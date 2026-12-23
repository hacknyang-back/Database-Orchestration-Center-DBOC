"""Role changes, backup and restore end to end against stand-in nodes (see fakes.py). Controller decisions only: 모의 검증."""
import pytest

from fakes import CNF, Unscripted, lab  # noqa: F401


# ---- the stand-in itself: without a fault everything must pass, and it must not hide what it does not know ----------------

def test_a_switchover_without_faults_succeeds(lab):
    lab.cluster(proxies=2)
    lab.w.traffic = True
    j = lab.switchover()
    assert j["status"] == "succeeded", (j["error"], j["log"])
    assert lab.w.writers() == ["db-02"] == [lab.primary()] and lab.w.max_writers == 1
    assert lab.w.lost_writes(lab.n["db-02"]) == []
    assert [lab.n[x].channel["master"] for x in ("db-01", "db-03")] == [lab.n["db-02"].addr] * 2
    assert "read_only = ON" in lab.n["db-01"].files[CNF] and "read_only = ON" not in lab.n["db-02"].files[CNF]
    assert all(p.writers() == ["db-02"] for p in lab.w.proxies.values())
    assert lab.alerts() == []


def test_a_failover_and_the_rejoin_after_it_succeed_without_faults(lab):
    lab.cluster(proxies=1)
    old = lab.n["db-01"]
    old.up = False
    j = lab.go("failover", cluster_id=lab.cid)
    assert j["status"] == "succeeded", (j["error"], j["log"])
    assert lab.w.writers() == ["db-02"] == [lab.primary()] and lab.role("db-01") == "fenced"
    old.restart()
    assert old.read_only == 1, "the fence step wrote read_only=ON into the config file"
    j = lab.go("rejoin", cluster_id=lab.cid, service_id=lab.sid["db-01"])
    assert j["status"] == "succeeded", (j["error"], j["log"])
    assert lab.role("db-01") == "replica" and lab.w.max_writers == 1


def test_a_backup_its_verification_and_a_restore_succeed_without_faults(lab):
    lab.cluster()
    j = lab.go("backup", cluster_id=lab.cid)
    assert j["status"] == "succeeded", (j["error"], j["log"])
    bid = j["result"]["backup_id"]
    assert lab.go("backup-verify", backup_id=bid)["status"] == "succeeded"
    lab.w.app_write(lab.n["db-01"], 4)
    j = lab.go("restore", backup_id=bid, cluster_id=lab.cid)
    assert j["status"] == "succeeded", (j["error"], j["log"])
    assert all(lab.n[x].data["shop"]["orders"] == [1, 2, 3] for x in ("db-01", "db-02", "db-03"))
    assert lab.w.writers() == ["db-01"]


def test_the_stand_in_reports_what_it_does_not_know(lab):
    lab.cluster()
    m = lab.svc.db.one("SELECT * FROM services WHERE id=?", (lab.sid["db-01"],))
    from dboc.sqlexec import query
    with pytest.raises(Unscripted):
        lab.run(query(lab.n["db-01"].addr, m["port"], "u", "p", "SELECT something_new"))
    with pytest.raises(Unscripted):
        lab.run(query("192.0.2.99", 3306, "u", "p", "SELECT 1"))
    assert len(lab.w.unscripted) == 2
    lab.w.unscripted.clear()


# ---- a switchover that stops before, at and after the promotion ------------------------------------------------------------

FREEZE, OPEN = "SET GLOBAL read_only=ON", "SET GLOBAL read_only=OFF"


def service(lab, name, action="restart"):
    return lab.go("service-control", host_id=lab.hid[name], action=action)


def test_a_lost_promotion_reply_never_opens_two_writers(lab):
    lab.cluster()
    lab.w.fault("lost", node=lab.n["db-02"], match=OPEN)
    j = lab.switchover()
    assert j["status"] == "failed" and lab.w.max_writers == 1
    assert lab.w.writers() == ["db-01"] == [lab.primary()]
    assert "read_only=OFF 확인" in j["log"] and "재합류" in j["log"], "the candidate lost its replication channel"
    assert lab.go("rejoin", cluster_id=lab.cid, service_id=lab.sid["db-02"])["status"] == "succeeded"


def test_an_unreachable_candidate_after_the_promotion_command_keeps_the_old_primary_closed_until_it_is_known(lab):
    lab.cluster()
    lab.w.fault("cut-lost", node=lab.n["db-02"], match=OPEN)
    j = lab.switchover()
    assert j["status"] == "failed" and lab.w.max_writers == 1 and lab.w.writers() == ["db-02"]
    assert lab.n["db-01"].read_only == 1 and "다음 행동" in j["log"]
    lab.w.aftermath()
    lab.collect()
    assert lab.primary() == "db-02" and lab.role("db-01") == "fenced", "recorded as soon as the node can be read"
    assert lab.go("rejoin", cluster_id=lab.cid, service_id=lab.sid["db-01"])["status"] == "succeeded"
    assert lab.w.max_writers == 1


def test_the_stated_way_out_works_when_the_promotion_never_arrived(lab):
    lab.cluster()
    lab.w.fault("cut", node=lab.n["db-02"], match=OPEN)
    j = lab.switchover()
    assert lab.w.writers() == [] and "재합류" in j["log"] and "db-01의 MariaDB를 DBOC에서 다시 시작" in j["log"]
    lab.w.aftermath()
    bad = [a for a in lab.alerts() if a["what"] == "쓰기 가능한 노드 없음"]
    assert bad and "재합류" in bad[0]["action"]
    rejoin = lab.plan("rejoin", cluster_id=lab.cid, service_id=lab.sid["db-02"])
    assert service(lab, "db-01")["status"] == "succeeded" and lab.w.writers() == ["db-01"]
    assert lab.finish(rejoin)["status"] == "succeeded"
    assert lab.alerts() == [] and lab.w.max_writers == 1


def test_a_candidate_that_already_took_writes_becomes_the_recorded_primary(lab):
    lab.cluster()
    cand = lab.n["db-02"]
    lab.w.traffic = True                # an application writes to every node that lets it
    lab.w.fault("call", node=cand, match=OPEN, call=lambda: lab.w.fault("refused", node=cand, match=r"^SELECT @@server_id"))
    j = lab.switchover()
    assert j["status"] == "failed" and lab.w.max_writers == 1
    assert lab.w.writers() == ["db-02"] == [lab.primary()] and lab.w.lost_writes(cand) == []


def test_reopening_is_reported_only_after_reading_it_back(lab):
    lab.cluster()
    lab.w.fault("lost", node=lab.n["db-01"], match=FREEZE)
    lab.w.fault("refused", node=lab.n["db-01"], match=OPEN, times=9)
    j = lab.switchover()
    assert lab.w.writers() == [] and "쓰기 재개" not in j["log"] and "다음 행동" in j["log"]
    assert any(a["what"] == "쓰기 가능한 노드 없음" and "db-01" in a["action"] for a in lab.alerts())
    assert service(lab, "db-01")["status"] == "succeeded" and lab.w.writers() == ["db-01"]


def test_a_write_stop_that_is_still_waiting_on_the_server_is_ended_before_writes_are_reopened(lab):
    lab.cluster()
    lab.w.fault("late", node=lab.n["db-01"], match=FREEZE)
    lab.switchover()
    lab.w.aftermath()
    assert lab.w.writers() == ["db-01"]


# ---- cancel ----------------------------------------------------------------------------------------------------------------

def cancel_at(lab, node, match, nth=1):
    lab.w.fault("call", node=lab.n[node], match=match, nth=nth, call=lambda: lab.svc.jobs.cancel(lab.jid, "admin1"))


def test_cancelling_during_the_write_stop_reopens_writes_and_says_cancelled(lab):
    lab.cluster()
    lab.jid = lab.plan("switchover", cluster_id=lab.cid, candidate_service_id=lab.sid["db-02"])
    cancel_at(lab, "db-01", FREEZE)
    j = lab.finish(lab.jid)
    assert j["status"] == "cancelled" and lab.w.writers() == ["db-01"]
    assert "실패" not in j["log"] and "None" not in j["log"] and "중단" in j["log"]
    assert j["steps"]["catchup"] == "cancelled" and j["steps"]["freeze"] == "succeeded"


def test_cancelling_after_the_promotion_waits_until_the_roles_are_recorded(lab):
    lab.cluster()
    lab.jid = lab.plan("switchover", cluster_id=lab.cid, candidate_service_id=lab.sid["db-02"])
    cancel_at(lab, "db-02", OPEN)
    j = lab.finish(lab.jid)
    assert j["status"] == "cancelled" and j["steps"]["model"] == "succeeded" and j["steps"]["verify"] == "cancelled"
    assert lab.w.writers() == ["db-02"] == [lab.primary()] and lab.role("db-01") == "replica"
    assert lab.alerts() == []


def test_cancelling_a_backup_verification_does_not_turn_it_into_a_failure(lab):
    lab.cluster()
    bid = lab.go("backup", cluster_id=lab.cid)["result"]["backup_id"]
    lab.jid = lab.svc.db.one("SELECT MAX(id) AS n FROM jobs")["n"] + 1
    lab.w.fault("call", match="mariadb-install-db --no-defaults", call=lambda: lab.svc.jobs.cancel(lab.jid, "admin1"))
    j = lab.go("backup-verify", backup_id=bid)
    assert j["id"] == lab.jid and j["status"] == "cancelled"
    assert lab.svc.db.one("SELECT verify_status FROM backups WHERE id=?", (bid,))["verify_status"] == "unverified"


def test_cancelling_a_restore_after_the_write_stop_says_that_writes_are_stopped(lab):
    lab.cluster()
    bid = lab.go("backup", cluster_id=lab.cid)["result"]["backup_id"]
    lab.go("backup-verify", backup_id=bid)
    lab.jid = lab.plan("restore", backup_id=bid, cluster_id=lab.cid)
    cancel_at(lab, "db-01", FREEZE)
    j = lab.finish(lab.jid)
    assert j["status"] == "cancelled" and "다음 행동" in j["log"]
    assert lab.w.writers() == [] and any(a["what"] == "쓰기 가능한 노드 없음" for a in lab.alerts())


# ---- the Controller restarts in the middle -----------------------------------------------------------------------------------

@pytest.mark.parametrize("node,match,says", [("db-02", "MASTER_GTID_WAIT", "db-01의 MariaDB를 DBOC에서 다시 시작"), ("db-01", "^CHANGE MASTER", "db-02")])
def test_a_restart_in_the_middle_of_a_switchover_leaves_one_warning_with_the_next_action(lab, node, match, says):
    lab.cluster()
    lab.w.fault("died", node=lab.n[node], match=match)
    j = lab.switchover()
    lab.boot()
    j = lab.job(j["id"])
    assert j["status"] == "interrupted" and "건너뜁니다" not in j["error"] and "다음 행동" in j["log"] and says in j["log"]
    warned = lab.events("작업 중단")
    assert len(warned) == 1 and warned[0]["scope"] == f"cluster:{lab.cid}" and says in warned[0]["detail"]


def test_a_restart_during_a_backup_marks_it_failed_and_removes_the_partial_copy(lab):
    lab.cluster()
    lab.w.fault("died", match="^ssh: download")
    j = lab.go("backup", cluster_id=lab.cid)
    lab.boot()
    assert [b["status"] for b in lab.svc.db.all("SELECT status FROM backups")] == ["failed"]
    assert list((lab.settings.data_dir / "backups").glob("b*")) == []
    j = lab.job(j["id"])
    assert "다음 행동" in j["log"] and "적용 재개" in j["log"], "the replica's SQL thread is still stopped"
    assert lab.go("repl-apply", cluster_id=lab.cid, service_id=lab.sid["db-03"], action="resume")["status"] == "succeeded"


# ---- a third server that does not answer ------------------------------------------------------------------------------------

def test_a_third_server_that_is_down_is_a_warning_and_does_not_stop_the_switchover(lab):
    lab.cluster()
    lab.n["db-03"].reach = lab.n["db-03"].ssh_up = False
    jid = lab.plan("switchover", cluster_id=lab.cid, candidate_service_id=lab.sid["db-02"])
    assert any("db-03" in w for w in lab.job(jid)["plan"]["warnings"])
    closed = {}
    lab.w.fault("call", node=lab.n["db-01"], match=FREEZE, call=lambda: closed.update(at=lab.w.clock.monotonic()))
    lab.w.fault("call", node=lab.n["db-02"], match=OPEN, call=lambda: closed.update(open=lab.w.clock.monotonic()))
    j = lab.finish(jid)
    assert j["status"] == "succeeded", j["error"]
    assert closed["open"] - closed["at"] < 10, "no extra write stop for a server that was known to be away"
    assert lab.w.writers() == ["db-02"] == [lab.primary()] and "db-03" in j["log"].split("다음 행동")[1]
    lab.n["db-03"].reach = lab.n["db-03"].ssh_up = True
    assert any(a["host"] == "db-03" and "재합류" in a["action"] for a in lab.alerts()), "it still replicates from the old primary"
    assert lab.go("rejoin", cluster_id=lab.cid, service_id=lab.sid["db-03"])["status"] == "succeeded"
    assert lab.alerts() == []


def test_a_connection_attempt_has_its_own_short_limit(monkeypatch):
    import pymysql
    from dboc import sqlexec
    seen = {}
    monkeypatch.setattr(pymysql, "connect", lambda **k: seen.update(k))
    sqlexec._connect("192.0.2.1", 3306, "u", "p", None, 70)
    assert seen["connect_timeout"] <= 10 and seen["read_timeout"] >= 70


# ---- Galera conversion ------------------------------------------------------------------------------------------------------

def test_a_stopped_galera_conversion_reopens_the_source(lab, monkeypatch):
    """Only the write stop of the conversion is driven here; its plan needs a real package and network inspection."""
    from dboc.jobs import Step
    from dboc.mariadb import galera
    lab.cluster()
    p = {"cluster_id": lab.cid, "seed_service_id": lab.sid["db-01"], "host_id": lab.hid["db-01"]}
    d = lab.svc.jobs.definitions["galera-create"]

    async def plan(ctx):
        return {"summary": "x"}

    def steps(ctx):
        real = {s.key: s for s in galera._create_steps(ctx)}
        return [real["freeze"], Step("later", "later", real["freeze"].fn)]
    monkeypatch.setattr(d, "plan", plan)
    monkeypatch.setattr(d, "steps", steps)
    lab.jid = lab.plan("galera-create", **p)
    cancel_at(lab, "db-01", FREEZE)
    j = lab.finish(lab.jid)
    assert j["status"] == "cancelled" and lab.w.writers() == ["db-01"] and "실패" not in j["log"]
    lab.w.fault("lost", node=lab.n["db-01"], match=FREEZE)
    j = lab.go("galera-create", **p)
    assert j["status"] == "failed" and lab.w.writers() == ["db-01"]
