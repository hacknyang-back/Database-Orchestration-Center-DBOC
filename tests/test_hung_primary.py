"""The MariaDB of the primary hangs: no answer to anybody, but its server can be reached with SSH. Seen on a real server (scripts/real_nodes.py, scene "frozen"):
after a failover it went on where it was, and took writes next to the new primary until DBOC's next round closed it. DBOC can stop it before it promotes."""
import pytest

from dboc.jobs import PlanBlocked

from fakes import CNF, Lab


@pytest.fixture
def lab(tmp_path, monkeypatch):
    x = Lab(tmp_path, monkeypatch, light=True)
    x.cluster()
    x.collect()
    n = x.n["db-01"]
    n.island, n.reach = True, False         # nobody gets an answer; SSH works, and systemd says: active
    x.w.links()
    yield x
    assert x.w.unscripted == []
    x.close()


def failover(lab):
    return lab.go("failover", cluster_id=lab.cid, candidate_service_id=lab.sid["db-02"])


def goes_on(lab):
    n = lab.n["db-01"]
    n.island, n.reach = False, True
    lab.w.links()


def test_it_is_stopped_before_the_promotion_and_stays_closed(lab):
    seen = []
    lab.w.on_change = lambda n: seen.append(lab.w.writers())
    j = failover(lab)
    assert j["status"] == "succeeded", j["error"]
    goes_on(lab)
    assert not lab.n["db-01"].up and lab.w.writers() == ["db-02"]
    assert seen and all(len(w) < 2 for w in seen), "never two that accept writes"
    lab.n["db-01"].restart()                # whoever starts it: its file was closed before it was stopped
    assert lab.n["db-01"].read_only


def test_the_plan_says_so(lab):
    plan = lab.job(lab.plan("failover", cluster_id=lab.cid))["plan"]
    assert any(c["kind"] == "stop" and "db-01" in c["detail"] for c in plan["changes"])
    assert "db-01" in plan["warning"] and "멈" in plan["warning"]


def test_no_promotion_while_it_cannot_be_stopped(lab):
    lab.n["db-01"].stuck = True       # waits for a disk that does not answer: not even SIGKILL ends it
    j = failover(lab)
    assert j["status"] == "failed" and "승격하지 않" in j["error"] and "db-01" in j["error"]
    assert lab.n["db-02"].read_only and "다음 행동" in j["log"]
    assert "read_only = ON" not in lab.n["db-01"].files[CNF], "it is the primary still, also after its next start"


def test_a_failover_that_stops_after_that_says_that_it_was_stopped(lab):
    lab.w.fault("refused", node=lab.n["db-02"], match="^STOP ALL SLAVES|^SET SESSION sql_log_bin=0")
    j = failover(lab)
    assert j["status"] == "failed" and not lab.n["db-01"].up, j["log"]
    said = j["log"].split("다음 행동")[1]
    assert "db-01" in said and "이 작업이 멈췄" in said and "시작" in said


@pytest.mark.parametrize("was", ["planned by 1.3.2", "SSH was down for the plan"])
def test_a_plan_that_does_not_stop_it_is_not_run_beside_it(lab, was):
    """Found in the review: the recheck saw it running, and the job went on without the stop, because the plan had none."""
    n = lab.n["db-01"]
    n.ssh_up = was == "planned by 1.3.2"
    jid = lab.plan("failover", cluster_id=lab.cid, candidate_service_id=lab.sid["db-02"])
    n.ssh_up = True
    if was == "planned by 1.3.2":
        lab.svc.db.execute("UPDATE jobs SET params_json=json_remove(params_json, '$.stop_old') WHERE id=?", (jid,))
    j = lab.finish(jid)
    assert j["status"] == "failed" and "다시 계획" in j["error"] and "db-01" in j["error"]
    assert lab.w.writers() == ["db-01"] and lab.w.max_writers == 1


def test_no_failover_is_planned_to_a_candidate_that_does_not_apply_what_it_received(lab):
    """Found in the review: the job would stop the old primary, and then find out."""
    c = lab.n["db-02"].channel
    c["sql"], c["io_pos"] = "No", "0-1001-999"
    with pytest.raises(PlanBlocked) as e:
        lab.plan("failover", cluster_id=lab.cid, candidate_service_id=lab.sid["db-02"])
    assert "db-02" in str(e.value.reasons) and "적용" in str(e.value.reasons)


def test_it_is_stopped_only_when_the_candidate_has_applied_everything(lab):
    lab.n["db-02"].lagging = True
    lab.n["db-02"].channel["io_pos"] = "0-1001-999"
    j = failover(lab)
    assert j["status"] == "failed" and lab.w.writers() == ["db-01"], "applications next to it can go on"


@pytest.mark.parametrize("step", ["MASTER_GTID_WAIT", "SET GLOBAL read_only=OFF"], ids=["before it was stopped", "after"])
def test_started_from_dboc_after_the_controller_died_it_accepts_writes_again(lab, step):
    """Found in the review: the line that the failover wrote into its file carried no mark, so DBOC took it for somebody else's."""
    jid = lab.plan("failover", cluster_id=lab.cid, candidate_service_id=lab.sid["db-02"])
    lab.w.fault("died", node=lab.n["db-02"], match=step)
    assert lab.finish(jid)["status"] == "controller-died"
    lab.boot()
    goes_on(lab)
    lab.collect()
    j = lab.go("service-control", host_id=lab.hid["db-01"], action="restart")
    assert j["status"] == "succeeded", j["error"]
    assert lab.w.writers() == ["db-01"] and "read_only = ON" not in lab.n["db-01"].files[CNF]


def test_a_stopped_primary_that_somebody_starts_before_its_file_is_closed(lab):
    """Found by the role model: said to be stopped at the recheck, started before its file said read_only. Nothing it answers gives it away."""
    n = lab.n["db-01"]
    n.up = False
    lab.w.links()
    jid = lab.plan("failover", cluster_id=lab.cid, candidate_service_id=lab.sid["db-02"])
    lab.w.fault("call", node=n, match=f"cat {CNF}", call=n.restart)
    j = lab.finish(jid)
    assert j["status"] == "failed" and "db-01" in j["error"] and lab.w.writers() == ["db-01"], j["error"]
