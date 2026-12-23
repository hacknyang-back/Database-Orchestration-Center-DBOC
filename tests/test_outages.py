"""One broken server, a full disk or a locked file must not stop the other backups or the Controller (stand-in nodes, 모의 검증)."""
import asyncio
import shutil
import sqlite3
import threading
import time
from types import SimpleNamespace

from dboc import recovery
from dboc.db import Database
from dboc.mariadb import backup

from fakes import lab  # noqa: F401

DAY, HOUR = 86400, 3600


def policy(lab, cid, now, every_min=1440, due_in=0):
    return lab.svc.db.insert("INSERT INTO backup_policies(cluster_id, enabled, interval_min, keep, verify, created_by, created_at, next_run_at) "
                             "VALUES (?,1,?,7,0,'admin1',?,?)", (cid, every_min, now - DAY, now + due_in))


def ok_backups(lab, cid):
    return lab.svc.db.one("SELECT COUNT(*) AS n FROM backups WHERE cluster_id=? AND status='ok'", (cid,))["n"]


# ---- scheduled backups ------------------------------------------------------------------------------------

def test_one_unreachable_database_does_not_stop_the_other_backups_and_is_backed_up_when_it_returns(lab):
    now = time.time()
    cids = [lab.cluster((f"solo-{i}",), name=f"c{i}") for i in (1, 2, 3)]
    pols = [policy(lab, c, now) for c in cids]
    lab.n["solo-1"].reach = False
    before = len(lab.w.trace)
    for minute in range(0, 60):
        lab.tick(now + minute * 60)
    assert [ok_backups(lab, c) for c in cids] == [0, 1, 1]
    waiting = lab.events("예약 백업 대기")
    assert len(waiting) == 1 and waiting[0]["scope"] == f"cluster:{cids[0]}", "one event per outage, not one per attempt"
    assert [t for n, t, _ in lab.w.trace[before:] if n == "solo-1"] == []
    lab.n["solo-1"].reach = True
    lab.tick(now + 70 * 60)
    assert ok_backups(lab, cids[0]) == 1
    assert lab.svc.db.one("SELECT next_run_at FROM backup_policies WHERE id=?", (pols[0],))["next_run_at"] > now + DAY


def test_an_unreachable_database_is_not_planned_again_every_tick(lab, monkeypatch):
    now, cid = time.time(), lab.cluster(("solo",), name="c")
    policy(lab, cid, now)
    lab.n["solo"].reach = False
    asked = []
    real = lab.svc.jobs.create

    async def create(*a, **k):
        asked.append(1)
        return await real(*a, **k)
    monkeypatch.setattr(lab.svc.jobs, "create", create)
    for s in range(0, 1800, 30):
        lab.tick(now + s)
    assert 3 <= len(asked) <= 6, f"{len(asked)} plans in 30 minutes"


def test_a_database_that_is_off_every_night_still_gets_a_backup_every_day(lab):
    """The refusal path moves to the next interval; treating an unreachable server that way would leave a lab that is
    switched off at night without any backup."""
    start = (time.time() // DAY) * DAY
    cid = lab.cluster(("solo",), name="c")
    policy(lab, cid, start, due_in=2 * HOUR)
    for quarter in range(3 * 24 * 4):
        t = start + quarter * 900
        lab.n["solo"].reach = (t - start) % DAY >= 8 * HOUR
        lab.tick(t)
    assert ok_backups(lab, cid) == 3
    assert len(lab.events("예약 백업 대기")) == 1, "the turn has moved to the hour at which the server comes back"


def test_an_unexpected_error_in_one_policy_does_not_stop_the_next(lab, monkeypatch):
    now = time.time()
    a, b = lab.cluster(("solo-1",), name="c1"), lab.cluster(("solo-2",), name="c2")
    policy(lab, a, now), policy(lab, b, now)
    real = lab.svc.jobs.create

    async def create(kind, params, actor):
        if params["cluster_id"] == a:
            raise RuntimeError("boom")
        return await real(kind, params, actor)
    monkeypatch.setattr(lab.svc.jobs, "create", create)
    lab.tick(now)
    assert ok_backups(lab, b) == 1


def test_planning_against_a_dead_database_answers_502_with_the_reason(lab):
    cid = lab.cluster(("solo",), name="c")
    pid = policy(lab, cid, time.time(), due_in=DAY)
    lab.n["solo"].reach = False
    for path in (f"/api/clusters/{cid}/backups", f"/api/backup-policies/{pid}/run"):
        r = lab.api("POST", path, {})
        assert r.status_code == 502 and "solo" in r.json()["detail"]["message"], (path, r.status_code, r.text)
    assert lab.svc.db.one("SELECT last_run_at FROM backup_policies WHERE id=?", (pid,))["last_run_at"] is None


# ---- a locked data file -------------------------------------------------------------------------------------

def test_a_failed_begin_does_not_keep_the_database_lock(tmp_path):
    db = Database(tmp_path / "d.sqlite3")
    db._conn.execute("PRAGMA busy_timeout=50")
    other = sqlite3.connect(tmp_path / "d.sqlite3", isolation_level=None)
    other.execute("BEGIN IMMEDIATE")
    try:
        with db.transaction():
            raise AssertionError("the file is locked")
    except sqlite3.OperationalError:
        pass
    other.execute("ROLLBACK")
    got = []
    t = threading.Thread(target=lambda: got.append(db.one("SELECT 1 AS x")), daemon=True)      # an RLock lets the same thread in again
    t.start()
    t.join(3)
    assert got == [{"x": 1}], "another thread still waits for the lock of the failed transaction"


def test_the_password_reset_does_not_hash_the_growing_tables_while_it_holds_the_write_lock(tmp_path):
    db = Database(tmp_path / "d.sqlite3")
    fp = recovery.fingerprint(db._conn)
    assert not {"metrics", "observations"} & set(fp) and {"users", "hosts", "secrets", "jobs"} <= set(fp)


# ---- a full disk --------------------------------------------------------------------------------------------

def test_a_full_disk_ends_the_job_as_failed_resumes_the_replica_and_removes_the_partial_copy(lab, monkeypatch):
    lab.cluster()
    root = lab.settings.data_dir / "backups"
    db = lab.svc.db

    def full():
        return any(root.glob("b*/*.gz"))
    for name in ("execute", "insert"):
        def guarded(sql, params=(), _real=getattr(db, name)):
            if full():
                raise sqlite3.OperationalError("database or disk is full")
            return _real(sql, params)
        monkeypatch.setattr(db, name, guarded)
    jid = lab.plan("backup", cluster_id=lab.cid)

    async def download(self, command, local_path, **_):
        local_path.write_bytes(b"half a dump")
        raise OSError(28, "No space left on device")
    monkeypatch.setattr("fakes.Ssh.download", download)
    j = lab.finish(jid)
    assert j["status"] == "failed", j["status"]
    assert all(lab.n[x].channel["sql"] == "Yes" for x in ("db-02", "db-03")), "the replica that was paused for the copy applies again"
    assert list(root.glob("b*")) == []
    assert [b["status"] for b in db.all("SELECT status FROM backups")] == ["failed"]


def test_a_failed_log_write_does_not_stop_a_job(lab, monkeypatch):
    lab.cluster()
    db, real = lab.svc.db, lab.svc.db.insert

    def insert(sql, params=()):
        if "job_logs" in sql:
            raise sqlite3.OperationalError("database or disk is full")
        return real(sql, params)
    jid = lab.plan("backup", cluster_id=lab.cid)
    monkeypatch.setattr(db, "insert", insert)
    assert lab.finish(jid)["status"] == "succeeded"


def test_a_backup_that_cannot_fit_is_refused_while_planning(lab, monkeypatch):
    import pytest
    from dboc.jobs import PlanBlocked
    lab.cluster()
    assert lab.go("backup", cluster_id=lab.cid)["status"] == "succeeded"
    lab.svc.db.execute("UPDATE backups SET size=?", (10 << 30,))
    monkeypatch.setattr(backup.shutil, "disk_usage", lambda p: SimpleNamespace(total=100 << 30, used=95 << 30, free=5 << 30))
    with pytest.raises(PlanBlocked, match="공간"):
        lab.plan("backup", cluster_id=lab.cid)
    monkeypatch.setattr(backup.shutil, "disk_usage", lambda p: shutil._ntuple_diskusage(100 << 30, 50 << 30, 50 << 30))
    lab.plan("backup", cluster_id=lab.cid)
    lab.tick()


# ---- SSH slots ----------------------------------------------------------------------------------------------

def test_the_collector_never_takes_every_ssh_slot(lab, monkeypatch):
    """Twenty dead servers, each holding a connection attempt open: a job must still get a connection."""
    col, now = lab.svc.collector, time.time()
    open_, peak = [0], [0]

    async def hang(host, log=None):
        open_[0] += 1
        peak[0] = max(peak[0], open_[0])
        await asyncio.sleep(0.01)
        open_[0] -= 1
        from dboc.ssh import SSHError
        raise SSHError("timeout", "no answer")
    monkeypatch.setattr(col.ssh, "connect", hang)
    cred = lab.cluster(("solo",), name="c") and 1
    for i in range(20):
        lab.svc.db.insert("INSERT INTO hosts(name, address, ssh_port, ssh_user, credential_id, hostkey_public, hostkey_fingerprint, state, created_at) "
                          "VALUES (?,?,22,'dboc',?,'ssh-ed25519 AAAA','SHA256:h','operational',?)", (f"h{i}", f"192.0.2.{100 + i}", cred, now))
    lab.run(col.collect_os_all())
    assert 1 <= peak[0] < lab.settings.ssh_max_concurrency, f"{peak[0]} of {lab.settings.ssh_max_concurrency} slots"


def test_a_result_that_cannot_be_stored_is_stored_as_soon_as_the_file_is_free_again(lab, monkeypatch):
    """Otherwise the job stays 'running' for ever and its servers refuse every later job."""
    from dboc import jobs
    monkeypatch.setattr(jobs, "FINISH_RETRY_S", 0.05)
    lab.cluster()
    db, real, refused = lab.svc.db, lab.svc.db.execute, []

    def execute(sql, params=()):
        if sql.startswith("UPDATE jobs SET status=?") and len(refused) < 2:
            refused.append(1)
            raise sqlite3.OperationalError("database is locked")
        return real(sql, params)
    monkeypatch.setattr(db, "execute", execute)
    jid = lab.plan("backup", cluster_id=lab.cid)

    async def go():
        await lab.svc.jobs.wait(jid)
        await asyncio.sleep(0.3)
    lab.run(go())
    assert len(refused) == 2 and lab.job(jid)["status"] == "succeeded"
