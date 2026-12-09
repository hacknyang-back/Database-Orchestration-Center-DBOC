"""L0 tests for the ProxySQL adapter, retention and scheduling (pure functions). NOT real-node verification."""
import time

from dboc.db import Database
from dboc.proxysql import adapter as A

BK = [{"service_id": 1, "address": "10.0.0.1", "port": 3306, "primary": True, "weight": 1000},
      {"service_id": 2, "address": "10.0.0.2", "port": 3306, "primary": False, "weight": 1000},
      {"service_id": 3, "address": "10.0.0.3", "port": 3306, "primary": False, "weight": 1000}]


def test_cnf_has_no_secret_and_local_admin():
    c = A.render_cnf()
    assert 'mysql_ifaces="127.0.0.1:6032"' in c and 'pgsql_ifaces="127.0.0.1:6132"' in c
    assert 'interfaces="127.0.0.1:6133"' in c and "web_enabled=false" in c and "monitor_enabled=false" in c
    assert 'admin_credentials="admin:admin"' in c      # bootstrap only; replaced over a local session before remote access
    assert "URIs: https://repo.proxysql.com/ProxySQL/proxysql-3.0.x/jammy/" in A.render_sources("jammy").splitlines()


def test_replication_config_uses_read_only_hostgroups_and_lag_on_readers_only():
    st = A.config_statements(topology="replication", backends=BK, policy={"max_lag_s": 7})
    sql = "\n".join(st)
    assert "INSERT INTO mysql_replication_hostgroups(writer_hostgroup, reader_hostgroup, check_type, comment) VALUES (10, 20, 'read_only'" in sql
    assert "mysql_galera_hostgroups(writer_hostgroup" not in sql.split("DELETE FROM mysql_galera_hostgroups")[1]
    w = [s for s in st if s.startswith("INSERT INTO mysql_servers") and "VALUES (10," in s]
    r = [s for s in st if s.startswith("INSERT INTO mysql_servers") and "VALUES (20," in s]
    assert len(w) == 1 and "'10.0.0.1'" in w[0] and ", 0, " in w[0]
    assert len(r) == 3 and all(", 7, " in x for x in r)          # writer also a reader by default
    st2 = A.config_statements(topology="replication", backends=BK, policy={"reads_on_writer": False})
    assert len([s for s in st2 if "VALUES (20," in s and s.startswith("INSERT INTO mysql_servers")]) == 2


def test_galera_config_single_writer_and_weights():
    bk = [dict(b, weight=1000 - 100 * i) for i, b in enumerate(BK)]
    st = A.config_statements(topology="galera", backends=bk, policy={"max_writers": 1, "reads_on_writer": False})
    sql = "\n".join(st)
    assert "VALUES (10, 30, 20, 40, 1, 1, 2, 100, 'dboc')" in sql     # writer_is_also_reader=2 → backup writers read
    assert "mysql_replication_hostgroups(writer" not in sql
    assert sum(1 for s in st if s.startswith("INSERT INTO mysql_servers")) == 3
    assert A.galera_writer_is_also_reader({"reads_on_writer": True}) == 1


def test_rules_pin_locking_reads_hint_and_split_switch():
    st = A.rule_statements({}, "replication")
    assert st[0] == "DELETE FROM mysql_query_rules WHERE rule_id BETWEEN 100 AND 299"
    by = {int(s.split("VALUES (")[1].split(",")[0]): s for s in st[1:]}
    assert "FOR UPDATE" in by[100] and ", 10, 1," in by[100]
    assert "dboc:writer" in by[110] and "match_pattern" in by[110]
    assert "'dboc_pxprobe'" in by[105] and ", 2, 0," in by[105] and "destination_hostgroup" not in by[105]   # probe only, routing untouched
    assert "'^SELECT'" in by[200] and "VALUES (200, 1," in by[200] and ", 20, 1," in by[200]
    off = A.rule_statements({"read_split": False}, "replication")
    assert any(s.startswith("INSERT") and "VALUES (200, 0," in s for s in off)


def test_quote_and_names():
    assert A.sq("a'b") == "'a''b'"
    assert A.admin_password_ok("Ab3-_.~^xxxxxxxxxxxxxxxx") and not A.admin_password_ok("short") and not A.admin_password_ok("a;b:cxxxxxxxxxxxxxxxx")
    assert A.app_user_ok("shop_app") and not A.app_user_ok("dboc_x") and not A.app_user_ok("Admin") and not A.app_user_ok("monitor")
    assert A.app_db_ok("shop") and not A.app_db_ok("mysql") and not A.app_db_ok("dboc_meta") and not A.app_db_ok("a-b")


SERVERS = [{"hostgroup_id": 10, "hostname": "10.0.0.1", "port": 3306, "status": "ONLINE", "weight": 1000, "max_replication_lag": 0},
           {"hostgroup_id": 20, "hostname": "10.0.0.1", "port": 3306, "status": "ONLINE", "weight": 1000, "max_replication_lag": 10},
           {"hostgroup_id": 20, "hostname": "10.0.0.2", "port": 3306, "status": "SHUNNED", "weight": 1000, "max_replication_lag": 10},
           {"hostgroup_id": 20, "hostname": "10.0.0.3", "port": 3306, "status": "ONLINE", "weight": 1000, "max_replication_lag": 10}]


def test_runtime_view_and_instance_verdicts():
    v = A.runtime_view(SERVERS, [{"hostgroup": "20", "srv_host": "10.0.0.3", "srv_port": "3306", "ConnUsed": "2", "Queries": "50"}])
    assert A.writers(v) == ["10.0.0.1"] and A.readers(v) == ["10.0.0.1", "10.0.0.3"]
    assert v["reader"][2]["conn_used"] == 2 and v["reader"][2]["queries"] == 50 and v["reader"][0]["conn_used"] is None
    lvl, text = A.instance_verdict({"admin_ok": True, "view": v}, topology="replication", expected_writer="10.0.0.1")
    assert lvl == "warn" and "SHUNNED" in text
    lvl, _ = A.instance_verdict({"admin_ok": True, "view": v}, topology="replication", expected_writer="10.0.0.2")
    assert lvl == "warn"
    nowriter = A.runtime_view([s for s in SERVERS if s["hostgroup_id"] != 10])
    assert A.instance_verdict({"admin_ok": True, "view": nowriter}, topology="replication")[0] == "bad"
    two = A.runtime_view(SERVERS + [{"hostgroup_id": 10, "hostname": "10.0.0.3", "port": 3306, "status": "ONLINE"}])
    assert "분할" in A.instance_verdict({"admin_ok": True, "view": two}, topology="replication")[1]
    # unreachable admin: stopped (systemd says so) vs unmeasured (nobody knows) — never guessed
    assert A.instance_verdict({"admin_ok": False, "service": "inactive"}, topology="replication")[0] == "bad"
    assert A.instance_verdict({"admin_ok": False, "service": None}, topology="replication")[0] == "none"
    assert A.instance_verdict(None, topology="galera")[0] == "none"


def test_layer_verdict():
    assert A.layer_verdict(["good", "good"]) == "good"
    assert A.layer_verdict(["good", "bad"]) == "warn"        # the app can still use the other proxy
    assert A.layer_verdict(["bad", "none"]) == "bad"
    assert A.layer_verdict(["none", "none"]) == "none"
    assert A.layer_verdict([]) == "none"
    assert A.layer_verdict(["warn", "warn"]) == "warn" and A.layer_verdict(["warn", "none"]) == "warn"


def test_route_verdict():
    s = [{"kind": "write", "backend": "db-01"}, {"kind": "tx", "backend": "db-01"}, {"kind": "lock", "backend": "db-01"},
         {"kind": "hint", "backend": "db-01"}, {"kind": "read", "backend": "db-02"}, {"kind": "read", "backend": "db-03"}]
    assert A.route_verdict(s, writer="db-01", readers_=["db-02", "db-03"], read_split=True)["ok"]
    bad = s + [{"kind": "tx", "backend": "db-02"}]
    v = A.route_verdict(bad, writer="db-01", readers_=["db-02", "db-03"], read_split=True)
    assert not v["ok"] and "tx" in v["problems"][0]
    v = A.route_verdict(s, writer="db-01", readers_=["db-02"], read_split=False)
    assert not v["ok"]                                        # split off but reads left the writer


def test_view_signature_detects_status_change():
    a = A.view_signature(A.runtime_view(SERVERS))
    b = A.view_signature(A.runtime_view([dict(x, status="ONLINE") for x in SERVERS]))
    assert a["10.0.0.2"] == "reader:SHUNNED" and b["10.0.0.2"] == "reader:ONLINE" and a["10.0.0.1"] == b["10.0.0.1"]


def test_prune_keeps_newest_and_newest_verified_and_ignores_failed():
    now = time.time()
    rows = [{"id": i, "status": "ok", "created_at": now - (10 - i) * 60, "verify_status": "unverified", "pruned_at": None} for i in range(1, 6)]
    rows[0]["verify_status"] = "verified"                    # oldest is the only verified one
    rows.append({"id": 9, "status": "failed", "created_at": now, "verify_status": "unverified", "pruned_at": None})
    assert A.prune_candidates(rows, 2) == [3, 2]             # keep 5, 4 (newest) and 1 (newest verified)
    rows[3]["verify_status"] = "verified"                    # id 4 verified → 1 no longer protected
    assert A.prune_candidates(rows, 2) == [3, 2, 1]
    assert A.prune_candidates(rows, 0) == [4, 3, 2, 1] or A.prune_candidates(rows, 0) == [3, 2, 1]   # keep>=1 always
    assert A.prune_candidates([], 3) == []


def test_next_run_after_outage_runs_once():
    t = 1_000_000.0
    assert A.next_run(None, t, 60, t + 10) == t + 3600
    assert A.next_run(t, t, 60, t + 4000) == t + 3600                   # due
    assert A.next_run(t, t, 60, t + 86400) == t + 86400                 # long outage: now, once


def test_schema_has_phase4_tables_and_migration(tmp_path):
    db = Database(tmp_path / "x.db")
    names = {r["name"] for r in db.all("SELECT name FROM sqlite_master WHERE type='table'")}
    assert {"proxy_layers", "proxy_instances", "events", "backup_policies"} <= names
    cols = {r["name"] for r in db.all("PRAGMA table_info(backups)")}
    assert {"policy_id", "pruned_at"} <= cols
    Database(tmp_path / "x.db")                               # re-open: migration is idempotent


def test_galera_standby_writers_are_not_exclusions():
    srv = [{"hostgroup_id": 10, "hostname": "a", "port": 3306, "status": "ONLINE"},
           {"hostgroup_id": 10, "hostname": "b", "port": 3306, "status": "SHUNNED"},
           {"hostgroup_id": 30, "hostname": "b", "port": 3306, "status": "ONLINE"},
           {"hostgroup_id": 20, "hostname": "a", "port": 3306, "status": "ONLINE"},
           {"hostgroup_id": 20, "hostname": "b", "port": 3306, "status": "ONLINE"}]
    lvl, text = A.instance_verdict({"admin_ok": True, "view": A.runtime_view(srv)}, topology="galera", names={"a": "db-01"})
    assert lvl == "good" and "db-01" in text and "대기 writer 1대" in text
    two = srv + [{"hostgroup_id": 10, "hostname": "c", "port": 3306, "status": "ONLINE"}]
    assert A.instance_verdict({"admin_ok": True, "view": A.runtime_view(two)}, topology="galera")[0] == "warn"
    assert A.instance_verdict({"admin_ok": True, "view": A.runtime_view(two)}, topology="galera", max_writers=2)[0] == "good"
