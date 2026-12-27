"""ProxySQL access layer jobs (phase 4).

ProxySQL routes application connections; it does NOT replicate, promote or recover databases. DBOC keeps the two
apart: the database jobs (switchover/failover/Galera recovery) change roles, ProxySQL follows the observable
signals (read_only for replication, wsrep state for Galera) through its own monitor, and DBOC verifies that it did.

Jobs
- proxy-deploy     install + configure ProxySQL on chosen hosts in front of one cluster (admin, typed approval)
- proxy-configure  re-derive backends/hostgroups/rules from the cluster's current topology and the policy
- proxy-backend    drain (OFFLINE_SOFT) / return (ONLINE) one database backend
- proxy-user       add / remove an application account (DB accounts + ProxySQL mysql_users, hashes only)
- proxy-service    start / stop / restart / crash (worker SIGKILL) / crash-hold (whole unit SIGKILL) a ProxySQL
- proxy-check      routing probe through every instance (writes, reads, transactions, locking reads, hint,
                   read-after-write) + multi-address client reconnect
- proxy-traffic    application-like load through the layer for N seconds, client-side reconnect, then checks
                   that every acknowledged write exists (runs without locks so it can overlap a failover)
"""
from __future__ import annotations

import asyncio
import json
import re
import time
import uuid

import pymysql

from .. import sqlwire
from ..db import jdumps, jloads
from ..jobs import JobContext, JobDefinition, PlanBlocked, Step, StepFailed
from ..mariadb import adapter as madapter
from ..mariadb.replication import admin, cluster_row, host_row, members, node_status, primary_of, wait_gtid
from ..secrets import generate_password
from ..sqlexec import PasswordKept, SQLError, session
from ..ssh import SSHError, q
from . import adapter as A

PROBE_TABLE = "dboc_meta.proxy_probe"
PROBE_DDL = ("CREATE TABLE IF NOT EXISTS dboc_meta.proxy_probe ("
             "id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY, token VARCHAR(64) NOT NULL, kind VARCHAR(16) NOT NULL, "
             "seq INT NOT NULL DEFAULT 0, backend VARCHAR(64), via VARCHAR(64), created TIMESTAMP(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6), "
             "KEY (token)) ENGINE=InnoDB")
WHO = "COALESCE(@@report_host, @@hostname)"

PRECHECK = r"""
set +e
. /etc/os-release; echo "codename=$VERSION_CODENAME"
echo "pkg=$(dpkg-query -W -f='${db:Status-Abbrev}${Version}' proxysql 2>/dev/null)"
echo "marker=$(cat /etc/dboc/proxysql.json 2>/dev/null | tr -d '\n')"
echo "datadb=$(test -s /var/lib/proxysql/proxysql.db && echo yes || echo no)"
for p in 6032 6033 6132 6133 6070 6080 6090; do echo "port$p=$(ss -Htln "sport = :$p" | wc -l)"; done
echo "mem_avail_kb=$(awk '/MemAvailable/{print $2}' /proc/meminfo)"
echo "disk_avail_kb=$(df -Pk /var/lib | awk 'NR==2{print $4}')"
echo "ufw=$(ufw status 2>/dev/null | head -1)"
echo "client=$(command -v mariadb || command -v mysql || echo none)"
echo "repo_http=$(curl -s -o /dev/null -m 8 -w '%{http_code}' https://repo.proxysql.com/ProxySQL/proxysql-3.0.x/$VERSION_CODENAME/InRelease)"
"""


# ---------------------------------------------------------------------------------------------------------
# model helpers
# ---------------------------------------------------------------------------------------------------------

def ref(layer_id: int, what: str) -> str:
    return f"proxy:{layer_id}:{what}"


def layer_row(db, layer_id: int) -> dict:
    l = db.one("SELECT * FROM proxy_layers WHERE id=?", (layer_id,))
    if not l:
        raise PlanBlocked("접속 계층을 찾을 수 없습니다")
    l["desired"] = jloads(l["desired_json"], {}) or {}
    l["observed"] = jloads(l["observed_json"], {}) or {}
    return l


def instances(db, layer_id: int) -> list[dict]:
    rows = db.all("SELECT i.*, h.name AS host_name, h.address, h.lab_safe, h.state AS host_state, h.facts_json "
                  "FROM proxy_instances i JOIN hosts h ON h.id=i.host_id WHERE i.layer_id=? ORDER BY i.id", (layer_id,))
    for r in rows:
        r["desired"] = jloads(r["desired_json"], {}) or {}
        r["observed"] = jloads(r["observed_json"], {}) or {}
    return rows


def layers_of(db, cluster_id: int) -> list[dict]:
    return [layer_row(db, r["id"]) for r in db.all("SELECT id FROM proxy_layers WHERE cluster_id=? ORDER BY id", (cluster_id,))]


def backends(db, cl: dict, ms: list[dict], fenced: bool = False) -> list[dict]:
    """The database members as ProxySQL backends, from the DBOC model (the monitor corrects roles live).
    fenced=True also returns an isolated ex-primary, for a configuration that lists it as OFFLINE_HARD."""
    prim = primary_of(db, cl, ms) if cl["topology"] == "replication" else None
    seed = ((cl["desired"].get("galera") or {}).get("seed_service_id")) if cl["topology"] == "galera" else None
    out = []
    order = sorted(ms, key=lambda m: (m["id"] != seed, m["id"]))
    for i, m in enumerate(order):
        if m["desired"].get("role") == "fenced" and not fenced:
            continue          # an isolated ex-primary must never receive traffic
        out.append({"service_id": m["id"], "host": m["host_name"], "address": m["address"], "port": m["port"],
                    "primary": bool(prim and m["id"] == prim["id"]),
                    # galera: max_writers picks by weight DESC → the seed (then the lowest id) is the preferred writer
                    "weight": 1000 - 100 * i if cl["topology"] == "galera" else 1000})
    return out


def _secret(ctx: JobContext, r: str, create: bool = False) -> str:
    if ctx.secrets.exists(r):
        v = ctx.secrets.get(r)
    elif create:
        v = generate_password(32)
        ctx.secrets.put(r, "proxysql_password", v)
    else:
        raise StepFailed(f"비밀 {r}이(가) 없습니다 — 배포 작업이 끝나지 않은 계층입니다")
    ctx.redact(v)
    return v


async def px(ctx: JobContext, inst: dict, statements, *, log: bool = True, timeout: float = 10.0):
    """Admin SQL on one ProxySQL (Controller → <host>:6032 as the remote admin user)."""
    sts = [statements] if isinstance(statements, (str, tuple)) else list(statements)
    pw = _secret(ctx, ref(inst["layer_id"], "admin"))
    if log:
        ctx.log("cmd", f"ProxySQL admin ({A.ADMIN_USER}@{inst['host_name']}:{inst['admin_port']}):\n"
                       + "\n".join(s[0] if isinstance(s, tuple) else s for s in sts))
    try:
        return await session(inst["address"], inst["admin_port"], A.ADMIN_USER, pw, sts, timeout=timeout)
    except PasswordKept:
        ctx.log("warn", f"{inst['host_name']}: 관리 접속의 인증서를 확인하지 못해, 비밀번호가 든 문장은 TCP 대신 SSH(호스트 키 고정)로 실행합니다")
        sql = "".join((s[0] % tuple(A.sq(v) for v in s[1]) if isinstance(s, tuple) else s) + ";\n" for s in sts)
        try:
            async with await ctx.engine.ssh.connect(host_row(ctx.db, inst["host_id"])) as c:
                r = await _local_admin(ctx, c, _secret(ctx, ref(inst["layer_id"], "admin_local")), sql, log=False)
        except SSHError as e:
            raise StepFailed(f"{inst['host_name']}: 비밀번호를 안전하게 보낼 길이 없습니다(인증서를 확인하지 못했고 SSH도 되지 않음: {e})", "SSH 연결을 고친 뒤 다시 실행하세요") from e
        if not r.ok:
            raise StepFailed(f"{inst['host_name']} ProxySQL 관리 SQL 실패(SSH): {ctx._clean(r.stderr.strip()[-400:])}")
        return []
    except SQLError as e:
        raise StepFailed(f"{inst['host_name']} ProxySQL 관리 SQL 실패: {ctx._clean(str(e))}")


async def _local_admin(ctx: JobContext, c, password: str, sql: str, log: bool = True):
    """Admin SQL on the server itself, as its local-only admin user. The password travels in a root-only option file, never on a command line,
    and no other option file is read: a password there would win."""
    tmp = f"/run/dboc-proxysql-{ctx.job_id}.cnf"
    await c.write_file(tmp, f"[client]\npassword={password}\n", mode="0600", secret=True)
    try:
        return await c.run(f"mariadb --defaults-file={tmp} --skip-ssl -h127.0.0.1 -P{A.ADMIN_PORT} -uadmin -N -B", sudo=True, input=sql, log=log)
    finally:
        await c.run(f"rm -f {tmp}", sudo=True, log=False)


async def try_px(ctx: JobContext, inst: dict, statements, timeout: float = 5.0):
    try:
        return await px(ctx, inst, statements, log=False, timeout=timeout), None
    except StepFailed as e:
        return None, str(e)


def rows_dicts(res) -> list[dict]:
    return [dict(zip(res.columns, r)) for r in res.rows]


async def runtime(ctx: JobContext, inst: dict) -> dict:
    """Live routing state of one instance (runtime tables are what ProxySQL actually uses)."""
    r = await px(ctx, inst, [
        "SELECT hostgroup_id, hostname, port, status, weight, max_replication_lag, comment FROM runtime_mysql_servers",
        "SELECT hostgroup, srv_host, srv_port, status, ConnUsed, ConnFree, ConnOK, ConnERR, Queries, Latency_us FROM stats_mysql_connection_pool",
    ], log=False)
    return A.runtime_view(rows_dicts(r[0]), rows_dicts(r[1]))


async def wait_writer(ctx: JobContext, inst: dict, want: str | None, seconds: int = 20, count: int | None = None,
                      stable: int = 1) -> tuple[bool, dict]:
    """Until the live writer set is [want] (replication) or has exactly `count` members (galera), seen `stable`
    times in a row (the monitor rearranges hostgroups over a few check intervals)."""
    view = {}
    deadline = time.monotonic() + seconds
    hits = 0
    while True:
        try:
            view = await runtime(ctx, inst)
        except StepFailed:
            view = {}
        ws = A.writers(view)
        ok = (ws == [want]) if want else (len(ws) == count if count else bool(ws))
        hits = hits + 1 if ok else 0
        if hits >= stable:
            return True, view
        if time.monotonic() > deadline:
            return False, view
        await asyncio.sleep(1)


def cluster_and_members(ctx: JobContext, cluster_id: int) -> tuple[dict, list[dict]]:
    cl = cluster_row(ctx.db, cluster_id)
    return cl, members(ctx.db, cluster_id)


# ---------------------------------------------------------------------------------------------------------
# backend accounts (on every database member; hashes only, never binlogged)
# ---------------------------------------------------------------------------------------------------------

async def ensure_probe_table(ctx: JobContext, cl: dict, ms: list[dict]) -> str:
    """DBOC's own probe table, created where writes go so every member receives it through replication."""
    src = primary_of(ctx.db, cl, ms)
    if not src:
        raise StepFailed("쓰기 원천(Primary 또는 응답하는 Galera 구성원)을 찾지 못했습니다")
    await admin(ctx, src, ["CREATE DATABASE IF NOT EXISTS dboc_meta", PROBE_DDL])
    if cl["topology"] == "replication":
        pos = (await admin(ctx, src, "SELECT @@gtid_binlog_pos", log=False))[0].rows[0][0]
        for m in ms:
            if m["id"] != src["id"] and m["desired"].get("role") != "fenced":
                if not await wait_gtid(ctx, m, pos, 30):
                    raise StepFailed(f"{m['host_name']}: 프로브 테이블 생성(GTID {pos})이 30초 안에 도달하지 않았습니다")
    return f"{PROBE_TABLE} ({src['host_name']}에서 생성, 복제로 전파)"


async def ensure_backend_accounts(ctx: JobContext, layer_id: int, cl: dict, ms: list[dict], proxy_ips: list[str]) -> str:
    mon_h = madapter.sql_quote(madapter.native_password_hash(_secret(ctx, ref(layer_id, "monitor"), create=True)))
    prb_h = madapter.sql_quote(madapter.native_password_hash(_secret(ctx, ref(layer_id, "probe"), create=True)))
    done = []
    for m in ms:
        if m["desired"].get("role") == "fenced":
            continue
        sts = ["SET SESSION sql_log_bin=0"]
        for ip in proxy_ips:
            ipq = madapter.sql_quote(madapter.validate_ident_host(ip))
            sts += [f"CREATE USER IF NOT EXISTS '{A.MONITOR_USER}'@{ipq} IDENTIFIED BY PASSWORD {mon_h}",
                    f"ALTER USER '{A.MONITOR_USER}'@{ipq} IDENTIFIED BY PASSWORD {mon_h}",
                    f"GRANT SLAVE MONITOR ON *.* TO '{A.MONITOR_USER}'@{ipq}",
                    f"CREATE USER IF NOT EXISTS '{A.PROBE_USER}'@{ipq} IDENTIFIED BY PASSWORD {prb_h}",
                    f"ALTER USER '{A.PROBE_USER}'@{ipq} IDENTIFIED BY PASSWORD {prb_h}",
                    f"GRANT SELECT, INSERT, UPDATE, DELETE ON dboc_meta.proxy_probe TO '{A.PROBE_USER}'@{ipq}"]
        await admin(ctx, m, sts)
        done.append(m["host_name"])
    return f"{A.MONITOR_USER}·{A.PROBE_USER}@{','.join(proxy_ips)} → {', '.join(done)} (sql_log_bin=0, native 해시)"


# ---------------------------------------------------------------------------------------------------------
# configuration of one instance (MEMORY → RUNTIME → DISK, then verified on all three layers)
# ---------------------------------------------------------------------------------------------------------

def _users_rows(ctx: JobContext, layer: dict) -> list[tuple[str, str, int]]:
    """(username, native hash, default hostgroup) for every user ProxySQL must know."""
    out = [(A.PROBE_USER, madapter.native_password_hash(_secret(ctx, ref(layer["id"], "probe"))), A.HG["writer"])]
    for u in (layer["desired"].get("users") or []):
        if u.get("removing"):
            continue
        h = ctx.secrets.get(ref(layer["id"], f"user:{u['name']}"))
        ctx.redact(h)
        out.append((u["name"], h, A.HG["writer"]))
    return out


async def apply_config(ctx: JobContext, layer: dict, inst: dict, cl: dict, ms: list[dict], peers: list[dict]) -> dict:
    policy = {**A.DEFAULT_POLICY, **(layer["desired"].get("policy") or {})}
    want = wanted_status(ctx.db, cl["id"], layer)
    bks = [{**b, "status": want.get((b["address"], b["port"]))} for b in backends(ctx.db, cl, ms, fenced=True)]
    mon_pw = _secret(ctx, ref(layer["id"], "monitor"))
    cl_pw = _secret(ctx, ref(layer["id"], "cluster"))
    var = [("UPDATE global_variables SET variable_value=%s WHERE variable_name=%s", (v, k))
           for k, v in A.variable_statements(monitor_user=A.MONITOR_USER, topology=cl["topology"], policy=policy)]
    var.append(("UPDATE global_variables SET variable_value=%s WHERE variable_name='mysql-monitor_password'", (mon_pw,)))
    await px(ctx, inst, var + ["LOAD MYSQL VARIABLES TO RUNTIME", "SAVE MYSQL VARIABLES TO DISK"])
    adm = [("UPDATE global_variables SET variable_value=%s WHERE variable_name=%s", (v, k)) for k, v in (
        ("admin-cluster_username", A.CLUSTER_USER),
        ("admin-cluster_check_interval_ms", "1000"),
        ("admin-cluster_mysql_servers_save_to_disk", "true"),
        ("admin-cluster_mysql_query_rules_save_to_disk", "true"),
        ("admin-cluster_mysql_users_save_to_disk", "true"),
        ("admin-cluster_proxysql_servers_save_to_disk", "true"),
        ("admin-cluster_mysql_variables_save_to_disk", "true"))]
    adm.append(("UPDATE global_variables SET variable_value=%s WHERE variable_name='admin-cluster_password'", (cl_pw,)))
    await px(ctx, inst, adm + ["LOAD ADMIN VARIABLES TO RUNTIME", "SAVE ADMIN VARIABLES TO DISK"])
    await px(ctx, inst, A.config_statements(topology=cl["topology"], backends=bks, policy=policy)
             + ["LOAD MYSQL SERVERS TO RUNTIME", "SAVE MYSQL SERVERS TO DISK",
                "LOAD MYSQL QUERY RULES TO RUNTIME", "SAVE MYSQL QUERY RULES TO DISK"])
    users = _users_rows(ctx, layer)
    ust = ["DELETE FROM mysql_users WHERE comment='dboc'"]          # one that was removed while this ProxySQL was off, too
    for name, h, hg in users:
        ust += [("DELETE FROM mysql_users WHERE username=%s", (name,)),
                ("INSERT INTO mysql_users(username, password, default_hostgroup, transaction_persistent, active, comment) "
                 "VALUES (%s, %s, %s, 1, 1, 'dboc')", (name, h, hg))]
    await px(ctx, inst, ust + ["LOAD MYSQL USERS TO RUNTIME", "SAVE MYSQL USERS TO DISK"])
    pst = ["DELETE FROM proxysql_servers"] + [
        ("INSERT INTO proxysql_servers(hostname, port, weight, comment) VALUES (%s, %s, 0, %s)", (p["address"], p["admin_port"], f"dboc:{p['host_name']}"))
        for p in peers]
    await px(ctx, inst, pst + ["LOAD PROXYSQL SERVERS TO RUNTIME", "SAVE PROXYSQL SERVERS TO DISK"])
    return {"backends": len(bks), "users": len(users), "peers": len(peers), "topology": cl["topology"]}


LAYERS_CHECK = [
    ("mysql_servers", "SELECT COUNT(*) FROM mysql_servers WHERE hostgroup_id IN (10,20,30,40)",
     "SELECT COUNT(*) FROM disk.mysql_servers WHERE hostgroup_id IN (10,20,30,40)", None),
    ("mysql_query_rules", "SELECT COUNT(*) FROM mysql_query_rules WHERE rule_id BETWEEN 100 AND 299",
     "SELECT COUNT(*) FROM disk.mysql_query_rules WHERE rule_id BETWEEN 100 AND 299",
     "SELECT COUNT(*) FROM runtime_mysql_query_rules WHERE rule_id BETWEEN 100 AND 299"),
    ("mysql_users", "SELECT COUNT(*) FROM mysql_users", "SELECT COUNT(*) FROM disk.mysql_users", None),
    ("proxysql_servers", "SELECT COUNT(*) FROM proxysql_servers", "SELECT COUNT(*) FROM disk.proxysql_servers",
     "SELECT COUNT(*) FROM runtime_proxysql_servers"),
]


async def verify_layers(ctx: JobContext, inst: dict) -> dict:
    """MEMORY = DISK (and = RUNTIME where the runtime table mirrors the config 1:1). mysql_servers at runtime is
    rearranged by the monitor (read_only / wsrep), so it is compared by backend set instead."""
    out, bad = {}, []
    for name, mem, disk, rt in LAYERS_CHECK:
        sts = [mem, disk] + ([rt] if rt else [])
        r = await px(ctx, inst, sts, log=False)
        vals = [int(x.rows[0][0]) for x in r]
        out[name] = vals
        if len(set(vals)) != 1:
            bad.append(f"{name} MEMORY/DISK{'/RUNTIME' if rt else ''} = {vals}")
    # a fenced server (OFFLINE_HARD) is not part of the traffic set, whether or not this version still lists it at runtime
    r = await px(ctx, inst, ["SELECT DISTINCT hostname FROM mysql_servers WHERE hostgroup_id IN (10,20,30,40) AND status<>'OFFLINE_HARD' ORDER BY 1",
                             "SELECT DISTINCT hostname FROM runtime_mysql_servers WHERE hostgroup_id IN (10,20,30,40) AND status<>'OFFLINE_HARD' ORDER BY 1",
                             "SELECT COUNT(*) FROM runtime_mysql_users WHERE username=%s" % A.sq(A.PROBE_USER)], log=False)
    mem_hosts, rt_hosts = [x[0] for x in r[0].rows], [x[0] for x in r[1].rows]
    if mem_hosts != rt_hosts:
        bad.append(f"백엔드 집합 MEMORY {mem_hosts} ≠ RUNTIME {rt_hosts}")
    if int(r[2].rows[0][0]) < 1:
        bad.append("프로브 사용자가 RUNTIME에 없음")
    if bad:
        raise StepFailed(f"{inst['host_name']}: 3계층 불일치 — " + "; ".join(bad))
    return out


async def monitor_health(ctx: JobContext, inst: dict) -> dict:
    """Latest monitor results per backend: can ProxySQL itself reach and authenticate to each database?"""
    # SQLite: a bare column next to MAX() comes from the row holding the maximum → the latest result per backend
    r = await px(ctx, inst, [
        "SELECT hostname, port, ping_error, MAX(time_start_us) FROM monitor.mysql_server_ping_log GROUP BY hostname, port",
        "SELECT hostname, port, connect_error, MAX(time_start_us) FROM monitor.mysql_server_connect_log GROUP BY hostname, port",
    ], log=False)
    return {"ping": {x[0]: x[2] for x in r[0].rows}, "connect": {x[0]: x[2] for x in r[1].rows}}


async def cluster_checksums(ctx: JobContext, inst: dict) -> list[dict]:
    r = await px(ctx, inst, "SELECT hostname, name, version, epoch, checksum, diff_check FROM stats_proxysql_servers_checksums "
                            "WHERE name IN ('mysql_query_rules','mysql_servers_v2','mysql_users','proxysql_servers')", log=False)
    return rows_dicts(r[0])


# ---------------------------------------------------------------------------------------------------------
# probing through the proxy (DBOC acts as an application client with its own probe user)
# ---------------------------------------------------------------------------------------------------------

def _conn(host: str, port: int, user: str, pw: str, timeout: float = 3.0):
    c = sqlwire.dial(host=host, port=port, user=user, password=pw, connect_timeout=timeout, read_timeout=timeout * 4, autocommit=True, charset="utf8mb4")
    c.own = True
    return c


def _probe(host: str, port: int, pw: str, via: str, reads: int = 12, raw_n: int = 10) -> dict:
    """Blocking. Every statement records which backend executed it (the INSERT stores it in the row)."""
    token = uuid.uuid4().hex
    t0 = time.monotonic()
    c = _conn(host, port, A.PROBE_USER, pw)
    samples, raw = [], []
    try:
        with c.cursor() as cur:
            def who(sql, args=None):
                cur.execute(sql, args)
                return cur.fetchone()[0]
            for i in range(3):
                cur.execute(f"INSERT INTO {PROBE_TABLE}(token, kind, seq, backend, via) VALUES (%s, 'write', %s, {WHO}, %s)", (token, i, via))
            for i in range(reads):
                samples.append({"kind": "read", "backend": who(f"SELECT {WHO}")})
            cur.execute("BEGIN")
            samples.append({"kind": "tx", "backend": who(f"SELECT {WHO}")})
            cur.execute(f"INSERT INTO {PROBE_TABLE}(token, kind, seq, backend, via) VALUES (%s, 'tx', 0, {WHO}, %s)", (token, via))
            samples.append({"kind": "tx", "backend": who(f"SELECT {WHO}")})
            cur.execute("COMMIT")
            samples.append({"kind": "lock", "backend": who(f"SELECT {WHO} FROM {PROBE_TABLE} WHERE token=%s LIMIT 1 FOR UPDATE", (token,))})
            samples.append({"kind": "hint", "backend": who(f"SELECT /* {A.WRITER_HINT} */ {WHO}")})
            for i in range(raw_n):
                t = f"{token}-raw{i}"
                cur.execute(f"INSERT INTO {PROBE_TABLE}(token, kind, seq, backend, via) VALUES (%s, 'raw', %s, {WHO}, %s)", (t, i, via))
                cur.execute(f"SELECT COUNT(*), {WHO} FROM {PROBE_TABLE} WHERE token=%s", (t,))
                n, b = cur.fetchone()
                cur.execute(f"SELECT /* {A.WRITER_HINT} */ COUNT(*) FROM {PROBE_TABLE} WHERE token=%s", (t,))
                raw.append({"visible": int(n) > 0, "backend": b, "hint_visible": int(cur.fetchone()[0]) > 0})
            cur.execute(f"SELECT /* {A.WRITER_HINT} */ backend FROM {PROBE_TABLE} WHERE token=%s AND kind IN ('write','tx')", (token,))
            for (b,) in cur.fetchall():
                samples.append({"kind": "write", "backend": b})
            cur.execute(f"DELETE FROM {PROBE_TABLE} WHERE created < NOW(6) - INTERVAL 1 DAY")
    finally:
        c.close()
    return {"token": token, "samples": samples, "raw": raw, "seconds": round(time.monotonic() - t0, 3)}


def connect_any(endpoints: list[tuple[str, int, str]], pw: str, timeout: float = 2.0):
    """What an application with a list of proxy addresses does: try each in order, keep the first that answers."""
    errors = []
    for host, port, name in endpoints:
        t0 = time.monotonic()
        try:
            return _conn(host, port, A.PROBE_USER, pw, timeout), name, round(time.monotonic() - t0, 3), errors
        except pymysql.err.MySQLError as e:
            errors.append(f"{name}: {e.args[1] if len(e.args) > 1 else e}")
    return None, None, None, errors


async def probe_instance(ctx: JobContext, layer: dict, inst: dict, read_split: bool) -> dict:
    pw = _secret(ctx, ref(layer["id"], "probe"))
    try:
        view = await runtime(ctx, inst)
    except StepFailed as e:
        return {"instance": inst["host_name"], "ok": False, "error": str(e)}
    names = {h["address"]: h["name"] for h in ctx.db.all("SELECT name, address FROM hosts")}
    ws, rs = [names.get(x, x) for x in A.writers(view)], [names.get(x, x) for x in A.readers(view)]
    try:
        res = await asyncio.to_thread(_probe, inst["address"], inst["port"], pw, inst["host_name"])
    except pymysql.err.MySQLError as e:
        return {"instance": inst["host_name"], "ok": False, "error": f"{e.args[0] if e.args else ''} {e.args[1] if len(e.args) > 1 else e}",
                "writer": ws, "readers": rs}
    v = A.route_verdict(res["samples"], writer=ws[0] if len(ws) == 1 else None, readers_=rs, read_split=read_split)
    raw = res["raw"]
    out = {"instance": inst["host_name"], "ok": v["ok"], "problems": v["problems"], "distribution": v["distribution"],
           "writer": ws, "readers": rs, "seconds": res["seconds"],
           "raw": {"n": len(raw), "stale": sum(1 for x in raw if not x["visible"]), "hint_stale": sum(1 for x in raw if not x["hint_visible"]),
                   "stale_backends": sorted({x["backend"] for x in raw if not x["visible"]})}}
    if out["raw"]["hint_stale"]:
        out["ok"] = False
        out["problems"].append(f"/* {A.WRITER_HINT} */ 읽기에서도 직전 쓰기가 안 보임 {out['raw']['hint_stale']}회")
    return out


# ---------------------------------------------------------------------------------------------------------
# proxy-deploy
# ---------------------------------------------------------------------------------------------------------

async def _precheck(ctx: JobContext, h: dict) -> dict:
    async with await ctx.engine.ssh.connect(h, log=ctx.log) as c:
        r = await c.run(PRECHECK, sudo=True, log=False)
    kv = {}
    for line in r.stdout.splitlines():
        if "=" in line:
            k, v = line.split("=", 1)
            kv[k.strip()] = v.strip()
    return kv


async def _deploy_plan(ctx: JobContext) -> dict:
    p = ctx.params
    cl = cluster_row(ctx.db, p["cluster_id"])
    if cl["topology"] not in ("replication", "galera"):
        raise PlanBlocked(f"ProxySQL 계층은 복제 또는 Galera 클러스터 앞에만 구성합니다 (현재 {cl['topology']}).")
    if cl.get("mode") != "managed":
        raise PlanBlocked("관찰 전용 클러스터에는 구성할 수 없습니다.")
    name = (p.get("name") or f"{cl['name']}-proxy").strip()
    if not re.match(r"^[A-Za-z][A-Za-z0-9_-]{2,40}$", name):
        raise PlanBlocked("계층 이름은 영문으로 시작하고 영문·숫자·-·_ 3~41자입니다.")
    if ctx.db.one("SELECT id FROM proxy_layers WHERE cluster_id=? AND name<>?", (cl["id"], name)):
        raise PlanBlocked("이 클러스터에는 이미 다른 접속 계층이 있습니다 (클러스터당 1개).")
    existing = ctx.db.one("SELECT * FROM proxy_layers WHERE name=?", (name,))
    if existing and (jloads(existing["desired_json"], {}) or {}).get("status") == "active":
        raise PlanBlocked("이미 구축된 계층입니다 — 설정 변경은 '재구성'을 사용하세요.")
    host_ids = [int(x) for x in (p.get("host_ids") or [])]
    if not 1 <= len(host_ids) <= 2 or len(set(host_ids)) != len(host_ids):
        raise PlanBlocked("ProxySQL 서버를 1대 또는 2대 고르세요 (2대면 한 대 장애 시 앱이 다른 주소로 재연결할 수 있습니다).")
    ms = members(ctx.db, cl["id"])
    if len(ms) < 2:
        raise PlanBlocked("구성원이 2대 이상인 클러스터에서만 의미가 있습니다.")
    for m in ms:
        if not m.get("admin_secret_ref"):
            raise PlanBlocked(f"{m['host_name']}: 관리 계정이 없는 서비스입니다.")
    hosts, checks, reasons = [], [], []
    for hid in host_ids:
        h = host_row(ctx.db, hid)
        if not h or not h.get("hostkey_fingerprint"):
            raise PlanBlocked(f"호스트 #{hid}: 등록·호스트 키 신뢰가 필요합니다.")
        hosts.append(h)
        kv = await _precheck(ctx, h)
        marker = jloads(kv.get("marker") or "null", None) if (kv.get("marker") or "").startswith("{") else None
        own = marker and marker.get("layer") == name
        if kv.get("codename") != "jammy":
            reasons.append(f"{h['name']}: Ubuntu 22.04(jammy)만 실노드 검증 대상입니다 ({kv.get('codename')}).")
        if (kv.get("pkg", "").startswith("ii") or kv.get("datadb") == "yes") and not own:
            reasons.append(f"{h['name']}: DBOC 마커 없는 ProxySQL이 이미 있습니다 — 기존 설정 보호를 위해 중단합니다.")
        if marker and not own:
            reasons.append(f"{h['name']}: 다른 접속 계층({marker.get('layer')})의 ProxySQL입니다.")
        busy = [port for port in ("6032", "6033") if kv.get(f"port{port}", "0") != "0"]
        if busy and not own:
            reasons.append(f"{h['name']}: 포트 {', '.join(busy)}를 이미 다른 프로세스가 사용합니다.")
        if int(kv.get("mem_avail_kb") or 0) < 300 * 1024:
            reasons.append(f"{h['name']}: 사용 가능 메모리 {int(kv.get('mem_avail_kb') or 0) // 1024} MiB < 300 MiB")
        if int(kv.get("disk_avail_kb") or 0) < 1024 * 1024:
            reasons.append(f"{h['name']}: /var/lib 여유 1 GiB 미만")
        if kv.get("repo_http") != "200":
            reasons.append(f"{h['name']}: ProxySQL 저장소에 접근할 수 없습니다 (HTTP {kv.get('repo_http')}).")
        if kv.get("client") == "none":
            reasons.append(f"{h['name']}: mariadb 클라이언트가 없습니다 (로컬 관리 세션에 필요).")
        colocated = any(m["host_id"] == hid for m in ms)
        checks.append({"host": h["name"], "address": h["address"], "codename": kv.get("codename"), "existing": kv.get("pkg") or "없음",
                       "mem_avail_mib": int(kv.get("mem_avail_kb") or 0) // 1024, "ufw": kv.get("ufw"),
                       "colocated_with_db": colocated, "ports_in_use": busy})
    if reasons:
        raise PlanBlocked("ProxySQL 구축 사전 점검 실패", reasons)
    ctx.host = hosts[0]
    p.update(name=name, cluster_name=cl["name"], codename="jammy", hosts=[h["name"] for h in hosts])
    policy = {**A.DEFAULT_POLICY, **{k: v for k, v in (p.get("policy") or {}).items() if k in A.DEFAULT_POLICY}}
    p["policy"] = policy
    bks = backends(ctx.db, cl, ms)
    notes = [
        "ProxySQL은 앱 접속을 나누는 계층입니다. 복제·승격·Galera 복구를 대신하지 않습니다 — 역할이 바뀌면 ProxySQL이 read_only/wsrep 상태를 보고 따라갑니다.",
        "기존 애플리케이션 접속(3306 직접)은 바뀌지 않습니다. 앱이 ProxySQL 주소(6033)로 바꿔야 이 계층을 씁니다.",
        "관리 인터페이스 6032는 LAN에 열립니다(Controller·다른 ProxySQL 접속용). 기본 admin 사용자는 로컬 전용이고 원격 사용자는 무작위 비밀번호입니다. "
        "방화벽 제한은 DBOC가 바꾸지 않습니다(SSH 단절 위험 변경은 승인 사항) — 운영에서는 Controller·Proxy 주소로만 제한하세요.",
    ]
    if any(c["colocated_with_db"] for c in checks):
        notes.append("ProxySQL이 DB와 같은 서버에서 실행됩니다: 그 서버가 죽으면 DB 노드와 ProxySQL을 함께 잃습니다(상관 장애). "
                     "2대에 나눠 두면 앱은 다른 Proxy 주소로 재연결할 수 있습니다. VIP(Keepalived)는 이번 구성에 없습니다.")
    if len(hosts) == 1:
        notes.append("ProxySQL 1대는 단일 장애점입니다.")
    if cl["topology"] == "galera":
        notes.append(f"Galera: 쓰기는 한 노드(max_writers={policy['max_writers']})로 모아 인증 충돌(1213)을 줄입니다. 그 노드가 빠지면 ProxySQL이 다음 가중치 노드를 writer로 올립니다.")
    else:
        notes.append(f"복제: writer는 read_only=0인 노드 하나입니다. Replica는 Seconds_Behind_Master > {policy['max_lag_s']}초면 읽기에서 제외됩니다. "
                     "Primary 장애 시 ProxySQL은 승격하지 않습니다 — DBOC Failover가 새 Primary의 read_only를 끄면 따라갑니다.")
    return {
        "summary": f"{cl['name']} 앞에 ProxySQL {A.SERIES} {len(hosts)}대 ({', '.join(h['name'] for h in hosts)}) — 계층 '{name}'",
        "checks": checks,
        "hostgroups": {"writer": A.HG["writer"], "reader": A.HG["reader"]} | ({"backup_writer": A.HG["backup_writer"], "offline": A.HG["offline"]} if cl["topology"] == "galera" else {}),
        "backends": [{"host": b["host"], "address": f"{b['address']}:{b['port']}", "model_primary": b["primary"], "weight": b["weight"]} for b in bks],
        "policy": policy,
        "changes": [
            {"kind": "db-accounts", "detail": f"모든 DB 노드: {A.MONITOR_USER}(SLAVE MONITOR), {A.PROBE_USER}({PROBE_TABLE} 전용) @Proxy 주소 — sql_log_bin=0, native 해시"},
            {"kind": "db-table", "detail": f"{PROBE_TABLE} (DBOC 메타 스키마, 쓰기 원천에서 생성 후 복제)"},
            {"kind": "file", "detail": f"Proxy 서버: {A.REMOTE_KEYRING}(서명 키 {A.SIGNING_KEY_FPR}), {A.REMOTE_SOURCES}, {A.CNF}(비밀 없음), {A.MARKER}"},
            {"kind": "package", "detail": f"proxysql {A.SERIES} 최신 (공식 저장소)"},
            {"kind": "proxysql", "detail": "관리 자격 증명 교체(로컬 세션) → 변수·백엔드·hostgroup·쿼리 규칙·사용자·Cluster 피어 → RUNTIME 적용·DISK 저장"},
        ],
        "data_impact": "기존 데이터 변경 없음 (DBOC 프로브 테이블·계정 추가만)",
        "downtime": "없음 — DB 서비스 재시작 없음",
        "notes": notes,
    }


def _deploy_steps(ctx: JobContext) -> list[Step]:
    p = ctx.params

    def insts() -> list[dict]:
        return instances(ctx.db, ctx.data["layer_id"])

    async def model(ctx: JobContext):
        cl = cluster_row(ctx.db, p["cluster_id"])
        hosts = [ctx.db.one("SELECT * FROM hosts WHERE name=?", (n,)) for n in p["hosts"]]
        with ctx.db.transaction() as db:
            l = db.one("SELECT * FROM proxy_layers WHERE name=?", (p["name"],))
            desired = {"status": "deploying", "topology": cl["topology"], "policy": p["policy"], "series": A.SERIES,
                       "users": (jloads(l["desired_json"], {}) or {}).get("users", []) if l else [], "job": ctx.job_id,
                       "hostgroups": A.HG}
            if l:
                lid = l["id"]
                db.execute("UPDATE proxy_layers SET desired_json=? WHERE id=?", (jdumps(desired), lid))
            else:
                lid = db.insert("INSERT INTO proxy_layers(name, cluster_id, kind, desired_json, created_at) VALUES (?,?,?,?,?)",
                                (p["name"], cl["id"], "proxysql", jdumps(desired), time.time()))
            for h in hosts:
                if not db.one("SELECT id FROM proxy_instances WHERE layer_id=? AND host_id=?", (lid, h["id"])):
                    db.insert("INSERT INTO proxy_instances(layer_id, host_id, port, admin_port, desired_json, created_at) VALUES (?,?,?,?,?,?)",
                              (lid, h["id"], A.APP_PORT, A.ADMIN_PORT, jdumps({"status": "deploying"}), time.time()))
        ctx.data["layer_id"] = lid
        ctx.result["layer_id"] = lid
        for w in ("admin_local", "admin", "cluster", "monitor", "probe"):
            _secret(ctx, ref(lid, w), create=True)
            if not A.admin_password_ok(ctx.secrets.get(ref(lid, w))):
                raise StepFailed("생성된 비밀번호 형식 오류")
        return f"접속 계층 #{lid} '{p['name']}', 인스턴스 {len(hosts)}대 (Desired 기록, 비밀은 암호화 저장소)"

    async def accounts(ctx: JobContext):
        cl, ms = cluster_and_members(ctx, p["cluster_id"])
        t = await ensure_probe_table(ctx, cl, ms)
        a = await ensure_backend_accounts(ctx, ctx.data["layer_id"], cl, ms, [i["address"] for i in insts()])
        return f"{t}; {a}"

    async def ownership(ctx: JobContext):
        out = []
        for i in insts():
            async with await ctx.engine.ssh.connect(host_row(ctx.db, i["host_id"]), log=ctx.log) as c:
                r = await c.run(f"cat {A.MARKER} 2>/dev/null || true", sudo=True, log=False)
                m = jloads(r.stdout.strip() or "null", None) if r.stdout.strip().startswith("{") else None
                if m and m.get("layer") != p["name"]:
                    raise StepFailed(f"{i['host_name']}: 다른 계층({m.get('layer')})의 ProxySQL입니다")
                if not m:
                    r = await c.run("dpkg-query -W -f='${db:Status-Abbrev}' proxysql 2>/dev/null; test -s /var/lib/proxysql/proxysql.db && echo db", log=False)
                    if r.stdout.startswith("ii") or "db" in r.stdout:
                        raise StepFailed(f"{i['host_name']}: 마커 없는 기존 ProxySQL — 보호를 위해 중단")
                    await c.run("mkdir -p /etc/dboc && chmod 755 /etc/dboc", sudo=True)
                    await c.write_file(A.MARKER, jdumps({"layer": p["name"], "layer_id": ctx.data["layer_id"], "cluster": p["cluster_name"],
                                                         "job_id": ctx.job_id, "created_at": time.time()}) + "\n", mode="0644")
                    out.append(f"{i['host_name']}: 마커 기록")
                else:
                    out.append(f"{i['host_name']}: 이 계층의 마커 — 재시도 모드")
        return "; ".join(out)

    async def install(ctx: JobContext):
        out = []
        key = A.keyring_bytes()
        want = A.keyring_sha256()
        for i in insts():
            async with await ctx.engine.ssh.connect(host_row(ctx.db, i["host_id"]), log=ctx.log) as c:
                r = await c.run("dpkg-query -W -f='${db:Status-Abbrev}${Version}' proxysql 2>/dev/null; true", log=False)
                if r.stdout.startswith("ii"):
                    out.append(f"{i['host_name']}: 이미 설치됨 {r.stdout[3:].strip()}")
                    continue
                for _ in range(40):
                    r = await c.run("fuser /var/lib/dpkg/lock-frontend /var/lib/dpkg/lock /var/lib/apt/lists/lock >/dev/null 2>&1 && echo busy || echo free",
                                    sudo=True, log=False)
                    if "free" in r.stdout:
                        break
                    ctx.log("info", f"{i['host_name']}: 다른 패키지 작업 진행 중 — 15초 후 재확인")
                    await asyncio.sleep(15)
                else:
                    raise StepFailed(f"{i['host_name']}: apt/dpkg 잠금이 풀리지 않았습니다")
                await c.run("install -d -m 0755 /etc/apt/keyrings", sudo=True)
                r = await c.run(f"sha256sum {A.REMOTE_KEYRING} 2>/dev/null | cut -d' ' -f1", log=False)
                if r.stdout.strip() != want:
                    await c.write_file(A.REMOTE_KEYRING, key, mode="0644")
                await c.write_file(A.REMOTE_SOURCES, A.render_sources(p["codename"]), mode="0644")
                # our cnf first: dpkg keeps it (--force-confold), so the very first start already listens on 127.0.0.1 only
                await c.write_file(A.CNF, A.render_cnf(), mode="0640")
                r = await c.run("apt-get update -o DPkg::Lock::Timeout=600", sudo=True, timeout=900)
                if not r.ok or "NO_PUBKEY" in r.stderr or "is not signed" in r.stderr:
                    raise StepFailed(f"{i['host_name']}: 저장소 갱신/서명 검증 실패", (r.stderr or r.stdout)[-800:])
                r = await c.run("apt-cache policy proxysql", log=False)
                cand = next((l.split(":", 1)[1].strip() for l in r.stdout.splitlines() if "Candidate:" in l), "")
                if not cand.startswith("3.0."):
                    raise StepFailed(f"{i['host_name']}: 설치 후보가 3.0.x가 아닙니다 ({cand})")
                r = await c.run("env DEBIAN_FRONTEND=noninteractive apt-get install -y -o DPkg::Lock::Timeout=600 "
                                "-o Dpkg::Options::=--force-confdef -o Dpkg::Options::=--force-confold proxysql", sudo=True, timeout=1200)
                if not r.ok:
                    raise StepFailed(f"{i['host_name']}: proxysql 설치 실패", (r.stderr or r.stdout)[-1200:])
                r = await c.run(f"dpkg-query -W -f='${{Version}}' proxysql; echo; stat -c '%U:%G %a' {A.CNF}; grep -c 'Managed by HackNyang DBOC' {A.CNF}", sudo=True)
                if r.stdout.strip().splitlines()[-1] != "1":
                    raise StepFailed(f"{i['host_name']}: 설치 후 {A.CNF}가 DBOC 파일이 아닙니다 (패키지가 덮어씀)", r.stdout)
                out.append(f"{i['host_name']}: proxysql {r.stdout.splitlines()[0]} 설치 (cnf {r.stdout.splitlines()[1]})")
        return "; ".join(out)

    async def start(ctx: JobContext):
        out = []
        for i in insts():
            async with await ctx.engine.ssh.connect(host_row(ctx.db, i["host_id"]), log=ctx.log) as c:
                await c.run(f"systemctl enable {A.SERVICE} && systemctl start {A.SERVICE}", sudo=True, timeout=120)
                for _ in range(30):
                    r = await c.run(f"systemctl is-active {A.SERVICE}; ss -Htln 'sport = :{A.ADMIN_PORT}' | head -1", log=False)
                    if r.stdout.startswith("active") and f":{A.ADMIN_PORT}" in r.stdout:
                        break
                    await asyncio.sleep(1)
                else:
                    j = await c.run(f"journalctl -u {A.SERVICE} -n 40 --no-pager; tail -n 40 {A.DATADIR}/proxysql.log", sudo=True)
                    raise StepFailed(f"{i['host_name']}: ProxySQL이 기동하지 않았습니다", j.stdout[-1500:])
                r = await c.run("ss -Htlnp | grep -E ':(6032|6033|6070|6080|6090|6132|6133) ' | awk '{print $4}' | sort -u | tr '\\n' ' '",
                                sudo=True, log=False)
                out.append(f"{i['host_name']}: active, LISTEN {r.stdout.strip()}")
        return "; ".join(out)

    async def credentials(ctx: JobContext):
        out = []
        lid = ctx.data["layer_id"]
        loc, adm, clu = (_secret(ctx, ref(lid, w)) for w in ("admin_local", "admin", "cluster"))
        for i in insts():
            ok, _ = await try_px(ctx, i, "SELECT 1")
            if ok:
                out.append(f"{i['host_name']}: 원격 관리 접속 이미 가능 (변경 없음)")
                continue
            sql = "".join(f"UPDATE global_variables SET variable_value={A.sq(v)} WHERE variable_name={A.sq(k)};\n" for k, v in (
                ("admin-admin_credentials", A.admin_credentials(loc, adm, clu)),
                ("admin-cluster_username", A.CLUSTER_USER),
                ("admin-cluster_password", clu),
                ("admin-mysql_ifaces", f"0.0.0.0:{A.ADMIN_PORT}"))) + "LOAD ADMIN VARIABLES TO RUNTIME;\nSAVE ADMIN VARIABLES TO DISK;\n"
            async with await ctx.engine.ssh.connect(host_row(ctx.db, i["host_id"]), log=ctx.log) as c:
                client = f"mariadb --no-defaults --skip-ssl -h127.0.0.1 -P{A.ADMIN_PORT} -uadmin -N -B"
                # 1) the bootstrap value from DBOC's own cnf (valid only until DBOC replaces it; that user is local-only)
                r = await c.run(f"env MYSQL_PWD=admin {client}", input=sql, log=True)
                if not r.ok:
                    # 2) DBOC's own local password (a previous run changed it)
                    r = await _local_admin(ctx, c, loc, sql)
                    if not r.ok:
                        raise StepFailed(f"{i['host_name']}: 로컬 관리 세션 실패 — 기본값도 DBOC 비밀번호도 맞지 않습니다 (알 수 없는 상태, 변경하지 않음)",
                                         ctx._clean(r.stderr[-400:]))
            for _ in range(15):
                ok, err = await try_px(ctx, i, "SELECT 1")
                if ok:
                    break
                await asyncio.sleep(1)
            else:
                raise StepFailed(f"{i['host_name']}: 자격 증명 교체 후 Controller에서 관리 접속 실패", err)
            r = await px(ctx, i, "SELECT variable_value FROM runtime_global_variables WHERE variable_name='admin-mysql_ifaces'", log=False)
            out.append(f"{i['host_name']}: admin:admin 폐기, 원격 관리 사용자 {A.ADMIN_USER}·Cluster 사용자 {A.CLUSTER_USER}, 관리 인터페이스 {r[0].rows[0][0]}")
        return "; ".join(out)

    async def configure(ctx: JobContext):
        layer = layer_row(ctx.db, ctx.data["layer_id"])
        cl, ms = cluster_and_members(ctx, p["cluster_id"])
        ins = insts()
        out = []
        for i in ins:
            r = await apply_config(ctx, layer, i, cl, ms, ins)
            out.append(f"{i['host_name']}: 백엔드 {r['backends']}·사용자 {r['users']}·피어 {r['peers']} ({r['topology']})")
        return "; ".join(out)

    async def verify(ctx: JobContext):
        return await verify_layer(ctx, ctx.data["layer_id"], p["cluster_id"])

    async def finalize(ctx: JobContext):
        lid = ctx.data["layer_id"]
        for i in insts():
            r = await px(ctx, i, "SELECT variable_value FROM runtime_global_variables WHERE variable_name='admin-version'", log=False)
            ver = r[0].rows[0][0] if r[0].rows else None
            ctx.db.execute("UPDATE proxy_instances SET version=?, desired_json=? WHERE id=?", (ver, jdumps({"status": "active"}), i["id"]))
        l = layer_row(ctx.db, lid)
        d = l["desired"] | {"status": "active", "deployed_at": time.time()}
        ctx.db.execute("UPDATE proxy_layers SET desired_json=? WHERE id=?", (jdumps(d), lid))
        _event(ctx.db, "proxysql", "good", f"proxy:{lid}", f"접속 계층 '{l['name']}' 구축 완료", f"작업 #{ctx.job_id}")
        return "계층 상태 active"

    return [
        Step("model", "토폴로지 모델 등록 (접속 계층·인스턴스, 비밀 생성)", model),
        Step("accounts", "DB 노드 계정·프로브 테이블 (모니터·프로브, native 해시)", accounts),
        Step("ownership", "Proxy 서버 소유권 확인·마커 기록 (기존 ProxySQL 보호)", ownership),
        Step("install", "ProxySQL 공식 저장소(서명 키 고정)·설정 파일·패키지 설치", install),
        Step("start", "ProxySQL 서비스 기동 (관리 인터페이스 127.0.0.1)", start),
        Step("credentials", "관리 자격 증명 교체 (로컬 세션) → 원격 관리 활성화", credentials),
        Step("configure", "백엔드·hostgroup·쿼리 규칙·사용자·Cluster 피어 → RUNTIME·DISK", configure),
        Step("verify", "검증 (3계층 일치·모니터·Cluster 체크섬·라우팅 프로브)", verify, verify=True),
        Step("finalize", "운영 상태 전환", finalize, verify=True),
    ]


async def verify_layer(ctx: JobContext, layer_id: int, cluster_id: int) -> str:
    layer = layer_row(ctx.db, layer_id)
    cl, ms = cluster_and_members(ctx, cluster_id)
    policy = {**A.DEFAULT_POLICY, **(layer["desired"].get("policy") or {})}
    want = None
    if cl["topology"] == "replication":
        prim = primary_of(ctx.db, cl, ms)
        want = prim["address"] if prim else None
    ins = instances(ctx.db, layer_id)
    out, problems = [], []
    for i in ins:
        lay = await verify_layers(ctx, i)
        count = int(policy["max_writers"]) if cl["topology"] == "galera" else None
        ok, view = await wait_writer(ctx, i, want, 40, count=count, stable=3)
        if not ok:
            problems.append(f"{i['host_name']}: writer {A.writers(view)} (기대 {want or f'{count}대'})")
        mon = await monitor_health(ctx, i)
        errs = {h: e for h, e in {**mon["connect"], **mon["ping"]}.items() if e}
        if errs:
            problems.append(f"{i['host_name']}: 모니터 오류 {errs}")
        pr = await probe_instance(ctx, layer, i, policy["read_split"])
        ctx.result.setdefault("probes", {})[i["host_name"]] = pr
        if not pr.get("ok"):
            problems.append(f"{i['host_name']}: 라우팅 {pr.get('problems') or pr.get('error')}")
        out.append(f"{i['host_name']}: 3계층 일치 {lay['mysql_query_rules'][0]}규칙/{lay['mysql_users'][0]}사용자, writer {A.writers(view)}, "
                   f"reader {A.readers(view)}, 프로브 {pr.get('distribution')}, RAW stale {pr.get('raw', {}).get('stale')}/{pr.get('raw', {}).get('n')}")
    if len(ins) > 1:
        await asyncio.sleep(3)
        sums = {}
        for i in ins:
            for row in await cluster_checksums(ctx, i):
                sums.setdefault(row["name"], set()).add(row["checksum"])
        diverged = [k for k, v in sums.items() if len(v) > 1]
        ctx.result["cluster_checksums"] = {k: sorted(v) for k, v in sums.items()}
        if diverged:
            problems.append(f"ProxySQL Cluster 체크섬 불일치: {diverged}")
        else:
            out.append(f"ProxySQL Cluster: 피어 {len(ins)}대 설정 체크섬 일치 ({', '.join(sorted(sums))})")
    if problems:
        raise StepFailed("검증 실패: " + "; ".join(problems))
    return " | ".join(out)


def _event(db, source: str, severity: str, scope: str, title: str, detail: str | None = None) -> None:
    db.insert("INSERT INTO events(ts, source, severity, scope, title, detail) VALUES (?,?,?,?,?,?)",
              (time.time(), source, severity, scope, title, detail))


async def _deploy_failure(ctx: JobContext):
    lid = ctx.data.get("layer_id")
    if not lid:
        return
    l = layer_row(ctx.db, lid)
    d = l["desired"] | {"status": "failed", "failed_job": ctx.job_id, "stopped_at": ctx.result.get("stopped_at")}
    ctx.db.execute("UPDATE proxy_layers SET desired_json=? WHERE id=?", (jdumps(d), lid))
    _event(ctx.db, "proxysql", "bad", f"proxy:{lid}", f"접속 계층 '{l['name']}' 구축 실패", f"작업 #{ctx.job_id}: {ctx.result.get('stopped_at')}")
    ctx.log("info", "실패 지점까지의 원격 변경은 그대로 둡니다(데이터 영향 없음). 원인을 해결한 뒤 같은 이름으로 다시 계획하면 끝난 단계는 건너뜁니다.")


PROXY_DEPLOY = JobDefinition(
    type="proxy-deploy", plan=_deploy_plan, steps=_deploy_steps,
    title=lambda ctx: f"ProxySQL 구축: {ctx.params.get('name')} → {ctx.params.get('cluster_name')}",
    risk="medium", requires_approval=True, changes_remote=True, on_failure=_deploy_failure,
)


# ---------------------------------------------------------------------------------------------------------
# proxy-configure: re-derive from the current topology / change policy
# ---------------------------------------------------------------------------------------------------------

def _layer_ctx(ctx: JobContext) -> tuple[dict, list[dict]]:
    layer = layer_row(ctx.db, ctx.params["layer_id"])
    if layer["desired"].get("status") not in ("active",):
        raise PlanBlocked(f"구축이 끝난 계층에서만 할 수 있습니다 (상태 {layer['desired'].get('status')}).")
    ins = instances(ctx.db, layer["id"])
    ctx.params["cluster_id"] = layer["cluster_id"]
    ctx.params["layer_name"] = layer["name"]
    return layer, ins


async def _configure_plan(ctx: JobContext) -> dict:
    layer, ins = _layer_ctx(ctx)
    cl, ms = cluster_and_members(ctx, layer["cluster_id"])
    if cl["topology"] not in ("replication", "galera"):
        raise PlanBlocked(f"클러스터 토폴로지 {cl['topology']}에는 구성하지 않습니다.")
    old = {**A.DEFAULT_POLICY, **(layer["desired"].get("policy") or {})}
    new = {**old, **{k: v for k, v in (ctx.params.get("policy") or {}).items() if k in A.DEFAULT_POLICY}}
    for k in ("max_lag_s", "max_writers", "max_transactions_behind"):
        new[k] = int(new[k])
        if new[k] < 0 or (k == "max_writers" and not 1 <= new[k] <= len(ms)):
            raise PlanBlocked(f"{k} 값이 범위를 벗어났습니다.")
    for k in ("read_split", "reads_on_writer"):
        new[k] = bool(new[k])
    ctx.params["policy"] = new
    ctx.host = host_row(ctx.db, ins[0]["host_id"])
    diff = {k: [old[k], new[k]] for k in new if old.get(k) != new[k]}
    topo_change = layer["desired"].get("topology") != cl["topology"]
    notes = []
    if topo_change:
        notes.append(f"클러스터 토폴로지가 {layer['desired'].get('topology')} → {cl['topology']}로 바뀌었습니다: "
                     f"{'mysql_replication_hostgroups(read_only 기반)' if cl['topology'] == 'replication' else 'mysql_galera_hostgroups(wsrep 상태 기반)'}로 다시 구성합니다.")
    if diff.get("read_split") == [True, False]:
        notes.append("읽기 분리를 끕니다: 모든 SELECT가 writer로 갑니다. Read-after-Write 문제가 사라지는 대신 Replica가 읽기를 나눠 받지 않습니다.")
    if diff.get("max_writers") and new["max_writers"] > 1:
        notes.append(f"Galera writer {new['max_writers']}대: 같은 행을 동시에 바꾸면 한쪽이 1213으로 실패합니다 — 앱 재시도 로직이 필요합니다.")
    return {"summary": f"접속 계층 '{layer['name']}' 재구성 ({cl['topology']}, 인스턴스 {len(ins)}대)",
            "policy_diff": diff, "topology_change": topo_change,
            "backends": [{"host": b["host"], "model_primary": b["primary"], "weight": b["weight"]} for b in backends(ctx.db, cl, ms)],
            "changes": [{"kind": "proxysql", "detail": "DBOC 소유 hostgroup(10/20/30/40)·규칙(100–299)·사용자 교체 → RUNTIME·DISK"},
                        {"kind": "db-accounts", "detail": "새 구성원이 있으면 모니터·프로브 계정 추가"}],
            "data_impact": "없음", "downtime": "LOAD TO RUNTIME 순간 새 연결부터 새 규칙 적용 — 진행 중 트랜잭션은 유지", "notes": notes}


def _configure_steps(ctx: JobContext) -> list[Step]:
    p = ctx.params

    async def accounts(ctx: JobContext):
        cl, ms = cluster_and_members(ctx, p["cluster_id"])
        ins = instances(ctx.db, p["layer_id"])
        return (await ensure_probe_table(ctx, cl, ms)) + "; " + await ensure_backend_accounts(ctx, p["layer_id"], cl, ms, [i["address"] for i in ins])

    async def apply(ctx: JobContext):
        layer = layer_row(ctx.db, p["layer_id"])
        cl, ms = cluster_and_members(ctx, p["cluster_id"])
        d = layer["desired"] | {"policy": p["policy"], "topology": cl["topology"]}
        ctx.db.execute("UPDATE proxy_layers SET desired_json=? WHERE id=?", (jdumps(d), layer["id"]))
        layer["desired"] = d
        ins = instances(ctx.db, layer["id"])
        out = []
        for i in ins:
            ok, err = await try_px(ctx, i, "SELECT 1")
            if not ok:
                out.append(f"{i['host_name']}: 관리 접속 불가 — 건너뜀 ({err}); 복구 후 다시 재구성하거나 Cluster 동기화로 받습니다")
                continue
            r = await apply_config(ctx, layer, i, cl, ms, ins)
            out.append(f"{i['host_name']}: 백엔드 {r['backends']}·사용자 {r['users']} ({r['topology']})")
        if all("건너뜀" in x for x in out):
            raise StepFailed("어느 ProxySQL에도 적용하지 못했습니다")
        _event(ctx.db, "proxysql", "info", f"proxy:{layer['id']}", f"접속 계층 '{layer['name']}' 재구성", f"작업 #{ctx.job_id}: {cl['topology']}, 정책 {p['policy']}")
        return "; ".join(out)

    async def verify(ctx: JobContext):
        return await verify_layer(ctx, p["layer_id"], p["cluster_id"])

    return [Step("accounts", "DB 노드 계정·프로브 테이블 확인", accounts),
            Step("apply", "정책·백엔드·hostgroup·규칙 적용 (RUNTIME·DISK)", apply),
            Step("verify", "검증 (3계층·writer·모니터·Cluster·라우팅 프로브)", verify, verify=True)]


PROXY_CONFIGURE = JobDefinition(
    type="proxy-configure", plan=_configure_plan, steps=_configure_steps,
    title=lambda ctx: f"접속 계층 재구성: {ctx.params.get('layer_name')}",
    risk="medium", requires_approval=True, changes_remote=True,
)


# ---------------------------------------------------------------------------------------------------------
# proxy-backend: drain / return one database backend (through ProxySQL Cluster when possible)
# ---------------------------------------------------------------------------------------------------------

async def _backend_plan(ctx: JobContext) -> dict:
    layer, ins = _layer_ctx(ctx)
    action = ctx.params.get("action")
    if action not in ("drain", "online"):
        raise PlanBlocked("action은 drain|online")
    cl, ms = cluster_and_members(ctx, layer["cluster_id"])
    m = next((x for x in ms if x["id"] == ctx.params.get("service_id")), None)
    if not m:
        raise PlanBlocked("이 클러스터의 구성원이 아닙니다")
    if m["desired"].get("role") == "fenced":
        raise PlanBlocked(f"{m['host_name']}는 격리된 서버입니다 — 접속 계층으로는 '재합류' 작업만 되돌립니다.")
    ctx.params.update(address=m["address"], port=m["port"], node=m["host_name"])
    ctx.host = host_row(ctx.db, m["host_id"])
    notes = []
    if action == "drain":
        views = {}
        for i in ins:
            try:
                views[i["host_name"]] = await runtime(ctx, i)
            except StepFailed:
                pass
        if any(A.writers(v) == [m["address"]] for v in views.values()):
            if cl["topology"] == "replication":
                raise PlanBlocked(f"{m['host_name']}는 지금 writer(Primary)입니다 — 드레인하면 쓰기가 멈춥니다. 먼저 Switchover로 역할을 옮기세요.")
            notes.append("이 노드는 지금 Galera writer입니다: 드레인하면 ProxySQL이 다음 가중치 노드를 writer로 올립니다.")
        notes.append("OFFLINE_SOFT: 새 쿼리는 보내지 않고 진행 중인 트랜잭션은 끝까지 둡니다. DB 서비스 자체는 그대로 실행됩니다(유지보수 준비).")
    return {"summary": f"{m['host_name']} 백엔드 {'드레인 (OFFLINE_SOFT)' if action == 'drain' else '복귀 (ONLINE)'} — 접속 계층 '{layer['name']}'",
            "changes": [{"kind": "proxysql", "detail": f"mysql_servers status={'OFFLINE_SOFT' if action == 'drain' else 'ONLINE'} ({m['address']}:{m['port']}, DBOC hostgroup 전체) → 한 인스턴스에 적용, ProxySQL Cluster 전파 확인"}],
            "data_impact": "없음", "downtime": "없음 (다른 백엔드가 받음)", "notes": notes}


def _backend_steps(ctx: JobContext) -> list[Step]:
    p = ctx.params
    status = "OFFLINE_SOFT" if p["action"] == "drain" else "ONLINE"

    async def set_status(ctx: JobContext, i: dict) -> None:
        r = await px(ctx, i, ("SELECT COUNT(*) FROM mysql_servers WHERE hostname=%s AND port=%s AND hostgroup_id IN (10,20,30,40)", (p["address"], p["port"])), log=False)
        if not int(r[0].rows[0][0]):
            raise StepFailed(f"{i['host_name']}: ProxySQL MEMORY에 {p['node']}가 없습니다 — 이대로 LOAD하면 실행 중인 백엔드가 사라질 수 있어 적용하지 않았습니다",
                             "접속 계층 '재구성'으로 MEMORY를 DBOC 설정과 맞춘 뒤 다시 실행하세요.")
        await px(ctx, i, [("UPDATE mysql_servers SET status=%s WHERE hostname=%s AND port=%s AND hostgroup_id IN (10,20,30,40)",
                           (status, p["address"], p["port"])), "LOAD MYSQL SERVERS TO RUNTIME", "SAVE MYSQL SERVERS TO DISK"])

    async def apply(ctx: JobContext):
        ins = instances(ctx.db, p["layer_id"])
        first, err = None, None
        for i in ins:
            ok, err = await try_px(ctx, i, "SELECT 1")
            if ok:
                first = i
                break
        if not first:
            raise StepFailed(f"관리 접속 가능한 ProxySQL이 없습니다: {err}")
        await set_status(ctx, first)
        ctx.data["applied_on"] = first["host_name"]
        synced, direct = [], []
        for i in ins:
            if i["id"] == first["id"]:
                continue
            got = False
            for _ in range(20):
                ok, _ = await try_px(ctx, i, ("SELECT COUNT(*) FROM runtime_mysql_servers WHERE hostname=%s AND port=%s AND status=%s",
                                              (p["address"], p["port"], status)))
                if ok and int(ok[0].rows[0][0]) > 0:
                    got = True
                    break
                await asyncio.sleep(1)
            if got:
                synced.append(i["host_name"])
            else:
                ok, _ = await try_px(ctx, i, "SELECT 1")
                if ok:
                    await set_status(ctx, i)
                    direct.append(i["host_name"])
                else:
                    direct.append(f"{i['host_name']}(접속 불가 — 미적용)")
        ctx.result["sync"] = {"applied_on": first["host_name"], "cluster_synced": synced, "direct": direct}
        layer = layer_row(ctx.db, p["layer_id"])
        dr = set(layer["desired"].get("drained") or [])
        (dr.add if p["action"] == "drain" else dr.discard)(p["service_id"])
        ctx.db.execute("UPDATE proxy_layers SET desired_json=? WHERE id=?", (jdumps(layer["desired"] | {"drained": sorted(dr)}), layer["id"]))
        _event(ctx.db, "proxysql", "warn" if p["action"] == "drain" else "good", f"proxy:{p['layer_id']}",
               f"{p['node']} 백엔드 {status}", f"작업 #{ctx.job_id}, {first['host_name']}에 적용, Cluster 전파 {synced or '-'}, 직접 {direct or '-'}")
        return (f"{first['host_name']}에 {status} 적용; ProxySQL Cluster로 전파: {', '.join(synced) or '없음'}"
                + (f"; 직접 적용: {', '.join(direct)}" if direct else ""))

    async def verify(ctx: JobContext):
        out = []
        await asyncio.sleep(2)
        for i in instances(ctx.db, p["layer_id"]):
            try:
                view = await runtime(ctx, i)
            except StepFailed as e:
                out.append(f"{i['host_name']}: 미측정 ({e})")
                continue
            sts = {f"{hg}:{x['status']}" for hg, xs in view.items() for x in xs if x["host"] == p["address"]}
            if p["action"] == "drain" and any(not s.endswith("OFFLINE_SOFT") for s in sts if not s.startswith("offline")):
                raise StepFailed(f"{i['host_name']}: {p['node']} 상태 {sorted(sts)}")
            if p["action"] == "online" and not any(s.endswith(":ONLINE") for s in sts):
                raise StepFailed(f"{i['host_name']}: {p['node']}가 아직 ONLINE이 아닙니다 {sorted(sts)} (모니터가 비정상으로 판정했을 수 있음)")
            used = sum((x.get("conn_used") or 0) for xs in view.values() for x in xs if x["host"] == p["address"])
            out.append(f"{i['host_name']}: {p['node']} {sorted(sts)}, 사용 중 연결 {used}")
        return "; ".join(out)

    return [Step("apply", f"백엔드 {status} 적용 (Cluster 전파 확인)", apply),
            Step("verify", "검증 (모든 인스턴스 RUNTIME 상태)", verify, verify=True)]


PROXY_BACKEND = JobDefinition(
    type="proxy-backend", plan=_backend_plan, steps=_backend_steps,
    title=lambda ctx: f"백엔드 {'드레인' if ctx.params.get('action') == 'drain' else '복귀'}: {ctx.params.get('node')} ({ctx.params.get('layer_name')})",
    risk="medium", requires_approval=True, changes_remote=True,
)


# ---------------------------------------------------------------------------------------------------------
# proxy-user: application accounts (DB + ProxySQL), hashes only
# ---------------------------------------------------------------------------------------------------------

async def _user_plan(ctx: JobContext) -> dict:
    layer, ins = _layer_ctx(ctx)
    p = ctx.params
    name, action = p.get("username"), p.get("action")
    if action not in ("add", "remove"):
        raise PlanBlocked("action은 add|remove")
    if not A.app_user_ok(name or ""):
        raise PlanBlocked("사용자 이름: 소문자로 시작, 영문 소문자·숫자·_ 3~32자, dboc_ 접두사·예약어 불가")
    users = {u["name"]: u for u in (layer["desired"].get("users") or [])}
    cl, ms = cluster_and_members(ctx, layer["cluster_id"])
    ctx.host = host_row(ctx.db, ins[0]["host_id"])
    if action == "add":
        if name in users:
            raise PlanBlocked("이미 있는 사용자입니다 (비밀번호 변경은 제거 후 다시 추가)")
        if not A.app_db_ok(p.get("database") or ""):
            raise PlanBlocked("데이터베이스 이름: 영문·숫자·_ (시스템 스키마 불가)")
        if p.get("privileges") not in A.PRIVS:
            raise PlanBlocked("권한은 rw 또는 ro")
        pw = p.get("secret_password") or ""
        if not 12 <= len(pw) <= 128:
            raise PlanBlocked("비밀번호는 12~128자")
        for m in ms:
            r = await admin(ctx, m, (f"SELECT COUNT(*) FROM mysql.user WHERE User=%s", (name,)), log=False)
            if int(r[0].rows[0][0]):
                raise PlanBlocked(f"{m['host_name']}에 같은 이름의 DB 계정이 이미 있습니다 — DBOC가 만들지 않은 계정은 건드리지 않습니다.")
        detail = f"{name}@<Proxy 주소> {A.PRIVS[p['privileges']]} ON {p['database']}.* (모든 DB 노드, sql_log_bin=0, native 해시) + ProxySQL mysql_users(해시, default_hostgroup=writer, transaction_persistent=1)"
    else:
        if name not in users:
            raise PlanBlocked("DBOC가 만든 사용자만 제거합니다")
        detail = f"ProxySQL mysql_users에서 {name} 제거 + 모든 DB 노드에서 {name}@<Proxy 주소> DROP USER와 KILL USER (DB의 기존 연결을 끊습니다. ProxySQL에 붙어 있던 앱 세션은 다음 문장부터 실패합니다)"
    return {"summary": f"앱 사용자 {'추가' if action == 'add' else '제거'}: {name} ({layer['name']})",
            "changes": [{"kind": "accounts", "detail": detail}],
            "data_impact": "없음 (계정만)", "downtime": "없음",
            "notes": ["앱은 ProxySQL 주소:6033으로 이 사용자로 접속합니다. 비밀번호 평문은 저장하지 않습니다(DB·ProxySQL 모두 해시)."]}


def _user_steps(ctx: JobContext) -> list[Step]:
    p = ctx.params

    async def remove(ctx: JobContext, layer: dict, ms: list[dict], ins: list[dict], name: str) -> str:
        """Everywhere that answers, whoever else does not: a user that has to go does not wait for a server that is down. Until all have answered, the user stays on the
        list as one that is being removed, and no configuration brings it back."""
        def keep(users):
            layer["desired"]["users"] = users
            ctx.db.execute("UPDATE proxy_layers SET desired_json=? WHERE id=?", (jdumps(layer["desired"]), layer["id"]))
        users = layer["desired"].get("users") or []
        keep([{**u, "removing": ctx.job_id} if u["name"] == name else u for u in users])
        left = []
        for i in ins:                   # first: a ProxySQL that still knows the user would open new connections
            try:
                await px(ctx, i, [("DELETE FROM mysql_users WHERE username=%s", (name,)), "LOAD MYSQL USERS TO RUNTIME", "SAVE MYSQL USERS TO DISK"])
            except StepFailed as e:
                left.append((i["host_name"], str(e)))
        at = [f"{madapter.sql_quote(name)}@{madapter.sql_quote(madapter.validate_ident_host(i['address']))}" for i in ins]
        for m in ms:
            try:
                await admin(ctx, m, ["SET SESSION sql_log_bin=0", *(f"DROP USER IF EXISTS {a}" for a in at), *(f"KILL USER {a}" for a in at)])
            except StepFailed as e:
                left.append((m["host_name"], str(e)))
        if left:
            for host, why in left:
                ctx.log("error", f"{host}: 제거하지 못함 — {why}")
            raise StepFailed(f"{name}을 지우지 못한 서버가 있습니다: {', '.join(h for h, _ in left)}. 그 서버에서는 이 계정이 아직 쓰일 수 있습니다. 나머지에서는 지웠습니다",
                             "그 서버가 돌아오면 같은 사용자의 '제거 계획'을 한 번 더 실행하세요. 돌아오지 않을 서버면 등록을 해제한 뒤 실행하세요")
        keep([u for u in users if u["name"] != name])
        ctx.secrets.delete(ref(layer["id"], f"user:{name}"))
        return f"ProxySQL {len(ins)}대와 DB 노드 {len(ms)}대에서 제거, DB의 기존 연결 종료"

    async def apply(ctx: JobContext):
        layer = layer_row(ctx.db, p["layer_id"])
        cl, ms = cluster_and_members(ctx, layer["cluster_id"])
        ins = instances(ctx.db, layer["id"])
        name = p["username"]
        if p["action"] == "add":
            h = madapter.native_password_hash(p["secret_password"])
            ctx.redact(h)
            ctx.secrets.put(ref(layer["id"], f"user:{name}"), "db_password_hash", h)
            hq = madapter.sql_quote(h)
            for m in ms:
                if m["desired"].get("role") == "fenced":
                    continue
                sts = ["SET SESSION sql_log_bin=0"]
                for i in ins:
                    ipq = madapter.sql_quote(madapter.validate_ident_host(i["address"]))
                    sts += [f"CREATE USER IF NOT EXISTS {madapter.sql_quote(name)}@{ipq} IDENTIFIED BY PASSWORD {hq}",
                            f"GRANT {A.PRIVS[p['privileges']]} ON {madapter.ident(p['database'])}.* TO {madapter.sql_quote(name)}@{ipq}"]
                await admin(ctx, m, sts)
            users = [u for u in (layer["desired"].get("users") or []) if u["name"] != name] + [
                {"name": name, "database": p["database"], "privileges": p["privileges"], "created": time.time(), "job": ctx.job_id}]
        else:
            return await remove(ctx, layer, ms, ins, name)
        layer["desired"]["users"] = users
        ctx.db.execute("UPDATE proxy_layers SET desired_json=? WHERE id=?", (jdumps(layer["desired"]), layer["id"]))
        out = []
        for i in ins:
            ok, err = await try_px(ctx, i, "SELECT 1")
            if not ok:
                out.append(f"{i['host_name']}: 접속 불가 — Cluster 동기화 또는 재구성으로 반영 필요")
                continue
            await px(ctx, i, [("DELETE FROM mysql_users WHERE username=%s", (name,)),
                              ("INSERT INTO mysql_users(username, password, default_hostgroup, transaction_persistent, active, comment) "
                               "VALUES (%s, %s, %s, 1, 1, 'dboc')", (name, ctx.secrets.get(ref(layer["id"], f"user:{name}")), A.HG["writer"])),
                              "LOAD MYSQL USERS TO RUNTIME", "SAVE MYSQL USERS TO DISK"])
            out.append(f"{i['host_name']}: 적용")
        return f"DB 노드 {len(ms)}대 + " + "; ".join(out)

    async def verify(ctx: JobContext):
        out = []
        for i in instances(ctx.db, p["layer_id"]):
            ok, _ = await try_px(ctx, i, ("SELECT COUNT(*) FROM runtime_mysql_users WHERE username=%s", (p["username"],)))
            if not ok:
                out.append(f"{i['host_name']}: 미측정")
                continue
            n = int(ok[0].rows[0][0])
            if (p["action"] == "add") != (n > 0):
                raise StepFailed(f"{i['host_name']}: RUNTIME mysql_users에 {p['username']} {n}행")
            out.append(f"{i['host_name']}: RUNTIME {n}행")
        return "; ".join(out)

    return [Step("apply", "DB 계정·ProxySQL 사용자 반영", apply), Step("verify", "검증 (RUNTIME mysql_users)", verify, verify=True)]


PROXY_USER = JobDefinition(
    type="proxy-user", plan=_user_plan, steps=_user_steps,
    title=lambda ctx: f"앱 사용자 {'추가' if ctx.params.get('action') == 'add' else '제거'}: {ctx.params.get('username')} ({ctx.params.get('layer_name')})",
    risk="medium", requires_approval=True, changes_remote=True,
)


# ---------------------------------------------------------------------------------------------------------
# proxy-service: start / stop / restart / crash / crash-hold
# ---------------------------------------------------------------------------------------------------------

SVC_ACTIONS = {"start": "시작", "stop": "중지", "restart": "재시작", "crash": "장애 주입(작업 프로세스 kill -9)",
               "crash-hold": "장애 주입 후 정지 유지(서비스 전체 kill -9)"}


async def _psvc_state(c) -> dict:
    r = await c.run(f"systemctl show {A.SERVICE} -p ActiveState -p SubState -p MainPID; echo \"pids=$(pgrep -u proxysql -x proxysql | tr '\\n' ' ')\"",
                    log=False)
    st = dict(l.split("=", 1) for l in r.stdout.splitlines() if "=" in l)
    st["pids"] = st.get("pids", "").split()
    return st


async def _psvc_plan(ctx: JobContext) -> dict:
    inst = ctx.db.one("SELECT * FROM proxy_instances WHERE id=?", (ctx.params.get("instance_id"),))
    if not inst:
        raise PlanBlocked("ProxySQL 인스턴스를 찾을 수 없습니다")
    action = ctx.params.get("action")
    if action not in SVC_ACTIONS:
        raise PlanBlocked("action은 " + "|".join(SVC_ACTIONS))
    h = host_row(ctx.db, inst["host_id"])
    if action in ("crash", "crash-hold") and not h.get("lab_safe"):
        raise PlanBlocked("장애 주입은 lab-safe 서버에서만 합니다.")
    layer = layer_row(ctx.db, inst["layer_id"])
    others = [i for i in instances(ctx.db, layer["id"]) if i["id"] != inst["id"]]
    ctx.host = h
    ctx.params.update(layer_id=layer["id"], layer_name=layer["name"], cluster_id=layer["cluster_id"])
    impact = {
        "start": "ProxySQL을 시작합니다. 설정은 디스크(proxysql.db)에서 읽습니다.",
        "stop": "ProxySQL을 정상 종료합니다. 이 주소로 연결된 앱 세션은 모두 끊깁니다. DB에는 영향이 없습니다.",
        "restart": "재시작 동안 수 초간 이 주소의 연결이 끊깁니다.",
        "crash": "작업 프로세스를 SIGKILL로 죽입니다. ProxySQL의 감시(angel) 프로세스가 곧바로 새 작업 프로세스를 띄웁니다 — 연결은 끊기지만 서비스는 스스로 돌아옵니다.",
        "crash-hold": "서비스의 모든 프로세스를 SIGKILL로 죽입니다(systemd Restart=no이므로 정지 상태 유지). 프록시 서버 장애를 재현합니다.",
    }[action]
    notes = []
    if action in ("stop", "crash-hold"):
        notes.append(f"다른 ProxySQL: {', '.join(i['host_name'] for i in others) or '없음 — 이 계층의 유일한 Proxy입니다: 앱 접속이 전부 끊깁니다'}. "
                     "VIP가 없으므로 앱이 다른 Proxy 주소로 다시 연결해야 합니다.")
    return {"summary": f"{h['name']} ProxySQL {SVC_ACTIONS[action]}", "downtime": impact, "data_impact": "없음",
            "changes": [{"kind": "systemd", "detail": f"{action} {A.SERVICE}"}], "notes": notes}


def _psvc_steps(ctx: JobContext) -> list[Step]:
    p = ctx.params

    async def act(ctx: JobContext):
        ssh = await ctx.ssh()
        before = await _psvc_state(ssh)
        ctx.data["before"] = before
        a = p["action"]
        if a == "start":
            if before.get("ActiveState") == "active":
                return "이미 실행 중 (변경 없음)"
            await ssh.run(f"systemctl reset-failed {A.SERVICE}; systemctl start {A.SERVICE}", sudo=True, timeout=120)
        elif a == "stop":
            await ssh.run(f"systemctl stop {A.SERVICE}", sudo=True, timeout=120)
        elif a == "restart":
            await ssh.run(f"systemctl restart {A.SERVICE}", sudo=True, timeout=120)
        elif a == "crash":
            pids = before.get("pids") or []
            worker = max(pids, key=int) if len(pids) >= 2 else None
            if not worker:
                raise StepFailed(f"작업 프로세스를 찾지 못했습니다 (pids={pids})")
            ctx.data["killed"] = worker
            await ssh.run(f"kill -9 {q(worker)}", sudo=True)
        elif a == "crash-hold":
            await ssh.run(f"systemctl kill -s KILL {A.SERVICE}", sudo=True)
        ctx.data["t_action"] = time.time()
        _event(ctx.db, "proxysql", "warn" if a in ("stop", "crash", "crash-hold") else "info", f"proxy:{p['layer_id']}",
               f"{ctx.host['name']} ProxySQL {SVC_ACTIONS[a]}", f"작업 #{ctx.job_id}")
        return f"{SVC_ACTIONS[a]} 실행 (이전 {before.get('ActiveState')}, pids {before.get('pids')})"

    async def verify(ctx: JobContext):
        ssh = await ctx.ssh()
        inst = ctx.db.one("SELECT i.*, h.name AS host_name, h.address FROM proxy_instances i JOIN hosts h ON h.id=i.host_id WHERE i.id=?",
                          (p["instance_id"],))
        a = p["action"]
        deadline = time.monotonic() + 30
        while True:
            st = await _psvc_state(ssh)
            up = st.get("ActiveState") == "active"
            ok, err = await try_px(ctx, inst, "SELECT 1", timeout=2) if up else (None, "inactive")
            if a in ("stop", "crash-hold"):
                if not up and not st.get("pids"):
                    ctx.result["state"] = st
                    return f"정지 확인: {st.get('ActiveState')}/{st.get('SubState')}, 프로세스 없음"
            elif up and ok:
                if a == "crash" and ctx.data.get("killed") in (st.get("pids") or []):
                    pass
                else:
                    rec = time.time() - ctx.data.get("t_action", time.time())
                    ctx.result["recovered_s"] = round(rec, 2) if a == "crash" else None
                    ctx.result["state"] = st
                    return (f"active, 관리 인터페이스 응답, pids {st.get('pids')}"
                            + (f", 감시 프로세스가 작업 프로세스를 {rec:.1f}초 만에 재기동" if a == "crash" else ""))
            if time.monotonic() > deadline:
                raise StepFailed(f"기대 상태에 도달하지 않았습니다: {st} {err or ''}")
            await asyncio.sleep(0.5)

    return [Step("action", "서비스 조작", act), Step("verify", "결과 검증 (systemd·프로세스·관리 인터페이스)", verify, verify=True)]


PROXY_SERVICE = JobDefinition(
    type="proxy-service", plan=_psvc_plan, steps=_psvc_steps,
    title=lambda ctx: f"ProxySQL {SVC_ACTIONS.get(ctx.params.get('action'), '?')}: {ctx.host['name'] if ctx.host else '?'}",
    risk=lambda ctx: "low" if ctx.params.get("action") == "start" else "medium",
    requires_approval=lambda ctx: ctx.params.get("action") != "start", changes_remote=True,
)


# ---------------------------------------------------------------------------------------------------------
# proxy-check: routing probe through every instance + multi-address client
# ---------------------------------------------------------------------------------------------------------

async def _check_plan(ctx: JobContext) -> dict:
    layer, ins = _layer_ctx(ctx)
    return {"summary": f"라우팅 점검: {layer['name']} (인스턴스 {len(ins)}대)",
            "changes": [{"kind": "probe", "detail": f"{A.PROBE_USER}로 각 ProxySQL 6033에 접속해 {PROBE_TABLE}에 프로브 행 쓰기·읽기 (DBOC 메타 스키마만)"}],
            "data_impact": "DBOC 프로브 행만 (하루 지난 행은 정리)", "downtime": "없음"}


def _check_steps(ctx: JobContext) -> list[Step]:
    p = ctx.params

    async def probe(ctx: JobContext):
        layer = layer_row(ctx.db, p["layer_id"])
        policy = {**A.DEFAULT_POLICY, **(layer["desired"].get("policy") or {})}
        out, res = [], {}
        for i in instances(ctx.db, layer["id"]):
            r = await probe_instance(ctx, layer, i, policy["read_split"])
            res[i["host_name"]] = r
            if r.get("error"):
                out.append(f"{i['host_name']}: 접속/조회 실패 — {r['error']}")
            else:
                out.append(f"{i['host_name']}: {'정상' if r['ok'] else '문제 ' + '; '.join(r['problems'])} — writer {r['writer']}, 분포 {r['distribution']}, "
                           f"RAW 직후 읽기 안 보임 {r['raw']['stale']}/{r['raw']['n']} (힌트 사용 시 {r['raw']['hint_stale']})")
        ctx.result["probes"] = res
        return " | ".join(out)

    async def client(ctx: JobContext):
        layer = layer_row(ctx.db, p["layer_id"])
        pw = _secret(ctx, ref(layer["id"], "probe"))
        eps = [(i["address"], i["port"], i["host_name"]) for i in instances(ctx.db, layer["id"])]

        def go():
            c, name, sec, errors = connect_any(eps, pw)
            if c:
                with c.cursor() as cur:
                    cur.execute(f"SELECT {WHO}")
                    b = cur.fetchone()[0]
                c.close()
                return {"connected_via": name, "seconds": sec, "backend": b, "skipped": errors}
            return {"connected_via": None, "skipped": errors}
        r = await asyncio.to_thread(go)
        ctx.result["client"] = r
        if not r["connected_via"]:
            raise StepFailed("어느 ProxySQL 주소로도 연결하지 못했습니다: " + "; ".join(r["skipped"]))
        return (f"주소 목록 {[e[2] for e in eps]} 순서로 시도 → {r['connected_via']} ({r['seconds']}초, 백엔드 {r['backend']})"
                + (f"; 건너뜀: {'; '.join(r['skipped'])}" if r["skipped"] else ""))

    async def verdict(ctx: JobContext):
        probes = ctx.result.get("probes") or {}
        bad = [n for n, r in probes.items() if not r.get("ok")]
        ok = [n for n, r in probes.items() if r.get("ok")]
        if not ok:
            raise StepFailed(f"정상 라우팅을 확인한 ProxySQL이 없습니다: {bad}")
        return f"정상 {ok}" + (f", 문제 {bad} (다른 주소로 서비스 가능)" if bad else "")

    return [Step("probe", "인스턴스별 라우팅 프로브 (쓰기·읽기·트랜잭션·잠금 읽기·힌트·Read-after-Write)", probe),
            Step("client", "여러 주소를 아는 앱의 연결 (첫 응답 주소 사용)", client),
            Step("verdict", "판정", verdict, verify=True)]


PROXY_CHECK = JobDefinition(
    type="proxy-check", plan=_check_plan, steps=_check_steps,
    title=lambda ctx: f"라우팅 점검: {ctx.params.get('layer_name')}",
    risk="low", requires_approval=False, changes_remote=False, exclusive=False,
)


# ---------------------------------------------------------------------------------------------------------
# proxy-traffic: application-like load with client-side reconnect; acknowledged writes must all survive
# ---------------------------------------------------------------------------------------------------------

def _traffic(endpoints, pw, seconds: int, rate: float, token: str, log) -> dict:
    deadline = time.monotonic() + seconds
    t_start = time.time()
    conn, via = None, None
    seq = 0
    acked, buckets, errors, switches = [], {}, [], []
    gap_start, gaps = None, []
    interval = 1.0 / rate
    while time.monotonic() < deadline:
        t = time.monotonic()
        sec = int(time.time() - t_start)
        b = buckets.setdefault(sec, {"w_ok": 0, "w_err": 0, "r_ok": 0, "r_err": 0, "via": None, "backend": None})
        try:
            if conn is None:
                conn, name, _, skipped = connect_any(endpoints, pw, timeout=1.5)
                if conn is None:
                    raise pymysql.err.OperationalError(2003, "; ".join(skipped))
                if via and name != via:
                    switches.append({"t": round(time.time() - t_start, 2), "from": via, "to": name})
                via = name
            seq += 1
            with conn.cursor() as cur:
                cur.execute(f"INSERT INTO {PROBE_TABLE}(token, kind, seq, backend, via) VALUES (%s, 'traffic', %s, {WHO}, %s)", (token, seq, via))
                acked.append(seq)
                b["w_ok"] += 1
                cur.execute(f"SELECT {WHO}")
                b["backend"] = cur.fetchone()[0]
                b["r_ok"] += 1
            b["via"] = via
            if gap_start is not None:
                gaps.append({"from": round(gap_start - t_start, 2), "to": round(time.time() - t_start, 2),
                             "seconds": round(time.time() - gap_start, 2)})
                gap_start = None
        except pymysql.err.MySQLError as e:
            msg = f"{e.args[0] if e.args else ''} {e.args[1] if len(e.args) > 1 else e}"[:200]
            b["w_err"] += 1
            if gap_start is None:
                gap_start = time.time()
            if not errors or errors[-1]["msg"] != msg:
                errors.append({"t": round(time.time() - t_start, 2), "via": via, "msg": msg})
                log("warn", f"+{time.time() - t_start:.1f}s {via}: {msg}")
            try:
                if conn:
                    conn.close()
            except Exception:
                pass
            conn = None
            time.sleep(0.2)
        time.sleep(max(0.0, interval - (time.monotonic() - t)))
    if gap_start is not None:
        gaps.append({"from": round(gap_start - t_start, 2), "to": None, "seconds": round(time.time() - gap_start, 2)})
    if conn:
        conn.close()
    return {"acked": acked, "buckets": buckets, "errors": errors, "switches": switches, "gaps": gaps, "attempts": seq}


async def _traffic_plan(ctx: JobContext) -> dict:
    layer, ins = _layer_ctx(ctx)
    s = int(ctx.params.get("seconds") or 60)
    r = float(ctx.params.get("rate") or 5)
    if not 10 <= s <= 600 or not 1 <= r <= 50:
        raise PlanBlocked("시간 10~600초, 초당 1~50회")
    ctx.params.update(seconds=s, rate=r)
    return {"summary": f"접속 계층 트래픽 시험 {s}초 × 초당 {r:g}회 ({layer['name']})",
            "changes": [{"kind": "probe", "detail": f"{A.PROBE_USER}로 쓰기(INSERT)+읽기를 반복 — 연결이 끊기면 다른 Proxy 주소로 재연결"}],
            "data_impact": f"{PROBE_TABLE} 프로브 행 최대 {int(s * r)}개", "downtime": "없음",
            "notes": ["잠금 없이 실행됩니다: 이 시험이 도는 동안 Switchover·서비스 중지 같은 다른 작업을 실행해 앱이 겪는 영향을 잴 수 있습니다.",
                      "끝나면 응답을 받은(ack) 쓰기가 현재 writer에 모두 있는지 확인합니다."]}


def _traffic_steps(ctx: JobContext) -> list[Step]:
    p = ctx.params

    async def run(ctx: JobContext):
        layer = layer_row(ctx.db, p["layer_id"])
        pw = _secret(ctx, ref(layer["id"], "probe"))
        eps = [(i["address"], i["port"], i["host_name"]) for i in instances(ctx.db, layer["id"])]
        token = f"traffic-{ctx.job_id}-{uuid.uuid4().hex[:8]}"
        ctx.data["token"] = token
        r = await asyncio.to_thread(_traffic, eps, pw, p["seconds"], p["rate"], token, ctx.log)
        ctx.data["traffic"] = r
        w_ok = sum(b["w_ok"] for b in r["buckets"].values())
        w_err = sum(b["w_err"] for b in r["buckets"].values())
        ctx.result["traffic"] = {"token": token, "attempts": r["attempts"], "acked": len(r["acked"]), "failed": w_err,
                                 "errors": r["errors"][:30], "switches": r["switches"], "gaps": r["gaps"],
                                 "timeline": [{"s": int(k), **v} for k, v in sorted(r["buckets"].items(), key=lambda kv: int(kv[0]))]}
        longest = max((g["seconds"] for g in r["gaps"]), default=0)
        return (f"시도 {r['attempts']}회: 성공 {w_ok}, 실패 {w_err}; 최장 중단 {longest:.1f}초; Proxy 전환 {len(r['switches'])}회"
                + (f" {r['switches']}" if r["switches"] else ""))

    async def acked(ctx: JobContext):
        cl, ms = cluster_and_members(ctx, layer_row(ctx.db, p["layer_id"])["cluster_id"])
        src = primary_of(ctx.db, cl, ms)
        if not src:
            raise StepFailed("현재 쓰기 원천을 찾지 못해 확인하지 못했습니다")
        r = await admin(ctx, src, (f"SELECT seq, backend FROM {PROBE_TABLE} WHERE token=%s", (ctx.data["token"],)), log=False)
        have = {int(x[0]) for x in r[0].rows}
        by_backend = {}
        for _, b in r[0].rows:
            by_backend[b] = by_backend.get(b, 0) + 1
        ack = ctx.data["traffic"]["acked"]
        lost = [s for s in ack if s not in have]
        ctx.result["traffic"]["writes_by_backend"] = by_backend
        ctx.result["traffic"]["lost_acked"] = lost[:50]
        ctx.result["traffic"]["checked_on"] = src["host_name"]
        if lost:
            raise StepFailed(f"응답을 받은 쓰기 {len(lost)}건이 {src['host_name']}에 없습니다 (예: {lost[:10]})")
        return f"ack {len(ack)}건 모두 {src['host_name']}에 존재 (손실 0), 실행 노드별 {by_backend}"

    return [Step("run", f"트래픽 {p.get('seconds')}초 (쓰기+읽기, 실패 시 다른 주소로 재연결)", run),
            Step("acked", "확인: 응답받은 쓰기가 모두 남아 있는가", acked, verify=True)]


PROXY_TRAFFIC = JobDefinition(
    type="proxy-traffic", plan=_traffic_plan, steps=_traffic_steps,
    title=lambda ctx: f"트래픽 시험 {ctx.params.get('seconds')}초: {ctx.params.get('layer_name')}",
    risk="low", requires_approval=False, changes_remote=False, exclusive=False,
)


# ---------------------------------------------------------------------------------------------------------
# role changes elsewhere: did the access layer follow? (called from switchover/failover/rejoin verification)
# ---------------------------------------------------------------------------------------------------------

def wanted_status(db, cluster_id: int, layer: dict) -> dict[tuple[str, int], str]:
    """Access-layer state each backend should have according to the DBOC model: a fenced ex-primary is
    OFFLINE_HARD (if it ever comes back with read_only=0 the monitor must not make it a writer again),
    an operator-drained backend OFFLINE_SOFT, everything else ONLINE."""
    drained = set(layer["desired"].get("drained") or [])
    out = {}
    for m in members(db, cluster_id):
        role = m["desired"].get("role")
        out[(m["address"], m["port"])] = "OFFLINE_HARD" if role == "fenced" else "OFFLINE_SOFT" if m["id"] in drained else "ONLINE"
    return out


async def sync_status(ctx: JobContext, layer: dict, inst: dict, want: dict) -> list[str]:
    """MEMORY is what is edited, RUNTIME is what routes: a job that ended between the two leaves a server fenced in one and served in the other, so both are read."""
    r = await px(ctx, inst, ["SELECT DISTINCT hostname, port, status FROM mysql_servers WHERE hostgroup_id IN (10,20,30,40)",
                             "SELECT DISTINCT hostname, port, status FROM runtime_mysql_servers WHERE hostgroup_id IN (10,20,30,40)"], log=False)
    live: dict[tuple, set] = {}
    for host, port, st in r[1].rows:
        live.setdefault((host, int(port)), set()).add(st)
    changes = []
    for host, port, st in r[0].rows:
        w = want.get((host, int(port)))
        if w and st != w:
            changes.append((host, int(port), st, w))
    listed = {(h, int(p)) for h, p, _ in r[0].rows}

    def routes(at, w) -> bool:              # loaded with OFFLINE_HARD a server is gone from RUNTIME; SHUNNED is the monitor's word about one that is ONLINE
        have = live.get(at, set())
        return have <= {"OFFLINE_HARD"} if w == "OFFLINE_HARD" else have == {"OFFLINE_SOFT"} if w == "OFFLINE_SOFT" else bool(have) and not any(x.startswith("OFFLINE") for x in have)
    stale = [at for at, w in want.items() if at in listed and not routes(at, w) and at not in {(h, p) for h, p, *_ in changes}]
    if changes or stale:
        await px(ctx, inst, [("UPDATE mysql_servers SET status=%s WHERE hostname=%s AND port=%s AND hostgroup_id IN (10,20,30,40)", (w, h, p))
                             for h, p, _, w in changes] + ["LOAD MYSQL SERVERS TO RUNTIME", "SAVE MYSQL SERVERS TO DISK"])
    return [f"{h}: {a} → {b}" for h, _, a, b in changes] + [f"{h}: 설정에는 {want[(h, p)]}였지만 실제 라우팅에 올라가지 않아 다시 올림" for h, p in stale] + [f"{h}: ProxySQL 설정에 없음 — 접속 계층 '재구성' 필요"
                                                           for (h, p), w in want.items() if w == "ONLINE" and (h, p) not in listed]


async def sync_backends(ctx: JobContext, cluster_id: int, shut_out: list[dict] = ()) -> dict:
    """Give every reachable ProxySQL the backend states of the model. shut_out: these members go OFFLINE_HARD although the model does not
    say so yet (a failover does this before it promotes). Returns {host: changes}; an unreachable ProxySQL is recorded, never an error."""
    topo, todo = cluster_row(ctx.db, cluster_id)["topology"], []
    for layer in layers_of(ctx.db, cluster_id):
        if layer["desired"].get("status") == "active" and layer["desired"].get("topology") == topo:
            want = wanted_status(ctx.db, cluster_id, layer)
            want.update({(m["address"], m["port"]): "OFFLINE_HARD" for m in shut_out})
            todo += [(layer, i, want) for i in instances(ctx.db, layer["id"])]

    async def one(layer, i, want):
        try:
            return await sync_status(ctx, layer, i, want)
        except StepFailed as e:
            return [f"미적용 ({e})"]
    out = {}
    for (_, i, _), ch in zip(todo, await asyncio.gather(*(one(*t) for t in todo))):      # together: a dead proxy must not delay a promotion
        if ch:
            out[i["host_name"]] = ch
            ctx.log("info", f"접속 계층 {i['host_name']}: 백엔드 상태 모델 반영 {ch}")
    return out


async def proxy_follow(ctx: JobContext, cluster_id: int, want_address: str | None, seconds: int = 20) -> dict | None:
    """After a database role change: align backend admin states with the model (fencing at the access layer),
    then record whether each ProxySQL's live writer followed. Never fails the calling database job."""
    topo = cluster_row(ctx.db, cluster_id)["topology"]
    out = {f"status:{h}": {"changed": ch} for h, ch in (await sync_backends(ctx, cluster_id)).items()}
    for layer in layers_of(ctx.db, cluster_id):
        if layer["desired"].get("status") != "active":
            continue
        if layer["desired"].get("topology") != topo:
            out[f"layer:{layer['name']}"] = {"followed": None, "error": f"계층이 {layer['desired'].get('topology')}용으로 구성됨 — 재구성 필요"}
            continue
        for i in instances(ctx.db, layer["id"]):
            t0 = time.monotonic()
            try:
                ok, view = await wait_writer(ctx, i, want_address, seconds)
                out[i["host_name"]] = {"followed": ok, "writer": A.writers(view), "seconds": round(time.monotonic() - t0, 1)}
            except Exception as e:  # noqa: BLE001 — observation only
                out[i["host_name"]] = {"followed": None, "error": str(e)}
        _event(ctx.db, "proxysql", "good" if all(v.get("followed") for k, v in out.items() if not k.startswith("status:")) else "warn", f"proxy:{layer['id']}",
               "역할 변경 후 접속 계층 확인", f"작업 #{ctx.job_id}: {json.dumps(out, ensure_ascii=False)}")
    return out or None


JOBS = (PROXY_DEPLOY, PROXY_CONFIGURE, PROXY_BACKEND, PROXY_USER, PROXY_SERVICE, PROXY_CHECK, PROXY_TRAFFIC)
