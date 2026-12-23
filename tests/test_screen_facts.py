"""What the screens are told about the present: who accepts writes, and when a value was last read."""
import time

import pytest

from dboc.topology import validate
from tests.fakes import Lab

RULE = "shop: 쓰기 가능 노드 1대"


@pytest.fixture
def lab(tmp_path, monkeypatch):
    lab = Lab(tmp_path, monkeypatch)
    lab.cluster()
    lab.collect()
    yield lab
    lab.close()


def rule(lab):
    return next(r for r in validate(lab.svc.db) if r["rule"] == RULE)


def test_one_writer_passes(lab):
    r = rule(lab)
    assert r["level"] == "pass" and "db-01" in r["detail"]


def test_no_writer_is_a_failure_although_every_role_looks_right(lab):
    lab.n["db-01"].read_only = True
    lab.collect()
    r = rule(lab)
    assert r["level"] == "block" and "쓰기 가능한 노드가 없" in r["detail"]


def test_a_replica_that_accepts_writes_is_a_second_writer_although_its_channel_is_there(lab):
    lab.n["db-02"].read_only = False
    lab.collect()
    r = rule(lab)
    assert r["level"] == "block" and "db-01" in r["detail"] and "db-02" in r["detail"]


@pytest.mark.parametrize("who", ["db-01", "db-02"])
def test_a_member_without_a_current_reading_is_unmeasured_and_never_a_pass(lab, who):
    lab.n[who].up = False
    lab.collect()
    r = rule(lab)
    assert r["level"] == "warn" and f"미측정: {who}" in r["detail"]


def test_a_reading_from_hours_ago_is_no_reading(lab):
    lab.svc.db.execute("UPDATE services SET observed_at=observed_at-18000")
    r = rule(lab)
    assert r["level"] == "warn" and "미측정: db-01, db-02, db-03" in r["detail"]


def test_the_header_shows_the_last_value_that_was_stored_and_not_the_last_attempt(lab):
    from fastapi.testclient import TestClient
    db = lab.svc.db
    old = time.time() - 18000
    db.execute("UPDATE observations SET ts=? WHERE name IN ('mariadb','os')", (old,))
    lab.svc.collector.last_cycle.update(sql=time.time(), os=time.time())        # the loops go on, and store nothing
    lab.svc.auth.create_user("viewer1", "correct horse battery", "student")
    c = TestClient(lab.app, base_url="https://testserver")
    c.post("/api/login", json={"username": "viewer1", "password": "correct horse battery"}, headers={"X-DBOC": "1"})
    o = c.get("/api/overview").json()
    assert o["collector"]["sql"] == pytest.approx(old, abs=1)
    for n in ("db-01", "db-02", "db-03"):
        lab.n[n].up = False
    lab.collect()                                                               # every server is down: the errors are stored, no value is
    assert c.get("/api/overview").json()["collector"]["sql"] == pytest.approx(old, abs=1)
