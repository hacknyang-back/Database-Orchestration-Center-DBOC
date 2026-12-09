"""L0 tests for Galera decision logic (pure functions). They do NOT count as real-node verification."""
from dboc.db import Database, jdumps
from dboc.mariadb import adapter
from dboc.mariadb.galera import (choose_recovery, classify_transfer, node_healthy, parse_cnf_kv, parse_grastate,
                                 parse_recovered, quorum, size_bytes)
from dboc.topology import validate

U = "6f7e1d2a-1111-2222-3333-444455556666"


def st(status="Primary", size=3, state="4", comment="Synced", last=100, uuid=U, conf=5):
    return {"wsrep_cluster_status": status, "wsrep_cluster_size": str(size), "wsrep_local_state": state,
            "wsrep_local_state_comment": comment, "wsrep_ready": "ON" if status == "Primary" else "OFF",
            "wsrep_connected": "ON", "wsrep_last_committed": str(last), "wsrep_cluster_state_uuid": uuid,
            "wsrep_cluster_conf_id": str(conf)}


def test_grastate_and_recovered_parsing():
    g = parse_grastate(f"# GALERA saved state\nversion: 2.1\nuuid:    {U}\nseqno:   -1\nsafe_to_bootstrap: 0\n")
    assert g == {"uuid": U, "seqno": -1, "safe_to_bootstrap": 0}
    assert parse_grastate("") is None
    assert parse_recovered(f"--wsrep_start_position={U}:1234") == (U, 1234)
    assert parse_recovered(f"WSREP: Recovered position: {U}:77,1-1001-90") == (U, 77)
    assert parse_recovered("WSREP: Position recovery skipped.") is None


def test_node_healthy_requires_all_four():
    assert node_healthy(st())
    assert not node_healthy(st(status="non-Primary"))
    assert not node_healthy(st(state="2", comment="Donor/Desynced"))
    assert not node_healthy(None)


def test_quorum_verdicts():
    assert quorum(3, {n: {"status": st()} for n in "abc"})["verdict"] == "healthy"
    q = quorum(3, {"a": {"status": st(size=2)}, "b": {"status": st(size=2)}, "c": {"status": None}})
    assert q["verdict"] == "degraded" and q["unmeasured"] == ["c"]
    q = quorum(3, {"a": {"status": st(status="non-Primary", size=1)}, "b": {"status": st(status="non-Primary", size=1)},
                   "c": {"status": st(status="non-Primary", size=1)}})
    assert q["verdict"] == "no-primary"
    # one member unmeasured: we cannot claim the whole cluster lost quorum
    q = quorum(3, {"a": {"status": st(status="non-Primary", size=1)}, "b": {"status": None}, "c": {"status": None}})
    assert q["verdict"] == "no-primary-partial"
    q = quorum(3, {"a": {"status": st(size=1, uuid=U)}, "b": {"status": st(size=2, uuid="aaaaaaaa-1111-2222-3333-444455556666")},
                   "c": {"status": None}})
    assert q["verdict"] == "split"
    assert quorum(3, {n: {"status": None} for n in "abc"})["verdict"] == "unmeasured"
    # systemd-observed stops are 'stopped', not 'unmeasured'
    q = quorum(3, {"a": {"status": st(status="non-Primary", size=1)}, "b": {"status": None, "stopped": True},
                   "c": {"status": None, "stopped": True}})
    assert q["verdict"] == "no-primary" and q["stopped"] == ["b", "c"] and q["unmeasured"] == []
    assert quorum(3, {n: {"status": None, "stopped": True} for n in "abc"})["verdict"] == "all-stopped"


def node(name, running, status=None, grastate=None, recovered=None, reachable=True):
    return {"name": name, "running": running, "status": status, "grastate": grastate, "recovered": recovered, "reachable": reachable}


def test_recovery_refuses_when_primary_exists_or_member_unobserved():
    d = choose_recovery([node("a", True, st()), node("b", False, grastate={"uuid": U, "seqno": 5, "safe_to_bootstrap": 0}),
                         node("c", False, grastate={"uuid": U, "seqno": 5, "safe_to_bootstrap": 0})])
    assert d["mode"] == "none"
    d = choose_recovery([node("a", True, st(status="non-Primary", size=1)), node("b", None, reachable=False),
                         node("c", False, grastate={"uuid": U, "seqno": 5, "safe_to_bootstrap": 0})])
    assert d["mode"] == "blocked" and any("b:" in r for r in d["reasons"])


def test_recovery_pc_bootstrap_picks_most_advanced_running():
    d = choose_recovery([node("a", True, st(status="non-Primary", size=2, last=90)),
                         node("b", True, st(status="non-Primary", size=2, last=95)),
                         node("c", False, recovered=(U, 95), grastate={"uuid": U, "seqno": -1, "safe_to_bootstrap": 0})])
    assert d["mode"] == "pc_bootstrap" and d["node"] == "b"


def test_recovery_blocks_when_stopped_member_is_ahead():
    d = choose_recovery([node("a", True, st(status="non-Primary", size=1, last=90)),
                         node("b", False, grastate={"uuid": U, "seqno": 120, "safe_to_bootstrap": 1}),
                         node("c", False, recovered=(U, 120))])
    assert d["mode"] == "blocked" and "앞서" in d["reasons"][0]


def test_recovery_unknown_position_blocks_until_recovered():
    d = choose_recovery([node("a", False, grastate={"uuid": U, "seqno": -1, "safe_to_bootstrap": 0}),
                         node("b", False, grastate={"uuid": U, "seqno": 10, "safe_to_bootstrap": 0}),
                         node("c", False, grastate={"uuid": U, "seqno": 10, "safe_to_bootstrap": 0})])
    assert d["mode"] == "blocked"


def test_recovery_full_shutdown_highest_seqno_then_safe_flag():
    d = choose_recovery([node("a", False, grastate={"uuid": U, "seqno": -1, "safe_to_bootstrap": 0}, recovered=(U, 30)),
                         node("b", False, grastate={"uuid": U, "seqno": 41, "safe_to_bootstrap": 0}),
                         node("c", False, grastate={"uuid": U, "seqno": 41, "safe_to_bootstrap": 1})])
    assert d["mode"] == "new_cluster" and d["node"] == "c" and d["tie"] == ["b", "c"]
    d = choose_recovery([node("a", False, recovered=(U, 50)),
                         node("b", False, grastate={"uuid": U, "seqno": 41, "safe_to_bootstrap": 1}),
                         node("c", False, grastate={"uuid": U, "seqno": 41, "safe_to_bootstrap": 0})])
    assert d["node"] == "a"          # highest position wins over safe_to_bootstrap


def test_recovery_refuses_mixed_cluster_uuids():
    d = choose_recovery([node("a", False, grastate={"uuid": U, "seqno": 3, "safe_to_bootstrap": 1}),
                         node("b", False, grastate={"uuid": "aaaaaaaa-1111-2222-3333-444455556666", "seqno": 9, "safe_to_bootstrap": 0}),
                         node("c", False, grastate={"uuid": U, "seqno": 3, "safe_to_bootstrap": 0})])
    assert d["mode"] == "blocked" and "UUID" in d["reasons"][0]


def test_classify_transfer():
    # anonymized MariaDB 11.8 journal excerpts: the joiner script starts in both cases
    joiner = "WSREP: Running: 'wsrep_sst_mariabackup --role 'joiner' --address '192.0.2.40'\n"
    sst = joiner + ("Member 2.0 (db-03) requested state transfer from '*any*'. Selected 0.0 (db-01)(SYNCED) as donor.\n"
                    "WSREP_SST: [INFO] Proceeding with SST\nWSREP_SST: [INFO] mariabackup SST completed on joiner\n"
                    "WSREP: Receiving IST... 100.0% (14/14 events) complete.")
    t = classify_transfer(sst)
    assert t["kind"] == "SST" and t["donor"] == "db-01"
    ist = joiner + ("WSREP_SST: [INFO] 'xtrabackup_ist' received from donor: Running IST\n"
                    "WSREP: Receiving IST: 11 writesets, seqnos 33-43\nWSREP: 2.0 (db-03): State transfer from 1.0 (db-02) complete.")
    t = classify_transfer(ist)
    assert t["kind"] == "IST" and t["donor"] == "db-02"
    # crash rejoin on DB-02: the server logs "SST received" for the IST hand-off as well
    crash = joiner + ("WSREP_SST: [INFO] 'xtrabackup_ist' received from donor: Running IST\nWSREP: SST received\n"
                      "WSREP: Receiving IST: 2 writesets, seqnos 44-45\nWSREP: 1.0 (db-02): State transfer from 2.0 (db-03) complete.")
    assert classify_transfer(crash)["kind"] == "IST"
    assert classify_transfer("Shifting JOINED -> SYNCED (TO: 9)")["kind"] == "none"
    assert classify_transfer("")["kind"] is None


def test_render_galera_cnf():
    t = adapter.render_dboc_cnf(bind_address="192.0.2.30", port=3306, server_id=1001, gtid_domain_id=1002, report_host="db-02",
                                datadir="/var/lib/mysql", buffer_pool=1536 << 20, role="galera",
                                galera={"cluster_name": "db-repl", "addresses": ["192.0.2.20", "192.0.2.30", "192.0.2.40"],
                                        "node_address": "192.0.2.30", "node_name": "db-02", "wsrep_gtid_domain_id": 1})
    kv = parse_cnf_kv(t)
    assert kv["wsrep_on"] == "ON" and kv["wsrep_cluster_address"] == "gcomm://192.0.2.20,192.0.2.30,192.0.2.40"
    assert kv["server_id"] == "1001" and kv["gtid_domain_id"] == "1002" and kv["wsrep_gtid_domain_id"] == "1"
    assert kv["wsrep_sst_auth"] == "mysql:" and kv["innodb_autoinc_lock_mode"] == "2" and kv["binlog_format"] == "ROW"
    assert "gtid_strict_mode" not in kv and "read_only" not in kv and "relay_log" not in kv
    assert "pc.ignore" not in t
    assert size_bytes("1536M", 0) == 1536 << 20 and size_bytes("bad", 7) == 7


def test_validator_allows_shared_server_id_inside_one_galera_cluster(tmp_path):
    db = Database(tmp_path / "t.db")
    for i, n in enumerate(("db-01", "db-02", "db-03"), 1):
        db.execute("INSERT INTO hosts(id, name, address, ssh_port, ssh_user, state, created_at) VALUES (?,?,?,?,?,?,?)",
                   (i, n, f"10.0.0.{i}", 22, "u", "operational", 0))
    db.execute("INSERT INTO clusters(id, name, topology, origin, mode, desired_json, created_at) VALUES (1,'g','galera','dboc','managed','{}',0)")
    db.execute("INSERT INTO clusters(id, name, topology, origin, mode, desired_json, created_at) VALUES (2,'s','standalone','dboc','managed','{}',0)")
    for i in (1, 2, 3):
        db.execute("INSERT INTO services(host_id, cluster_id, kind, port, server_id, gtid_domain_id, mode, desired_json, created_at) "
                   "VALUES (?,1,'mariadb',3306,1001,1,'managed',?,0)", (i, jdumps({"role": "galera"})))
    r = {x["rule"]: x for x in validate(db)}
    assert r["server_id 고유성"]["level"] == "pass"
    assert r["g: Galera 구성원 수"]["level"] == "pass"
    db.execute("INSERT INTO hosts(id, name, address, ssh_port, ssh_user, state, created_at) VALUES (4,'db-04','10.0.0.4',22,'u','operational',0)")
    db.execute("INSERT INTO services(host_id, cluster_id, kind, port, server_id, gtid_domain_id, mode, desired_json, created_at) "
               "VALUES (4,2,'mariadb',3306,1001,2,'managed','{}',0)")
    r = {x["rule"]: x for x in validate(db)}
    assert r["server_id 고유성"]["level"] == "block"    # same id in another cluster is still a conflict
