"""Collector pass for ProxySQL access layers (observation only — no admin writes).

Per instance, over the admin interface as the remote admin user: runtime_mysql_servers (what ProxySQL actually
routes to), stats_mysql_connection_pool, stats_mysql_global, rule hits, recent monitor errors and ProxySQL Cluster
checksums. When the admin interface does not answer, systemd is asked over SSH so "stopped" and "unmeasured"
stay distinct. State changes become events (one timeline with the rest of DBOC)."""
from __future__ import annotations

import asyncio
import logging
import time

from ..db import jdumps, jloads
from ..sqlexec import LOOK_S, SQLError, session
from . import adapter as A

log = logging.getLogger("dboc.collector.proxy")

GLOBALS = ("Client_Connections_connected", "Client_Connections_created", "Client_Connections_aborted", "Questions",
           "Server_Connections_connected", "Server_Connections_aborted", "ProxySQL_Uptime", "Active_Transactions",
           "Slow_queries", "MySQL_Monitor_Workers")


async def _instance(col, layer: dict, inst: dict, pw: str) -> dict:
    t0 = time.time()
    try:
        res = await session(inst["address"], inst["admin_port"], A.ADMIN_USER, pw, [
            "SELECT hostgroup_id, hostname, port, status, weight, max_replication_lag, comment FROM runtime_mysql_servers",
            "SELECT hostgroup, srv_host, srv_port, status, ConnUsed, ConnFree, ConnOK, ConnERR, Queries, Latency_us FROM stats_mysql_connection_pool",
            "SELECT Variable_Name, Variable_Value FROM stats_mysql_global WHERE Variable_Name IN (%s)" % ",".join(A.sq(x) for x in GLOBALS),
            "SELECT r.rule_id, r.hits, q.comment, q.destination_hostgroup, q.active FROM stats_mysql_query_rules r "
            "JOIN runtime_mysql_query_rules q ON q.rule_id=r.rule_id WHERE r.rule_id BETWEEN 100 AND 299 ORDER BY r.rule_id",
            "SELECT hostname, port, connect_error, MAX(time_start_us) FROM monitor.mysql_server_connect_log GROUP BY hostname, port",
            "SELECT hostname, port, ping_error, MAX(time_start_us) FROM monitor.mysql_server_ping_log GROUP BY hostname, port",
            "SELECT hostname, port, error, MAX(time_start_us) FROM monitor.mysql_server_read_only_log GROUP BY hostname, port",
            "SELECT hostname, port, repl_lag, error, MAX(time_start_us) FROM monitor.mysql_server_replication_lag_log GROUP BY hostname, port",
            "SELECT hostname, port, primary_partition, read_only, wsrep_local_recv_queue, wsrep_local_state, error, MAX(time_start_us) "
            "FROM monitor.mysql_server_galera_log GROUP BY hostname, port",
            "SELECT hostname, name, checksum, epoch, diff_check FROM stats_proxysql_servers_checksums "
            "WHERE name IN ('mysql_query_rules','mysql_servers_v2','mysql_users','proxysql_servers','mysql_variables')",
            "SELECT variable_value FROM runtime_global_variables WHERE variable_name='admin-version'",
        ], timeout=4, until=time.monotonic() + LOOK_S)
    except SQLError as e:
        svc = None
        try:
            h = col.db.one("SELECT * FROM hosts WHERE id=?", (inst["host_id"],))
            async with col.ssh_slots, await col.ssh.connect(h) as c:
                r = await c.run(f"systemctl is-active {A.SERVICE}", log=False)
                svc = r.stdout.strip() or None
        except Exception as e2:  # noqa: BLE001 — SSH may be down as well: then it is simply unmeasured
            svc = None
            log.debug("proxy systemd check failed: %s", e2)
        return {"ts": t0, "admin_ok": False, "error": str(e)[:300], "service": svc}

    def d(r):
        return [dict(zip(r.columns, x)) for x in r.rows]
    servers, pool = d(res[0]), d(res[1])
    g = {k: v for k, v in res[2].rows}
    view = A.runtime_view(servers, pool)
    mon = {}
    for x in res[4].rows:
        mon.setdefault(x[0], {})["connect_error"] = x[2]
    for x in res[5].rows:
        mon.setdefault(x[0], {})["ping_error"] = x[2]
    for x in res[6].rows:
        mon.setdefault(x[0], {})["read_only_error"] = x[2]
    for x in res[7].rows:
        mon.setdefault(x[0], {}).update(repl_lag=x[2], lag_error=x[3])
    for x in res[8].rows:
        mon.setdefault(x[0], {}).update(primary_partition=x[2], read_only=x[3], recv_queue=x[4], wsrep_state=x[5], galera_error=x[6])
    return {"ts": t0, "admin_ok": True, "service": "active", "view": view,
            "globals": {k: _int(v) for k, v in g.items()},
            "rules": [{"id": x[0], "hits": _int(x[1]), "comment": x[2], "dest": x[3], "active": x[4]} for x in res[3].rows],
            "monitor": mon, "checksums": [dict(zip(res[9].columns, x)) for x in res[9].rows],
            "version": res[10].rows[0][0] if res[10].rows else None}


def _int(v):
    try:
        return int(v)
    except (TypeError, ValueError):
        return None


async def collect(col) -> None:
    from .jobs import instances, layer_row
    now = time.time()
    for lr in col.db.all("SELECT id FROM proxy_layers"):
        layer = layer_row(col.db, lr["id"])
        if layer["desired"].get("status") not in ("active",):
            continue
        cl = col.db.one("SELECT * FROM clusters WHERE id=?", (layer["cluster_id"],))
        cd = jloads(cl["desired_json"], {}) or {}
        topo = cl["topology"]
        names = {h["address"]: h["name"] for h in col.db.all("SELECT name, address FROM hosts")}
        expected = None
        if topo == "replication" and cd.get("primary_service_id"):
            s = col.db.one("SELECT h.address FROM services s JOIN hosts h ON h.id=s.host_id WHERE s.id=?", (cd["primary_service_id"],))
            expected = s["address"] if s else None
        try:
            pw = col.secrets.get(f"proxy:{layer['id']}:admin")
        except Exception as e:  # noqa: BLE001
            log.warning("proxy layer %s: admin secret unavailable: %s", layer["id"], e)
            continue
        ins = instances(col.db, layer["id"])
        obs = await asyncio.gather(*(_instance(col, layer, i, pw) for i in ins), return_exceptions=True)
        prev = layer["observed"] or {}
        prev_inst = prev.get("instances") or {}
        out, levels, alerts = {}, [], []
        for i, o in zip(ins, obs):
            if isinstance(o, Exception):
                o = {"ts": now, "admin_ok": False, "error": repr(o)[:300], "service": None}
            stale = layer["desired"].get("topology") != topo
            pol = {**A.DEFAULT_POLICY, **(layer["desired"].get("policy") or {})}
            lvl, text = A.instance_verdict(o, topology=topo, expected_writer=expected, max_writers=int(pol["max_writers"]), names=names)
            if stale and lvl == "good":
                lvl, text = "warn", f"계층이 {layer['desired'].get('topology')}용으로 구성됨 — 클러스터는 {topo}: 재구성 필요"
            o.update(level=lvl, text=text, host=i["host_name"], host_id=i["host_id"], instance_id=i["id"],
                     sig=A.view_signature(o.get("view") or {}) if o.get("admin_ok") else {"_admin": o.get("service") or "미측정"})
            g = o.get("globals") or {}
            pg = ((prev_inst.get(i["host_name"]) or {}).get("globals")) or {}
            pts = (prev_inst.get(i["host_name"]) or {}).get("ts")
            if g.get("Questions") is not None and pg.get("Questions") is not None and pts and g["Questions"] >= pg["Questions"] \
                    and (g.get("ProxySQL_Uptime") or 0) >= (pg.get("ProxySQL_Uptime") or 0):
                o["qps"] = round((g["Questions"] - pg["Questions"]) / max(1e-3, o["ts"] - pts), 2)
            else:
                o["qps"] = None   # first sample, counter reset (restart) or unmeasured: no rate
            col._metric(i["host_id"], "proxy_qps", o.get("qps"), now)
            col._metric(i["host_id"], "proxy_client_conns", g.get("Client_Connections_connected"), now)
            levels.append(lvl)
            out[i["host_name"]] = o
            col.db.execute("UPDATE proxy_instances SET observed_json=?, observed_at=? WHERE id=?", (jdumps(o), now, i["id"]))
            if lvl in ("bad", "warn", "none"):
                alerts.append({"level": "bad" if lvl == "bad" else "warn", "host": i["host_name"], "what": text})
            # events: backend status transitions and instance reachability, per instance
            ps = (prev_inst.get(i["host_name"]) or {}).get("sig")
            if ps is not None and ps != o["sig"]:
                changed = sorted(set(ps) | set(o["sig"]))
                parts = []
                for h in changed:
                    a, b = ps.get(h), o["sig"].get(h)
                    if a != b:
                        parts.append(f"{names.get(h, h)}: {a or '-'} → {b or '-'}")
                bad = any("SHUNNED" in (o["sig"].get(h) or "") or "OFFLINE" in (o["sig"].get(h) or "") for h in changed) or not o.get("admin_ok")
                col.db.insert("INSERT INTO events(ts, source, severity, scope, title, detail) VALUES (?,?,?,?,?,?)",
                              (now, "proxysql", "warn" if bad else "info", f"proxy:{layer['id']}",
                               f"{i['host_name']} ProxySQL 라우팅 변화", "; ".join(parts)))
        lv = A.layer_verdict(levels)
        sums = {}
        for o in out.values():
            for row in o.get("checksums") or []:
                if row.get("checksum") and row["checksum"] != "0x0000000000000000":
                    sums.setdefault(row["name"], set()).add(row["checksum"])
        cluster_sync = None if len(ins) < 2 or not sums else all(len(v) == 1 for v in sums.values())
        if cluster_sync is False:
            alerts.append({"level": "warn", "what": "ProxySQL Cluster 설정 체크섬 불일치",
                           "why": ", ".join(k for k, v in sums.items() if len(v) > 1)})
        if prev.get("verdict") and prev.get("verdict") != lv:
            sev = {"good": "good", "warn": "warn", "bad": "bad"}.get(lv, "info")
            col.db.insert("INSERT INTO events(ts, source, severity, scope, title, detail) VALUES (?,?,?,?,?,?)",
                          (now, "proxysql", sev, f"proxy:{layer['id']}", f"접속 계층 '{layer['name']}' 상태 {prev.get('verdict')} → {lv}",
                           "; ".join(f"{n}: {o['text']}" for n, o in out.items())))
        col.db.execute("UPDATE proxy_layers SET observed_json=? WHERE id=?",
                       (jdumps({"ts": now, "verdict": lv, "instances": out, "alerts": alerts, "cluster_sync": cluster_sync,
                                "expected_writer": names.get(expected, expected), "topology": topo}), layer["id"]))
