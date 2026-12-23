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
