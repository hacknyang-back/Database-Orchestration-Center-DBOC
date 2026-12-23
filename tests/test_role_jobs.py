"""Role changes, backup and restore end to end against stand-in nodes (see fakes.py). Controller decisions only: 모의 검증."""
import pytest

from dboc.jobs import PlanBlocked
from dboc.mariadb import replication, service as service_mod

from fakes import CNF, Ssh, Unscripted, lab  # noqa: F401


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


# ---- the old primary is closed for its next start before anybody else is opened ------------------------------------------------

def file_closed(lab, name="db-01"):
    return "read_only = ON" in lab.n[name].files[CNF]


def test_the_file_of_the_old_primary_is_closed_before_writes_stop(lab):
    """Before the promotion for safety, before the write stop so that it does not last longer."""
    lab.cluster()
    assert lab.switchover()["status"] == "succeeded"
    ops = [(n, t) for n, t, _ in lab.w.trace]
    assert ops.index(("db-01", f"ssh: write {CNF}")) < ops.index(("db-01", FREEZE)) < ops.index(("db-02", OPEN))


def test_an_old_primary_that_restarts_during_the_catch_up_does_not_stop_the_switchover(lab):
    lab.cluster()
    lab.w.traffic = True
    lab.w.fault("call", node=lab.n["db-02"], match="MASTER_GTID_WAIT", call=lab.n["db-01"].restart)
    j = lab.switchover()
    assert j["status"] == "succeeded", (j["error"], j["log"])
    assert lab.w.writers() == ["db-02"] == [lab.primary()] and lab.w.max_writers == 1 and lab.w.lost_writes(lab.n["db-02"]) == []


@pytest.mark.parametrize("why", ["disk", "no SSH"])
def test_nobody_is_promoted_and_no_write_is_stopped_when_the_file_cannot_be_closed(lab, why):
    lab.cluster()
    lab.n["db-01"].disk_ro, lab.n["db-01"].ssh_up = why == "disk", why != "no SSH"
    j = lab.switchover()
    said = [t for n, t, _ in lab.w.trace if FREEZE in t or (n == "db-02" and OPEN in t)]
    assert j["status"] == "failed" and said == [] and lab.w.writers() == ["db-01"] == [lab.primary()]
    assert "승격하지 않습니다" in j["error"] and "Failover" in j["log"], j["log"]
    assert not file_closed(lab) and lab.alerts() == []


@pytest.mark.parametrize("how", ["failed", "cancelled"])
def test_a_switchover_that_goes_back_opens_the_file_again(lab, how):
    lab.cluster()
    before = lab.n["db-01"].files[CNF]
    lab.jid = lab.plan("switchover", cluster_id=lab.cid, candidate_service_id=lab.sid["db-02"])
    if how == "failed":
        lab.w.fault("refused", node=lab.n["db-02"], match="MASTER_GTID_WAIT")
    else:
        cancel_at(lab, "db-01", FREEZE)
    assert lab.finish(lab.jid)["status"] == how
    assert "db-01" in [n for n, t, _ in lab.w.trace if t == f"ssh: write {CNF}"] and before.strip() in lab.n["db-01"].files[CNF]
    lab.n["db-01"].restart()
    assert lab.w.writers() == ["db-01"] == [lab.primary()]


def test_going_back_opens_writes_before_it_connects_for_the_file(lab):
    """Applications wait, and an SSH connection may have to wait for a free slot."""
    lab.cluster()
    lab.w.fault("refused", node=lab.n["db-02"], match="MASTER_GTID_WAIT")
    lab.switchover()
    ops = [(n, t) for n, t, _ in lab.w.trace]
    back = ops[next(i for i, (n, t) in enumerate(ops) if n == "db-02" and "MASTER_GTID_WAIT" in t):]
    assert back.index(("db-01", OPEN)) < next(i for i, (n, t) in enumerate(back) if n == "db-01" and t.startswith("ssh:")) and not file_closed(lab)


def in_doubt(lab):
    """The promotion was applied, nobody knows, and db-02 is out of reach."""
    lab.cluster()
    lab.w.fault("cut-lost", node=lab.n["db-02"], match=OPEN)
    assert lab.switchover()["status"] == "failed" and file_closed(lab)


def db02_is_back(lab):
    lab.n["db-02"].reach = lab.n["db-02"].ssh_up = True
    lab.w.links()


@pytest.mark.parametrize("how", ["already running", "refused", "died"])
def test_a_start_that_starts_nothing_leaves_the_file_closed(lab, how):
    in_doubt(lab)
    if how != "already running":
        lab.w.fault(how, node=lab.n["db-01"], match="systemctl restart")
    j = service(lab, "db-01", "start" if how == "already running" else "restart")
    assert j["status"] == ("controller-died" if how == "died" else "failed"), j["log"]
    if how == "died":
        lab.boot()
    assert file_closed(lab)
    db02_is_back(lab)
    lab.collect()
    assert lab.primary() == "db-02"
    lab.n["db-01"].restart()
    lab.w.links()
    assert lab.w.writers() == ["db-02"] and lab.w.max_writers == 1


def test_a_start_of_the_running_primary_closes_the_candidate_that_it_settles_the_question_against(lab):
    lab.cluster()
    lab.w.fault("died", node=lab.n["db-01"], match="^STOP ALL")             # db-02 is promoted and its file is open
    lab.switchover()
    lab.n["db-02"].up = False                                               # MariaDB crashed; the server itself answers
    lab.w.changed(lab.n["db-02"], "crash")
    lab.boot()
    a = lab.n["db-01"]
    a.files[CNF] = a.files[CNF].replace("read_only = ON\n", "")             # somebody opens the old one on the server
    a.restart()
    lab.w.links()
    lab.collect()
    lab.w.max_writers = 1
    assert service(lab, "db-01", "start")["status"] == "succeeded"
    lab.n["db-02"].restart()
    lab.w.links()
    assert lab.w.writers() == ["db-01"] and lab.w.max_writers == 1


def test_a_server_that_was_fenced_while_it_started_is_not_opened(lab, monkeypatch):
    """The collector reaches the promoted candidate during the restart, records it, and loses it again before the last look at the others."""
    in_doubt(lab)
    real, once = service_mod.sql_ping, []

    async def ping(ctx, svc, attempts=20):
        r = await real(ctx, svc, attempts)
        if not once:
            once.append(1)
            db02_is_back(lab)
            await lab.svc.collector.collect_sql_all()
            lab.n["db-02"].reach = lab.n["db-02"].ssh_up = False
        return r
    monkeypatch.setattr(service_mod, "sql_ping", ping)
    j = service(lab, "db-01")
    assert lab.primary() == "db-02" and lab.role("db-01") == "fenced", "the set-up"
    assert j["status"] == "failed" and file_closed(lab) and lab.w.writers() == ["db-02"] and lab.w.max_writers == 1


@pytest.mark.parametrize("op", ["ssh: cat", "ssh: install", "ssh: write"])
def test_a_primary_that_restarts_again_before_its_file_is_open_is_said_to_be_closed(lab, op):
    lab.cluster()
    lab.w.fault("died", node=lab.n["db-02"], match="MASTER_GTID_WAIT")
    lab.switchover()
    lab.boot()

    def armed():
        lab.w.fault("call", node=lab.n["db-01"], match=op, call=lab.n["db-01"].restart)
    lab.w.fault("call", node=lab.n["db-01"], match=OPEN, call=armed)
    j = service(lab, "db-01")
    assert j["status"] == "failed" and "쓰기를 받지 않" in j["error"] and "그런 줄이 없으면" in j["log"] and lab.w.writers() == []
    assert service(lab, "db-01")["status"] == "succeeded" and lab.w.writers() == ["db-01"] and not file_closed(lab)


def test_a_primary_that_was_fenced_after_it_was_opened_is_not_opened_again(lab, monkeypatch):
    """Before its file is changed it restarts by itself, closed, and the promoted candidate is found and recorded."""
    in_doubt(lab)
    real = replication.set_cnf_role

    async def set_cnf_role(ctx, m, role, by=""):
        if m["host_name"] == "db-01" and role == "primary":
            lab.n["db-01"].restart()
            db02_is_back(lab)
            await lab.svc.collector.collect_sql_all()
            assert lab.w.writers() == ["db-02"] == [lab.primary()] and lab.role("db-01") == "fenced", "the set-up"
            lab.w.max_writers = 1
        return await real(ctx, m, role, by)
    monkeypatch.setattr(replication, "set_cnf_role", set_cnf_role)
    j = service(lab, "db-01")
    assert lab.w.writers() == ["db-02"] and lab.w.max_writers == 1 and j["status"] == "failed" and "다른 서버로 바뀌었습니다" in j["error"]


def test_a_server_that_became_the_primary_during_its_restart_must_accept_writes_too(lab, monkeypatch):
    """The promotion was applied, its file is still closed, and it is recorded just before the restart."""
    in_doubt(lab)
    db02_is_back(lab)
    real = Ssh.run

    async def run(self, c, *a, **k):
        if c.startswith("systemctl restart"):
            await lab.svc.collector.collect_sql_all()
            assert lab.primary() == "db-02" and lab.w.writers() == ["db-02"], "the set-up"
        return await real(self, c, *a, **k)
    monkeypatch.setattr(Ssh, "run", run)
    j = service(lab, "db-02")
    assert lab.w.writers() == [] and j["status"] == "failed" and "쓰기를 받지 않" in j["error"], j["log"]


def test_one_lost_answer_does_not_turn_a_good_restart_into_a_failure(lab, monkeypatch):
    lab.cluster()
    real = service_mod.set_host_state

    def armed(*a, **k):
        lab.w.fault("refused", node=lab.n["db-01"], match="SELECT @@read_only")
        return real(*a, **k)
    monkeypatch.setattr(service_mod, "set_host_state", armed)
    j = service(lab, "db-01")
    assert j["status"] == "succeeded" and lab.w.writers() == ["db-01"], j["log"]


@pytest.mark.parametrize("why", ["file not readable", "started before"])
def test_a_start_that_leaves_the_primary_closed_is_no_success(lab, why):
    lab.cluster()
    lab.w.fault("died", node=lab.n["db-02"], match="MASTER_GTID_WAIT")
    lab.switchover()
    lab.boot()
    if why == "file not readable":
        lab.w.fault("call", node=lab.n["db-01"], match="systemctl restart",
                    call=lambda: lab.w.fault("refused", node=lab.n["db-01"], match="ssh: cat"))
    j = service(lab, "db-01", "start" if why == "started before" else "restart")
    assert lab.w.writers() == [] and j["status"] == "failed"
    assert "쓰기를 받지 않" in j["error"] and "재시작" in j["log"] and CNF in j["log"], j["log"]
    assert service(lab, "db-01")["status"] == "succeeded" and lab.w.writers() == ["db-01"]


def test_a_primary_is_not_opened_next_to_a_candidate_that_came_back_while_it_started(lab):
    in_doubt(lab)
    lab.w.fault("call", node=lab.n["db-01"], match="systemctl restart", call=lambda: db02_is_back(lab))
    j = service(lab, "db-01")
    assert j["status"] == "failed" and "쓰기 노드가 둘" in j["log"] and file_closed(lab)
    assert lab.w.writers() == ["db-02"] and lab.w.max_writers == 1


@pytest.mark.parametrize("op", ["ssh: cat", "ssh: install", "ssh: write"])
def test_going_back_ends_with_an_open_primary_although_it_restarts_in_between(lab, op):
    """With the line still in its file it comes up closed, after its writes had been opened."""
    lab.cluster()

    def armed():
        lab.w.fault("call", node=lab.n["db-01"], match=op, call=lab.n["db-01"].restart)
    lab.w.fault("call", node=lab.n["db-01"], match=OPEN, call=armed)
    lab.w.fault("refused", node=lab.n["db-02"], match="MASTER_GTID_WAIT")
    assert lab.switchover()["status"] == "failed" and lab.n["db-01"].pid > 1
    assert lab.w.writers() == ["db-01"] and not file_closed(lab)


@pytest.mark.parametrize("line", ["read_only = ON", "read_only=on", "read_only = TRUE", "read_only=1", 'read_only = "ON"', "read_only='on'", "read-only = ON"])
def test_a_switchover_that_goes_back_leaves_the_line_of_somebody_else(lab, line):
    lab.cluster()
    lab.n["db-01"].files[CNF] += line + "\n"
    before = lab.n["db-01"].files[CNF]
    lab.w.fault("refused", node=lab.n["db-02"], match="MASTER_GTID_WAIT")
    assert lab.switchover()["status"] == "failed" and lab.w.writers() == ["db-01"]
    assert lab.n["db-01"].files[CNF] == before


@pytest.mark.parametrize("line", ["read_only = ON", 'read_only = "ON"', "read-only = ON"])
@pytest.mark.parametrize("ours", ["removed", "still there"])
def test_a_line_that_somebody_wrote_later_is_not_taken_for_ours(lab, ours, line):
    lab.cluster()
    lab.w.fault("call", node=lab.n["db-01"], match=FREEZE, call=lambda: setattr(lab.n["db-01"], "ssh_up", False))
    lab.w.fault("refused", node=lab.n["db-02"], match="MASTER_GTID_WAIT")
    lab.switchover()
    lab.n["db-01"].ssh_up = True
    if ours == "removed":
        lab.n["db-01"].files[CNF] = lab.n["db-01"].files[CNF].replace("read_only = ON\n", "")
    lab.n["db-01"].files[CNF] += line + "\n"
    service(lab, "db-01")
    assert line in lab.n["db-01"].files[CNF] and lab.w.writers() == []


def test_the_file_is_opened_again_when_nobody_heard_that_it_was_closed(lab):
    lab.cluster()
    lab.w.fault("lost", node=lab.n["db-01"], match=f"ssh: write {CNF}")
    assert lab.switchover()["status"] == "failed"
    assert lab.w.writers() == ["db-01"] and not file_closed(lab)


def test_a_restart_can_be_planned_while_ssh_is_down(lab):
    lab.cluster()
    lab.n["db-01"].ssh_up = False
    assert lab.job(lab.plan("service-control", host_id=lab.hid["db-01"], action="restart"))["status"] == "awaiting-approval"


def test_a_line_that_could_not_be_taken_back_is_reported_and_a_start_through_dboc_removes_it(lab):
    lab.cluster()
    lab.w.fault("call", node=lab.n["db-01"], match=FREEZE, call=lambda: setattr(lab.n["db-01"], "ssh_up", False))
    lab.w.fault("refused", node=lab.n["db-02"], match="MASTER_GTID_WAIT")
    j = lab.switchover()
    assert j["status"] == "failed" and lab.w.writers() == ["db-01"], "writes do not wait for the file"
    a = j["result"]["attention"]["action"]
    assert CNF in a and "읽기 전용으로 시작" in a
    lab.n["db-01"].ssh_up = True
    lab.n["db-01"].restart()                        # by itself, before anybody did that
    lab.w.links()
    assert lab.w.writers() == []
    assert any(x["what"] == "쓰기 가능한 노드 없음" and "db-01의 MariaDB를 DBOC에서 다시 시작" in x["action"] for x in lab.alerts())
    jid = lab.plan("service-control", host_id=lab.hid["db-01"], action="restart")
    assert any(CNF in n and "read_only = ON" in n for n in lab.job(jid)["plan"]["notes"]), "the plan says what it changes"
    assert lab.finish(jid)["status"] == "succeeded" and lab.w.writers() == ["db-01"] and not file_closed(lab)


@pytest.mark.parametrize("mode,node", [("cut-lost", "db-02"), ("refused", "db-01")], ids=["promotion unknown", "demotion failed"])
def test_an_old_primary_stays_closed_when_the_switchover_ended_halfway(lab, mode, node):
    lab.cluster(proxies=1)
    lab.w.fault(mode, node=lab.n[node], match=OPEN if node == "db-02" else "^STOP ALL")
    j = lab.switchover()
    assert j["status"] == "failed" and lab.w.writers() == ["db-02"]
    if node == "db-01":                             # known to be closed: no warning about a second writer
        a = j["result"]["attention"]["action"]
        assert "'재합류'" in a and "쓰기 가능으로 시작" not in a
    lab.n["db-01"].restart()
    lab.w.links()
    assert lab.w.writers() == ["db-02"] and lab.w.max_writers == 1


def test_a_start_leaves_a_line_that_somebody_else_wrote(lab):
    lab.cluster()
    lab.n["db-01"].files[CNF] += "read_only = ON\n"
    j = service(lab, "db-01")
    assert file_closed(lab) and lab.w.writers() == [] and j["status"] == "failed" and CNF in j["log"], "and says that nobody accepts writes"


def test_a_start_that_cannot_open_the_file_opens_writes_and_says_what_is_left(lab):
    lab.cluster()
    lab.w.fault("died", node=lab.n["db-02"], match="MASTER_GTID_WAIT")
    lab.switchover()
    lab.boot()
    lab.n["db-01"].disk_ro = True
    j = service(lab, "db-01")
    assert j["status"] == "failed" and lab.w.writers() == ["db-01"] and file_closed(lab)
    assert CNF in j["log"] and "읽기 전용으로 시작" in j["log"], j["log"]
    lab.n["db-01"].disk_ro = False
    assert service(lab, "db-01")["status"] == "succeeded" and lab.w.writers() == ["db-01"] and not file_closed(lab)


@pytest.mark.parametrize("kind", ["switchover", "failover"])
def test_only_an_old_primary_that_was_not_closed_is_said_to_start_writable(lab, kind):
    lab.cluster()
    if kind == "failover":
        lab.n["db-01"].up = lab.n["db-01"].ssh_up = False
        lab.w.links()
    lab.w.fault("refused", node=lab.n["db-01" if kind == "switchover" else "db-03"], match="CHANGE MASTER")
    j = lab.switchover() if kind == "switchover" else lab.go("failover", cluster_id=lab.cid)
    assert j["status"] == "failed" and lab.primary() == "db-02"
    assert ("쓰기 가능으로 시작해" in j["result"]["attention"]["action"]) == (kind == "failover")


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


@pytest.mark.parametrize("where", ["closed before", "after the conversion"])
def test_a_galera_conversion_only_reopens_what_it_closed(lab, monkeypatch, where):
    from dboc.jobs import Step, StepFailed
    from dboc.mariadb import galera
    lab.cluster()
    d = lab.svc.jobs.definitions["galera-create"]

    async def plan(ctx):
        return {"summary": "x"}

    async def fail(ctx):
        raise StepFailed("검증 실패")
    keys = ["freeze"] if where == "closed before" else ["freeze", "model"]
    monkeypatch.setattr(d, "plan", plan)
    monkeypatch.setattr(d, "steps", lambda ctx: [s for s in galera._create_steps(ctx) if s.key in keys] + [Step("later", "later", fail)])
    jid = lab.plan("galera-create", cluster_id=lab.cid, seed_service_id=lab.sid["db-01"], host_id=lab.hid["db-01"], galera_name="g", shared_server_id=9, wsrep_gtid_domain_id=9)
    if where == "closed before":
        lab.w.set_read_only(lab.n["db-01"], True)
    j = lab.finish(jid)
    assert j["status"] == "failed" and lab.w.writers() == [] and "노드 정지 전" not in j["log"]
    assert ("이미 read_only" in j["error"]) == (where == "closed before")


# ---- fenced: only that node's own rejoin may lift it ------------------------------------------------------------------------

def test_rejoining_another_server_does_not_lift_the_fence_of_the_old_primary(lab):
    lab.cluster()
    lab.w.fault("refused", node=lab.n["db-01"], match="^STOP ALL")
    j = lab.switchover()
    assert j["status"] == "failed" and lab.role("db-01") == "fenced" and j["result"]["left"] == ["db-01", "db-03"]
    assert lab.go("rejoin", cluster_id=lab.cid, service_id=lab.sid["db-03"])["status"] == "succeeded"
    assert lab.role("db-01") == "fenced", "its config file would still start it writable"
    with pytest.raises(PlanBlocked, match="격리"):
        service(lab, "db-01")
    assert lab.go("rejoin", cluster_id=lab.cid, service_id=lab.sid["db-01"])["status"] == "succeeded"
    assert lab.role("db-01") == "replica" and lab.w.max_writers == 1 and lab.alerts() == []


def test_a_planned_switchover_works_while_a_failed_primary_is_still_fenced(lab):
    lab.cluster()
    lab.w.app_write(lab.n["db-01"], 4)
    lost = lab.n["db-01"]
    lost.up = False
    assert lab.go("failover", cluster_id=lab.cid, candidate_service_id=lab.sid["db-02"])["status"] == "succeeded"
    lost.log.append((0, lost.sid, 99))              # committed there, never sent: it can only come back by a reseed
    lost.restart()
    jid = lab.plan("switchover", cluster_id=lab.cid, candidate_service_id=lab.sid["db-03"])
    assert any("db-01" in w and "격리" in w for w in lab.job(jid)["plan"]["warnings"])
    j = lab.finish(jid)
    assert j["status"] == "succeeded", j["error"]
    assert lab.primary() == "db-03" and lab.role("db-01") == "fenced" and lost.channel is None and lost.read_only == 1
    assert lab.w.writers() == ["db-03"] and lab.w.max_writers == 1


def test_following_the_advice_before_the_next_collection_never_opens_two_writers(lab):
    lab.cluster()
    lab.w.fault("cut-lost", node=lab.n["db-02"], match=OPEN)
    lab.switchover()
    restart = lab.plan("service-control", host_id=lab.hid["db-01"], action="restart")
    assert any("재합류" in n for n in lab.job(restart)["plan"]["notes"]), "the order given by the stopped job is repeated in the plan"
    lab.w.aftermath()                               # db-02 answers again and is writable; no collection has seen it yet
    lab.svc.db.execute("UPDATE services SET observed_json=json_set(observed_json, '$.read_only', 'ON') WHERE id=?", (lab.sid["db-01"],))
    with pytest.raises(PlanBlocked, match="다른 서버가 쓰기를 받고 있어"):
        lab.plan("service-control", host_id=lab.hid["db-01"], action="start")
    with pytest.raises(PlanBlocked, match="쓰기를 받는 서버는 db-02"):
        lab.plan("rejoin", cluster_id=lab.cid, service_id=lab.sid["db-02"])
    assert lab.primary() == "db-02" and lab.role("db-01") == "fenced"
    with pytest.raises(PlanBlocked, match="역할이 바뀌었습니다"):
        lab.finish(restart)                         # planned while db-01 was still recorded as the primary
    assert lab.w.writers() == ["db-02"] and lab.w.max_writers == 1


# ---- the access layer (ProxySQL) keeps a fenced or drained server out --------------------------------------------------------

def lose_primary(lab, proxies=2):
    """The primary stops answering and its config file cannot be changed: if it comes back it is writable."""
    lab.cluster(proxies=proxies)
    lab.n["db-01"].up = lab.n["db-01"].ssh_up = False


def test_a_failover_shuts_the_old_primary_out_of_the_access_layer_before_it_promotes(lab):
    lose_primary(lab)
    assert lab.go("failover", cluster_id=lab.cid)["status"] == "succeeded"
    ops = [(n, t) for n, t, _ in lab.w.trace]
    out = [i for i, (n, t) in enumerate(ops) if n.startswith("px-") and "OFFLINE_HARD" in t]
    assert {ops[i][0] for i in out} == {"px-01", "px-02"} and max(out) < ops.index(("db-02", OPEN))
    lab.n["db-01"].restart()
    assert lab.n["db-01"].writable and all(p.writers() == ["db-02"] for p in lab.w.proxies.values())


def test_the_old_primary_stays_out_when_the_failover_fails_in_its_verification(lab):
    lose_primary(lab)
    lab.w.fault("refused", node=lab.n["db-02"], match="^INSERT INTO dboc_meta.deploy_check", times=9)
    assert lab.go("failover", cluster_id=lab.cid)["status"] == "failed"
    lab.n["db-01"].restart()
    assert all(p.writers() == ["db-02"] for p in lab.w.proxies.values())


def test_an_unreachable_proxy_does_not_stop_a_failover(lab):
    lose_primary(lab)
    lab.n["px-01"].reach = False
    j = lab.go("failover", cluster_id=lab.cid)
    assert j["status"] == "succeeded", j["error"]
    assert lab.n["px-02"].status(lab.n["db-01"].addr) == {"OFFLINE_HARD"} and "px-01" in j["log"]


def test_a_failover_that_does_not_promote_lets_the_primary_back_in(lab):
    lab.cluster(proxies=2)
    lab.n["db-01"].up = False
    lab.w.fault("refused", node=lab.n["db-02"], match="MASTER_GTID_WAIT")
    assert lab.go("failover", cluster_id=lab.cid)["status"] == "failed"
    lab.n["db-01"].restart()
    assert lab.w.writers() == ["db-01"] and all(p.writers() == ["db-01"] for p in lab.w.proxies.values())


def test_a_switchover_that_stops_after_the_promotion_shuts_the_old_primary_out(lab):
    lab.cluster(proxies=2)
    lab.w.fault("refused", node=lab.n["db-01"], match="^STOP ALL")
    lab.switchover()
    lab.n["db-01"].restart()                        # by hand on the server, against the advice
    assert all(p.writers() == ["db-02"] for p in lab.w.proxies.values())
    lab.w.set_read_only(lab.n["db-01"], True)
    assert lab.go("rejoin", cluster_id=lab.cid, service_id=lab.sid["db-01"])["status"] == "succeeded"
    assert all(p.status(lab.n["db-01"].addr) == {"ONLINE"} for p in lab.w.proxies.values()), "its own rejoin lets it back in"


def reconfigure(lab, monkeypatch):
    """Only the configuration step: accounts and routing probes need a real ProxySQL."""
    d = lab.svc.jobs.definitions["proxy-configure"]
    real = d.steps
    monkeypatch.setattr(d, "steps", lambda ctx: [s for s in real(ctx) if s.key == "apply"])
    return lab.go("proxy-configure", layer_id=lab.layer)


def test_a_reconfiguration_keeps_fenced_and_drained_servers_out(lab, monkeypatch):
    lose_primary(lab)
    assert lab.go("failover", cluster_id=lab.cid)["status"] == "succeeded"
    lab.n["db-01"].restart()
    assert lab.go("proxy-backend", layer_id=lab.layer, service_id=lab.sid["db-03"], action="drain")["status"] == "succeeded"
    j = reconfigure(lab, monkeypatch)
    assert j["status"] == "succeeded", j["error"]
    for p in lab.w.proxies.values():
        assert p.status(lab.n["db-01"].addr) == {"OFFLINE_HARD"} and p.status(lab.n["db-03"].addr) == {"OFFLINE_SOFT"}
        assert p.writers() == ["db-02"]


def test_a_drained_candidate_is_refused_because_the_proxies_would_have_no_writer(lab):
    lab.cluster(proxies=1)
    assert lab.go("proxy-backend", layer_id=lab.layer, service_id=lab.sid["db-02"], action="drain")["status"] == "succeeded"
    with pytest.raises(PlanBlocked) as e:
        lab.plan("switchover", cluster_id=lab.cid, candidate_service_id=lab.sid["db-02"])
    assert any("드레인" in r for r in e.value.reasons)


def test_a_status_change_is_not_loaded_over_a_running_configuration_that_does_not_list_the_server(lab):
    lab.cluster(proxies=1)
    px = lab.n["px-01"]
    px.memory = []                                  # someone emptied MEMORY without loading it: LOAD would drop every server
    j = lab.go("proxy-backend", layer_id=lab.layer, service_id=lab.sid["db-02"], action="drain")
    assert j["status"] == "failed" and "재구성" in j["log"] and px.writers() == ["db-01"]


@pytest.mark.parametrize("ssh,shown", [(True, True), (False, False)])
def test_a_failover_plan_warns_when_the_old_primary_server_is_still_alive(lab, ssh, shown):
    lab.cluster()
    lab.n["db-01"].reach, lab.n["db-01"].ssh_up = False, ssh
    for x in ("db-02", "db-03"):
        lab.n[x].channel.update(io="Connecting", blocked=True)       # the replicas lost it as well
    plan = lab.job(lab.plan("failover", cluster_id=lab.cid))["plan"]
    assert ("직접 접속하는 앱의 쓰기를 받을 수 있습니다" in (plan.get("warning") or "")) is shown
