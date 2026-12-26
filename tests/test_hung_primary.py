"""The MariaDB of the primary hangs: no answer to anybody, but its server can be reached with SSH. Seen on a real server (scripts/real_nodes.py, scene "frozen"):
after a failover it went on where it was, and took writes next to the new primary until DBOC's next round closed it. DBOC can stop it before it promotes."""
import pytest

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
    lab.n["db-02"].lagging = True     # the candidate does not get through what it received
    lab.n["db-02"].channel["io_pos"] = "0-1001-999"
    j = failover(lab)
    assert j["status"] == "failed" and not lab.n["db-01"].up
    said = next(x for x in j["log"].splitlines() if "다음 행동" in x)
    assert "db-01" in said and "이 작업이 멈췄" in said and "시작" in said


def test_a_plan_of_an_earlier_version_does_what_was_approved(lab):
    jid = lab.plan("failover", cluster_id=lab.cid, candidate_service_id=lab.sid["db-02"])
    lab.svc.db.execute("UPDATE jobs SET params_json=json_remove(params_json, '$.stop_old') WHERE id=?", (jid,))
    assert lab.finish(jid)["status"] == "succeeded" and lab.n["db-01"].up


def test_a_stopped_primary_that_somebody_starts_before_its_file_is_closed(lab):
    """Found by the role model: said to be stopped at the recheck, started before its file said read_only. Nothing it answers gives it away."""
    n = lab.n["db-01"]
    n.up = False
    lab.w.links()
    jid = lab.plan("failover", cluster_id=lab.cid, candidate_service_id=lab.sid["db-02"])
    lab.w.fault("call", node=n, match=f"cat {CNF}", call=n.restart)
    j = lab.finish(jid)
    assert j["status"] == "failed" and "db-01" in j["error"] and lab.w.writers() == ["db-01"], j["error"]
