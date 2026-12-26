"""Gaps that were known when 1.3.2 was published, closed in 1.4.0."""
import re
import time

import pytest

from dboc.jobs import JobContext
from tests.test_security_api import W, _as, ctl  # noqa: F401 (fixture)

from pathlib import Path

STATIC = Path(__file__).parent.parent / "dboc" / "static"


def observed(app, mode="observe"):
    svc, now = app.state.svc, time.time()
    svc.secrets.put("db:1:imported", "db_password", "synthetic")
    h = svc.db.insert("INSERT INTO hosts(name, address, ssh_port, ssh_user, state, created_at) VALUES ('old-db','192.0.2.60',22,'x','registered',?)", (now,))
    c = svc.db.insert("INSERT INTO clusters(name, topology, origin, mode, created_at) VALUES ('old','standalone','imported',?,?)", (mode, now))
    return svc.db.insert("INSERT INTO services(cluster_id, host_id, kind, port, mode, monitor_user, monitor_secret_ref, created_at) VALUES (?,?,'mariadb',3306,?,'imported','db:1:imported',?)",
                         (c, h, mode, now))


@pytest.mark.parametrize("role, allowed", [("student", False), ("instructor", False), ("operator", True), ("admin", True)])
def test_the_account_of_an_imported_server_is_not_lent_to_learners(ctl, monkeypatch, role, allowed):
    """It is an account of somebody's own database, often one that reads every table."""
    from dboc import app as app_mod
    app, c, _ = ctl
    sid, sent = observed(app), []

    async def query(address, port, user, *a, **k):
        sent.append(user)
        raise app_mod.sqlexec.SQLError("stop here")
    monkeypatch.setattr(app_mod, "_read_only_query", query, raising=False)
    _as(c, app, "user1", role)
    r = c.post("/api/sql", headers=W, json={"service_id": sid, "sql": "SELECT * FROM shop.customers", "write": False})
    assert (r.status_code == 403, sent) == (not allowed, ["imported"] if allowed else []), r.text


def test_the_import_page_says_who_uses_the_password():
    line = next(x for x in (STATIC / "app.js").read_text().splitlines() if "비밀번호는 암호화해 저장하며" in x)
    assert "수집기만 사용" not in line and "SQL 콘솔" in line


@pytest.mark.parametrize("text", [
    "CREATE USER a@b IDENTIFIED BY PASSWORD '*{h}'", "ALTER USER a@b IDENTIFIED VIA mysql_native_password USING '*{h}' OR unix_socket",
    "ALTER USER a@b IDENTIFIED VIA mysql_native_password AS '*{h}'", "GRANT USAGE ON *.* TO `a`@`b` IDENTIFIED VIA ed25519 USING '{e}'",
    "GRANT USAGE ON *.* TO `a`@`b` IDENTIFIED VIA unix_socket OR ed25519 USING '{e}' REQUIRE SSL", "ALTER USER a@b IDENTIFIED WITH ed25519 AS '{e}'",
    "a@b\\tidentified via parsec using '{p}'", "INSERT INTO mysql_users VALUES ('a', '*{h}', 10)", 'SET PASSWORD FOR a@b = "*{h}"',
])
def test_a_password_hash_does_not_reach_the_job_log(text):
    h, e, p = "0123456789ABCDEF0123456789ABCDEF01234567", "ZIgUREUg5PVgQ6LskhXmO+eZLS0nC8be6HPjYWR4YJY", "P0lkVqX8Ut3nNbUtM8ZzkB+w==:9kM2rF0xYQ=="
    line = text.format(h=h, e=e, p=p)
    out = JobContext._clean(type("C", (), {"_secrets": set()})(), line)
    assert not any(x in out for x in (h, e, p)), out
    assert out.startswith(line.split("'")[0].split('"')[0][:12])


def job(app, type_, status="awaiting-approval"):
    return app.state.svc.db.insert("INSERT INTO jobs(type, title, status, risk, requires_approval, params_json, plan_json, created_by, created_at) VALUES (?,'t',?,'high',1,'{}','{}','adm',?)",
                                   (type_, status, time.time()))


@pytest.mark.parametrize("what", ["approve", "cancel"])
def test_an_operator_does_not_decide_about_a_job_of_the_administrator(ctl, what):
    app, c, _ = ctl
    _as(c, app, "oper1", "operator")
    for t in ("restore", "proxy-user", "galera-recover"):
        j = job(app, t)
        r = c.post(f"/api/jobs/{j}/{what}", headers=W, json={"confirm": "x"})
        assert r.status_code == 403, (t, r.status_code, r.text)
        assert app.state.svc.db.one("SELECT status FROM jobs WHERE id=?", (j,))["status"] == "awaiting-approval"
    assert c.post(f"/api/jobs/{job(app, 'switchover')}/cancel", headers=W, json={}).status_code == 200, "its own kinds stay"


def test_the_current_password_cannot_be_guessed_without_end(ctl):
    app, c, _ = ctl
    _as(c, app, "user1", "student")
    codes = [c.post("/api/me/password", headers=W, json={"current_password": f"guess {i}", "new_password": "x" * 12}).status_code for i in range(7)]
    assert codes == [403] * 5 + [429] * 2
    r = c.post("/api/me/password", headers=W, json={"current_password": "correct horse battery", "new_password": "x" * 12})
    assert r.status_code == 429, "the right one says nothing either"
    _as(c, app, "user2", "student")
    assert c.post("/api/me/password", headers=W, json={"current_password": "correct horse battery", "new_password": "x" * 12}).status_code == 200, "another person is not held up"


def test_the_record_names_who_trusted_the_key_again(ctl, monkeypatch):
    from dboc import app as app_mod
    app, c, _ = ctl
    observed(app)
    app.state.svc.db.execute("UPDATE hosts SET state='fenced'")

    async def scan(*_):
        return {"fingerprint": "SHA256:x", "type": "ssh-ed25519", "public": "ssh-ed25519 AAAA"}
    monkeypatch.setattr(app_mod, "scan_host_key", scan)
    _as(c, app, "oper1", "operator")
    assert c.post("/api/hosts/1/hostkey/trust", headers=W, json={"fingerprint": "SHA256:x"}).status_code == 200
    assert "oper1" in app.state.svc.db.one("SELECT state_reason FROM hosts")["state_reason"]


def test_what_a_proxy_reports_is_text_on_the_screen():
    js = (STATIC / "proxy.js").read_text()
    assert not re.findall(r">\$\{r\.(?:id|hits|\w+)\}", js), "a value of ProxySQL stands in the page as it came"
