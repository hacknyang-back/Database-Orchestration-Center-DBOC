"""What DBOC says about a backup is what it has seen: "verified" only when the contents were compared, and a comparison that did not take place is not a match."""
import gzip
import json

import pytest

from dboc.jobs import PlanBlocked, StepFailed
from dboc.proxysql.adapter import prune_candidates

from fakes import lab  # noqa: F401


def backup(lab):
    return lab.go("backup", cluster_id=lab.cid)["result"]["backup_id"]


def row(lab, b):
    return lab.svc.db.one("SELECT * FROM backups WHERE id=?", (b,))


def edit(lab, b, change):
    """The stored dump holds something else than it did; its checksum in the manifest is the one of the changed file (a tool that lies, not a broken disk)."""
    import hashlib
    r = row(lab, b)
    man = json.loads(r["manifest_json"])
    f = lab.tmp / "data" / "backups" / f"b{b:05d}" / "shop.sql.gz"
    lines = gzip.decompress(f.read_bytes()).decode().splitlines()
    k = next(i for i, x in enumerate(lines) if x.startswith("{"))
    data = json.loads(lines[k])
    change(data["shop"])
    lines[k] = json.dumps(data)
    f.write_bytes(gzip.compress("\n".join(lines).encode()))
    man["files"]["shop.sql.gz"]["sha256"] = hashlib.sha256(f.read_bytes()).hexdigest()
    lab.svc.db.execute("UPDATE backups SET manifest_json=? WHERE id=?", (json.dumps(man), b))


@pytest.mark.parametrize("names", [("Zebra", "apple"), ("order items",), ("a.b", "a-b")])
def test_a_good_backup_is_verified_whatever_its_tables_are_called(lab, names):
    """The server sorts names by its collation, and a name may hold a space or a dot."""
    lab.cluster()
    for n in lab.n.values():
        n.data["shop"].update({t: [1] for t in names})
    b = backup(lab)
    j = lab.go("backup-verify", backup_id=b)
    assert j["status"] == "succeeded", j["error"]
    assert row(lab, b)["verify_status"] == "verified" and json.loads(row(lab, b)["verify_detail"])["checksum_compared"] == 1 + len(names)


def test_a_copy_of_the_primary_is_loaded_not_verified(lab):
    """Writes go on during that copy, so there is nothing to compare the rows with. It can still be restored: the plan says what is not known."""
    lab.cluster(("db-01",))
    b = backup(lab)
    assert lab.go("backup-verify", backup_id=b)["status"] == "succeeded"
    assert row(lab, b)["verify_status"] == "loaded"
    plan = lab.job(lab.plan("restore", backup_id=b))["plan"]
    assert any("내용이 원본과 같은지는 확인하지 못했습니다" in n for n in plan["notes"])


@pytest.mark.parametrize("names", [("db-01",), ("db-01", "db-02")])
def test_a_listing_that_fails_is_not_an_empty_database(lab, names):
    lab.cluster(names)
    b = backup(lab)
    for n in lab.n.values():
        n.scratch_mute = True
    j = lab.go("backup-verify", backup_id=b)
    assert j["status"] == "failed" and row(lab, b)["verify_status"] == "failed", j["log"]


@pytest.mark.parametrize("names", [("db-01",), ("db-01", "db-02")])
def test_a_table_that_did_not_come_back_is_named(lab, names):
    lab.cluster(names)
    b = backup(lab)
    edit(lab, b, lambda shop: shop.pop("orders"))
    j = lab.go("backup-verify", backup_id=b)
    assert j["status"] == "failed" and "shop.orders" in j["error"] and row(lab, b)["verify_status"] == "failed"


def test_the_primary_must_hold_every_table_of_the_backup_after_a_restore(lab, monkeypatch):
    lab.cluster()
    b = backup(lab)
    assert lab.go("backup-verify", backup_id=b)["status"] == "succeeded"
    jid = lab.plan("restore", backup_id=b)
    lab.w.fault("call", match="SELECT @@gtid_binlog_pos", times=99, call=lambda: lab.w.step() == "load" and [n.data["shop"].pop("orders", None) for n in lab.n.values()])
    j = lab.finish(jid)
    assert j["status"] == "failed" and "shop.orders" in j["error"]


@pytest.mark.parametrize("change, why", [("verify_status='failed'", "검증"), ("pruned_at=1", "정리")])
def test_a_backup_that_went_bad_after_the_plan_is_not_restored(lab, change, why):
    lab.cluster()
    b = backup(lab)
    assert lab.go("backup-verify", backup_id=b)["status"] == "succeeded"
    jid = lab.plan("restore", backup_id=b)
    lab.svc.db.execute(f"UPDATE backups SET {change} WHERE id=?", (b,))
    before = list(lab.w.trace)
    try:
        j = lab.finish(jid)
    except (PlanBlocked, StepFailed) as e:
        assert why in str(e)
    else:
        assert j["status"] == "failed" and why in j["error"], j["error"]
    assert not any("read_only=ON" in str(x) for x in lab.w.trace[len(before):]), "the writes never stopped"


def test_two_checksums_that_do_not_exist_are_no_match(lab, monkeypatch):
    """CHECKSUM TABLE answers NULL for a table that it cannot read."""
    from fakes import mariadb
    import fakes
    lab.cluster()

    def broken(w, n, sql, *a):
        res = mariadb(w, n, sql, *a)
        return res if not sql.startswith("CHECKSUM TABLE") else (res[0], [(r[0], None) for r in res[1]])
    monkeypatch.setattr(fakes, "mariadb", broken)
    j = lab.go("repl-check", cluster_id=lab.cid)
    assert j["status"] == "failed" and j["result"]["consistency"]["verdict"] == "mismatch" and "읽지 못" in j["error"], j["error"]


def test_retention_keeps_the_newest_copy_that_was_compared(lab):
    def b(i, v):
        return {"id": i, "status": "ok", "pruned_at": None, "created_at": i, "verify_status": v}
    assert prune_candidates([b(1, "verified"), b(2, "loaded"), b(3, "unverified"), b(4, "unverified")], 1) == [3, 2]
    assert prune_candidates([b(1, "loaded"), b(2, "loaded"), b(3, "unverified")], 1) == [1], "without a compared one, the newest that at least loaded"


def test_a_backup_that_1_3_called_verified_without_a_comparison_is_called_loaded(lab):
    lab.cluster()
    a, b = backup(lab), backup(lab)
    lab.svc.db.execute("UPDATE backups SET verify_status='verified', verify_detail='{\"tables_restored\": 0}' WHERE id=?", (a,))
    lab.svc.db.execute("UPDATE backups SET verify_status='verified', verify_detail='{\"checksum_compared\": 2}' WHERE id=?", (b,))
    lab.close()
    lab.loop = __import__("asyncio").new_event_loop()
    lab.boot()
    assert [row(lab, x)["verify_status"] for x in (a, b)] == ["loaded", "verified"]


def test_a_table_that_was_not_compared_is_named_and_the_backup_is_not_called_verified(lab, monkeypatch):
    """Found in the review: system-versioned tables are loaded but not compared, and the result said that everything matched."""
    lab.cluster()
    for n in lab.n.values():
        n.data["shop"]["hist"] = [1, 2, 3]
        n.versioned = {"hist"}
    b = backup(lab)
    edit(lab, b, lambda shop: shop["hist"].clear())
    j = lab.go("backup-verify", backup_id=b)
    assert j["status"] == "succeeded", j["error"]
    assert row(lab, b)["verify_status"] == "loaded"
    said = lab.svc.db.one("SELECT outcome FROM job_steps WHERE job_id=? AND key='compare'", (j["id"],))["outcome"]
    assert "shop.hist" in said and "비교하지 못" in said and "모두 일치. " in said


def test_what_1_3_called_verified_next_to_a_table_that_was_not_compared_is_corrected(lab):
    lab.cluster()
    b = backup(lab)
    for detail, now in (({"tables_restored": 2, "checksum_compared": 1}, "loaded"), ({"tables_restored": 2, "checksum_compared": 2}, "verified")):
        lab.svc.db.execute("UPDATE backups SET verify_status='verified', verify_detail=? WHERE id=?", (json.dumps(detail), b))
        lab.boot()
        assert row(lab, b)["verify_status"] == now
