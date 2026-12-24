"""Security Assurance L0 tests at the API boundary (Access Control, Input Validation).

A throwaway Controller (temporary SQLite + temporary master key, collector and scheduler off) behind FastAPI's
TestClient. Only synthetic rows; nothing here opens an SSH, MariaDB or ProxySQL connection: every request below is
answered by the auth dependency, the CSRF middleware or request validation before a job could be planned."""
import hashlib
import re
import sqlite3

import pytest
from fastapi.testclient import TestClient

from dboc import auth as auth_mod
from dboc.app import create_app
from dboc.config import Settings

PUBLIC = {("GET", "/api/setup"), ("POST", "/api/setup"), ("POST", "/api/login"), ("POST", "/api/logout")}
# what a signed-in user of each role may call: everything else must be refused by role (403)
ADMIN_ONLY = {
    ("GET", "/api/users"), ("POST", "/api/users"), ("POST", "/api/credentials/generate"), ("POST", "/api/credentials/import"),
    ("POST", "/api/hosts/{host_id}/forget"), ("GET", "/api/hosts/{host_id}/forget-impact"),
    ("POST", "/api/hosts/{host_id}/lab-safe"), ("POST", "/api/clusters/{cluster_id}/forget"),
    ("GET", "/api/clusters/{cluster_id}/forget-impact"), ("POST", "/api/proxies/{layer_id}/forget"),
    ("GET", "/api/proxies/{layer_id}/forget-impact"),
    ("POST", "/api/clusters/{cluster_id}/galera/convert"), ("POST", "/api/clusters/{cluster_id}/galera/recover"),
    ("POST", "/api/clusters/{cluster_id}/galera/revert"), ("POST", "/api/clusters/{cluster_id}/galera/resync"),
    ("POST", "/api/backups/{backup_id}/restore"), ("POST", "/api/clusters/{cluster_id}/proxy"),
    ("POST", "/api/proxies/{layer_id}/configure"), ("POST", "/api/proxies/{layer_id}/users"),
    ("POST", "/api/clusters/{cluster_id}/backup-policy"), ("GET", "/api/audit"),
}
ANY_SIGNED_IN_WRITE = {("POST", "/api/me/password"), ("POST", "/api/sql")}   # body decides (read-only SQL for every role)


def _routes(app):
    out = []
    for r in app.routes:
        if getattr(r, "path", "").startswith("/api/"):
            for m in sorted(r.methods - {"HEAD"}):
                out.append((m, r.path))
    return out


def _url(path):
    return re.sub(r"\{[a-z_]+\}", "1", path)


@pytest.fixture
def ctl(tmp_path):
    s = Settings(data_dir=tmp_path / "data", master_key_path=tmp_path / "master.key", listen_host="127.0.0.1",
                 listen_port=1, controller_ip="192.0.2.10")
    app = create_app(s, start_background=False)
    with TestClient(app, base_url="https://testserver") as c:
        yield app, c, s


def _as(c, app, username, role, password="correct horse battery"):
    app.state.svc.auth.create_user(username, password, role)
    c.cookies.clear()
    r = c.post("/api/login", json={"username": username, "password": password}, headers={"X-DBOC": "1"})
    assert r.status_code == 200, r.text
    return c


W = {"X-DBOC": "1"}


def test_every_api_route_requires_a_session_except_setup_and_login(ctl):
    app, c, _ = ctl
    routes = _routes(app)
    assert len(routes) >= 65
    opened = []
    for m, p in routes:
        r = c.request(m, _url(p), headers=W, json={})
        if (m, p) in PUBLIC:
            continue
        if r.status_code != 401:
            opened.append((m, p, r.status_code))
    assert not opened, opened
    assert {(m, p) for m, p in routes} >= PUBLIC


def test_api_writes_need_the_csrf_header_even_with_a_session(ctl):
    app, c, _ = ctl
    _as(c, app, "adm1", "admin")
    for m, p in _routes(app):
        if m == "GET":
            continue
        r = c.request(m, _url(p), json={})            # no X-DBOC
        assert r.status_code == 403 and "X-DBOC" in r.text, (m, p, r.status_code)


@pytest.mark.parametrize("role", ["student", "instructor"])
def test_learning_roles_cannot_change_anything(ctl, role):
    app, c, _ = ctl
    _as(c, app, f"u-{role}", role)
    for m, p in _routes(app):
        if m == "GET" and (m, p) not in ADMIN_ONLY:
            continue
        if (m, p) in PUBLIC or (m, p) in ANY_SIGNED_IN_WRITE:
            continue
        r = c.request(m, _url(p), headers=W, json={})
        assert r.status_code == 403, (role, m, p, r.status_code, r.text[:80])


def test_operator_cannot_call_admin_only_routes(ctl):
    app, c, _ = ctl
    _as(c, app, "op1", "operator")
    for m, p in ADMIN_ONLY:
        r = c.request(m, _url(p), headers=W, json={})
        assert r.status_code == 403, (m, p, r.status_code)


def test_read_only_sql_for_learning_roles_never_uses_write_mode(ctl):
    app, c, _ = ctl
    _as(c, app, "stu", "student")
    r = c.post("/api/sql", headers=W, json={"service_id": 1, "sql": "DELETE FROM t", "write": True})
    assert r.status_code in (403, 404)               # no such service in the synthetic DB, or refused by role
    db = app.state.svc.db
    hid = db.insert("INSERT INTO hosts(name, address, ssh_port, ssh_user, credential_id, site, state, created_at) VALUES (?,?,?,?,?,?,?,?)",
                    ("syn-1", "192.0.2.21", 22, "dboc", None, "default", "registered", 0))
    sid = db.insert("INSERT INTO services(host_id, kind, port, mode, admin_user, admin_secret_ref, monitor_user, monitor_secret_ref, created_at) "
                    "VALUES (?,?,?,?,?,?,?,?,?)", (hid, "mariadb", 3306, "managed", "dboc_admin", "svc:1:admin", "dboc_monitor", "svc:1:monitor", 0))
    r = c.post("/api/sql", headers=W, json={"service_id": sid, "sql": "UPDATE t SET a=1", "write": True})
    assert r.status_code == 403


def test_session_cookie_flags_and_logout(ctl):
    app, c, _ = ctl
    app.state.svc.auth.create_user("adm2", "correct horse battery", "admin")
    r = c.post("/api/login", json={"username": "adm2", "password": "correct horse battery"}, headers=W)
    sc = r.headers["set-cookie"].lower()
    assert "httponly" in sc and "secure" in sc and "samesite=strict" in sc and "path=/" in sc
    assert c.get("/api/me").status_code == 200
    c.post("/api/logout", headers=W)
    assert c.get("/api/me").status_code == 401


def test_password_change_ends_every_session(ctl):
    app, c, _ = ctl
    _as(c, app, "adm3", "admin")
    other = TestClient(app, base_url="https://testserver")
    other.post("/api/login", json={"username": "adm3", "password": "correct horse battery"}, headers=W)
    assert other.get("/api/me").status_code == 200
    assert c.post("/api/me/password", headers=W, json={"current_password": "wrong-one-xx", "new_password": "x" * 12}).status_code == 403
    assert c.post("/api/me/password", headers=W, json={"current_password": "correct horse battery", "new_password": "a new long passphrase"}).status_code == 200
    assert other.get("/api/me").status_code == 401 and c.get("/api/me").status_code == 401


def test_first_admin_setup_only_once(ctl):
    _, c, _ = ctl
    assert c.get("/api/setup").json() == {"needs_setup": True}
    assert c.post("/api/setup", headers=W, json={"username": "bad name;", "password": "x" * 12}).status_code == 400
    assert c.post("/api/setup", headers=W, json={"username": "root-admin", "password": "short"}).status_code == 400
    assert c.post("/api/setup", headers=W, json={"username": "root-admin", "password": "x" * 12}).status_code == 200
    assert c.post("/api/setup", headers=W, json={"username": "second", "password": "x" * 12}).status_code == 409


def test_security_headers_on_pages_api_and_static(ctl):
    _, c, _ = ctl
    for path in ("/", "/trust", "/api/setup", "/static/app.css", "/static/trust/security-trust.json"):
        h = c.get(path).headers
        assert h["x-content-type-options"] == "nosniff" and h["x-frame-options"] == "DENY", path
        assert "frame-ancestors 'none'" in h["content-security-policy"] and "unsafe-inline" not in h["content-security-policy"], path
        assert h["referrer-policy"] == "no-referrer", path
        # directives that do not fall back to default-src (ZAP 10055 in the DAST run)
        assert "base-uri 'none'" in h["content-security-policy"] and "form-action 'self'" in h["content-security-policy"], path
    assert c.get("/api/setup").headers["cache-control"] == "no-store"
    for doc in ("/docs", "/redoc", "/openapi.json"):
        assert c.get(doc).status_code == 404


def test_static_files_do_not_escape_the_static_folder(ctl):
    _, c, s = ctl
    for p in ("/static/../app.py", "/static/%2e%2e/app.py", "/static/..%2fapp.py", "/static/%2e%2e/%2e%2e/data/dboc.sqlite3"):
        r = c.get(p)
        assert r.status_code in (400, 404), (p, r.status_code)
        assert b"create_app" not in r.content and b"SQLite format" not in r.content


# ---- login abuse: throttling and equal work for unknown users ----
def test_failed_logins_are_throttled_per_client_and_account(ctl):
    app, c, _ = ctl
    app.state.svc.auth.create_user("victim", "correct horse battery", "admin")
    codes = [c.post("/api/login", headers=W, json={"username": "victim", "password": f"guess-{i}"}).status_code for i in range(8)]
    assert codes[:5] == [401] * 5 and 429 in codes[5:], codes
    r = c.post("/api/login", headers=W, json={"username": "victim", "password": "correct horse battery"})
    assert r.status_code == 429 and int(r.headers["retry-after"]) > 0       # still blocked: no password oracle while throttled
    audit = [a["action"] for a in app.state.svc.db.all("SELECT action FROM audit_log")]
    assert audit.count("auth.login-throttled") >= 1


def test_unknown_and_known_usernames_cost_the_same_hashing(ctl, monkeypatch):
    app, c, _ = ctl
    app.state.svc.auth.create_user("known", "correct horse battery", "admin")
    app.state.svc.auth.login("warm-up", "x")                                 # builds the decoy hash once
    calls = []
    real = hashlib.scrypt
    monkeypatch.setattr(auth_mod.hashlib, "scrypt", lambda *a, **k: calls.append(1) or real(*a, **k))
    app.state.svc.auth.login("known", "wrong password")
    known = len(calls); calls.clear()
    app.state.svc.auth.login("nobody-here", "wrong password")
    assert known == len(calls) == 1


@pytest.mark.parametrize("typed", ["Tr0ub4dor-and-3", "비밀번호 1234!", "KNOWN", "known ", "x" * 64])
def test_a_password_typed_as_the_user_name_is_kept_nowhere(ctl, caplog, capfd, typed):
    """The audit log cannot be changed afterwards. Only the name of an account may stay in it."""
    app, c, s = ctl
    db = app.state.svc.db
    app.state.svc.auth.create_user("known", "correct horse battery", "admin")
    caplog.set_level("DEBUG", "dboc")
    answers = [c.post("/api/login", headers=W, json={"username": typed, "password": "x"}) for _ in range(6)]
    assert [r.status_code for r in answers] == [401] * 5 + [429]
    assert typed not in caplog.text + "".join(capfd.readouterr()) + "".join(r.text for r in answers)
    rows = db.all("SELECT * FROM audit_log")
    assert [r["action"] for r in rows] == ["auth.login-failed"] * 5 + ["auth.login-throttled"]
    assert {r["actor"] for r in rows} == {auth_mod.NO_ACCOUNT} and all("testclient" in r["detail"] for r in rows), "when and from where is still known"
    db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    assert not [f.name for f in s.data_dir.rglob("*") if f.is_file() and typed.encode() in f.read_bytes()]


@pytest.mark.parametrize("path, body", [("/api/login", '{"username": "SecretAAA\\ud800", "password": "SecretBBB\\ud800"}'), ("/api/login", '{"username": ["SecretAAA"], "password": 7}'),
                                        ("/api/login", '{"username": "SecretAAA'), ("/api/setup", '{"username": "ab", "password": "SecretBBB\\ud800"}')])
def test_a_request_that_is_not_valid_is_refused_without_repeating_it(ctl, caplog, capfd, path, body):
    """A broken character made the framework's answer fail, and the server wrote what was typed to its log."""
    _, c, _ = ctl
    r = c.post(path, headers={**W, "Content-Type": "application/json"}, content=body)
    assert r.status_code == 422 and r.json()["detail"] and all(set(x) == {"type", "loc", "msg"} for x in r.json()["detail"])
    assert "Secret" not in r.text + caplog.text + "".join(capfd.readouterr())


def test_a_failed_sign_in_names_the_account_it_was_aimed_at(ctl):
    app, c, _ = ctl
    db = app.state.svc.db
    for name in ("known", "switched-off"):
        app.state.svc.auth.create_user(name, "correct horse battery", "operator")
    db.execute("UPDATE users SET disabled=1 WHERE username='switched-off'")
    for name in ("known", "switched-off"):
        assert c.post("/api/login", headers=W, json={"username": name, "password": "x"}).status_code == 401
    assert [(r["actor"], r["action"]) for r in db.all("SELECT actor, action FROM audit_log")] == [("known", "auth.login-failed"), ("switched-off", "auth.login-failed")]


def test_no_account_can_have_the_name_that_stands_for_none(ctl):
    app, c, _ = ctl
    assert c.post("/api/setup", headers=W, json={"username": auth_mod.NO_ACCOUNT, "password": "correct horse battery"}).status_code == 400
    _as(c, app, "adm9", "admin")
    assert c.post("/api/users", headers=W, json={"username": auth_mod.NO_ACCOUNT, "password": "correct horse battery", "role": "student"}).status_code == 422


# ---- input validation at the boundary ----
def test_user_creation_validates_name_role_and_lengths(ctl):
    app, c, _ = ctl
    _as(c, app, "adm4", "admin")
    bad = [{"username": "a b", "password": "x" * 12, "role": "operator"},
           {"username": "x;rm -rf", "password": "x" * 12, "role": "operator"},
           {"username": "ok-name", "password": "x" * 12, "role": "root"},
           {"username": "ok-name", "password": "x" * 300, "role": "operator"},
           {"username": "x" * 100, "password": "x" * 12, "role": "operator"}]
    for b in bad:
        assert c.post("/api/users", headers=W, json=b).status_code in (400, 422), b
    assert c.post("/api/users", headers=W, json={"username": "ops.kim", "password": "x" * 12, "role": "operator"}).status_code == 200
    assert c.post("/api/me/password", headers=W, json={"current_password": "x" * 5000, "new_password": "y" * 12}).status_code == 422


def test_host_registration_rejects_non_ip_addresses_and_odd_names(ctl):
    app, c, _ = ctl
    _as(c, app, "adm5", "admin")
    cid = c.post("/api/credentials/generate", headers=W, json={"name": "syn-key"}).json()["id"]
    base = {"name": "db-x", "address": "192.0.2.30", "ssh_port": 22, "ssh_user": "dboc", "credential_id": cid}
    for patch in ({"address": "db.example.com"}, {"address": "192.0.2.30; id"}, {"address": "$(id)"}, {"name": "db x"},
                  {"name": "../etc"}, {"ssh_user": "root;id"}, {"ssh_port": 70000}):
        r = c.post("/api/hosts", headers=W, json={**base, **patch})
        assert r.status_code in (400, 422), (patch, r.status_code, r.text[:120])
    assert app.state.svc.db.one("SELECT COUNT(*) AS n FROM hosts")["n"] == 0


def test_only_admins_mark_a_host_lab_safe(ctl):
    app, c, _ = ctl
    _as(c, app, "adm8", "admin")
    cid = c.post("/api/credentials/generate", headers=W, json={"name": "syn-key2"}).json()["id"]
    _as(c, app, "op2", "operator")
    body = {"name": "db-y", "address": "192.0.2.31", "ssh_port": 22, "ssh_user": "dboc", "credential_id": cid, "lab_safe": True}
    assert c.post("/api/hosts", headers=W, json=body).status_code == 403
    r = c.post("/api/hosts", headers=W, json={**body, "lab_safe": False})
    assert r.status_code == 200 and r.json()["lab_safe"] in (0, False)


def test_sql_console_boundary_rules(ctl):
    app, c, _ = ctl
    _as(c, app, "adm6", "admin")
    db = app.state.svc.db
    hid = db.insert("INSERT INTO hosts(name, address, ssh_port, ssh_user, credential_id, site, state, created_at) VALUES (?,?,?,?,?,?,?,?)",
                    ("syn-2", "192.0.2.22", 22, "dboc", None, "default", "registered", 0))
    sid = db.insert("INSERT INTO services(host_id, kind, port, mode, monitor_user, monitor_secret_ref, created_at) VALUES (?,?,?,?,?,?,?)",
                    (hid, "mariadb", 3306, "observe", "ro", "svc:2:monitor", 0))
    for stmt in ("SELECT 1; DROP TABLE t", "SELECT 'unterminated", "SELECT * FROM t INTO OUTFILE '/tmp/x'",
                 "SELECT a INTO @v FROM t", "SELECT * FROM t FOR UPDATE", "/*!50000 DROP TABLE t */", "DELETE FROM t"):
        r = c.post("/api/sql", headers=W, json={"service_id": sid, "sql": stmt})
        assert r.status_code == 400, (stmt, r.status_code, r.text[:120])
    r = c.post("/api/sql", headers=W, json={"service_id": sid, "sql": "UPDATE t SET a=1", "write": True})
    assert r.status_code == 403                                               # observe-only service: never written
    assert c.post("/api/sql", headers=W, json={"service_id": sid, "sql": "S" * 20001}).status_code == 422
    assert db.one("SELECT COUNT(*) AS n FROM audit_log WHERE action LIKE 'sql.%'")["n"] == 0   # refused before any connection


def test_cluster_rename_and_identifiers(ctl):
    app, c, _ = ctl
    _as(c, app, "adm7", "admin")
    app.state.svc.db.insert("INSERT INTO clusters(name, topology, origin, mode, desired_json, created_at) VALUES (?,?,?,?,?,?)",
                            ("syn-c", "replication", "deployed", "managed", "{}", 0))
    for name in ("a b", "x;id", "../../c", "<script>", ""):
        assert c.post("/api/clusters/1/rename", headers=W, json={"name": name}).status_code == 422, name


def test_login_throttle_window_and_separation(monkeypatch):
    t = [1000.0]
    monkeypatch.setattr(auth_mod.time, "time", lambda: t[0])
    th = auth_mod.LoginThrottle(per_client=20, per_account=5, window_s=600)
    for _ in range(5):
        assert th.begin("10.0.0.1", "admin") == 0
    assert th.begin("10.0.0.1", "admin") > 0                  # sixth attempt refused, and not recorded
    assert th.retry_after("10.0.0.1", "other") == 0          # another name from the same client: below the client limit
    assert th.retry_after("10.0.0.2", "admin") == 0          # another client is not locked out by this one
    t[0] += 601
    assert th.retry_after("10.0.0.1", "admin") == 0          # the window passed
    for i in range(20):
        assert th.begin("10.0.0.3", f"name{i}") == 0          # a spray of names from one client
    assert th.begin("10.0.0.3", "fresh-name") > 0
    assert th.begin("10.0.0.4", "admin") == 0
    th.succeeded("10.0.0.4", "admin")                         # a valid sign-in hands its reservation back
    assert ("c", "10.0.0.4") not in th._fail and ("a", "10.0.0.4", "admin") not in th._fail


def test_login_throttle_counts_concurrent_attempts_and_lookups_do_not_grow_it():
    """Review findings on the first version: the check and the record were separate steps (parallel guesses all passed
    the check), and a lookup inserted an entry before the size cap applied."""
    import threading
    th = auth_mod.LoginThrottle(per_client=20, per_account=5, window_s=600)
    allowed, gate = [], threading.Barrier(50)

    def guess():
        gate.wait()
        allowed.append(th.begin("10.0.0.9", "admin") == 0)
    workers = [threading.Thread(target=guess) for _ in range(50)]
    [w.start() for w in workers]
    [w.join() for w in workers]
    assert sum(allowed) == 5
    for i in range(30000):
        th.retry_after(f"10.1.{i // 250}.{i % 250}", f"user{i}")
    assert len(th._fail) == 2                                   # lookups created nothing
    th.MAX_KEYS = 100
    for i in range(500):
        th.begin(f"10.2.{i // 250}.{i % 250}", "x")
    assert len(th._fail) <= 100


def test_duplicate_credential_name_is_refused_without_orphan_secret(ctl):
    """Found by the DAST run: a second key with an existing name returned 500 and left an encrypted private key that no
    credential referenced."""
    app, c, _ = ctl
    _as(c, app, "adm", "admin")
    assert c.post("/api/credentials/generate", json={"name": "dup-key"}, headers=W).status_code == 200
    n = app.state.svc.db.one("SELECT COUNT(*) AS n FROM secrets")["n"]
    r = c.post("/api/credentials/generate", json={"name": "dup-key"}, headers=W)
    assert r.status_code == 409
    from cryptography.hazmat.primitives.asymmetric import ed25519
    from cryptography.hazmat.primitives import serialization
    pem = ed25519.Ed25519PrivateKey.generate().private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.OpenSSH,
                                                             serialization.NoEncryption()).decode()
    r = c.post("/api/credentials/import", json={"name": "dup-key", "private_key": pem}, headers=W)
    assert r.status_code == 400 and "이미" in r.json()["detail"]
    assert app.state.svc.db.one("SELECT COUNT(*) AS n FROM secrets")["n"] == n


def test_login_boolean_sql_payloads_get_identical_answers(ctl):
    """ZAP 40018 flagged /api/login (boolean conditions on username). The lookup is parameterised; the differing pages
    came from the login throttle switching 401 to 429 during the scan. Without the throttle in play every payload must get
    the same 401 and none may sign in."""
    app, c, _ = ctl
    app.state.svc.auth.create_user("John.Doe", "correct horse battery", "admin")
    answers = set()
    for payload in ("John.Doe AND 1=1 -- ", "John.Doe AND 1=2 -- ", "John.Doe' AND '1'='1' -- ", "John.Doe' AND '1'='2' -- ",
                    "' OR '1'='1' -- ", "John.Doe'--", "John.Doe\" OR \"\"=\""):
        app.state.svc.auth.throttle = auth_mod.LoginThrottle()
        r = c.post("/api/login", json={"username": payload, "password": "x"}, headers=W)
        answers.add((r.status_code, r.text))
        assert "dboc_session" not in r.cookies
    assert len(answers) == 1 and answers.pop()[0] == 401


def test_retry_needs_the_role_of_the_endpoint_that_creates_the_job_type(ctl):
    """Retrying re-creates a job from its parameters: an operator must not start (through retry) a type that only an
    admin may create directly. ADMIN_JOB_TYPES is checked against the routes themselves."""
    import inspect
    from dboc import app as app_mod
    src = inspect.getsource(app_mod)
    admin_types = set()
    for block in re.split(r"\n    @app\.", src):
        if "Depends(admin)" in block:
            admin_types |= set(re.findall(r'create_job\(\s*"([a-z-]+)"', block))
    declared = set(re.search(r"ADMIN_JOB_TYPES = \{([^}]*)\}", src, re.S).group(1).replace('"', "").replace("\n", " ").replace(" ", "").split(",")) - {""}
    assert declared == admin_types, (declared ^ admin_types)
    app, c, _ = ctl
    db = app.state.svc.db
    done = [db.insert("INSERT INTO jobs(type, title, status, params_json, created_by, created_at) VALUES (?,?, 'cancelled', '{}', 'a', 1)", (t, t))
            for t in ("restore", "proxy-deploy", "galera-create")]
    _as(c, app, "op2", "operator")
    for jid in done:
        r = c.post(f"/api/jobs/{jid}/retry", json={}, headers=W)
        assert r.status_code == 403, (jid, r.status_code, r.text[:80])
    assert db.one("SELECT count(*) AS n FROM jobs")["n"] == 3
