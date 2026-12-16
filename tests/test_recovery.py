"""Administrator password recovery (python -m dboc.recovery reset-password).

A throwaway data folder with the real schema and synthetic rows (servers, a cluster, encrypted secrets, jobs, an SSH
credential). The prompts are replaced by fixed answers; the passwords here are synthetic test values."""
import hashlib
import json
import os
import sqlite3
import stat

import pytest

from dboc import recovery
from dboc.auth import AuthService, verify_password
from dboc.db import Database
from dboc.secrets import SecretStore

OLD = "old password forgotten"
NEW = "brand new password 2026"


@pytest.fixture
def env(tmp_path):
    data = tmp_path / "data"
    data.mkdir()
    db = Database(data / "dboc.sqlite3")
    auth = AuthService(db, 12)
    admin = auth.create_user("admin", OLD, "admin")
    op = auth.create_user("operator1", "operator password ok", "operator")
    ss = SecretStore(db, tmp_path / "master.key")
    ss.put("db:syn:dboc_admin", "db_password", "synthetic-db-secret")
    ss.put("sshkey:syn", "ssh_private_key", "synthetic-key-material")
    cred = db.insert("INSERT INTO ssh_credentials(name, key_type, public_key, fingerprint, secret_ref, origin, created_at) VALUES ('k','ed25519','ssh-ed25519 AAAA','SHA256:x','sshkey:syn','generated',1)")
    h = db.insert("INSERT INTO hosts(name, address, ssh_port, ssh_user, credential_id, state, created_at) VALUES ('db-01','192.0.2.21',22,'dboc',?,'managed',1)", (cred,))
    cl = db.insert("INSERT INTO clusters(name, topology, origin, mode, created_at) VALUES ('c','replication','deployed','managed',1)")
    db.insert("INSERT INTO services(cluster_id, host_id, kind, port, mode, admin_secret_ref, created_at) VALUES (?,?,'mariadb',3306,'managed','db:syn:dboc_admin',1)", (cl, h))
    db.insert("INSERT INTO jobs(type, title, status, params_json, created_by, created_at) VALUES ('preflight','t','succeeded','{}','a',1)")
    t_admin = auth.login("admin", OLD)
    t_op = auth.login("operator1", "operator password ok")
    assert t_admin and t_op
    mk = tmp_path / "master.key"
    key_before = mk.read_bytes()
    db._conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    return dict(data=data, db=data / "dboc.sqlite3", auth=auth, database=db, admin=admin, op=op, t_admin=t_admin, t_op=t_op, key=mk, key_before=key_before)


def snapshot(path):
    c = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    c.row_factory = sqlite3.Row
    try:
        return recovery.fingerprint(c), sorted(r[0] for r in c.execute("SELECT name FROM sqlite_master"))
    finally:
        c.close()


def run(env, monkeypatch, answers, tty=True, user="admin", capsys=None):
    it = iter(answers)
    monkeypatch.setattr(recovery.getpass, "getpass", lambda prompt="": next(it))
    monkeypatch.setattr(recovery.sys.stdin, "isatty", lambda: tty)
    monkeypatch.setattr(recovery.sys.stderr, "isatty", lambda: tty)
    return recovery.main(["reset-password", "--user", user, "--data-dir", str(env["data"])])


def test_reset_changes_only_the_password_hash_and_login_works_afterwards(env, monkeypatch, capsys):
    before, tables_before = snapshot(env["db"])
    assert run(env, monkeypatch, [NEW, NEW]) == 0
    after, tables_after = snapshot(env["db"])
    # every table except users is identical, users differs only in that one hash (masked fingerprint computed below)
    assert {k: v for k, v in after.items() if k != "users"} == {k: v for k, v in before.items() if k != "users"}
    assert tables_after == tables_before, "no schema step ran"
    c = sqlite3.connect(env["db"])
    rows = dict(c.execute("SELECT username, pw_hash FROM users"))
    c.close()
    assert verify_password(NEW, rows["admin"]) and not verify_password(OLD, rows["admin"])
    assert verify_password("operator password ok", rows["operator1"]), "other accounts keep their password"
    # the product's own login accepts the new password and refuses the old one
    fresh = AuthService(Database(env["db"]), 12)
    assert fresh.login("admin", NEW) and fresh.login("admin", OLD) is None
    assert env["key"].read_bytes() == env["key_before"], "master key untouched"
    out = capsys.readouterr()
    assert NEW not in out.out + out.err and OLD not in out.out + out.err


def test_sessions_of_the_account_end_and_one_audit_row_is_added_without_the_password(env, monkeypatch):
    c = sqlite3.connect(env["db"])
    sess_before = c.execute("SELECT count(*) FROM sessions").fetchone()[0]
    audit_before = c.execute("SELECT count(*) FROM audit_log").fetchone()[0]
    c.close()
    assert run(env, monkeypatch, [NEW, NEW]) == 0
    c = sqlite3.connect(env["db"])
    assert c.execute("SELECT count(*) FROM sessions").fetchone()[0] == sess_before - 1
    assert c.execute("SELECT count(*) FROM sessions WHERE user_id=?", (env["op"],)).fetchone()[0] == 1, "the operator's session stays"
    assert c.execute("SELECT count(*) FROM audit_log").fetchone()[0] == audit_before + 1
    row = c.execute("SELECT actor, action, target, detail FROM audit_log ORDER BY id DESC LIMIT 1").fetchone()
    c.close()
    assert row[1] == "user.password-reset" and row[2] == "admin" and row[0].startswith("local:")
    assert NEW not in json.dumps(row, ensure_ascii=False)


def test_a_consistent_owner_only_backup_is_made_before_the_change(env, monkeypatch):
    assert run(env, monkeypatch, [NEW, NEW]) == 0
    dirs = list((env["data"] / "recovery").glob("pre-reset-*"))
    assert len(dirs) == 1
    assert stat.S_IMODE(os.stat(env["data"] / "recovery").st_mode) == 0o700
    assert stat.S_IMODE(os.stat(dirs[0]).st_mode) == 0o700
    bk = dirs[0] / "dboc.sqlite3"
    assert stat.S_IMODE(os.stat(bk).st_mode) == 0o600
    c = sqlite3.connect(bk)
    assert c.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    h = c.execute("SELECT pw_hash FROM users WHERE username='admin'").fetchone()[0]
    c.close()
    assert verify_password(OLD, h) and not verify_password(NEW, h), "the backup holds the state before the reset"
    assert hashlib.sha256(NEW.encode()).hexdigest() not in bk.read_bytes().hex()
    assert NEW.encode() not in bk.read_bytes()


def test_mismatching_or_short_passwords_change_nothing_and_make_no_backup(env, monkeypatch):
    before, _ = snapshot(env["db"])
    assert run(env, monkeypatch, [NEW, NEW + "x"]) == 1
    assert run(env, monkeypatch, ["short", "short"]) == 1
    assert not (env["data"] / "recovery").exists()
    assert snapshot(env["db"])[0] == before
    assert AuthService(Database(env["db"]), 12).login("admin", OLD)


def test_it_refuses_without_a_terminal_and_never_takes_the_password_from_arguments(env, monkeypatch, capsys):
    assert run(env, monkeypatch, [NEW, NEW], tty=False) == 1
    assert "터미널" in capsys.readouterr().err
    with pytest.raises(SystemExit):
        recovery.main(["reset-password", "--password", NEW, "--data-dir", str(env["data"])])
    with pytest.raises(SystemExit):
        recovery.main(["reset-password", NEW, "--data-dir", str(env["data"])])
    assert AuthService(Database(env["db"]), 12).login("admin", OLD)
    assert not (env["data"] / "recovery").exists()


def test_unknown_account_or_missing_database_is_an_error_with_no_changes(env, monkeypatch, tmp_path):
    before, _ = snapshot(env["db"])
    assert run(env, monkeypatch, [NEW, NEW], user="nobody") == 1
    assert snapshot(env["db"])[0] == before
    assert recovery.main(["reset-password", "--data-dir", str(tmp_path / "empty")]) == 1


def test_a_changed_fingerprint_rolls_the_whole_change_back(env, monkeypatch):
    """If anything besides the hash differed inside the transaction, nothing is committed."""
    real = recovery.fingerprint
    calls = {"n": 0}

    def fake(c, mask=None):
        calls["n"] += 1
        d = real(c, mask)
        if calls["n"] == 2:
            d["hosts"] = "different"
        return d
    monkeypatch.setattr(recovery, "fingerprint", fake)
    assert run(env, monkeypatch, [NEW, NEW]) == 1
    monkeypatch.setattr(recovery, "fingerprint", real)
    fresh = AuthService(Database(env["db"]), 12)
    assert fresh.login("admin", OLD), "old password still valid"
    c = sqlite3.connect(env["db"])
    assert c.execute("SELECT count(*) FROM audit_log WHERE action='user.password-reset'").fetchone()[0] == 0
    c.close()


def test_a_damaged_database_is_not_touched(env, monkeypatch):
    raw = env["db"].read_bytes()
    env["db"].write_bytes(raw[:4096] + b"\x00" * 4096 + raw[8192:])
    before = env["db"].read_bytes()
    rc = run(env, monkeypatch, [NEW, NEW])
    assert rc == 1
    assert env["db"].read_bytes() == before


def test_a_disabled_account_stays_disabled(env, monkeypatch, capsys):
    c = sqlite3.connect(env["db"])
    c.execute("UPDATE users SET disabled=1 WHERE username='operator1'")
    c.commit(); c.close()
    assert run(env, monkeypatch, [NEW, NEW], user="operator1") == 0
    assert "비활성" in capsys.readouterr().out
    c = sqlite3.connect(env["db"])
    assert c.execute("SELECT disabled FROM users WHERE username='operator1'").fetchone()[0] == 1
    c.close()
    assert AuthService(Database(env["db"]), 12).login("operator1", NEW) is None
