"""L0 tests: pure logic only. They do NOT count as real-node verification."""
import asyncio
import sqlite3

import pytest

from dboc.app import is_read_statement, redact_sql, strip_sql
from dboc.auth import AuthService, hash_password, verify_password
from dboc.db import Database
from dboc.jobs import JobDefinition, JobEngine, PlanBlocked, Step, StepFailed
from dboc.mariadb import adapter
from dboc.mariadb.importer import _parse_snapshot, grant_write_privs
from dboc.preflight import evaluate, parse_facts, summarize
from dboc.secrets import SecretStore, generate_password
from dboc.ssh import q


@pytest.fixture
def db(tmp_path):
    return Database(tmp_path / "t.db")


FACTS = """os_id=ubuntu
os_version=22.04
os_codename=jammy
os_pretty=Ubuntu 22.04.5 LTS
arch=x86_64
hostname=fixture-node
machine_id=11111111222233334444555555555555
cpus=2
mem_kb=3990000
swap_kb=0
ntp_synced=yes
disk_varlib_avail_kb=24000000
sudo_nopasswd=yes
db_packages=
datadir_nonempty=no
service_mariadb=inactive
service_mysql=inactive
port3306_listen=0
dpkg_lock=free
"""


def test_preflight_clean_node_passes_with_duplicate_identity_warning():
    f = parse_facts(FACTS)
    checks = evaluate(f, others=[], controller={"hostname": "fixture-node", "machine_id": "11111111222233334444555555555555"},
                      repo_http="200", managed_service=False)
    by = {c["id"]: c["status"] for c in checks}
    assert by["os"] == "pass" and by["existing_db"] == "pass" and by["repo"] == "pass"
    assert by["hostname_unique"] == "warn" and by["machine_id_unique"] == "warn"
    s = summarize(checks)
    assert s["deploy_allowed"] and not s["import_suggested"]


def test_preflight_existing_mariadb_blocks_deploy_and_suggests_import():
    f = parse_facts(FACTS.replace("db_packages=", "db_packages=mariadb-server mariadb-client").replace("port3306_listen=0", "port3306_listen=1"))
    s = summarize(evaluate(f, others=[], controller={}, repo_http="200", managed_service=False))
    assert not s["deploy_allowed"] and s["import_suggested"]


def test_preflight_unsupported_os_and_no_sudo_block():
    f = parse_facts(FACTS.replace("os_id=ubuntu", "os_id=centos").replace("sudo_nopasswd=yes", "sudo_nopasswd=no"))
    checks = evaluate(f, others=[], controller={}, repo_http=None, managed_service=False)
    by = {c["id"]: c["status"] for c in checks}
    assert by["os"] == "block" and by["sudo"] == "block"


def test_mysql_package_conflict_blocks():
    f = parse_facts(FACTS.replace("db_packages=", "db_packages=mysql-server-8.0 mysql-common"))
    checks = evaluate(f, others=[], controller={}, repo_http=None, managed_service=False)
    assert any(c["id"] == "pkg_conflict" and "mysql-server-8.0" in c["detail"] and "mysql-common" not in c["detail"] for c in checks)


def test_dboc_cnf_render():
    cnf = adapter.render_dboc_cnf(bind_address="192.0.2.20", port=3306, server_id=1001, gtid_domain_id=1,
                                  report_host="db-01", datadir="/var/lib/mysql", buffer_pool=adapter.buffer_pool_bytes(3990000))
    assert "bind_address = 192.0.2.20" in cnf and "server_id = 1001" in cnf and "[mariadbd]" in cnf
    assert "innodb_buffer_pool_size = 1536M" in cnf  # 40% of ~3.8GiB rounded to 128MiB


def test_sql_quote_and_shell_quote():
    assert adapter.sql_quote("a'b\\c") == "'a\\'b\\\\c'"
    assert q("x; rm -rf /") == "'x; rm -rf /'"
    with pytest.raises(ValueError):
        adapter.validate_ident_host("192.168.1.1' OR 1")


def test_generated_passwords_have_no_quote_chars():
    for _ in range(50):
        p = generate_password()
        assert len(p) == 32 and not set(p) & set("'\"\\`$ ;")


def test_read_statement_guard():
    assert is_read_statement("SELECT 1")
    assert is_read_statement("show global status")
    assert not is_read_statement("DELETE FROM t")
    assert not is_read_statement("SELECT * FROM t INTO OUTFILE '/tmp/x'")
    assert not is_read_statement("SELECT * FROM t FOR UPDATE")
    assert strip_sql("-- c\n/* x */ SELECT 1") == "SELECT 1"
    with pytest.raises(Exception):
        strip_sql("/*!50000 DROP TABLE t */")


def test_redact_sql():
    s = redact_sql("CREATE USER 'a'@'1.2.3.4' IDENTIFIED BY 'secret123'")
    assert "secret123" not in s and "******" in s


def test_secret_store_roundtrip_and_key_permissions(db, tmp_path):
    ss = SecretStore(db, tmp_path / "k" / "master.key")
    ss.put("r", "x", "hello")
    assert ss.get("r") == "hello"
    raw = db.one("SELECT ciphertext FROM secrets WHERE ref='r'")["ciphertext"]
    assert b"hello" not in raw
    assert oct((tmp_path / "k" / "master.key").stat().st_mode & 0o777) == "0o600"


def test_audit_log_is_append_only(db):
    db.audit("u", "a")
    with pytest.raises(sqlite3.DatabaseError):
        db.execute("UPDATE audit_log SET actor='x'")
    with pytest.raises(sqlite3.DatabaseError):
        db.execute("DELETE FROM audit_log")


def test_auth_first_admin_only_once(db):
    a = AuthService(db, 1)
    a.create_first_admin("admin", "longpassword1")
    with pytest.raises(PermissionError):
        a.create_first_admin("evil", "longpassword2")
    assert a.login("admin", "wrong") is None
    tok = a.login("admin", "longpassword1")
    assert a.session_user(tok)["role"] == "admin"
    assert verify_password("x" * 10, hash_password("x" * 10))


def test_import_helpers():
    assert grant_write_privs(["GRANT SELECT, PROCESS ON *.* TO `ro`@`1.2.3.4`"]) == []
    assert "ALL PRIVILEGES" in grant_write_privs(["GRANT ALL PRIVILEGES ON *.* TO `a`@`x` WITH GRANT OPTION"])
    snap = _parse_snapshot("ActiveState=active\nMainPID=42\n---cnf\nabc  /etc/mysql/my.cnf\n")
    assert snap["systemd"]["MainPID"] == "42" and snap["config_sha256"] == {"/etc/mysql/my.cnf": "abc"}


def _engine(db, tmp_path):
    return JobEngine(db, SecretStore(db, tmp_path / "mk"), ssh=None)


def test_job_engine_success_failure_and_approval(db, tmp_path):
    async def run():
        eng = _engine(db, tmp_path)
        calls = []

        async def ok(ctx):
            calls.append("ok"); ctx.log("info", "secret=" + ctx.params["secret_x"]); return "changed"

        async def boom(ctx):
            raise StepFailed("broken", "fix it")

        async def plan(ctx):
            return {"summary": "t"}

        eng.register(JobDefinition("t-ok", plan, lambda c: [Step("a", "A", ok)], lambda c: "ok job"))
        eng.register(JobDefinition("t-fail", plan, lambda c: [Step("a", "A", ok), Step("b", "B", boom), Step("c", "C", ok)],
                                   lambda c: "fail job"))
        eng.register(JobDefinition("t-appr", plan, lambda c: [Step("a", "A", ok)], lambda c: "appr", requires_approval=True))

        j1 = await eng.create("t-ok", {"secret_x": "TOPSECRET"}, "u")
        r1 = await eng.wait(j1, 5)
        assert r1["status"] == "succeeded"
        assert "TOPSECRET" not in (r1["params_json"] or "")
        logs = " ".join(x["message"] for x in db.all("SELECT message FROM job_logs WHERE job_id=?", (j1,)))
        assert "TOPSECRET" not in logs and "******" in logs

        j2 = await eng.create("t-fail", {"secret_x": "abcd"}, "u")
        r2 = await eng.wait(j2, 5)
        assert r2["status"] == "failed" and "broken" in r2["error"]
        st = {s["key"]: s["status"] for s in db.all("SELECT key, status FROM job_steps WHERE job_id=?", (j2,))}
        assert st == {"a": "succeeded", "b": "failed", "c": "not-run"}

        j3 = await eng.create("t-appr", {"secret_x": "wxyz"}, "u")
        assert db.one("SELECT status FROM jobs WHERE id=?", (j3,))["status"] == "awaiting-approval"
        eng.approve(j3, "admin", None)
        assert (await eng.wait(j3, 5))["status"] == "succeeded"
        with pytest.raises(PlanBlocked):
            eng.approve(j3, "admin", None)

    asyncio.run(run())


def test_interrupted_after_restart(db, tmp_path):
    db.insert("INSERT INTO jobs(type,title,status,params_json,created_by,created_at) VALUES ('x','x','running','{}','u',0)")
    eng = _engine(db, tmp_path)
    assert eng.recover_after_restart() == 1
    assert db.one("SELECT status FROM jobs")["status"] == "interrupted"


def test_bp_hit_ratio_never_negative():
    from dboc.collector import bp_hit_ratio
    k1, k2 = "innodb_buffer_pool_read_requests", "innodb_buffer_pool_reads"
    assert bp_hit_ratio(None, {k1: 93, k2: 185}) is None                      # no interval yet
    assert bp_hit_ratio({k1: 93, k2: 185}, {k1: 93, k2: 185}) is None        # idle interval: unmeasured
    assert bp_hit_ratio({k1: 93, k2: 185}, {k1: 1093, k2: 195}) == 99.0
    assert bp_hit_ratio({k1: 93, k2: 185}, {k1: 100, k2: 300}) is None       # inconsistent counters
    assert bp_hit_ratio({k1: 5000, k2: 10}, {k1: 10, k2: 1}) is None         # restart / counter reset


def test_read_guard_sees_through_inline_comments():
    assert not is_read_statement("SELECT 1 INTO/**/OUTFILE '/tmp/x'")
    assert not is_read_statement("SELECT 1 INTO -- c\n DUMPFILE '/tmp/x'")
    assert not is_read_statement("SELECT * FROM t FOR/*x*/UPDATE")
    assert not is_read_statement("SELECT 1 AS `'` INTO OUTFILE '/tmp/x' -- `'`")   # backtick holding a quote
    assert not is_read_statement("SELECT 'INTO OUTFILE' AS s")                     # ambiguous -> refused (conservative)
    assert is_read_statement("SELECT `a``b`, 'it''s', \"x\" FROM t WHERE c = 'it\\'s'")


def test_redaction_covers_replication_and_password_forms():
    for stmt in ("CHANGE MASTER TO MASTER_HOST='10.0.0.1', MASTER_USER='r', MASTER_PASSWORD='s3cr3t-x'",
                 "SET PASSWORD FOR 'a'@'%' = PASSWORD('s3cr3t-x')", "SET PASSWORD = 's3cr3t-x'",
                 "ALTER USER a IDENTIFIED VIA ed25519 USING PASSWORD('s3cr3t-x')", "SELECT PASSWORD('s3cr3t-x')"):
        assert "s3cr3t-x" not in redact_sql(stmt), stmt


def test_import_defaults_filter():
    from dboc.mariadb.importer import _SECRET_OPT
    assert _SECRET_OPT.search("--wsrep_sst_auth=root:pw") and _SECRET_OPT.search("--password=x") and _SECRET_OPT.search("--ssl-key=/x")
    assert not _SECRET_OPT.search("--bind-address=10.0.0.1")


def test_console_write_guard():
    from dboc.sqlexec import write_block_reason as w
    assert w(model_role="primary", is_model_primary=True, read_only="0", channels=0) is None
    assert w(model_role=None, is_model_primary=None, read_only="OFF", channels=0) is None      # standalone
    assert w(model_role="primary", is_model_primary=True, read_only="ON", channels=0)          # live read_only wins
    assert w(model_role="primary", is_model_primary=True, read_only="0", channels=1)           # live channel wins
    assert w(model_role="replica", is_model_primary=False, read_only=None, channels=0)         # model alone refuses
    assert w(model_role="fenced", is_model_primary=False, read_only="0", channels=0)


def test_identifier_and_db_name_safety():
    import pytest
    from dboc.mariadb import adapter
    assert adapter.qualified("a`b", "t") == "`a``b`.`t`"
    for bad in ("../etc", "x;rm", "a/b", "a'b", "", "a b"):
        with pytest.raises(ValueError):
            adapter.safe_db_name(bad)
    assert adapter.safe_db_name("dboc_lab") == "dboc_lab"


def test_replica_lag_signals():
    from dboc.collector import replica_lag
    prim = {"rows": {1001: {"ts": 100.0, "seq": 50}}, "now": 100.5, "error": None}
    assert replica_lag(1001, prim, {"rows": {1001: {"ts": 100.0, "seq": 50}}, "now": 100.6, "error": None})["hb_lag_s"] == 0.0
    r = replica_lag(1001, prim, {"rows": {1001: {"ts": 94.0, "seq": 47}}, "now": 100.6, "error": None})
    assert r["hb_lag_s"] == 6.0 and r["hb_seq_behind"] == 3
    assert replica_lag(1001, prim, {"rows": {}, "now": None, "error": "conn refused"})["hb_lag_s"] is None   # unmeasured, not 0
    assert replica_lag(1001, prim, None)["hb_lag_s"] is None


def test_replication_lag_observation_dropped_when_node_is_no_longer_a_replica(tmp_path):
    """After a switchover the old replica reading of the new Primary must not linger as a 'stale' warning."""
    from dboc.collector import prune_lag_observations
    from dboc.db import Database, jdumps
    db = Database(tmp_path / "t.db")
    for i in (1, 2, 3, 4):
        db.execute("INSERT INTO hosts(id, name, address, ssh_port, ssh_user, state, created_at) VALUES (?,?,?,?,?,?,?)",
                   (i, f"db-0{i}", f"10.0.0.{i}", 22, "u", "operational", 0))
    db.execute("INSERT INTO clusters(id, name, topology, origin, mode, desired_json, created_at) VALUES (1,'r','replication','dboc','managed',?,0)",
               (jdumps({"primary_service_id": 1}),))
    for i in (1, 2, 3):
        db.execute("INSERT INTO services(id, host_id, cluster_id, kind, port, server_id, gtid_domain_id, mode, desired_json, created_at) "
                   "VALUES (?,?,1,'mariadb',3306,?,1,'managed','{}',0)", (i, i, 1000 + i))
    for i in (1, 2, 3, 4):   # 1 = current Primary (stale reading from when it was a replica), 4 = not in the cluster
        db.execute("INSERT INTO observations(host_id, name, value_json, source, ts) VALUES (?,?,?,?,?)", (i, "replication_lag", "{}", "t", 0))
    assert sorted(prune_lag_observations(db)) == [1, 4]
    assert sorted(r["host_id"] for r in db.all("SELECT host_id FROM observations WHERE name='replication_lag'")) == [2, 3]


def test_replication_pass_tolerates_unknown_server_id(tmp_path):
    """An imported node can report server_id 0 (stored as NULL). The pass must keep going for every cluster and leave
    heartbeat lag and errant GTIDs unmeasured, not stop with a TypeError on each 10 s cycle."""
    import json
    import time
    from dboc.collector import Collector
    from dboc.db import Database
    db = Database(tmp_path / "c.sqlite3")
    now = time.time()
    for i in (1, 2):
        db.execute("INSERT INTO hosts(name, address, ssh_user, created_at) VALUES (?,?,?,?)", (f"n{i}", f"192.0.2.{i}", "u", now))
    db.execute("INSERT INTO clusters(name, topology, origin, mode, desired_json, created_at) VALUES ('c','replication','imported','observe',?,?)",
               (json.dumps({"primary_service_id": 1}), now))
    for i, role in ((1, "primary"), (2, "replica")):
        db.execute("INSERT INTO services(cluster_id, host_id, kind, port, mode, observed_json, desired_json, created_at) "
                   "VALUES (1,?,'mariadb',3306,'observe',?,?,?)", (i, json.dumps({"sql_ok": True}), json.dumps({"role": role}), now))
    col = Collector(db, None, None, 10, 30, 1)
    col._db_obs = {1: {"gtid_binlog_pos": "1-1-5", "gtid_binlog_state": "1-1-5"}, 2: {"gtid_slave_pos": "1-1-5", "gtid_binlog_state": "1-1-5"}}
    col.replication_pass()
    rep = json.loads(db.one("SELECT observed_json FROM clusters WHERE id=1")["observed_json"])["replication"]
    r = rep["replicas"]["2"] if "2" in rep["replicas"] else next(iter(rep["replicas"].values()))
    assert r["errant"] is None and r["hb_lag_s"] is None and r["gtid_behind"] == 0
