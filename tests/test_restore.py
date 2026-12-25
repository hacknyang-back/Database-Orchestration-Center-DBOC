"""A restore keeps a way back, and its instructions really lead back (stand-in nodes, 모의 검증)."""
import pytest

from dboc.jobs import PlanBlocked

from fakes import lab  # noqa: F401

NAMES = ("db-01", "db-02", "db-03")


def orders(lab, name="db-01"):
    return lab.n[name].data["shop"]["orders"]


def verified_backup(lab):
    """A verified backup of the rows 1, 2, 3; row 4 is written after it."""
    b = lab.go("backup", cluster_id=lab.cid)["result"]["backup_id"]
    assert lab.go("backup-verify", backup_id=b)["status"] == "succeeded"
    lab.w.app_write(lab.n[lab.primary() or "db-01"], 4)
    return b


def copy_of(lab, j):
    return lab.svc.db.one("SELECT * FROM backups WHERE id=?", (j["result"]["pre_restore_backup_id"],))


def back(lab, j):
    """The three steps the stopped restore names, done as written."""
    pre = j["result"]["pre_restore_backup_id"]
    advice = j["result"]["attention"]["action"]
    assert advice.index(f"사본 #{pre}의 '복원 검증'") < advice.index("db-01의 MariaDB를 DBOC에서 다시 시작") < advice.index(f"사본 #{pre}를 복원")
    assert lab.go("backup-verify", backup_id=pre)["status"] == "succeeded"
    assert lab.go("service-control", host_id=lab.hid["db-01"], action="restart")["status"] == "succeeded"
    r = lab.go("restore", backup_id=pre)
    assert r["status"] == "succeeded", (r["error"], r["log"])


@pytest.mark.parametrize("channel", [{"sql": "No"}, {"io": "No"}])
def test_the_copy_is_not_taken_from_a_replica_that_stopped(lab, channel):
    """Its rows are old: going back to them would lose what the primary had."""
    lab.cluster(("db-01", "db-02"))
    b = verified_backup(lab)
    lab.n["db-02"].channel.update(channel)
    lab.w.app_write(lab.n["db-01"], 5)
    jid = lab.plan("restore", backup_id=b)
    assert any("db-02" in n and "멈춘 채" in n for n in lab.job(jid)["plan"]["notes"])
    j = lab.finish(jid)
    assert j["status"] == "succeeded", (j["error"], j["log"])
    assert copy_of(lab, j)["source_host"] == "db-01" and orders(lab) == [1, 2, 3] and lab.w.writers() == ["db-01"]
    assert channel.items() <= lab.n["db-02"].channel.items(), "a replica somebody stopped is not started by a restore"
    assert "db-02" in j["log"] and "멈춘 채" in j["log"]
    pre = j["result"]["pre_restore_backup_id"]
    assert lab.go("backup-verify", backup_id=pre)["status"] == "succeeded"
    assert lab.go("restore", backup_id=pre)["status"] == "succeeded" and orders(lab) == [1, 2, 3, 4, 5]


def test_the_copy_is_not_taken_from_a_replica_that_is_far_behind(lab):
    lab.cluster()
    b = verified_backup(lab)
    lab.n["db-03"].lagging = True                   # both threads run, the last row has not arrived
    lab.w.app_write(lab.n["db-01"], 5)
    lab.w.fault("call", node=lab.n["db-01"], match="read_only=ON", call=lambda: setattr(lab.n["db-03"], "lagging", False))
    j = lab.go("restore", backup_id=b)
    assert j["status"] == "succeeded", (j["error"], j["log"])
    assert copy_of(lab, j)["source_host"] == "db-02"


def test_an_unreachable_replica_does_not_leave_the_restore_half_done(lab):
    lab.cluster()
    b = verified_backup(lab)
    lab.n["db-03"].up = False
    j = lab.go("restore", backup_id=b)
    assert j["status"] == "succeeded", (j["error"], j["log"])
    assert orders(lab) == orders(lab, "db-02") == [1, 2, 3] and lab.w.writers() == ["db-01"] and "db-03" in j["log"]


@pytest.mark.parametrize("names", [("db-01",), NAMES])
@pytest.mark.parametrize("mode", ["refused", "lost"])
def test_a_failed_load_can_be_undone_by_following_the_instructions(lab, names, mode):
    lab.cluster(names)
    b = verified_backup(lab)
    lab.w.fault(mode, node=lab.n["db-01"], match="^ssh: upload .*mariadb --batch")
    j = lab.go("restore", backup_id=b)
    assert j["status"] == "failed" and lab.w.writers() == []
    back(lab, j)
    assert all(orders(lab, n) == [1, 2, 3, 4] for n in names) and lab.w.writers() == ["db-01"]


def test_a_socket_of_another_server_stops_the_restore_before_the_writes_are(lab):
    """It stopped at the load: the writes stayed closed, and the message spoke of data that may have changed in part."""
    lab.cluster()
    b = verified_backup(lab)
    lab.n["db-01"].socket_port = 3310
    j = lab.go("restore", backup_id=b)
    assert j["status"] == "failed" and "포트 3310의 DB" in j["error"] and "일부만" not in j["log"] and lab.w.writers() == ["db-01"], j
    assert not lab.svc.db.one("SELECT 1 FROM backups WHERE purpose='pre-restore'") and orders(lab) == [1, 2, 3, 4]


@pytest.mark.parametrize("port", ["3310", "none"])
def test_a_load_that_was_not_begun_is_not_called_half_done(lab, port):
    """The option file changed between the check and the load."""
    lab.cluster()
    b = verified_backup(lab)
    lab.w.fault("call", node=lab.n["db-01"], match="read_only=ON", call=lambda: setattr(lab.n["db-01"], "socket_port", port))
    j = lab.go("restore", backup_id=b)
    assert j["status"] == "failed" and "보내거나 받지 않았습니다" in j["error"] and "일부만" not in str(j) and "데이터를 바꾸기 전에" in str(j), j
    assert orders(lab) == [1, 2, 3, 4]


def test_a_replica_that_breaks_during_the_load_still_fails_the_restore(lab):
    lab.cluster()
    b = verified_backup(lab)
    lab.w.fault("call", node=lab.n["db-01"], match="read_only=ON", call=lambda: lab.n["db-03"].channel.update(sql="No"))
    j = lab.go("restore", backup_id=b)
    assert j["status"] == "failed" and "db-03" in j["error"]


def test_a_galera_restore_is_refused_when_it_is_planned(lab):
    """read_only on one member does not stop the writes of the others."""
    lab.cluster()
    b = verified_backup(lab)
    lab.svc.db.execute("UPDATE clusters SET topology='galera' WHERE id=?", (lab.cid,))
    before = len(lab.w.trace)
    with pytest.raises(PlanBlocked, match="Galera"):
        lab.plan("restore", backup_id=b)
    assert len(lab.w.trace) == before


def test_the_plan_says_which_writes_the_copy_does_not_have(lab):
    lab.cluster()
    assert "사본을 만드는 동안 들어온 쓰기는 사본에 없습니다" in lab.job(lab.plan("restore", backup_id=verified_backup(lab)))["plan"]["safety"]


def test_a_backup_without_checksums_is_called_loaded_only(lab):
    lab.cluster(("db-01",))
    b = lab.go("backup", cluster_id=lab.cid)["result"]["backup_id"]
    v = lab.go("backup-verify", backup_id=b)
    outcome = lambda jid, key: lab.svc.db.one("SELECT outcome FROM job_steps WHERE job_id=? AND key=?", (jid, key))["outcome"]  # noqa: E731
    assert "적재만 확인" in outcome(v["id"], "record")
    r = lab.go("restore", backup_id=b)
    assert r["status"] == "succeeded" and "적재만 확인" in outcome(r["id"], "verify"), "nothing was compared, so nothing 'matches'"


@pytest.mark.parametrize("state", ["fenced", "unreachable"])
def test_a_backup_is_verified_on_a_server_that_can_be_used(lab, state):
    """A restore, and its undo, need a verified copy: the first replica being out of use must not stop that."""
    lab.cluster()
    b = lab.go("backup", cluster_id=lab.cid)["result"]["backup_id"]
    lab.n["db-02"].ssh_up = False
    if state == "fenced":
        lab.svc.db.execute("UPDATE services SET desired_json=json_set(desired_json, '$.role', 'fenced') WHERE id=?", (lab.sid["db-02"],))
    else:
        lab.svc.db.execute("UPDATE hosts SET state='unreachable' WHERE id=?", (lab.hid["db-02"],))
    j = lab.go("backup-verify", backup_id=b)
    assert j["status"] == "succeeded" and j["host_id"] == lab.hid["db-03"]
