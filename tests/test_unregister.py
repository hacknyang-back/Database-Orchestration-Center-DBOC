"""Unregister servers, clusters and access layers (Controller metadata only).

A throwaway Controller (temporary SQLite + temporary master key, collector and scheduler off) holding synthetic rows in
the same shape as a real replication cluster behind ProxySQL: 3 servers, 1 cluster with 3 members and 2 replication
links, 1 access layer with 2 instances, encrypted secrets, jobs, events, backups, a backup policy. Nothing here opens an
SSH, MariaDB or ProxySQL connection: the network entry points are replaced by functions that fail the test."""
import json
import sqlite3

import pytest
from fastapi.testclient import TestClient

from dboc import sqlwire
from dboc.app import create_app
from dboc.config import Settings

W = {"X-DBOC": "1"}
SSH_MSG = "unregister must never reach a remote server"


@pytest.fixture
def ctl(tmp_path, monkeypatch):
    import asyncssh
    import pymysql

    def refuse(*a, **k):
        raise AssertionError(SSH_MSG)
    monkeypatch.setattr(asyncssh, "connect", refuse)
    monkeypatch.setattr(pymysql, "connect", refuse)
    monkeypatch.setattr(sqlwire, "Wire", refuse)
    s = Settings(data_dir=tmp_path / "data", master_key_path=tmp_path / "master.key", listen_host="127.0.0.1",
                 listen_port=1, controller_ip="192.0.2.10")
    app = create_app(s, start_background=False)
    with TestClient(app, base_url="https://testserver") as c:
        svc = app.state.svc
        svc.auth.create_user("admin1", "correct horse battery", "admin")
        r = c.post("/api/login", json={"username": "admin1", "password": "correct horse battery"}, headers=W)
        assert r.status_code == 200, r.text
        yield app, c, svc


def seed(svc):
    """3 servers + cluster 'db-repl' (3 members, 2 links) + access layer 'px' on servers 2 and 3. Returns the ids."""
    db, now = svc.db, 1.0
    svc.secrets.put("sshkey:syn", "ssh_private_key", "synthetic-private-key-material")
    cred = db.insert("INSERT INTO ssh_credentials(name, key_type, public_key, fingerprint, secret_ref, origin, created_at) "
                     "VALUES ('key1','ed25519','ssh-ed25519 AAAA syn','SHA256:syn','sshkey:syn','generated',?)", (now,))
    hosts = [db.insert("INSERT INTO hosts(name, address, ssh_port, ssh_user, credential_id, state, created_at) VALUES (?,?,22,'dboc',?,'managed',?)",
                       (f"db-0{i}", f"192.0.2.{20 + i}", cred, now)) for i in (1, 2, 3)]
    cl = db.insert("INSERT INTO clusters(name, topology, origin, mode, created_at) VALUES ('db-repl','replication','deployed','managed',?)", (now,))
    sv = []
    for i, h in enumerate(hosts):
        m, a = f"db:syn{i}:dboc_monitor", f"db:syn{i}:dboc_admin"
        svc.secrets.put(m, "db_password", f"mon-secret-{i}")
        svc.secrets.put(a, "db_password", f"adm-secret-{i}")
        sv.append(db.insert("INSERT INTO services(cluster_id, host_id, kind, port, mode, monitor_user, monitor_secret_ref, admin_user, admin_secret_ref, created_at) "
                            "VALUES (?,?,'mariadb',3306,'managed','dboc_monitor',?,'dboc_admin',?,?)", (cl, h, m, a, now)))
    for t in sv[1:]:
        db.insert("INSERT INTO replication_links(cluster_id, source_service_id, target_service_id) VALUES (?,?,?)", (cl, sv[0], t))
    svc.secrets.put(f"cluster:{cl}:dboc_repl", "db_password", "repl-secret")
    layer = db.insert("INSERT INTO proxy_layers(name, cluster_id, created_at) VALUES ('px',?,?)", (cl, now))
    for h in hosts[1:]:
        db.insert("INSERT INTO proxy_instances(layer_id, host_id, port, admin_port, created_at) VALUES (?,?,6033,6032,?)", (layer, h, now))
    for what in ("admin", "monitor", "user:app"):
        svc.secrets.put(f"proxy:{layer}:{what}", "proxysql_password", f"px-{what}")
    svc.secrets.put("proxy:10:admin", "proxysql_password", "another-layer")        # id 10 must not match prefix proxy:1:
    for h in hosts:
        db.insert("INSERT INTO host_events(host_id, ts, to_state, reason) VALUES (?,?,'managed','syn')", (h, now))
        db.insert("INSERT INTO observations(host_id, name, value_json, source, ts) VALUES (?,'x','1','sql',?)", (h, now))
        db.insert("INSERT INTO metrics(host_id, ts, name, value) VALUES (?,?,'cpu',1)", (h, now))
    jobs = {}
    for key, (typ, st, host, cluster, prm) in {
        "deploy": ("deploy-standalone", "succeeded", hosts[0], cl, {}), "pdeploy": ("proxy-deploy", "succeeded", hosts[1], cl, {"layer_id": layer}),
        "pcheck": ("proxy-check", "succeeded", None, cl, {"layer_id": layer}), "failed": ("preflight", "failed", hosts[2], None, {})}.items():
        jobs[key] = db.insert("INSERT INTO jobs(type, title, status, host_id, cluster_id, params_json, created_by, created_at) VALUES (?,?,?,?,?,?,'admin1',?)",
                              (typ, key, st, host, cluster, json.dumps(prm), now))
    db.insert("INSERT INTO events(ts, source, severity, scope, title) VALUES (?,'proxysql','info',?,'layer event')", (now, f"proxy:{layer}"))
    db.insert("INSERT INTO events(ts, source, severity, scope, title) VALUES (?,'replication','info',?,'cluster event')", (now, f"cluster:{cl}"))
    bk = db.insert("INSERT INTO backups(cluster_id, service_id, source_host, kind, status, created_at, path, size) VALUES (?,?,'db-02','logical','ok',?,'/nonexistent/b1',1234)",
                   (cl, sv[1], now))
    db.insert("INSERT INTO backup_policies(cluster_id, enabled, interval_min, keep, created_by, created_at) VALUES (?,0,1440,7,'admin1',?)", (cl, now))
    db.audit("admin1", "seed", "synthetic")
    return {"cred": cred, "hosts": hosts, "cluster": cl, "services": sv, "layer": layer, "jobs": jobs, "backup": bk}


def counts(svc) -> dict:
    tabs = ("hosts", "ssh_credentials", "clusters", "services", "replication_links", "proxy_layers", "proxy_instances", "backup_policies",
            "jobs", "job_steps", "job_logs", "audit_log", "backups", "events", "host_events", "observations", "metrics", "secrets")
    return {t: svc.db.one(f"SELECT count(*) AS n FROM {t}")["n"] for t in tabs}


def refs(svc) -> set:
    return {r["ref"] for r in svc.db.all("SELECT ref FROM secrets")}


def post(c, path, name):
    return c.post(path, json={"confirm": name}, headers=W)


# ---- the three defects found when checking the existing functions -------------------------------------

def test_forgetting_a_replication_cluster_no_longer_fails_on_its_links(ctl):
    """Regression: services were deleted before the replication_links that point at them (foreign key, HTTP 500)."""
    app, c, svc = ctl
    ids = seed(svc)
    svc.db.execute("DELETE FROM proxy_layers")                       # no access layer in front: the only precondition left
    r = post(c, f"/api/clusters/{ids['cluster']}/forget", "db-repl")
    assert r.status_code == 200, r.text
    n = counts(svc)
    assert n["clusters"] == n["services"] == n["replication_links"] == 0


def test_forgetting_a_server_that_is_a_proxy_instance_is_a_409_not_a_500(ctl):
    app, c, svc = ctl
    ids = seed(svc)
    svc.db.execute("DELETE FROM replication_links")
    svc.db.execute("DELETE FROM services")                           # only the proxy instance still points at the server
    before = counts(svc)
    r = post(c, f"/api/hosts/{ids['hosts'][1]}/forget", "db-02")
    assert r.status_code == 409 and "접속 계층 'px'" in json.dumps(r.json(), ensure_ascii=False), r.text
    assert counts(svc) == before


def test_a_reference_the_code_does_not_know_ends_as_409_and_changes_nothing(ctl):
    """A table added later that points at hosts must not turn into a 500, and the partial work is rolled back."""
    app, c, svc = ctl
    ids = seed(svc)
    svc.db.execute("DELETE FROM replication_links")
    svc.db.execute("DELETE FROM services")
    svc.db.execute("DELETE FROM proxy_layers")
    svc.db.execute("CREATE TABLE later_feature(host_id INTEGER REFERENCES hosts(id))")
    svc.db.execute("INSERT INTO later_feature VALUES (?)", (ids["hosts"][0],))
    before = counts(svc)
    r = post(c, f"/api/hosts/{ids['hosts'][0]}/forget", "db-01")
    assert r.status_code == 409, r.text
    assert counts(svc) == before and svc.db.one("SELECT host_id FROM jobs WHERE id=?", (ids["jobs"]["deploy"],))["host_id"] == ids["hosts"][0]


# ---- the whole sequence: access layer -> cluster -> servers --------------------------------------------

def test_full_sequence_keeps_history_and_cleans_only_its_own_secrets(ctl):
    app, c, svc = ctl
    ids = seed(svc)
    before = counts(svc)
    secrets_before = refs(svc)

    # the order is enforced: neither the cluster nor a server can go first
    assert post(c, f"/api/clusters/{ids['cluster']}/forget", "db-repl").status_code == 409
    assert post(c, f"/api/hosts/{ids['hosts'][0]}/forget", "db-01").status_code == 409
    assert counts(svc) == before

    assert post(c, f"/api/proxies/{ids['layer']}/forget", "px").status_code == 200
    assert refs(svc) == secrets_before - {f"proxy:{ids['layer']}:{w}" for w in ("admin", "monitor", "user:app")}
    assert "proxy:10:admin" in refs(svc), "prefix match must not reach another layer id"
    assert post(c, f"/api/hosts/{ids['hosts'][1]}/forget", "db-02").status_code == 409        # still a cluster member

    r = post(c, f"/api/clusters/{ids['cluster']}/forget", "db-repl")
    assert r.status_code == 200 and r.json()["secrets_removed"] == 7
    assert refs(svc) == {"sshkey:syn", "proxy:10:admin"}

    for h, name in zip(ids["hosts"], ("db-01", "db-02", "db-03")):
        assert post(c, f"/api/hosts/{h}/forget", name).status_code == 200

    after = counts(svc)
    for t in ("hosts", "clusters", "services", "replication_links", "proxy_layers", "proxy_instances", "backup_policies", "host_events", "observations", "metrics"):
        assert after[t] == 0, t
    for t in ("jobs", "job_steps", "job_logs", "backups", "events", "ssh_credentials"):
        assert after[t] == before[t], t                                  # history and the SSH credential stay
    assert after["audit_log"] == before["audit_log"] + 5                  # one audit row per unregister
    assert svc.secrets.get("sshkey:syn") == "synthetic-private-key-material"
    j = svc.db.one("SELECT host_id, cluster_id FROM jobs WHERE id=?", (ids["jobs"]["deploy"],))
    assert j == {"host_id": None, "cluster_id": None}
    b = svc.db.one("SELECT cluster_id, service_id, source_host, path, size FROM backups WHERE id=?", (ids["backup"],))
    assert b == {"cluster_id": None, "service_id": None, "source_host": "db-02", "path": "/nonexistent/b1", "size": 1234}
    acts = [r["action"] for r in svc.db.all("SELECT action FROM audit_log ORDER BY id DESC LIMIT 5")]
    assert acts == ["host.unregister"] * 3 + ["cluster.forget", "proxy.forget"]
    assert svc.db.one("PRAGMA foreign_key_check") is None
    detail = " ".join(r["detail"] or "" for r in svc.db.all("SELECT detail FROM audit_log"))
    assert "secret" not in detail.lower() or "저장된" in detail                # wording only: never a secret value
    for v in ("mon-secret", "adm-secret", "repl-secret", "px-admin"):
        assert v not in detail


def test_ids_that_are_reused_do_not_inherit_secrets_or_events(ctl):
    """SQLite hands out the freed id again. A new layer/cluster with that id must start without the old one's secrets/events."""
    app, c, svc = ctl
    ids = seed(svc)
    assert post(c, f"/api/proxies/{ids['layer']}/forget", "px").status_code == 200
    assert post(c, f"/api/clusters/{ids['cluster']}/forget", "db-repl").status_code == 200
    cl2 = svc.db.insert("INSERT INTO clusters(name, topology, origin, mode, created_at) VALUES ('c2','replication','deployed','managed',2)")
    layer2 = svc.db.insert("INSERT INTO proxy_layers(name, cluster_id, created_at) VALUES ('px2',?,2)", (cl2,))
    assert (cl2, layer2) == (ids["cluster"], ids["layer"]), "ids are reused (this is the hazard the clean-up addresses)"
    assert not [r for r in refs(svc) if r.startswith((f"proxy:{layer2}:", f"cluster:{cl2}:"))]
    assert svc.db.one("SELECT count(*) AS n FROM events WHERE scope IN (?,?)", (f"proxy:{layer2}", f"cluster:{cl2}"))["n"] == 0
    kept = {r["scope"] for r in svc.db.all("SELECT scope FROM events")}
    assert kept == {f"retired:proxy:{ids['layer']}", f"retired:cluster:{ids['cluster']}"}


def test_a_secret_shared_with_another_cluster_is_not_deleted(ctl):
    app, c, svc = ctl
    ids = seed(svc)
    svc.db.execute("DELETE FROM proxy_layers")
    cl2 = svc.db.insert("INSERT INTO clusters(name, topology, origin, mode, created_at) VALUES ('other','replication','imported','observe',2)")
    h = svc.db.insert("INSERT INTO hosts(name, address, ssh_user, credential_id, state, created_at) VALUES ('o-1','192.0.2.90','dboc',?,'managed',2)", (ids["cred"],))
    svc.db.insert("INSERT INTO services(cluster_id, host_id, kind, port, mode, monitor_secret_ref, created_at) VALUES (?,?,'mariadb',3306,'observe','db:syn0:dboc_monitor',2)", (cl2, h))
    assert post(c, f"/api/clusters/{ids['cluster']}/forget", "db-repl").status_code == 200
    assert "db:syn0:dboc_monitor" in refs(svc) and "db:syn0:dboc_admin" not in refs(svc)


# ---- confirmation, cancellation, blockers -------------------------------------------------------------

@pytest.mark.parametrize("kind", ["hosts", "clusters", "proxies"])
def test_wrong_or_missing_confirmation_changes_nothing(ctl, kind):
    app, c, svc = ctl
    ids = seed(svc)
    one = {"hosts": ids["hosts"][0], "clusters": ids["cluster"], "proxies": ids["layer"]}[kind]
    before = counts(svc)
    for body in ({"confirm": ""}, {"confirm": "nope"}, {"confirm": "DB-REPL "}):
        assert c.post(f"/api/{kind}/{one}/forget", json=body, headers=W).status_code == 409
    assert c.post(f"/api/{kind}/{one}/forget", json={}, headers=W).status_code == 422
    assert c.post(f"/api/{kind}/{one}/forget", json={"confirm": "x" * 129}, headers=W).status_code == 422
    assert c.post(f"/api/{kind}/{one}/forget", json={"confirm": "x"}).status_code == 403          # no CSRF header
    assert counts(svc) == before


def test_impact_is_read_only_and_describes_what_happens(ctl):
    app, c, svc = ctl
    ids = seed(svc)
    before = counts(svc)
    lay = c.get(f"/api/proxies/{ids['layer']}/forget-impact").json()
    cl = c.get(f"/api/clusters/{ids['cluster']}/forget-impact").json()
    h = c.get(f"/api/hosts/{ids['hosts'][0]}/forget-impact").json()
    assert counts(svc) == before
    assert lay["blockers"] == [] and cl["blockers"] and h["blockers"]
    assert "px" in cl["blockers"][0] and "db-repl" in h["blockers"][0]
    assert {"label": "저장된 ProxySQL 관리·모니터·앱 사용자 비밀(암호화)", "count": 3} in lay["removes"]
    assert any("서비스 등록" in x["label"] and x["count"] == 3 for x in cl["removes"])
    assert any("백업 기록" in x["label"] and x["count"] == 1 for x in cl["keeps"])
    for imp in (lay, cl, h):
        assert imp["remote"] and imp["limits"]
        assert any("관리 모드가 자동으로 복원되지 않습니다" in x for x in imp["limits"])
        text = json.dumps(imp, ensure_ascii=False)
        assert not any(v in text for v in ("mon-secret", "adm-secret", "repl-secret", "px-admin", "db:syn", "sshkey:"))
    assert c.get("/api/hosts/999/forget-impact").status_code == 404
    assert c.post("/api/clusters/999/forget", json={"confirm": "x"}, headers=W).status_code == 404
    assert c.post("/api/proxies/999/forget", json={"confirm": "x"}, headers=W).status_code == 404


@pytest.mark.parametrize("status", ["awaiting-approval", "queued", "running", "verifying"])
def test_active_jobs_block_every_step_and_finished_ones_do_not(ctl, status):
    app, c, svc = ctl
    ids = seed(svc)
    jid = svc.db.insert("INSERT INTO jobs(type, title, status, host_id, cluster_id, params_json, created_by, created_at) "
                        "VALUES ('x','x',?,?,?,?,'a',3)", (status, ids["hosts"][1], ids["cluster"], json.dumps({"layer_id": ids["layer"]})))
    before = counts(svc)
    for path, name in ((f"/api/proxies/{ids['layer']}", "px"), (f"/api/clusters/{ids['cluster']}", "db-repl"), (f"/api/hosts/{ids['hosts'][1]}", "db-02")):
        r = post(c, path + "/forget", name)
        assert r.status_code == 409 and f"#{jid}" in json.dumps(r.json(), ensure_ascii=False), (path, r.text)
    assert counts(svc) == before
    svc.db.execute("UPDATE jobs SET status='cancelled' WHERE id=?", (jid,))
    assert post(c, f"/api/proxies/{ids['layer']}/forget", "px").status_code == 200


def test_unregister_never_touches_a_remote_server(ctl):
    """asyncssh.connect, pymysql.connect and sqlwire.Wire are replaced by functions that raise: the full sequence passes without them."""
    app, c, svc = ctl
    ids = seed(svc)
    assert post(c, f"/api/proxies/{ids['layer']}/forget", "px").status_code == 200
    assert post(c, f"/api/clusters/{ids['cluster']}/forget", "db-repl").status_code == 200
    for h, n in zip(ids["hosts"], ("db-01", "db-02", "db-03")):
        assert post(c, f"/api/hosts/{h}/forget", n).status_code == 200


# ---- registering again afterwards ------------------------------------------------------------------------

def test_a_server_can_be_registered_again_but_is_not_managed_again(ctl):
    app, c, svc = ctl
    ids = seed(svc)
    assert post(c, f"/api/proxies/{ids['layer']}/forget", "px").status_code == 200
    assert post(c, f"/api/clusters/{ids['cluster']}/forget", "db-repl").status_code == 200
    assert post(c, f"/api/hosts/{ids['hosts'][0]}/forget", "db-01").status_code == 200
    r = c.post("/api/hosts", json={"name": "db-01", "address": "192.0.2.21", "ssh_user": "dboc", "credential_id": ids["cred"]}, headers=W)
    assert r.status_code == 200, r.text
    h = svc.db.one("SELECT * FROM hosts WHERE name='db-01'")
    assert h["state"] == "registered" and h["hostkey_fingerprint"] is None                  # host key must be trusted again
    assert svc.db.one("SELECT count(*) AS n FROM services WHERE host_id=?", (h["id"],))["n"] == 0
    assert svc.db.one("SELECT count(*) AS n FROM clusters")["n"] == 0


def test_the_other_cluster_and_servers_are_untouched(ctl):
    app, c, svc = ctl
    ids = seed(svc)
    cl2 = svc.db.insert("INSERT INTO clusters(name, topology, origin, mode, created_at) VALUES ('keep','replication','deployed','managed',2)")
    h2 = svc.db.insert("INSERT INTO hosts(name, address, ssh_user, credential_id, state, created_at) VALUES ('k-1','192.0.2.91','dboc',?,'managed',2)", (ids["cred"],))
    s2 = svc.db.insert("INSERT INTO services(cluster_id, host_id, kind, port, mode, monitor_secret_ref, created_at) VALUES (?,?,'mariadb',3306,'managed','db:keep:mon',2)", (cl2, h2))
    svc.secrets.put("db:keep:mon", "db_password", "keep-me")
    snap = (svc.db.one("SELECT * FROM clusters WHERE id=?", (cl2,)), svc.db.one("SELECT * FROM services WHERE id=?", (s2,)), svc.db.one("SELECT * FROM hosts WHERE id=?", (h2,)))
    assert post(c, f"/api/proxies/{ids['layer']}/forget", "px").status_code == 200
    assert post(c, f"/api/clusters/{ids['cluster']}/forget", "db-repl").status_code == 200
    assert snap == (svc.db.one("SELECT * FROM clusters WHERE id=?", (cl2,)), svc.db.one("SELECT * FROM services WHERE id=?", (s2,)), svc.db.one("SELECT * FROM hosts WHERE id=?", (h2,)))
    assert svc.secrets.get("db:keep:mon") == "keep-me"


def test_a_backup_of_a_forgotten_cluster_is_refused_cleanly(ctl):
    """Its files stay, but without a cluster there is nothing to restore into: a clear 409, never a 500."""
    app, c, svc = ctl
    ids = seed(svc)
    assert post(c, f"/api/proxies/{ids['layer']}/forget", "px").status_code == 200
    assert post(c, f"/api/clusters/{ids['cluster']}/forget", "db-repl").status_code == 200
    svc.db.execute("UPDATE backups SET verify_status='verified'")        # the case that used to end as a 500
    r = c.post(f"/api/backups/{ids['backup']}/restore", json={}, headers=W)
    assert r.status_code == 409 and "등록 해제" in json.dumps(r.json(), ensure_ascii=False), r.text
    r = c.post(f"/api/backups/{ids['backup']}/verify", json={}, headers=W)
    assert r.status_code in (200, 409), r.text
    assert any(b["id"] == ids["backup"] and b["cluster_id"] is None for b in c.get("/api/backups").json())


def test_the_database_file_is_never_deleted_or_reset(ctl):
    app, c, svc = ctl
    ids = seed(svc)
    size = svc.db.path.stat().st_size
    post(c, f"/api/proxies/{ids['layer']}/forget", "px")
    assert svc.db.path.exists() and svc.db.one("SELECT 1 AS x FROM users") and sqlite3.connect(svc.db.path).execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    assert svc.db.path.stat().st_size >= size // 2


# ---- reused ids must never reach something that belongs to the removed object -------------------------------

@pytest.mark.parametrize("params", [{}, {"host_ids": [2, 3]}, {"layer_id": 99}])
def test_any_unfinished_job_blocks_unregistering_even_when_it_looks_unrelated(ctl, params):
    """A plan waiting for approval carries ids; once freed, SQLite hands them to the next row. So nothing is unregistered
    while any job is unfinished, whatever it names."""
    app, c, svc = ctl
    ids = seed(svc)
    jid = svc.db.insert("INSERT INTO jobs(type, title, status, params_json, created_by, created_at) VALUES ('proxy-deploy','x','awaiting-approval',?,'a',3)", (json.dumps(params),))
    before = counts(svc)
    for path, name in ((f"/api/proxies/{ids['layer']}", "px"), (f"/api/clusters/{ids['cluster']}", "db-repl"), (f"/api/hosts/{ids['hosts'][2]}", "db-03")):
        r = post(c, path + "/forget", name)
        assert r.status_code == 409 and f"#{jid}" in json.dumps(r.json(), ensure_ascii=False), (path, r.text)
    assert counts(svc) == before


def test_backups_leave_their_policy_so_a_reused_policy_id_cannot_prune_them(ctl, tmp_path, monkeypatch):
    from dboc.mariadb import backup as bk
    app, c, svc = ctl
    ids = seed(svc)
    root = tmp_path / "backups"
    root.mkdir()
    monkeypatch.setattr(bk, "backup_root", lambda: root)
    old = []
    for n in range(3):                                           # three files made by the old cluster's policy #1
        d = root / f"b{n}"; d.mkdir(); (d / "data.sql").write_text("x")
        old.append(svc.db.insert("INSERT INTO backups(cluster_id, kind, purpose, status, created_at, path, size, policy_id, verify_status) VALUES (?,'logical','scheduled','ok',?,?,1,1,'unverified')",
                                 (ids["cluster"], 10 + n, str(d))))
    assert post(c, f"/api/proxies/{ids['layer']}/forget", "px").status_code == 200
    assert post(c, f"/api/clusters/{ids['cluster']}/forget", "db-repl").status_code == 200
    assert svc.db.one("SELECT count(*) AS n FROM backups WHERE policy_id IS NOT NULL")["n"] == 0
    cl2 = svc.db.insert("INSERT INTO clusters(name, topology, origin, mode, created_at) VALUES ('c2','replication','deployed','managed',99)")
    pol2 = svc.db.insert("INSERT INTO backup_policies(cluster_id, enabled, interval_min, keep, created_by, created_at) VALUES (?,1,60,1,'a',99)", (cl2,))
    assert pol2 == 1, "the policy id is reused"
    bk.prune_policy(svc.db, pol2)
    assert all((root / f"b{n}").exists() for n in range(3)), "files of the removed cluster were deleted by a new policy"
    assert svc.db.one("SELECT count(*) AS n FROM backups WHERE pruned_at IS NOT NULL")["n"] == 0


def test_pruning_never_leaves_the_policys_own_cluster(ctl, tmp_path, monkeypatch):
    """Defence in depth: even a leftover policy_id on another cluster's backup is not a pruning candidate."""
    from dboc.mariadb import backup as bk
    app, c, svc = ctl
    ids = seed(svc)
    root = tmp_path / "backups"; root.mkdir()
    monkeypatch.setattr(bk, "backup_root", lambda: root)
    other = svc.db.insert("INSERT INTO clusters(name, topology, origin, mode, created_at) VALUES ('other','replication','deployed','managed',2)")
    pol = svc.db.one("SELECT id FROM backup_policies WHERE cluster_id=?", (ids["cluster"],))["id"]
    svc.db.execute("UPDATE backup_policies SET keep=1 WHERE id=?", (pol,))
    for n, cluster in enumerate((ids["cluster"], ids["cluster"], other, other)):
        d = root / f"b{n}"; d.mkdir()
        svc.db.insert("INSERT INTO backups(cluster_id, kind, purpose, status, created_at, path, size, policy_id) VALUES (?,'logical','scheduled','ok',?,?,1,?)", (cluster, 10 + n, str(d), pol))
    bk.prune_policy(svc.db, pol)
    assert (root / "b2").exists() and (root / "b3").exists()      # the other cluster's backups are untouched
    assert not (root / "b0").exists() and (root / "b1").exists()   # its own: only the oldest beyond keep=1 went


def _finished_job(svc, ids, host=None, **params):
    return svc.db.insert("INSERT INTO jobs(type, title, status, host_id, params_json, created_by, created_at, started_at, finished_at) "
                         "VALUES ('service-control','old','failed',?,?,'a',2,3,4)", (host, json.dumps(params)))


def test_a_finished_job_is_not_run_again_against_a_reused_id(ctl):
    from dboc import unregister as u
    app, c, svc = ctl
    ids = seed(svc)
    old = _finished_job(svc, ids, host_id=ids["hosts"][0])
    job = lambda: {"created_at": 2, "started_at": 3, "finished_at": 4, "params": {"host_id": ids["hosts"][0], "cluster_id": ids["cluster"], "service_id": ids["services"][0]}}  # noqa: E731
    assert u.stale_reference(svc.db, job()) is None, "objects that existed before the job are fine"
    assert post(c, f"/api/proxies/{ids['layer']}/forget", "px").status_code == 200
    assert post(c, f"/api/clusters/{ids['cluster']}/forget", "db-repl").status_code == 200
    for h, n in zip(ids["hosts"], ("db-01", "db-02", "db-03")):           # SQLite reuses an id only once nothing above it remains
        assert post(c, f"/api/hosts/{h}/forget", n).status_code == 200
    r = c.post(f"/api/jobs/{old}/retry", json={}, headers=W)
    assert r.status_code == 409 and "등록 해제" in json.dumps(r.json(), ensure_ascii=False), r.text           # gone
    r = c.post("/api/hosts", json={"name": "db-01", "address": "192.0.2.21", "ssh_user": "dboc", "credential_id": ids["cred"]}, headers=W)
    assert r.status_code == 200 and r.json()["id"] == ids["hosts"][0], "the id is reused"
    r = c.post(f"/api/jobs/{old}/retry", json={}, headers=W)
    assert r.status_code == 409 and "같은 번호로 새로" in json.dumps(r.json(), ensure_ascii=False), r.text      # a different server now
    assert svc.db.one("SELECT count(*) AS n FROM jobs WHERE title='old'")["n"] == 1, "no new job was created"


def test_objects_a_job_created_itself_do_not_look_reused(ctl):
    """A deploy that failed after creating its cluster/service must stay retryable: they are newer than the job's start."""
    from dboc import unregister as u
    app, c, svc = ctl
    ids = seed(svc)
    svc.db.execute("UPDATE clusters SET created_at=3.5 WHERE id=?", (ids["cluster"],))
    assert u.stale_reference(svc.db, {"created_at": 2, "started_at": 3, "finished_at": 4, "params": {"cluster_id": ids["cluster"]}}) is None
    svc.db.execute("UPDATE clusters SET created_at=5 WHERE id=?", (ids["cluster"],))              # after the job ended: someone else's
    assert u.stale_reference(svc.db, {"created_at": 2, "started_at": 3, "finished_at": 4, "params": {"cluster_id": ids["cluster"]}})


# ---- a job that is still being planned while an unregister commits -------------------------------------------

def _plan_that_unregisters(svc, monkeypatch, then_register_again=False):
    """Replace preflight's plan by one that, mid-planning, unregisters the server the plan is for (what a second admin
    request could do during the seconds a real plan spends on SSH), optionally registering a new server in its id."""
    from dboc import unregister as u
    d = svc.jobs.definitions["preflight"]

    async def plan(ctx):
        u.forget_host(svc.db, ctx.params["host_id"], "h-x", "admin2")
        if then_register_again:
            svc.db.insert("INSERT INTO hosts(name, address, ssh_user, state, created_at) VALUES ('h-x','192.0.2.99','dboc','registered',?)", (__import__("time").time() + 1,))
        return {}
    monkeypatch.setattr(d, "plan", plan)


@pytest.mark.parametrize("register_again", [False, True])
def test_a_job_planned_while_its_server_is_unregistered_is_not_created(ctl, monkeypatch, register_again):
    import asyncio
    from dboc.jobs import PlanBlocked
    app, c, svc = ctl
    hid = svc.db.insert("INSERT INTO hosts(name, address, ssh_user, state, created_at) VALUES ('h-x','192.0.2.98','dboc','registered',1)")
    _plan_that_unregisters(svc, monkeypatch, register_again)
    before = svc.db.one("SELECT count(*) AS n FROM jobs")["n"]
    with pytest.raises(PlanBlocked) as e:
        asyncio.run(svc.jobs.create("preflight", {"host_id": hid}, "admin1"))
    assert "등록 해제" in str(e.value) or "같은 번호" in str(e.value)
    assert svc.db.one("SELECT count(*) AS n FROM jobs")["n"] == before, "no job row (and so no stale plan) was left behind"


def test_approving_a_plan_that_names_a_replaced_object_is_refused(ctl):
    from dboc.jobs import PlanBlocked
    app, c, svc = ctl
    ids = seed(svc)
    jid = svc.db.insert("INSERT INTO jobs(type, title, status, params_json, created_by, created_at, risk) VALUES ('proxy-deploy','x','awaiting-approval',?,'a',1,'low')",
                        (json.dumps({"host_ids": [ids["hosts"][0]]}),))
    svc.db.execute("UPDATE hosts SET created_at=5 WHERE id=?", (ids["hosts"][0],))           # the id now belongs to a newer server
    with pytest.raises(PlanBlocked, match="같은 번호"):
        svc.jobs.approve(jid, "admin1", None)


UUID_A = "11111111-2222-3333-4444-555555555555"
UUID_B = "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"


def test_an_unregistered_deployment_cannot_be_replayed_in_any_state(ctl):
    """Whatever the job's status, a deploy that carries the uuid of an unregistered deployment is refused (retry, create,
    approve); a deployment that never registered anything can still be completed."""
    import asyncio
    from dboc import unregister as u
    from dboc.jobs import PlanBlocked
    app, c, svc = ctl
    ids = seed(svc)
    svc.db.execute("UPDATE clusters SET desired_json=? WHERE id=?", (json.dumps({"deployment_uuid": UUID_A}), ids["cluster"]))
    svc.db.execute("UPDATE services SET monitor_secret_ref=? WHERE id=?", (f"db:{UUID_B}:dboc_monitor", ids["services"][0]))
    svc.secrets.put(f"db:{UUID_B}:dboc_monitor", "db_password", "x")
    mk = lambda uid, st: {"type": "deploy-standalone", "status": st, "created_at": 2, "started_at": 3, "finished_at": 4,  # noqa: E731
                          "params": {"host_id": ids["hosts"][0], "deployment_uuid": uid}}
    for uid in (UUID_A, UUID_B):
        assert u.stale_reference(svc.db, mk(uid, "failed")) is None, "nothing is unregistered yet"
    assert post(c, f"/api/proxies/{ids['layer']}/forget", "px").status_code == 200
    assert post(c, f"/api/clusters/{ids['cluster']}/forget", "db-repl").status_code == 200
    for uid in (UUID_A, UUID_B):
        for st in ("succeeded", "failed", "cancelled", "interrupted", "awaiting-approval"):
            assert "등록 해제" in (u.stale_reference(svc.db, mk(uid, st)) or ""), (uid, st)
    other = "99999999-9999-9999-9999-999999999999"
    assert u.stale_reference(svc.db, mk(other, "failed")) is None, "an unrelated (e.g. half-finished) deployment may be completed"
    j = svc.db.insert("INSERT INTO jobs(type, title, status, params_json, created_by, created_at, started_at, finished_at) VALUES ('deploy-standalone','d','failed',?,'a',2,3,4)",
                      (json.dumps({"deployment_uuid": UUID_A}),))
    r = c.post(f"/api/jobs/{j}/retry", json={}, headers=W)
    assert r.status_code == 409 and "등록 해제" in json.dumps(r.json(), ensure_ascii=False), r.text
    jid = svc.db.insert("INSERT INTO jobs(type, title, status, params_json, created_by, created_at, risk) VALUES ('deploy-standalone','d','awaiting-approval',?,'a',2,'low')",
                        (json.dumps({"deployment_uuid": UUID_A}),))
    with pytest.raises(PlanBlocked, match="등록 해제"):
        svc.jobs.approve(jid, "admin1", None)
    assert svc.db.one("SELECT count(*) AS n FROM retired_deployments")["n"] == 2


def test_service_control_records_its_service_and_rechecks_before_acting(ctl, monkeypatch):
    """The plan stores the service it validated; the gates in create()/approve() then cover it, and the act step refuses
    when the service was unregistered or replaced in between, before any command is sent."""
    import asyncio
    from dboc.mariadb import service as sv
    from dboc.jobs import JobContext, PlanBlocked, StepFailed
    app, c, svc = ctl
    ids = seed(svc)
    host = svc.db.one("SELECT * FROM hosts WHERE id=?", (ids["hosts"][0],))
    ctx = JobContext(svc.jobs, None, {"host_id": host["id"], "action": "restart"}, "admin1", host=host)
    asyncio.run(sv._plan(ctx))
    assert ctx.params["service_id"] == ids["services"][0]
    # the cluster is unregistered after planning: the stored service no longer exists
    assert post(c, f"/api/proxies/{ids['layer']}/forget", "px").status_code == 200
    assert post(c, f"/api/clusters/{ids['cluster']}/forget", "db-repl").status_code == 200
    from dboc import unregister as u
    assert "등록 해제" in (u.stale_reference(svc.db, {"created_at": 1, "params": ctx.params}) or "")
    # act: no SSH may be opened
    ctx.data["before"] = {"ActiveState": "active"}
    async def no_ssh():
        raise AssertionError("a command was about to run on the node")
    ctx.ssh = no_ssh
    act = [s for s in sv._steps(ctx) if s.key == "act"][0]
    with pytest.raises(StepFailed, match="등록되어 있지 않습니다"):
        asyncio.run(act.fn(ctx))
    # a new service on the same host (reused id) is not the one that was planned either
    h = svc.db.one("SELECT id FROM hosts WHERE id=?", (ids["hosts"][0],))
    cl2 = svc.db.insert("INSERT INTO clusters(name, topology, origin, mode, created_at) VALUES ('c2','standalone','deployed','managed',9)")
    svc.db.insert("INSERT INTO services(cluster_id, host_id, kind, port, mode, created_at) VALUES (?,?,'mariadb',3306,'managed',9)", (cl2, h["id"]))
    ctx.params["service_id"] = 12345
    with pytest.raises(StepFailed, match="등록되어 있지 않습니다"):
        asyncio.run(act.fn(ctx))


def test_service_control_act_refuses_a_fenced_or_observe_only_service(ctl):
    import asyncio
    from dboc.mariadb import service as sv
    from dboc.jobs import JobContext, StepFailed
    app, c, svc = ctl
    ids = seed(svc)
    host = svc.db.one("SELECT * FROM hosts WHERE id=?", (ids["hosts"][1],))
    ctx = JobContext(svc.jobs, None, {"host_id": host["id"], "action": "start", "service_id": ids["services"][1]}, "admin1", host=host)
    ctx.data["before"] = {"ActiveState": "inactive"}
    async def no_ssh():
        raise AssertionError("a command was about to run on the node")
    ctx.ssh = no_ssh
    act = [s for s in sv._steps(ctx) if s.key == "act"][0]
    svc.db.execute("UPDATE services SET mode='observe' WHERE id=?", (ids["services"][1],))
    with pytest.raises(StepFailed, match="관리 모드"):
        asyncio.run(act.fn(ctx))
    svc.db.execute("UPDATE services SET mode='managed' WHERE id=?", (ids["services"][1],))
    svc.db.execute("UPDATE hosts SET state='fenced' WHERE id=?", (host["id"],))
    with pytest.raises(StepFailed, match="격리"):
        asyncio.run(act.fn(ctx))


def test_the_collector_forgets_the_previous_samples_of_an_unregistered_server(ctl):
    """A new server that gets the freed id must not have its first interval computed against the old server's counters."""
    app, c, svc = ctl
    ids = seed(svc)
    col = svc.collector
    for h in ids["hosts"]:
        col._prev_sql[h] = (1.0, {"Questions": 10**9}); col._prev_cpu[h] = [1, 2]; col._ssh_fail[h] = 3; col._sql_fail[h] = 3
    for sid in ids["services"]:
        col._hb[sid] = {"x": 1}; col._db_obs[sid] = {"x": 1}; col._wsrep[sid] = {"x": 1}; col.hb_errors[sid] = "e"
    assert post(c, f"/api/proxies/{ids['layer']}/forget", "px").status_code == 200
    assert post(c, f"/api/clusters/{ids['cluster']}/forget", "db-repl").status_code == 200
    assert not col._prev_sql and not col._prev_cpu, "the database service is gone: its samples go with it"
    assert not (col._hb or col._db_obs or col._wsrep or col.hb_errors), "per-service observations are dropped too"
    col._prev_sql[ids["hosts"][0]] = (1.0, {}); col._prev_cpu[ids["hosts"][0]] = [1]
    assert post(c, f"/api/hosts/{ids['hosts'][0]}/forget", "db-01").status_code == 200
    assert ids["hosts"][0] not in col._prev_sql and ids["hosts"][0] not in col._prev_cpu


def test_a_succeeded_deploy_is_refused_when_nothing_carries_its_uuid_even_without_a_retired_record(ctl):
    """Clusters unregistered before retired_deployments existed (or restored from an older backup) have no record:
    a succeeded deployment whose cluster/services are gone is still refused, while one that is present may be re-applied."""
    from dboc import unregister as u
    app, c, svc = ctl
    ids = seed(svc)
    svc.db.execute("UPDATE clusters SET desired_json=? WHERE id=?", (json.dumps({"deployment_uuid": UUID_A}), ids["cluster"]))
    job = lambda st, uid: {"type": "deploy-standalone", "status": st, "created_at": 2, "started_at": 3, "finished_at": 4, "params": {"deployment_uuid": uid}}  # noqa: E731
    assert u.stale_reference(svc.db, job("succeeded", UUID_A)) is None, "present: re-applying a finished deploy stays possible"
    assert post(c, f"/api/proxies/{ids['layer']}/forget", "px").status_code == 200
    assert post(c, f"/api/clusters/{ids['cluster']}/forget", "db-repl").status_code == 200
    svc.db.execute("DELETE FROM retired_deployments")                      # as if it had been unregistered by an older version
    assert "등록 해제" in (u.stale_reference(svc.db, job("succeeded", UUID_A)) or "")
    assert u.stale_reference(svc.db, job("failed", UUID_A)) is None, "a failed deploy may be half-finished; without a record it is not refused"


def test_the_decision_is_per_deployment_not_per_job_status(ctl):
    """A failed or cancelled job sharing the uuid of a deployment that succeeded (and was unregistered) is refused too;
    create() and approve() pass no status, so they must reach the same answer."""
    from dboc import unregister as u
    app, c, svc = ctl
    ids = seed(svc)
    svc.db.insert("INSERT INTO jobs(type, title, status, params_json, created_by, created_at) VALUES ('deploy-standalone','ok','succeeded',?,'a',1)",
                  (json.dumps({"deployment_uuid": UUID_A}),))
    svc.db.execute("UPDATE clusters SET desired_json=? WHERE id=?", (json.dumps({"deployment_uuid": UUID_A}), ids["cluster"]))
    plan_params = {"created_at": 5, "params": {"deployment_uuid": UUID_A}}            # what create()/approve() pass: no type, no status
    assert u.stale_reference(svc.db, plan_params) is None
    assert post(c, f"/api/proxies/{ids['layer']}/forget", "px").status_code == 200
    assert post(c, f"/api/clusters/{ids['cluster']}/forget", "db-repl").status_code == 200
    svc.db.execute("DELETE FROM retired_deployments")
    for st in ("failed", "cancelled", "interrupted", None):
        assert "등록 해제" in (u.stale_reference(svc.db, {**plan_params, "status": st}) or ""), st
    assert u.stale_reference(svc.db, {"created_at": 5, "params": {"deployment_uuid": UUID_B}}) is None, "another deployment is unaffected"
