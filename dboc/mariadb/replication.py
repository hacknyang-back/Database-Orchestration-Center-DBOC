"""Primary / N-Replica (asynchronous, GTID) — design §7.4, §7.5, §7.10, §8.2.

Model: one replication cluster = one writer at a time = one gtid_domain_id (the primary's). Replicas get
their own server_id but share the domain, so after a switchover the new primary simply continues the
domain and every node's gtid_slave_pos stays comparable. (A second domain is only needed for a second
concurrent write source — multi-source/bidirectional — which DBOC does not build.)

Rules every procedure here follows:
- Node-local statements (accounts, seeding, CHANGE MASTER) run with sql_log_bin=0: a write that lands
  in a replica's own binlog is an errant GTID and breaks a later promotion.
- Passwords: accounts are created from a native hash; the replication password reaches a node only in
  CHANGE MASTER (stdin/SQL session), redacted from job logs.
- Nothing here deletes data. Re-seeding a diverged node moves its datadir aside (kept) and needs
  explicit approval as a separate high-risk mode.
"""
from __future__ import annotations

import asyncio
import gzip
import json
import re
import time
import uuid
from pathlib import Path

from ..db import jdumps, jloads
from ..inventory import set_host_state
from ..jobs import JobContext, JobDefinition, PlanBlocked, Step, StepFailed
from ..preflight import controller_identity, evaluate, gather_facts
from ..secrets import generate_password
from ..sqlexec import SQLError, query, session
from ..ssh import q
from ..topology import next_server_id
from . import adapter
from .deploy import MARKER, _steps as deploy_steps, read_marker, unfinished

WAIT_GTID_S = 60


# ---------------------------------------------------------------------------------------------
# model helpers
# ---------------------------------------------------------------------------------------------

def members(db, cluster_id: int) -> list[dict]:
    rows = db.all("SELECT s.*, h.name AS host_name, h.address, h.state AS host_state FROM services s "
                  "JOIN hosts h ON h.id=s.host_id WHERE s.cluster_id=? AND s.kind='mariadb' ORDER BY s.id", (cluster_id,))
    for r in rows:
        r["desired"] = jloads(r["desired_json"], {}) or {}
        r["observed"] = jloads(r["observed_json"], {}) or {}
    return rows


def cluster_row(db, cluster_id: int) -> dict:
    c = db.one("SELECT * FROM clusters WHERE id=?", (cluster_id,))
    if not c:
        raise PlanBlocked("클러스터를 찾을 수 없습니다")
    c["desired"] = jloads(c["desired_json"], {}) or {}
    return c


def primary_of(db, cluster: dict, ms: list[dict]) -> dict | None:
    """Replication: the model's primary. Galera (every member writable): a member the collector last saw answering
    SQL, the seed first — used as backup source / restore target, never as a 'write owner'."""
    if cluster.get("topology") == "galera":
        seed = (cluster["desired"].get("galera") or {}).get("seed_service_id")
        ok = sorted((m for m in ms if m["observed"].get("sql_ok")), key=lambda m: (m["id"] != seed, m["id"]))
        return ok[0] if ok else None
    pid = cluster["desired"].get("primary_service_id")
    if pid:
        return next((m for m in ms if m["id"] == pid), None)
    return ms[0] if len(ms) == 1 else None


def repl_ref(cluster_id: int) -> str:
    return f"cluster:{cluster_id}:dboc_repl"


def host_row(db, host_id: int) -> dict:
    return db.one("SELECT * FROM hosts WHERE id=?", (host_id,))


# ---------------------------------------------------------------------------------------------
# SQL over TCP as dboc_admin (Controller → node), logged with secrets redacted
# ---------------------------------------------------------------------------------------------

def _admin_pw(ctx: JobContext, m: dict) -> str:
    if not m.get("admin_secret_ref"):
        raise StepFailed(f"{m['host_name']}: 관리 계정이 없는 서비스(관찰 전용)입니다 — 변경 작업 불가")
    pw = ctx.secrets.get(m["admin_secret_ref"])
    ctx.redact(pw)
    return pw


async def admin(ctx: JobContext, m: dict, statements, *, log: bool = True, timeout: float = 10.0):
    """statements: str or list (one session). Returns the list of SQLResult."""
    sts = [statements] if isinstance(statements, (str, tuple)) else list(statements)
    if log:
        shown = "\n".join(s[0] if isinstance(s, tuple) else s for s in sts)
        ctx.log("cmd", f"SQL (TCP dboc_admin@{m['host_name']}):\n{shown}")
    try:
        res = await session(m["address"], m["port"], "dboc_admin", _admin_pw(ctx, m), sts, timeout=timeout)
    except SQLError as e:
        raise StepFailed(f"{m['host_name']} SQL 실패: {e}")
    if log:
        for r in res:
            if r.rows:
                ctx.log("out", "\n".join("\t".join("NULL" if v is None else str(v) for v in row) for row in r.rows[:50]))
    return res


async def node_status(ctx: JobContext, m: dict) -> dict:
    """Live state of one node: identity/GTID variables + every replication channel."""
    res = await admin(ctx, m, [
        "SELECT @@server_id, @@read_only, @@gtid_binlog_pos, @@gtid_binlog_state, @@gtid_slave_pos, "
        "@@gtid_current_pos, @@gtid_domain_id, @@log_bin, @@log_slave_updates, @@version",
        "SHOW ALL REPLICAS STATUS"], log=False)
    v = res[0].rows[0]
    keys = ("server_id", "read_only", "gtid_binlog_pos", "gtid_binlog_state", "gtid_slave_pos", "gtid_current_pos",
            "gtid_domain_id", "log_bin", "log_slave_updates", "version")
    st = dict(zip(keys, v))
    st["channels"] = [dict(zip(res[1].columns, row)) for row in res[1].rows]
    ch = st["channels"][0] if st["channels"] else None
    st["io"] = ch.get("Slave_IO_Running") if ch else None
    st["sql"] = ch.get("Slave_SQL_Running") if ch else None
    st["master_host"] = ch.get("Master_Host") if ch else None
    st["gtid_io_pos"] = ch.get("Gtid_IO_Pos") if ch else None
    st["last_io_errno"] = int(ch.get("Last_IO_Errno") or 0) if ch else 0
    st["last_io_error"] = ch.get("Last_IO_Error") if ch else None
    st["last_sql_errno"] = int(ch.get("Last_SQL_Errno") or 0) if ch else 0
    st["last_sql_error"] = ch.get("Last_SQL_Error") if ch else None
    st["sbm"] = ch.get("Seconds_Behind_Master") if ch else None
    st["ssl"] = ch.get("Master_SSL_Allowed") if ch else None
    st["ssl_verify"] = ch.get("Master_SSL_Verify_Server_Cert") if ch else None
    return st


def _brief(name: str, st: dict) -> str:
    return (f"{name}: server_id={st['server_id']} read_only={st['read_only']} binlog={st['gtid_binlog_pos'] or '-'} "
            f"slave_pos={st['gtid_slave_pos'] or '-'}" + (f" IO={st['io']} SQL={st['sql']} SBM={st['sbm']}" if st["channels"] else ""))


async def wait_gtid(ctx: JobContext, m: dict, pos: str, timeout: int = WAIT_GTID_S) -> bool:
    if not pos:
        return True
    r = await admin(ctx, m, (f"SELECT MASTER_GTID_WAIT(%s, %s)", (pos, timeout)), timeout=timeout + 10)
    return str(r[0].rows[0][0]) == "0"


async def wait_threads(ctx: JobContext, m: dict, seconds: int = 30) -> dict:
    deadline = time.monotonic() + seconds
    while True:
        st = await node_status(ctx, m)
        if st["io"] == "Yes" and st["sql"] == "Yes":
            return st
        if st["last_sql_errno"] or (st["last_io_errno"] and time.monotonic() > deadline - seconds / 2):
            return st
        if time.monotonic() > deadline:
            return st
        await asyncio.sleep(2)


# ---------------------------------------------------------------------------------------------
# building blocks
# ---------------------------------------------------------------------------------------------

async def ensure_repl_accounts(ctx: JobContext, cluster_id: int, ms: list[dict]) -> str:
    """'dboc_repl'@'<peer ip>' on every node for every other node (any node may become the source)."""
    ref = repl_ref(cluster_id)
    pw = ctx.secrets.get(ref) if ctx.secrets.exists(ref) else None
    new = pw is None
    if new:
        pw = generate_password()
    ctx.redact(pw)
    h = adapter.sql_quote(adapter.native_password_hash(pw))
    done = []
    for m in ms:
        peers = [x for x in ms if x["id"] != m["id"]]
        sts = ["SET SESSION sql_log_bin=0"]
        for p in peers:
            ipq = adapter.sql_quote(adapter.validate_ident_host(p["address"]))
            sts += [f"CREATE USER IF NOT EXISTS 'dboc_repl'@{ipq} IDENTIFIED BY PASSWORD {h}",
                    f"ALTER USER 'dboc_repl'@{ipq} IDENTIFIED BY PASSWORD {h}",
                    f"GRANT REPLICATION SLAVE ON *.* TO 'dboc_repl'@{ipq}"]
        if peers:
            await admin(ctx, m, sts)
            done.append(f"{m['host_name']}←{','.join(p['address'] for p in peers)}")
    if new:
        ctx.secrets.put(ref, "db_password", pw)
    return "; ".join(done) + (" (신규 비밀번호 저장)" if new else " (기존 비밀번호)")


async def set_cnf_role(ctx: JobContext, m: dict, role: str) -> str:
    """Persist the role in 60-dboc.cnf (backup first): replica → read_only=ON; primary → no read_only line.
    Takes effect at the next restart; the live value is set separately with SET GLOBAL."""
    async with await ctx.engine.ssh.connect(host_row(ctx.db, m["host_id"]), log=ctx.log) as c:
        r = await c.run(f"cat {adapter.DBOC_CNF}", sudo=True, log=False)
        if not r.ok:
            raise StepFailed(f"{m['host_name']}: {adapter.DBOC_CNF} 읽기 실패", r.stderr)
        lines = [l for l in r.stdout.splitlines()
                 if not re.match(r"\s*(read_only|relay_log|relay_log_recovery)\s*=", l) and not l.startswith("# Replication (role:")]
        while lines and not lines[-1].strip():
            lines.pop()
        lines += ["", f"# Replication (role: {role})", "relay_log = mariadb-relay-bin", "relay_log_recovery = ON"]
        if role == "replica":
            lines.append("read_only = ON")
        new = "\n".join(lines) + "\n"
        if new == r.stdout:
            return f"{m['host_name']}: 설정 동일"
        ts = time.strftime("%Y%m%d-%H%M%S")
        await c.run(f"install -d -m 0700 {adapter.DBOC_BACKUP_DIR} && cp -p {adapter.DBOC_CNF} {adapter.DBOC_BACKUP_DIR}/60-dboc.cnf.{ts}", sudo=True)
        await c.write_file(adapter.DBOC_CNF, new, mode="0644")
    return f"{m['host_name']}: 60-dboc.cnf role={role} (이전 파일 {adapter.DBOC_BACKUP_DIR}/60-dboc.cnf.{ts})"


async def point_to(ctx: JobContext, m: dict, source: dict, *, slave_pos: str | None) -> dict:
    """(Re)point a node at `source` with GTID. slave_pos: set gtid_slave_pos first (seeded / demoted node);
    None keeps the node's own gtid_slave_pos (a replica that just changes source)."""
    pw = ctx.secrets.get(repl_ref(source["cluster_id"]))
    ctx.redact(pw)
    sts = ["SET SESSION sql_log_bin=0", "STOP ALL SLAVES", "SET GLOBAL read_only=ON"]
    if slave_pos is not None:
        sts.append((f"SET GLOBAL gtid_slave_pos=%s", (slave_pos,)))
    sts += [adapter.change_master_sql(host=source["address"], port=source["port"], password=pw), "START SLAVE"]
    await admin(ctx, m, sts)
    st = await wait_threads(ctx, m, 30)
    if st["io"] != "Yes" or st["sql"] != "Yes":
        raise StepFailed(f"{m['host_name']}: 복제 스레드가 시작되지 않았습니다 (IO={st['io']}, SQL={st['sql']})",
                         f"IO {st['last_io_errno']}: {st['last_io_error'] or '-'} / SQL {st['last_sql_errno']}: {st['last_sql_error'] or '-'}")
    ctx.log("info", _brief(m["host_name"], st) + f" SSL={st['ssl']} verify_cert={st['ssl_verify']}")
    return st


async def promote(ctx: JobContext, m: dict) -> dict:
    await admin(ctx, m, ["SET SESSION sql_log_bin=0", "STOP ALL SLAVES", "RESET SLAVE ALL", "SET GLOBAL read_only=OFF"])
    st = await node_status(ctx, m)
    if st["channels"] or str(st["read_only"]) not in ("0", "OFF"):
        raise StepFailed(f"{m['host_name']}: 승격 후 상태 이상 (채널 {len(st['channels'])}개, read_only={st['read_only']})")
    return st


async def _end_pending(ctx: JobContext, m: dict) -> None:
    """End a read_only statement of ours that still waits on the server: the client gave up on it, the server did not, and it
    would undo later whatever is set now."""
    r = await admin(ctx, m, "SELECT ID FROM information_schema.PROCESSLIST WHERE USER='dboc_admin' AND ID<>CONNECTION_ID() "
                            "AND INFO LIKE 'SET GLOBAL read_only=%'", log=False)
    for row in r[0].rows:
        try:
            await admin(ctx, m, f"KILL {int(row[0])}")
        except StepFailed:
            pass                    # it ended by itself in the meantime


async def set_writable(ctx: JobContext, m: dict, on: bool, tries: int = 3) -> None:
    """read_only OFF/ON, confirmed by reading it back. Raises StepFailed when the node's state is not known to be the wanted one."""
    for left in range(tries - 1, -1, -1):
        try:
            await _end_pending(ctx, m)
            r = await admin(ctx, m, [f"SET GLOBAL read_only={'OFF' if on else 'ON'}", "SELECT @@read_only"])
            if (str(r[1].rows[0][0]) in ("0", "OFF")) == on:
                return
            raise StepFailed(f"{m['host_name']}: read_only가 {r[1].rows[0][0]}로 읽힙니다")
        except StepFailed:
            if not left:
                raise
            await asyncio.sleep(2)


async def write_probe(ctx: JobContext, m: dict) -> str:
    """Prove the node accepts writes and they reach the binlog (dboc_meta.deploy_check)."""
    import secrets as pysecrets
    tok = pysecrets.token_hex(16)
    r = await admin(ctx, m, [("INSERT INTO dboc_meta.deploy_check(token, job_id) VALUES (%s, %s)", (tok, ctx.job_id or 0)),
                             "SELECT @@gtid_binlog_pos"])
    return r[1].rows[0][0]


# ---- consistency: GTID wait + CHECKSUM TABLE on every node ----------------------------------

async def consistency(ctx: JobContext, primary: dict, replicas: list[dict], attempts: int = 3) -> dict:
    tabs = await admin(ctx, primary, "SELECT TABLE_SCHEMA, TABLE_NAME FROM information_schema.TABLES WHERE TABLE_TYPE='BASE TABLE' "
                                     "AND TABLE_SCHEMA NOT IN ('mysql','information_schema','performance_schema','sys') "
                                     "ORDER BY 1, 2", log=False)
    # the heartbeat row changes every few seconds by design; it is compared by the lag monitor instead
    # names come back from the server: kept as data, quoted with adapter.qualified() wherever they enter SQL
    tables = [f"{s}.{t}" for s, t in tabs[0].rows if not (s == "dboc_meta" and t == "heartbeat") and "." not in s]
    if not tables:
        return {"tables": [], "verdict": "no-tables"}
    ident = ", ".join(adapter.qualified(*t.split(".", 1)) for t in tables)
    pending, result = list(tables), {}
    for attempt in range(1, attempts + 1):
        pos = (await admin(ctx, primary, "SELECT @@gtid_binlog_pos", log=False))[0].rows[0][0]
        cs_p = {f"{r[0]}": r[1] for r in (await admin(ctx, primary, f"CHECKSUM TABLE {ident}", log=False))[0].rows}
        pos2 = (await admin(ctx, primary, "SELECT @@gtid_binlog_pos", log=False))[0].rows[0][0]
        per = {}
        for rp in replicas:
            ok = await wait_gtid(ctx, rp, pos2, 30)
            cs_r = {f"{r[0]}": r[1] for r in (await admin(ctx, rp, f"CHECKSUM TABLE {ident}", log=False))[0].rows}
            per[rp["host_name"]] = (ok, cs_r)
        still = []
        for t in pending:
            row = {"primary": cs_p.get(t), "nodes": {n: cs.get(t) for n, (_, cs) in per.items()},
                   "gtid_reached": {n: ok for n, (ok, _) in per.items()}, "attempt": attempt, "primary_pos": pos2}
            row["match"] = all(v == cs_p.get(t) for v in row["nodes"].values())
            result[t] = row
            if not row["match"]:
                still.append(t)
        ctx.log("info", f"체크섬 시도 {attempt}: {len(pending) - len(still)}/{len(pending)} 일치"
                        + (f", 불일치 {still}" if still else "") + f" (Primary GTID {pos}→{pos2})")
        pending = still
        if not pending:
            break
        await asyncio.sleep(2)
    verdict = "match" if not pending else "mismatch"
    return {"tables": result, "verdict": verdict, "mismatched": pending, "checked": len(tables)}


# ---------------------------------------------------------------------------------------------
# add-replica
# ---------------------------------------------------------------------------------------------

async def _add_plan(ctx: JobContext) -> dict:
    p, host = ctx.params, ctx.host
    if not host or not host["hostkey_public"]:
        raise PlanBlocked("대상 서버의 호스트 키를 먼저 신뢰해야 합니다.")
    cl = cluster_row(ctx.db, int(p.get("cluster_id") or 0))
    if cl["mode"] != "managed" or cl["topology"] not in ("standalone", "replication"):
        raise PlanBlocked("DBOC가 관리하는 Standalone/Replication 클러스터에만 Replica를 추가할 수 있습니다 (가져온 클러스터는 관찰 전용).")
    ms = members(ctx.db, cl["id"])
    prim = primary_of(ctx.db, cl, ms)
    if not prim:
        raise PlanBlocked("현재 Primary를 확정할 수 없습니다.")
    retry = bool(p.get("deployment_uuid"))
    mine = next((m for m in ms if m["host_id"] == host["id"]), None)
    if mine and not retry:
        raise PlanBlocked("이 서버는 이미 클러스터 구성원입니다.")
    unfinished(ctx.db.one("SELECT desired_json FROM services WHERE host_id=? AND kind='mariadb'", (host["id"],)))
    if not mine and ctx.db.one("SELECT 1 AS x FROM services WHERE host_id=?", (host["id"],)):
        raise PlanBlocked("이 서버에는 다른 클러스터의 MariaDB 서비스가 있습니다.")
    # live primary check
    pst = await node_status(ctx, prim)
    if str(pst["read_only"]) not in ("0", "OFF"):
        raise PlanBlocked(f"Primary {prim['host_name']}가 read_only입니다 — 쓰기 원천이 아닙니다.")
    if str(pst["log_bin"]) not in ("1", "ON"):
        raise PlanBlocked("Primary에서 log_bin이 꺼져 있습니다.")
    series = str(pst["version"]).split("-")[0].rsplit(".", 1)[0]
    p["series"] = series if series in adapter.SUPPORTED_SERIES else adapter.DEFAULT_SERIES
    # new node: same live Preflight re-check as Standalone deploy
    facts = await gather_facts(ctx)
    ssh = await ctx.ssh()
    marker = await read_marker(ssh)
    others = [{"name": h["name"], "facts": jloads(h["facts_json"], {})}
              for h in ctx.db.all("SELECT name, facts_json FROM hosts WHERE id<>?", (host["id"],))]
    checks = evaluate(facts, others=others, controller=controller_identity(), repo_http=None, managed_service=False)
    owned = marker is not None and marker.get("deployment_uuid") == p.get("deployment_uuid")
    blocks = [c for c in checks if c["status"] == "block" and not (c["id"] == "existing_db" and owned)]
    if marker and not owned:
        blocks.append({"title": "다른 DBOC 배포의 마커", "detail": f"{MARKER}: {marker}"})
    if blocks:
        raise PlanBlocked("Preflight 차단 항목이 있어 계획을 만들 수 없습니다.", [f"{b['title']}: {b['detail']}" for b in blocks])
    support = adapter.OS_SUPPORT.get((facts["os_id"], facts["os_version"]))
    from ..config import settings
    if not retry:
        p["deployment_uuid"] = str(uuid.uuid4())
        p["server_id"] = next_server_id(ctx.db)
    p.update(role="replica", cluster_name=cl["name"], port=int(p.get("port") or 3306), bind_address=host["address"],
             datadir=adapter.DEFAULT_DATADIR, codename=(support or {}).get("codename") or facts["os_codename"],
             buffer_pool=adapter.buffer_pool_bytes(facts["mem_kb"]), controller_ip=settings.controller_ip,
             gtid_domain_id=int(pst["gtid_domain_id"]), primary_service_id=prim["id"])
    dbs = await admin(ctx, prim, "SELECT SCHEMA_NAME FROM information_schema.SCHEMATA WHERE SCHEMA_NAME NOT IN "
                                 "('mysql','information_schema','performance_schema','sys') ORDER BY 1", log=False)
    dbl = [r[0] for r in dbs[0].rows]
    cnf = adapter.render_dboc_cnf(bind_address=p["bind_address"], port=p["port"], server_id=p["server_id"],
                                  gtid_domain_id=p["gtid_domain_id"], report_host=host["name"], datadir=p["datadir"],
                                  buffer_pool=p["buffer_pool"], role="replica")
    warn = [f"{c['title']}: {c['detail']}" for c in checks if c["status"] == "warn"]
    return {
        "summary": f"{cl['name']}: {host['name']}({host['address']})를 {prim['host_name']}의 Replica로 추가 (MariaDB {p['series']}, GTID 복제)",
        "target": {"host": host["name"], "address": host["address"], "os": facts.get("os_pretty")},
        "source": {"primary": prim["host_name"], "address": prim["address"], "gtid_binlog_pos": pst["gtid_binlog_pos"],
                   "server_id": pst["server_id"], "gtid_domain_id": pst["gtid_domain_id"]},
        "warnings": warn,
        "changes": [
            {"kind": "install", "detail": "Standalone 배포와 같은 단계: 저장소(서명 키 고정)·패키지·보안 초기화·DBOC 계정 (노드 로컬, binlog 미기록)"},
            {"kind": "file", "path": adapter.DBOC_CNF, "content": cnf},
            {"kind": "accounts", "detail": "dboc_repl@<피어 IP> — 모든 구성원에 서로의 IP로 생성 (REPLICATION SLAVE, 해시 전달, sql_log_bin=0)"},
            {"kind": "seed", "detail": f"Primary에서 mariadb-dump --single-transaction --gtid --master-data=2 (DB: {', '.join(dbl) or '없음'}) "
                                       "→ Controller 경유 스트림 → 새 노드에 적재 (sql_log_bin=0). 애플리케이션 계정은 SHOW CREATE USER로 복사"},
            {"kind": "replication", "detail": f"SET GLOBAL gtid_slave_pos=<덤프 GTID>; CHANGE MASTER TO {prim['address']}:{prim['port']} "
                                              "MASTER_USE_GTID=slave_pos, MASTER_SSL=1; START SLAVE"},
            {"kind": "verify", "detail": "IO/SQL 스레드, MASTER_GTID_WAIT로 GTID 도달, errant GTID 없음, 전체 테이블 CHECKSUM 비교"},
        ],
        "primary_impact": "Primary 데이터·설정 변경 없음. 덤프 시작 시 FLUSH TABLES WITH READ LOCK이 짧게 걸리고(GTID 고정), 덤프 동안 읽기 부하. "
                          "dboc_repl 계정만 추가(binlog 미기록).",
        "data_impact": "새 노드는 신규 설치 (기존 DB 없음 확인). Primary 데이터는 읽기만 합니다.",
        "identity": {"server_id": p["server_id"], "gtid_domain_id": p["gtid_domain_id"], "report_host": host["name"],
                     "domain_policy": "클러스터 하나 = 쓰기 원천 하나 = GTID 도메인 하나 (Primary의 도메인을 공유)"},
    }


def _add_steps(ctx: JobContext) -> list[Step]:
    p = ctx.params
    base = {s.key: s for s in deploy_steps(ctx)}

    async def model(ctx: JobContext):
        h = ctx.host
        cid = int(p["cluster_id"])
        with ctx.db.transaction() as db:
            c = db.one("SELECT * FROM clusters WHERE id=?", (cid,))
            d = jloads(c["desired_json"], {}) or {}
            d.update(topology="replication", primary_service_id=p["primary_service_id"], gtid_domain_id=p["gtid_domain_id"])
            db.execute("UPDATE clusters SET topology='replication', desired_json=? WHERE id=?", (jdumps(d), cid))
            db.execute("UPDATE services SET desired_json=json_set(COALESCE(desired_json,'{}'), '$.role', 'primary') WHERE id=?",
                       (p["primary_service_id"],))
            s = db.one("SELECT id FROM services WHERE host_id=? AND kind='mariadb'", (h["id"],))
            sd = {"series": p["series"], "port": p["port"], "bind_address": p["bind_address"], "status": "deploying", "role": "replica"}
            if s:
                sid = s["id"]
                db.execute("UPDATE services SET desired_json=? WHERE id=?", (jdumps(sd), sid))
            else:
                sid = db.insert("INSERT INTO services(cluster_id, host_id, kind, port, datadir, server_id, gtid_domain_id, mode, "
                                "monitor_user, monitor_secret_ref, admin_user, admin_secret_ref, desired_json, created_at) "
                                "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                                (cid, h["id"], "mariadb", p["port"], p["datadir"], p["server_id"], p["gtid_domain_id"], "managed",
                                 "dboc_monitor", f"db:{p['deployment_uuid']}:dboc_monitor", "dboc_admin",
                                 f"db:{p['deployment_uuid']}:dboc_admin", jdumps(sd), time.time()))
            db.execute("UPDATE jobs SET cluster_id=? WHERE id=?", (cid, ctx.job_id))
        ctx.data.update(cluster_id=cid, service_id=sid)
        set_host_state(ctx.db, h["id"], "configuring", f"Replica 추가 작업 #{ctx.job_id}")
        return f"cluster #{cid} → topology=replication, service #{sid} (role replica, Desired 기록)"

    def me() -> dict:
        return next(m for m in members(ctx.db, int(p["cluster_id"])) if m["id"] == ctx.data["service_id"])

    def prim() -> dict:
        return next(m for m in members(ctx.db, int(p["cluster_id"])) if m["id"] == p["primary_service_id"])

    async def repl_accounts(ctx: JobContext):
        return await ensure_repl_accounts(ctx, int(p["cluster_id"]), members(ctx.db, int(p["cluster_id"])))

    async def seed(ctx: JobContext):
        target, source = me(), prim()
        st = await node_status(ctx, target)
        if st["channels"]:
            ctx.data["seed_pos"] = None
            return f"이미 복제 채널이 있음 (재시도) — 시딩 건너뜀: {_brief(target['host_name'], st)}"
        if st["gtid_binlog_pos"]:
            raise StepFailed(f"새 노드의 binlog에 이미 트랜잭션이 있습니다 ({st['gtid_binlog_pos']}) — errant GTID 위험으로 중단",
                             "노드에서 sql_log_bin=1 상태로 쓰기가 있었습니다. 원인을 확인하세요.")
        user_dbs = await admin(ctx, target, "SELECT s.SCHEMA_NAME, COUNT(t.TABLE_NAME) FROM information_schema.SCHEMATA s "
                                            "LEFT JOIN information_schema.TABLES t ON t.TABLE_SCHEMA=s.SCHEMA_NAME WHERE s.SCHEMA_NAME NOT IN "
                                            "('mysql','information_schema','performance_schema','sys') GROUP BY 1", log=False)
        nonempty = [f"{r[0]}({r[1]})" for r in user_dbs[0].rows if int(r[1]) > 0]
        if nonempty:
            raise StepFailed(f"새 노드에 이미 테이블이 있습니다: {nonempty} — 덮어쓰지 않고 중단")
        dbs = [r[0] for r in (await admin(ctx, source, "SELECT SCHEMA_NAME FROM information_schema.SCHEMATA WHERE SCHEMA_NAME NOT IN "
                                                       "('mysql','information_schema','performance_schema','sys') ORDER BY 1", log=False))[0].rows]
        from ..config import settings
        tmp = settings.data_dir / "tmp"
        tmp.mkdir(mode=0o700, exist_ok=True)
        dump = tmp / f"seed-job{ctx.job_id}.sql.gz"
        try:
            src_host = host_row(ctx.db, source["host_id"])
            async with await ctx.engine.ssh.connect(src_host, log=ctx.log) as c:
                unsafe = [x for x in dbs if not adapter.SAFE_DB_RE.match(x)]
                if unsafe:
                    raise StepFailed(f"시딩할 수 없는 DB 이름(영문/숫자/_/$ 외 문자): {unsafe}")
                cmd = ("set -o pipefail; mariadb-dump --single-transaction --gtid --master-data=2 --routines --events --triggers "
                       "--hex-blob --default-character-set=utf8mb4 --databases " + " ".join(q(d) for d in dbs) + " | gzip -c")
                d = await c.download(f"bash -c {q(cmd)}", dump, sudo=True)
            if d["exit"] != 0:
                raise StepFailed("Primary 덤프 실패", d["stderr"][-800:])
            # 11.8 prints the snapshot GTID as a *deferred* comment at the end of the dump: scan it all, keep the last.
            pos = None
            with gzip.open(dump, "rt", errors="replace") as f:
                for line in f:
                    if line.startswith("-- SET GLOBAL gtid_slave_pos="):
                        mm = re.search(r"gtid_slave_pos='([0-9,\-]*)'", line)
                        pos = mm.group(1) if mm else pos
            if pos is None:
                raise StepFailed("덤프에서 GTID 위치(-- SET GLOBAL gtid_slave_pos=…)를 찾지 못했습니다")
            ctx.data["seed_pos"] = pos
            ctx.log("info", f"덤프 GTID 위치: {pos} ({d['size']} bytes gzip, sha256 {d['sha256'][:16]}…, DB: {', '.join(dbs)})")
            # application accounts (not system/DBOC ones): copy definitions, node-local
            users = (await admin(ctx, source, "SELECT User, Host FROM mysql.user WHERE is_role='N' AND User NOT IN (" +
                                 ",".join(adapter.sql_quote(u) for u in adapter.SYSTEM_USERS) + ")", log=False))[0].rows
            copied = []
            for u, hst in users:
                ident = f"{adapter.sql_quote(u)}@{adapter.sql_quote(hst)}"
                r = await admin(ctx, source, [f"SHOW CREATE USER {ident}", f"SHOW GRANTS FOR {ident}"], log=False)
                stmts = ["SET SESSION sql_log_bin=0", r[0].rows[0][0]] + [g[0] for g in r[1].rows]
                await admin(ctx, target, stmts, log=False)
                copied.append(f"{u}@{hst}")
            if copied:
                ctx.log("info", f"애플리케이션 계정 복사(정의·권한, 해시 그대로): {copied}")
        except BaseException:
            dump.unlink(missing_ok=True)
            raise
        ssh = await ctx.ssh()
        load = 'set -o pipefail; { echo "SET SESSION sql_log_bin=0;"; gunzip -c; } | mariadb --batch'
        try:
            r = await ssh.upload(f"bash -c {q(load)}", dump, sudo=True)
        finally:
            dump.unlink(missing_ok=True)
        if not r.ok:
            raise StepFailed("새 노드에 덤프 적재 실패", r.stderr[-800:])
        st = await node_status(ctx, target)
        if st["gtid_binlog_pos"]:
            raise StepFailed(f"적재 후 새 노드 binlog에 GTID가 생겼습니다({st['gtid_binlog_pos']}) — errant 위험으로 중단")
        return f"GTID {pos}까지의 스냅샷 적재 (DB {len(dbs)}개, 계정 {len(copied)}개), 새 노드 binlog 깨끗함"

    async def start_repl(ctx: JobContext):
        target, source = me(), prim()
        st = await node_status(ctx, target)
        if st["channels"] and st["io"] == "Yes" and st["sql"] == "Yes" and st["master_host"] == source["address"]:
            return f"이미 복제 중 (변경 없음): {_brief(target['host_name'], st)}"
        pos = ctx.data.get("seed_pos")
        st = await point_to(ctx, target, source, slave_pos=pos)
        return f"{target['host_name']} → {source['host_name']} IO=Yes SQL=Yes (SSL={st['ssl']}, 인증서 검증={st['ssl_verify']})"

    async def verify(ctx: JobContext):
        target, source = me(), prim()
        pos = (await admin(ctx, source, "SELECT @@gtid_binlog_pos", log=False))[0].rows[0][0]
        if not await wait_gtid(ctx, target, pos, WAIT_GTID_S):
            raise StepFailed(f"{WAIT_GTID_S}초 안에 Primary GTID {pos}에 도달하지 못했습니다")
        st = await node_status(ctx, target)
        pst = await node_status(ctx, source)
        problems = []
        if str(st["read_only"]) not in ("1", "ON"):
            problems.append("read_only가 켜져 있지 않음")
        err = adapter.errant_gtids(st["gtid_binlog_state"], int(st["server_id"]), pst["gtid_binlog_state"])
        if err:
            problems.append(f"errant GTID {err}")
        if problems:
            raise StepFailed("검증 실패: " + "; ".join(problems))
        cons = await consistency(ctx, source, [target])
        ctx.result["consistency"] = cons
        if cons["verdict"] == "mismatch":
            raise StepFailed(f"체크섬 불일치 테이블: {cons['mismatched']}")
        ctx.result["replication"] = {"primary": pst["gtid_binlog_pos"], "replica_slave_pos": st["gtid_slave_pos"],
                                     "io": st["io"], "sql": st["sql"], "ssl": st["ssl"], "ssl_verify": st["ssl_verify"]}
        return (f"GTID {pos} 도달, read_only=ON, errant 없음, 테이블 {cons['checked']}개 CHECKSUM 일치 "
                f"(Primary {pst['gtid_binlog_pos']} / Replica slave_pos {st['gtid_slave_pos']})")

    async def finalize(ctx: JobContext):
        cid = int(p["cluster_id"])
        sid = ctx.data["service_id"]
        with ctx.db.transaction() as db:
            db.execute("UPDATE services SET desired_json=json_set(desired_json, '$.status', 'deployed') WHERE id=?", (sid,))
            db.execute("DELETE FROM replication_links WHERE target_service_id=?", (sid,))
            db.execute("INSERT INTO replication_links(cluster_id, source_service_id, target_service_id, channel, desired_json) VALUES (?,?,?,?,?)",
                       (cid, p["primary_service_id"], sid, "", jdumps({"gtid": "slave_pos", "ssl": True, "job": ctx.job_id})))
        set_host_state(ctx.db, ctx.host["id"], "operational", f"Replica 추가 작업 #{ctx.job_id} 검증 통과")
        ctx.result.update(cluster_id=cid, service_id=sid)
        return "링크 등록, 호스트 '운영', 하트비트·지연 수집 대상"

    return [
        Step("model", "토폴로지 모델 갱신 (Desired: Replica 추가)", model),
        base["ownership"], base["apt_lock"], base["repo"], base["apt_update"], base["install"],
        base["configure"], base["service"], base["security"], base["accounts"], base["firewall"],
        Step("repl_accounts", "복제 계정 dboc_repl (모든 구성원, 피어 IP 제한)", repl_accounts),
        Step("seed", "Primary 스냅샷으로 시딩 (GTID 위치 기록)", seed),
        Step("start_repl", "GTID 복제 시작 (MASTER_USE_GTID=slave_pos, SSL)", start_repl),
        Step("verify", "검증 (GTID 도달·read_only·errant·CHECKSUM)", verify, verify=True),
        Step("finalize", "링크 등록·운영 상태 전환", finalize, verify=True),
    ]


async def _add_failure(ctx: JobContext):
    if ctx.host and ctx.data.get("service_id"):
        stop = ctx.result.get("stopped_at") or {}
        set_host_state(ctx.db, ctx.host["id"], "failed",
                       f"Replica 추가 #{ctx.job_id} 실패 — 정지 지점: {stop.get('title')}. 같은 작업을 재시도하면 완료 단계는 건너뜁니다.")
        ctx.db.execute("UPDATE services SET desired_json=json_set(desired_json, '$.status', 'deploy-failed') WHERE id=?",
                       (ctx.data["service_id"],))


ADD_REPLICA = JobDefinition(
    type="add-replica", plan=_add_plan, steps=_add_steps,
    title=lambda ctx: f"Replica 추가: {ctx.host['name']} → {ctx.params.get('cluster_name') or '클러스터'}",
    risk="medium", requires_approval=True, changes_remote=True, on_failure=_add_failure,
)


# ---------------------------------------------------------------------------------------------
# consistency check (read-only)
# ---------------------------------------------------------------------------------------------

async def _check_plan(ctx: JobContext) -> dict:
    cl = cluster_row(ctx.db, int(ctx.params.get("cluster_id") or 0))
    ms = members(ctx.db, cl["id"])
    prim = primary_of(ctx.db, cl, ms)
    reps = [m for m in ms if prim and m["id"] != prim["id"] and m["desired"].get("role") == "replica"]
    if cl["topology"] != "replication" or not prim or not reps:
        raise PlanBlocked("Primary와 Replica가 있는 복제 클러스터에서만 실행할 수 있습니다.")
    ctx.params["cluster_name"] = cl["name"]
    return {"summary": f"{cl['name']}: 복제 상태·GTID·전체 테이블 CHECKSUM 비교 (읽기 전용)",
            "nodes": [m["host_name"] for m in ms],
            "method": "Primary GTID 기록 → CHECKSUM TABLE → 각 Replica MASTER_GTID_WAIT로 같은 위치 도달 후 CHECKSUM → 비교. "
                      "불일치 테이블은 최대 3회 재시도(쓰기 중인 테이블 구분). dboc_meta.heartbeat는 설계상 계속 바뀌므로 제외.",
            "data_impact": "없음 (읽기만)"}


def _check_steps(ctx: JobContext) -> list[Step]:
    p = ctx.params

    async def status(ctx: JobContext):
        cl = cluster_row(ctx.db, int(p["cluster_id"]))
        ms = members(ctx.db, cl["id"])
        prim = primary_of(ctx.db, cl, ms)
        pst = await node_status(ctx, prim)
        out, problems = {}, []
        for m in ms:
            st = pst if m["id"] == prim["id"] else await node_status(ctx, m)
            ctx.log("info", _brief(m["host_name"], st))
            item = {k: st[k] for k in ("server_id", "read_only", "gtid_binlog_pos", "gtid_slave_pos", "io", "sql", "sbm",
                                       "last_io_error", "last_sql_error", "ssl", "ssl_verify")}
            if m["id"] != prim["id"]:
                item["gtid_behind"] = adapter.gtid_behind(pst["gtid_binlog_pos"], st["gtid_slave_pos"])
                item["errant"] = adapter.errant_gtids(st["gtid_binlog_state"], int(st["server_id"]), pst["gtid_binlog_state"])
                if st["io"] != "Yes" or st["sql"] != "Yes":
                    problems.append(f"{m['host_name']}: IO={st['io']} SQL={st['sql']}")
                if item["errant"]:
                    problems.append(f"{m['host_name']}: errant {item['errant']}")
            out[m["host_name"]] = item
        ctx.result["status"] = out
        ctx.data.update(prim=prim, reps=[m for m in ms if m["id"] != prim["id"]])
        if problems:
            ctx.result["problems"] = problems
        return "복제 정상" if not problems else "문제: " + "; ".join(problems)

    async def checksum(ctx: JobContext):
        ok_reps = [m for m in ctx.data["reps"] if ctx.result["status"][m["host_name"]]["sql"] == "Yes"]
        if not ok_reps:
            raise StepFailed("SQL 스레드가 동작하는 Replica가 없어 비교할 수 없습니다")
        cons = await consistency(ctx, ctx.data["prim"], ok_reps)
        ctx.result["consistency"] = cons
        if cons["verdict"] == "mismatch":
            raise StepFailed(f"체크섬 불일치(재시도 후에도 지속): {cons['mismatched']}",
                             "쓰기가 계속되는 테이블이면 쓰기를 멈춘 뒤 다시 검사하세요. 지속되면 Replica 재시딩이 필요합니다.")
        return f"테이블 {cons['checked']}개 모두 CHECKSUM 일치 ({', '.join(m['host_name'] for m in ok_reps)})"

    return [Step("status", "복제 상태·GTID·errant 확인", status), Step("checksum", "테이블 CHECKSUM 비교", checksum, verify=True)]


REPL_CHECK = JobDefinition(
    type="repl-check", plan=_check_plan, steps=_check_steps,
    title=lambda ctx: f"복제 일관성 검사: {ctx.params.get('cluster_name')}",
    risk="low", requires_approval=False, changes_remote=False,
)


# ---------------------------------------------------------------------------------------------
# repl-apply: pause / resume applying on one replica (phase 4). Maintenance action and the real-node way to
# create replication lag for verifying lag-aware routing. Changes no data; the IO thread keeps receiving, so
# nothing is lost and resume catches up from the relay log.

async def _apply_plan(ctx: JobContext) -> dict:
    p = ctx.params
    cl = cluster_row(ctx.db, int(p.get("cluster_id") or 0))
    if cl["topology"] != "replication":
        raise PlanBlocked("복제 클러스터의 Replica에서만 합니다.")
    ms = members(ctx.db, cl["id"])
    m = next((x for x in ms if x["id"] == p.get("service_id")), None)
    prim = primary_of(ctx.db, cl, ms)
    if not m or not prim or m["id"] == prim["id"] or m["desired"].get("role") != "replica":
        raise PlanBlocked("Replica 구성원을 고르세요 (Primary·격리 노드 불가).")
    if p.get("action") not in ("pause", "resume"):
        raise PlanBlocked("action은 pause|resume")
    st = await node_status(ctx, m)
    if p["action"] == "pause" and st["sql"] != "Yes":
        raise PlanBlocked(f"{m['host_name']}: SQL 스레드가 이미 멈춰 있습니다 (SQL={st['sql']}).")
    if p["action"] == "resume" and st["sql"] == "Yes":
        raise PlanBlocked(f"{m['host_name']}: 이미 적용 중입니다.")
    if p["action"] == "resume" and st["last_sql_errno"]:
        raise PlanBlocked(f"{m['host_name']}: SQL 오류 {st['last_sql_errno']}로 멈춘 상태입니다 — 단순 재개 대상이 아닙니다.", [st["last_sql_error"] or ""])
    ctx.host = host_row(ctx.db, m["host_id"])
    p.update(cluster_name=cl["name"], node=m["host_name"])
    notes = []
    if p["action"] == "pause":
        notes = ["IO 스레드는 계속 받으므로 데이터 손실은 없습니다. 멈춘 동안 이 노드의 데이터는 점점 오래됩니다(지연 증가).",
                 "접속 계층(ProxySQL)이 있으면 지연 기준(max_lag)에 따라 이 노드를 읽기에서 뺍니다 — 이 작업으로 그 동작을 확인할 수 있습니다.",
                 "멈춘 채로 두면 Failover 후보 판단·백업 원천 선택에서 제외됩니다. 끝나면 '적용 재개'를 실행하세요."]
    return {"summary": f"{m['host_name']} 복제 적용 {'일시 중지 (STOP SLAVE SQL_THREAD)' if p['action'] == 'pause' else '재개 (START SLAVE SQL_THREAD)'}",
            "state": {"io": st["io"], "sql": st["sql"], "sbm": st["sbm"]},
            "changes": [{"kind": "sql", "detail": f"{'STOP' if p['action'] == 'pause' else 'START'} SLAVE SQL_THREAD ({m['host_name']})"}],
            "data_impact": "없음", "downtime": "없음 (Primary 쓰기 영향 없음)", "notes": notes}


def _apply_steps(ctx: JobContext) -> list[Step]:
    p = ctx.params

    def node():
        return next(x for x in members(ctx.db, int(p["cluster_id"])) if x["id"] == p["service_id"])

    async def act(ctx: JobContext):
        m = node()
        await admin(ctx, m, "STOP SLAVE SQL_THREAD" if p["action"] == "pause" else "START SLAVE SQL_THREAD")
        d = dict(m["desired"])
        if p["action"] == "pause":
            d["apply_paused"] = {"at": time.time(), "job": ctx.job_id}
        else:
            d.pop("apply_paused", None)
        ctx.db.execute("UPDATE services SET desired_json=? WHERE id=?", (jdumps(d), m["id"]))
        return f"{m['host_name']}: {'적용 중지' if p['action'] == 'pause' else '적용 재개'}"

    async def verify(ctx: JobContext):
        m = node()
        if p["action"] == "pause":
            st = await node_status(ctx, m)
            if st["sql"] == "Yes" or st["io"] != "Yes":
                raise StepFailed(f"기대 IO=Yes SQL=No, 실제 IO={st['io']} SQL={st['sql']}")
            return f"IO=Yes SQL=No (수신 계속, 적용 중지), SBM={st['sbm']}"
        cl = cluster_row(ctx.db, int(p["cluster_id"]))
        prim = primary_of(ctx.db, cl, members(ctx.db, cl["id"]))
        pos = (await admin(ctx, prim, "SELECT @@gtid_binlog_pos", log=False))[0].rows[0][0]
        if not await wait_gtid(ctx, m, pos, 120):
            raise StepFailed(f"120초 안에 Primary 위치 {pos}에 도달하지 못했습니다")
        st = await node_status(ctx, m)
        return f"IO={st['io']} SQL={st['sql']}, Primary 위치 {pos}까지 적용 완료"

    return [Step("apply", "SQL 스레드 조작", act), Step("verify", "검증 (스레드 상태·따라잡기)", verify, verify=True)]


REPL_APPLY = JobDefinition(
    type="repl-apply", plan=_apply_plan, steps=_apply_steps,
    title=lambda ctx: f"복제 적용 {'일시 중지' if ctx.params.get('action') == 'pause' else '재개'}: {ctx.params.get('node')}",
    risk="medium", requires_approval=True, changes_remote=True,
)


# ---------------------------------------------------------------------------------------------
# switchover (planned, no data loss — proven by GTID wait before promotion)
# ---------------------------------------------------------------------------------------------

async def _switch_plan(ctx: JobContext) -> dict:
    p = ctx.params
    cl = cluster_row(ctx.db, int(p.get("cluster_id") or 0))
    ms = members(ctx.db, cl["id"])
    prim = primary_of(ctx.db, cl, ms)
    cand = next((m for m in ms if m["id"] == int(p.get("candidate_service_id") or 0)), None)
    if cl["topology"] != "replication" or not prim:
        raise PlanBlocked("복제 클러스터가 아닙니다.")
    if not cand or cand["id"] == prim["id"]:
        raise PlanBlocked("승격 후보는 현재 Primary가 아닌 Replica여야 합니다.")
    p["host_id"] = cand["host_id"]
    ctx.host = host_row(ctx.db, cand["host_id"])
    pst = await node_status(ctx, prim)
    reasons = []
    if str(pst["read_only"]) not in ("0", "OFF"):
        reasons.append(f"현재 Primary {prim['host_name']}가 이미 read_only")
    sts, warnings = {}, []
    for m in ms:
        if m["id"] == prim["id"]:
            continue
        if m["desired"].get("role") == "fenced" and m["id"] != cand["id"]:
            warnings.append(f"{m['host_name']}는 격리된 서버라 건너뜁니다 — 전환 뒤에도 격리된 채로 남고, '재합류'로만 돌아옵니다.")
            continue
        try:
            sts[m["id"]] = await node_status(ctx, m)
        except StepFailed as e:
            if m["id"] == cand["id"]:
                reasons.append(str(e))
            else:
                warnings.append(f"{m['host_name']}에 연결되지 않습니다 — 이 서버는 건너뛰고 전환합니다. 돌아오면 '재합류'로 새 Primary에 연결하세요. ({e})")
    cst = sts.get(cand["id"])
    if cst:
        if cst["io"] != "Yes" or cst["sql"] != "Yes":
            reasons.append(f"후보 {cand['host_name']} 복제 스레드 IO={cst['io']} SQL={cst['sql']}")
        if cst["master_host"] != prim["address"]:
            reasons.append(f"후보가 현재 Primary가 아닌 {cst['master_host']}에서 복제 중")
        err = adapter.errant_gtids(cst["gtid_binlog_state"], int(cst["server_id"]), pst["gtid_binlog_state"])
        if err:
            reasons.append(f"후보에 errant GTID {err}")
        behind = adapter.gtid_behind(pst["gtid_binlog_pos"], cst["gtid_slave_pos"])
        if behind is not None and behind > 10000:
            reasons.append(f"후보 지연이 큼 (GTID {behind}건 뒤)")
    from ..proxysql.jobs import layers_of
    for layer in layers_of(ctx.db, cl["id"]):
        if cand["id"] in (layer["desired"].get("drained") or []):
            reasons.append(f"후보 {cand['host_name']}는 접속 계층 '{layer['name']}'에서 드레인(사용 중지) 상태 — 전환하면 그 계층에 쓰기 대상이 없습니다. 먼저 '복귀(ONLINE)'하세요")
    if reasons:
        raise PlanBlocked("Switchover 사전 조건 불충족", reasons)
    others = [m for m in ms if m["id"] not in (prim["id"], cand["id"])]
    p.update(cluster_name=cl["name"], old_primary_service_id=prim["id"])
    return {
        "summary": f"{cl['name']}: Primary {prim['host_name']} → {cand['host_name']} 계획 전환",
        "warnings": warnings,
        "current": {"primary": prim["host_name"], "gtid_binlog_pos": pst["gtid_binlog_pos"],
                    "candidate_slave_pos": cst["gtid_slave_pos"], "candidate_gtid_behind": adapter.gtid_behind(pst["gtid_binlog_pos"], cst["gtid_slave_pos"])},
        "changes": [
            {"kind": "freeze", "detail": f"{prim['host_name']}: SET GLOBAL read_only=ON, GTID 위치 고정 확인 (쓰기 중단 시작)"},
            {"kind": "catch-up", "detail": f"{cand['host_name']}: MASTER_GTID_WAIT(고정 위치) — 도달하지 못하면 중단하고 read_only를 되돌림"},
            {"kind": "promote", "detail": f"{cand['host_name']}: STOP SLAVE, RESET SLAVE ALL, read_only=OFF, 60-dboc.cnf role=primary"},
            {"kind": "demote", "detail": f"{prim['host_name']}: gtid_slave_pos=자신의 binlog 위치, CHANGE MASTER → {cand['host_name']}, 60-dboc.cnf role=replica"},
        ] + [{"kind": "repoint", "detail": f"{m['host_name']}: CHANGE MASTER → {cand['host_name']} (slave_pos 유지)"} for m in others] + [
            {"kind": "verify", "detail": "새 Primary 쓰기 → 모든 노드 GTID 도달·스레드·read_only·errant 확인"}],
        "downtime": "쓰기 중단: read_only 설정부터 승격까지 (보통 수 초). 애플리케이션 연결 전환은 아직 자동화되지 않음 (ProxySQL은 4차) — 새 Primary 주소로 재연결 필요.",
        "data_impact": "데이터 손실 없음: 후보가 구 Primary의 마지막 GTID에 도달한 것을 확인한 뒤에만 승격합니다.",
        "notes": ["relay_log_recovery 등 시작 옵션은 각 노드의 다음 재시작 때 반영됩니다 (재시작하지 않음).",
                  "MariaDB의 READ ONLY ADMIN 권한 보유 계정(dboc_admin 포함)은 read_only를 우회할 수 있습니다 — DBOC 하트비트는 read_only=0일 때만 기록하도록 조건을 둡니다."],
    }


def _switch_steps(ctx: JobContext) -> list[Step]:
    p = ctx.params

    def ms_():
        cl = cluster_row(ctx.db, int(p["cluster_id"]))
        ms = members(ctx.db, cl["id"])
        return ms, next(m for m in ms if m["id"] == p["old_primary_service_id"]), next(m for m in ms if m["id"] == int(p["candidate_service_id"]))

    async def precheck(ctx: JobContext):
        ms, old, cand = ms_()
        cst = await node_status(ctx, cand)
        if cst["io"] != "Yes" or cst["sql"] != "Yes" or cst["master_host"] != old["address"]:
            raise StepFailed(f"후보 상태 변화: IO={cst['io']} SQL={cst['sql']} source={cst['master_host']}")
        for m in ms:                # found out here, before writes stop: waiting for a dead server must not lengthen the stop
            if m["desired"].get("role") == "fenced":
                ctx.data.setdefault("away", {})[m["id"]] = m["host_name"]
            elif m["id"] not in (old["id"], cand["id"]):
                try:
                    await node_status(ctx, m)
                except StepFailed as e:
                    ctx.data.setdefault("away", {})[m["id"]] = m["host_name"]
                    ctx.log("warn", f"{m['host_name']}에 연결되지 않아 건너뜁니다: {e}")
        return _brief(cand["host_name"], cst) + (f"; 건너뛰는 서버 {list(ctx.data['away'].values())}" if ctx.data.get("away") else "")

    async def freeze(ctx: JobContext):
        ms, old, cand = ms_()
        ctx.data["frozen"] = True       # before the statement: without a reply it may still have been applied
        await admin(ctx, old, "SET GLOBAL read_only=ON")
        prev, stable_since = None, None
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline:
            pos = (await admin(ctx, old, "SELECT @@gtid_binlog_pos", log=False))[0].rows[0][0]
            if pos == prev:
                if time.monotonic() - stable_since >= 3:
                    ctx.data["freeze_pos"] = pos
                    return f"{old['host_name']} read_only=ON, GTID {pos} 3초간 고정"
            else:
                prev, stable_since = pos, time.monotonic()
            await asyncio.sleep(1)
        raise StepFailed("read_only 후에도 GTID가 계속 증가합니다 — READ ONLY ADMIN 권한 계정의 쓰기가 있습니다",
                         "해당 세션을 확인하세요. 작업은 실패 처리되고 구 Primary의 read_only는 되돌립니다.")

    async def catchup(ctx: JobContext):
        ms, old, cand = ms_()
        pos = ctx.data["freeze_pos"]
        if not await wait_gtid(ctx, cand, pos, WAIT_GTID_S):
            raise StepFailed(f"후보가 {WAIT_GTID_S}초 안에 {pos}에 도달하지 못했습니다 — 승격하지 않습니다")
        late = []
        for m in ms:
            if m["id"] not in (old["id"], cand["id"], *ctx.data.get("away", ())) and not await wait_gtid(ctx, m, pos, 30):
                late.append(m["host_name"])
        return f"후보 {cand['host_name']} {pos} 도달" + (f"; 도달 못한 Replica {late}(새 Primary에서 이어받음)" if late else "")

    async def do_promote(ctx: JobContext):
        ms, old, cand = ms_()
        ctx.data["own_before"] = _own_writes(await node_status(ctx, cand))
        ctx.data.update(promote_sent=True, no_cancel=True)      # before the statement, like frozen
        st = await promote(ctx, cand)
        ctx.data["promoted"] = True
        msg = await set_cnf_role(ctx, cand, "primary")
        ctx.data["cand_cnf"] = True
        return f"{cand['host_name']} 승격 (read_only=OFF, binlog {st['gtid_binlog_pos']}); {msg}"

    async def demote(ctx: JobContext):
        ms, old, cand = ms_()
        ost = await node_status(ctx, old)
        await point_to(ctx, old, cand, slave_pos=ost["gtid_binlog_pos"])
        msg = await set_cnf_role(ctx, old, "replica")
        ctx.data["demoted"] = True
        return f"{old['host_name']} → {cand['host_name']} 복제 (slave_pos={ost['gtid_binlog_pos']}); {msg}"

    async def repoint(ctx: JobContext):
        ms, old, cand = ms_()
        done = []
        for m in ms:
            if m["id"] in (old["id"], cand["id"], *ctx.data.get("away", ())):
                continue
            await point_to(ctx, m, cand, slave_pos=None)
            done.append(m["host_name"])
        return ("재지정: " + ", ".join(done)) if done else "다른 Replica 없음"

    async def model(ctx: JobContext):
        ms, old, cand = ms_()
        _set_primary_model(ctx.db, ctx.job_id, int(p["cluster_id"]), cand["id"], [m["id"] for m in ms if m["id"] != cand["id"]])
        _recorded(ctx)
        return f"Desired: Primary={cand['host_name']}"

    async def verify(ctx: JobContext):
        ms, old, cand = ms_()
        return await _verify_cluster(ctx, int(p["cluster_id"]))

    return [Step("precheck", "사전 확인 (후보 복제 상태)", precheck),
            Step("freeze", "구 Primary 쓰기 중지 (read_only)·GTID 고정", freeze),
            Step("catchup", "후보가 같은 GTID까지 적용 대기", catchup),
            Step("promote", "후보 승격", do_promote),
            Step("demote", "구 Primary를 새 Primary의 Replica로", demote),
            Step("repoint", "다른 Replica 재지정", repoint),
            Step("model", "토폴로지 모델 갱신", model),
            Step("verify", "검증 (쓰기→전 노드 GTID 도달·errant·read_only)", verify, verify=True)]


def _set_primary_model(db, job_id: int, cid: int, new_primary: int, replica_ids: list[int], fenced: int | None = None, rejoined: int | None = None):
    """fenced: this one becomes fenced. A node that already is stays so: only its own rejoin (`rejoined`) lifts it, because only that
    compares its history and writes read_only into its config file."""
    with db.transaction() as db:
        keep = {r["id"] for r in db.all("SELECT id FROM services WHERE cluster_id=? AND json_extract(desired_json, '$.role')='fenced'", (cid,))}
        keep = (keep | {fenced}) - {rejoined}
        c = db.one("SELECT desired_json FROM clusters WHERE id=?", (cid,))
        d = jloads(c["desired_json"], {}) or {}
        hist = d.get("primary_history", [])
        if d.get("primary_service_id") != new_primary:   # history records changes of primary only (rejoin keeps it)
            hist.append({"service_id": new_primary, "since": time.time(), "job": job_id})
        d.update(primary_service_id=new_primary, primary_history=hist[-20:])
        db.execute("UPDATE clusters SET desired_json=? WHERE id=?", (jdumps(d), cid))
        db.execute("UPDATE services SET desired_json=json_set(COALESCE(desired_json,'{}'), '$.role', 'primary') WHERE id=?", (new_primary,))
        db.execute("DELETE FROM replication_links WHERE cluster_id=?", (cid,))
        for r in replica_ids:
            if r in keep:
                db.execute("UPDATE services SET desired_json=json_set(COALESCE(desired_json,'{}'), '$.role', 'fenced') WHERE id=?", (r,))
                continue
            db.execute("UPDATE services SET desired_json=json_set(COALESCE(desired_json,'{}'), '$.role', 'replica') WHERE id=?", (r,))
            db.execute("INSERT INTO replication_links(cluster_id, source_service_id, target_service_id, channel, desired_json) VALUES (?,?,?,?,?)",
                       (cid, new_primary, r, "", jdumps({"gtid": "slave_pos", "ssl": True, "job": job_id})))


def _recorded(ctx: JobContext) -> None:
    """DBOC's record equals the servers again: a cancel may take effect from here on."""
    ctx.data["modeled"] = True
    ctx.data.pop("no_cancel", None)
    if ctx.data.get("away"):
        names = ", ".join(ctx.data["away"].values())
        ctx.result["left"] = list(ctx.data["away"].values())
        ctx.log("warn", f"연결되지 않아 건너뛴 서버가 있습니다. 다음 행동: {names}가 돌아오면 '재합류'로 새 Primary에 연결하세요.")


async def _verify_cluster(ctx: JobContext, cid: int, only: int | None = None) -> str:
    """only: check just this member (rejoin: other members may still wait for their own rejoin)."""
    cl = cluster_row(ctx.db, cid)
    ms = members(ctx.db, cid)
    prim = primary_of(ctx.db, cl, ms)
    pos = await write_probe(ctx, prim)
    pst = await node_status(ctx, prim)
    problems, ok = [], []
    if str(pst["read_only"]) not in ("0", "OFF"):
        problems.append(f"새 Primary read_only={pst['read_only']}")
    for m in ms:
        if m["id"] == prim["id"] or m["desired"].get("role") == "fenced" or m["id"] in ctx.data.get("away", ()) or only not in (None, m["id"]):
            continue
        if not await wait_gtid(ctx, m, pos, 30):
            problems.append(f"{m['host_name']}: {pos} 미도달")
            continue
        st = await node_status(ctx, m)
        err = adapter.errant_gtids(st["gtid_binlog_state"], int(st["server_id"]), pst["gtid_binlog_state"])
        if st["io"] != "Yes" or st["sql"] != "Yes" or st["master_host"] != prim["address"]:
            problems.append(f"{m['host_name']}: IO={st['io']} SQL={st['sql']} source={st['master_host']}")
        if str(st["read_only"]) not in ("1", "ON"):
            problems.append(f"{m['host_name']}: read_only 꺼짐")
        if err:
            problems.append(f"{m['host_name']}: errant {err}")
        ok.append(m["host_name"])
    if problems:
        raise StepFailed("검증 실패: " + "; ".join(problems))
    ctx.result["verified"] = {"primary": prim["host_name"], "probe_gtid": pos, "replicas": ok}
    msg = f"새 Primary {prim['host_name']} 쓰기 GTID {pos} → {', '.join(ok) or '(Replica 없음)'} 도달, 스레드·read_only·errant 정상"
    # the access layer (ProxySQL) is not part of the database change: record whether it followed, never fail on it
    from ..proxysql.jobs import proxy_follow
    try:
        pf = await proxy_follow(ctx, cid, prim["address"])
    except Exception as e:  # noqa: BLE001
        pf = {"error": str(e)}
    if pf:
        ctx.result["proxy_follow"] = pf
        msg += "; 접속 계층 " + ", ".join(
            (f"{n[7:]} 백엔드 상태 {v['changed']}" if n.startswith("status:") else
             f"{n}: {'writer 전환 확인' if v.get('followed') else '미확인 ' + str(v.get('writer') or v.get('error'))} ({v.get('seconds', '-')}초)")
            for n, v in pf.items() if isinstance(v, dict))
    return msg


def _own_writes(st: dict) -> dict:
    """GTIDs this node wrote itself (its own server_id): they change only when it accepts writes."""
    return {k: v for k, v in adapter.parse_gtid_state(st["gtid_binlog_state"]).items() if k[1] == int(st["server_id"])}


def _ended(ctx: JobContext) -> str:
    return "중단 요청으로 멈춤" if ctx.data.get("cancelled") else "실패"


def _names(db, job: dict) -> tuple[str, str]:
    """Host names of (old primary, candidate) of a switchover/failover job."""
    def name(sid):
        r = db.one("SELECT h.name FROM services s JOIN hosts h ON h.id=s.host_id WHERE s.id=?", (sid,))
        return r["name"] if r else f"서비스 #{sid}"
    return name(job["params"].get("old_primary_service_id")), name(job["params"].get("candidate_service_id"))


def _took_writes(cand: str) -> str:
    return (f"{cand}가 이미 승격되어 쓰기를 받은 것입니다. {cand}의 {adapter.DBOC_CNF}에서 read_only = ON 줄을 지우고 MariaDB를 다시 시작하면 "
            "DBOC가 새 Primary로 기록합니다.")


def _unknown_switch(old: str, cand: str, detail: str = "") -> tuple[str, str]:
    return (f"{cand}에 보낸 승격 명령의 결과를 확인하지 못했습니다{detail}. 두 노드가 함께 쓰기를 받지 않도록 구 Primary {old}는 읽기 전용으로 둡니다.",
            f"{cand}에 연결되면 — 쓰기 가능으로 관측되면 DBOC가 새 Primary로 기록합니다(클러스터 화면). 아니면 {cand}의 '재합류' 계획을 만드세요. "
            f"계획이 만들어지면 {old}의 MariaDB를 DBOC에서 다시 시작한 뒤 재합류를 승인하세요. "
            f"갈라진 이력으로 거부되면 {old}를 열지 마세요 — {_took_writes(cand)}")


def _unknown_failover(old: str, cand: str, detail: str = "") -> tuple[str, str]:
    return (f"{cand}에 보낸 승격 명령의 결과를 확인하지 못했습니다{detail}.",
            f"{cand}에 연결되면 — 쓰기 가능으로 관측되면 DBOC가 새 Primary로 기록합니다(클러스터 화면). 아니면 Failover 계획을 다시 만드세요. "
            f"errant GTID로 거부되면 {_took_writes(cand)} 그 전에 구 Primary {old}를 켜지 마세요.")


def _reopen_action(old: str) -> str:
    return f"{old}에 연결되면 {old}의 MariaDB를 DBOC에서 다시 시작하세요(서버 화면 → 서비스 다시 시작). 설정 파일대로 쓰기 가능으로 돌아옵니다."


async def _reopen(ctx: JobContext, old: dict, why: str) -> None:
    try:
        await set_writable(ctx, old, True)
    except StepFailed as e:
        ctx.attention(f"{why} — {old['host_name']}의 쓰기를 다시 열었는지 확인하지 못했습니다: {e}", _reopen_action(old["host_name"]))
        return
    ctx.log("warn", f"{why} — {old['host_name']} read_only=OFF 확인 (쓰기 재개).")


async def _done_but_unverified(ctx: JobContext, cand: dict) -> None:
    try:
        open_ = str((await node_status(ctx, cand))["read_only"]) in ("0", "OFF")
    except StepFailed:
        open_ = False
    if not open_:
        return ctx.attention(f"역할 전환은 끝났지만(DBOC 기록 Primary={cand['host_name']}) 지금 {cand['host_name']}에 쓸 수 없습니다.",
                             f"{cand['host_name']}의 MariaDB 상태를 확인해 DBOC에서 다시 시작하세요. 돌아오지 않으면 Failover 계획을 만드세요.")
    ctx.log("warn", f"역할 전환은 끝났고 DBOC 기록도 Primary={cand['host_name']}입니다. 마지막 검증만 마치지 못했습니다({_ended(ctx)}) — "
                    "'복제·일관성 점검'으로 확인하세요.")


def record_promotion(db, job_id: int, cid: int, cand_id: int, old_id: int, demoted: bool) -> None:
    """The candidate is the primary in fact: make DBOC's record say so. An old primary whose demotion did not finish is recorded as
    fenced — its config file may still start it writable, so only 'rejoin' may bring it back."""
    ids = [r["id"] for r in db.all("SELECT id FROM services WHERE cluster_id=? AND kind='mariadb' AND id<>?", (cid, cand_id))]
    _set_primary_model(db, job_id, cid, cand_id, ids, fenced=None if demoted else old_id)


async def _promotion_stays(ctx: JobContext, ms: list[dict], old: dict, cand: dict) -> None:
    """After the promotion nothing is taken back (the candidate accepts writes). Record it and list exactly what is left."""
    demoted = bool(ctx.data.get("demoted"))
    record_promotion(ctx.db, ctx.job_id, int(ctx.params["cluster_id"]), cand["id"], old["id"], demoted)
    left = [] if demoted else [old["host_name"]]
    for m in ms:
        if m["id"] in (old["id"], cand["id"]) or m["desired"].get("role") == "fenced":
            continue
        try:
            st = await node_status(ctx, m)
            follows = st["io"] == "Yes" and st["sql"] == "Yes" and st["master_host"] == cand["address"]
        except StepFailed:
            follows = False
        if not follows:
            left.append(m["host_name"])
    ctx.result["left"] = left
    from ..proxysql.jobs import sync_backends
    await sync_backends(ctx, int(ctx.params["cluster_id"]))
    try:
        now = "쓰기 가능 확인" if str((await node_status(ctx, cand))["read_only"]) in ("0", "OFF") else "지금은 읽기 전용"
    except StepFailed as e:
        now = f"지금은 연결되지 않음: {e}"
    action = f"{', '.join(left)}에 '재합류'를 실행하세요(한 대씩)." if left else "'복제·일관성 점검'으로 확인하세요."
    if not demoted:
        action += f" 그 전에는 {old['host_name']}의 MariaDB를 서버에서 직접 다시 시작하지 마세요 — 쓰기 가능으로 시작해 쓰기 노드가 둘이 될 수 있습니다."
    if not ctx.data.get("cand_cnf"):
        action += (f" {cand['host_name']}의 {adapter.DBOC_CNF}에 read_only = ON이 남아 있습니다 — 그 줄을 지우지 않으면 다시 시작한 뒤 쓰기가 막힙니다"
                   "(이미 막혔으면 줄을 지우고 다시 시작).")
    ctx.attention(f"승격 뒤 {_ended(ctx)} — Primary는 {cand['host_name']}({now})이고 DBOC 기록도 그렇게 고쳤습니다. "
                  f"연결을 마치지 못한 서버: {', '.join(left) or '없음'}.", action)


async def _switch_failure(ctx: JobContext):
    """At most one node may accept writes at any moment: the old primary is reopened only when the candidate is known to be closed."""
    d = ctx.data
    if not d.get("frozen"):
        return
    ms = members(ctx.db, int(ctx.params["cluster_id"]))
    old = next(m for m in ms if m["id"] == ctx.params["old_primary_service_id"])
    cand = next(m for m in ms if m["id"] == int(ctx.params["candidate_service_id"]))
    if d.get("modeled"):
        return await _done_but_unverified(ctx, cand)
    if d.get("promoted"):
        return await _promotion_stays(ctx, ms, old, cand)
    if not d.get("promote_sent"):
        return await _reopen(ctx, old, f"승격 전 {_ended(ctx)}")
    # sent, not acknowledged: it may have been applied, or may be applied later. Closing is safe in every case, reading alone is not.
    try:
        await set_writable(ctx, cand, False)
        st = await node_status(ctx, cand)
    except StepFailed as e:
        return ctx.attention(*_unknown_switch(old["host_name"], cand["host_name"], f" ({e})"))
    if _own_writes(st) == d["own_before"]:
        await _reopen(ctx, old, f"승격을 확인하지 못해 되돌림 ({cand['host_name']} read_only=ON 확인, 그 사이 받은 쓰기 없음)")
        if st["io"] != "Yes" or st["sql"] != "Yes":
            ctx.log("warn", f"다음 행동: {cand['host_name']}는 복제가 끊긴 상태입니다 — '재합류'로 다시 연결하세요.")
        return
    try:
        await set_writable(ctx, cand, True)
    except StepFailed as e:
        record_promotion(ctx.db, ctx.job_id, int(ctx.params["cluster_id"]), cand["id"], old["id"], demoted=False)
        return ctx.attention(f"{cand['host_name']}가 승격되어 쓰기를 받은 뒤 다시 열리지 않았습니다: {e}. 새 데이터가 있는 {cand['host_name']}를 Primary로 기록했습니다.",
                             f"{cand['host_name']}에서 SET GLOBAL read_only=OFF를 실행하고 {adapter.DBOC_CNF}의 read_only = ON 줄을 지우세요. "
                             f"{old['host_name']}는 열지 말고 그 뒤에 '재합류'하세요.")
    await _promotion_stays(ctx, ms, old, cand)


def _switch_interrupted(db, job: dict, started: set[str]):
    if "freeze" not in started or "model" in started:
        return None
    old, cand = _names(db, job)
    if "promote" in started:
        return _unknown_switch(old, cand)
    return f"Switchover가 승격 전에 멈췄습니다 — {old}의 쓰기가 멈춘 채일 수 있습니다(쓰기 가능한 노드 없음).", _reopen_action(old)


ROLE_JOBS = "('switchover','failover','rejoin','restore','galera-create')"     # jobs that stop or move writes


def open_action(db, cid: int) -> str | None:
    """The next action left by the last job that stopped or moved the cluster's writes. Only meaningful while no node is writable."""
    j = db.one(f"SELECT id, json_extract(result_json, '$.attention.action') AS action FROM jobs WHERE cluster_id=? AND type IN {ROLE_JOBS} "
               "AND started_at IS NOT NULL ORDER BY id DESC LIMIT 1", (cid,))
    return f"{j['action']} (작업 #{j['id']})" if j and j["action"] else None


def adopt_promotion(db, cid: int, writable, closed) -> dict | None:
    """The last role change ended early after its promotion was sent, and the servers now answer: record what they show.
    writable(service_id): observed after that job with read_only=OFF and no replication channel. closed(service_id, failover): observed
    read_only=ON after that job (or not answering, for the failed primary of a failover). Returns the job when the record was changed."""
    j = db.one("SELECT * FROM jobs WHERE cluster_id=? AND type IN ('switchover','failover') AND started_at IS NOT NULL ORDER BY id DESC LIMIT 1", (cid,))
    if not j or j["status"] not in ("failed", "cancelled", "interrupted"):
        return None
    p, steps = jloads(j["params_json"], {}) or {}, {s["key"]: s["status"] for s in db.all("SELECT key, status FROM job_steps WHERE job_id=?", (j["id"],))}
    old, cand = p.get("old_primary_service_id"), int(p.get("candidate_service_id") or 0)
    d = jloads(db.one("SELECT desired_json FROM clusters WHERE id=?", (cid,))["desired_json"], {}) or {}
    if steps.get("promote") not in ("succeeded", "failed", "interrupted") or d.get("primary_service_id") != old \
            or not writable(cand, j["finished_at"]) or not closed(old, j["finished_at"], j["type"] == "failover"):
        return None
    record_promotion(db, j["id"], cid, cand, old, demoted=steps.get("demote") == "succeeded")
    return {**j, "params": p}


SWITCHOVER = JobDefinition(
    type="switchover", plan=_switch_plan, steps=_switch_steps,
    title=lambda ctx: f"Switchover: {ctx.params.get('cluster_name')} → {ctx.host['name'] if ctx.host else ''}",
    risk="high", requires_approval=True, changes_remote=True, on_failure=_switch_failure, on_interrupted=_switch_interrupted,
)


# ---------------------------------------------------------------------------------------------
# failover (operator-guided: plan shows evidence + possible loss; human approves)
# ---------------------------------------------------------------------------------------------

async def _primary_down_evidence(ctx: JobContext, prim: dict, reps: list[dict]) -> dict:
    ev = {"controller_sql": None, "ssh": None, "systemd": None, "replicas": {}}
    try:
        await query(prim["address"], prim["port"], "dboc_admin", _admin_pw(ctx, prim), "SELECT 1", timeout=3)
        ev["controller_sql"] = "ok"
    except SQLError as e:
        ev["controller_sql"] = f"실패: {e}"
    try:
        async with await ctx.engine.ssh.connect(host_row(ctx.db, prim["host_id"])) as c:
            r = await c.run("systemctl is-active mariadb; systemctl show mariadb -p MainPID --value", log=False, timeout=10)
            ev["ssh"] = "ok"
            ev["systemd"] = r.stdout.split()[0] if r.stdout.split() else "?"
    except Exception as e:
        ev["ssh"] = f"실패: {e}"
    for m in reps:
        try:
            st = await node_status(ctx, m)
            ev["replicas"][m["host_name"]] = {"io": st["io"], "sql": st["sql"], "io_errno": st["last_io_errno"],
                                              "io_error": (st["last_io_error"] or "")[:200], "gtid_io_pos": st["gtid_io_pos"],
                                              "slave_pos": st["gtid_slave_pos"], "binlog_state": st["gtid_binlog_state"],
                                              "server_id": int(st["server_id"]), "master_host": st["master_host"]}
        except StepFailed as e:
            ev["replicas"][m["host_name"]] = {"error": str(e)}
    return ev


async def _fail_plan(ctx: JobContext) -> dict:
    p = ctx.params
    cl = cluster_row(ctx.db, int(p.get("cluster_id") or 0))
    ms = members(ctx.db, cl["id"])
    prim = primary_of(ctx.db, cl, ms)
    if cl["topology"] != "replication" or not prim:
        raise PlanBlocked("복제 클러스터가 아닙니다.")
    reps = [m for m in ms if m["id"] != prim["id"] and m["desired"].get("role") == "replica"]
    ev = await _primary_down_evidence(ctx, prim, reps)
    reasons = []
    if ev["controller_sql"] == "ok":
        reasons.append(f"Controller에서 Primary {prim['host_name']} SQL 접속이 정상입니다 — 장애가 아니면 Switchover를 사용하세요.")
    connected = [n for n, r in ev["replicas"].items() if r.get("io") == "Yes"]
    if connected:
        reasons.append(f"Replica {connected}의 IO 스레드가 아직 Primary와 연결되어 있습니다 — Controller 쪽 네트워크 문제일 수 있어 거부합니다.")
    alive = {n: r for n, r in ev["replicas"].items() if "error" not in r}
    if not alive:
        reasons.append("SQL로 접근 가능한 Replica가 없습니다.")
    if reasons:
        raise PlanBlocked("Failover 조건 불충족 (교차 확인)", reasons)
    # candidate: most advanced received GTID (Gtid_IO_Pos), unless the operator chose one
    by_name = {m["host_name"]: m for m in reps}
    ranked = sorted(alive, key=lambda n: sum(s for _, s in adapter.parse_gtid_pos(alive[n]["gtid_io_pos"] or alive[n]["slave_pos"]).values()), reverse=True)
    cand_name = next((m["host_name"] for m in reps if m["id"] == int(p.get("candidate_service_id") or 0)), None) or ranked[0]
    if cand_name not in alive:
        raise PlanBlocked(f"선택한 후보 {cand_name}에 접근할 수 없습니다.")
    cand = by_name[cand_name]
    ce = alive[cand_name]
    best = ranked[0]
    reasons = []
    if not adapter.gtid_ahead(ce["gtid_io_pos"] or ce["slave_pos"], alive[best]["gtid_io_pos"] or alive[best]["slave_pos"]):
        reasons.append(f"선택한 후보 {cand_name}보다 {best}가 더 앞서 있습니다 — {best}를 선택하세요.")
    # errant: candidate's own-server GTIDs that no other node and the last observed primary state contain
    last_obs = ctx.db.one("SELECT value_json, ts FROM observations WHERE host_id=? AND name='mariadb'", (prim["host_id"],))
    lo = jloads(last_obs["value_json"], {}) if last_obs and last_obs["value_json"] else {}
    ref_states = ",".join(filter(None, [lo.get("gtid_binlog_state") or ""] + [r["binlog_state"] for n, r in alive.items() if n != cand_name]))
    err = adapter.errant_gtids(ce["binlog_state"], ce["server_id"], ref_states)
    if err:
        reasons.append(f"후보 {cand_name}에 errant GTID {err} — 승격 시 다른 노드와 데이터가 갈라집니다.")
    if reasons:
        raise PlanBlocked("후보 검증 실패", reasons)
    p.update(host_id=cand["host_id"], candidate_service_id=cand["id"], old_primary_service_id=prim["id"], cluster_name=cl["name"])
    ctx.host = host_row(ctx.db, cand["host_id"])
    lost = adapter.gtid_behind(lo.get("gtid_binlog_pos"), ce["gtid_io_pos"] or ce["slave_pos"])
    return {
        "summary": f"{cl['name']}: Primary {prim['host_name']} 장애 → {cand_name} 승격 (운영자 승인 Failover)",
        "warning": (f"옛 Primary {prim['host_name']}가 살아 있으며 직접 접속하는 앱의 쓰기를 받을 수 있습니다 — 그 서버의 MariaDB를 먼저 멈추거나 앱의 직접 접속을 막으세요."
                    if ev["ssh"] == "ok" and ev["systemd"] not in ("inactive", "failed") else None),
        "evidence": ev,
        "candidate": {"host": cand_name, "received": ce["gtid_io_pos"], "applied": ce["slave_pos"], "ranking": ranked},
        "data_loss": {
            "warning": "비동기 복제 Failover는 Primary에서 커밋됐지만 Replica에 전달되지 않은 마지막 트랜잭션을 잃을 수 있습니다.",
            "last_observed_primary_pos": lo.get("gtid_binlog_pos"),
            "last_observed_at": last_obs["ts"] if last_obs else None,
            "known_missing_transactions": lost,
            "note": "마지막 관측 이후 Primary에서 커밋된 트랜잭션 수는 확인할 수 없습니다.",
        },
        "changes": [
            {"kind": "fence", "detail": f"{prim['host_name']}: 접속 계층(ProxySQL)이 있으면 OFFLINE_HARD, DBOC에서 '격리됨' 표시, 자동 재합류 금지. SSH 가능하면 60-dboc.cnf에 read_only=ON 기록(재기동 시 쓰기 차단)"},
            {"kind": "drain", "detail": f"{cand_name}: 받은 relay log를 모두 적용(MASTER_GTID_WAIT(Gtid_IO_Pos))"},
            {"kind": "promote", "detail": f"{cand_name}: STOP SLAVE, RESET SLAVE ALL, read_only=OFF, cnf role=primary"},
        ] + [{"kind": "repoint", "detail": f"{m['host_name']}: CHANGE MASTER → {cand_name}"} for m in reps if m["id"] != cand["id"]] + [
            {"kind": "verify", "detail": "새 Primary 쓰기 → 남은 Replica 도달 확인"}],
        "after": f"{prim['host_name']}이 돌아오면 '재합류' 작업이 GTID를 비교해 단순 재연결 또는 재시딩 필요 여부를 판정합니다.",
        "downtime": "Primary 장애 시점부터 승격까지. 애플리케이션 연결 전환은 자동화되지 않음(ProxySQL 4차).",
    }


def _fail_steps(ctx: JobContext) -> list[Step]:
    p = ctx.params

    def ms_():
        ms = members(ctx.db, int(p["cluster_id"]))
        return ms, next(m for m in ms if m["id"] == p["old_primary_service_id"]), next(m for m in ms if m["id"] == int(p["candidate_service_id"]))

    async def recheck(ctx: JobContext):
        ms, old, cand = ms_()
        reps = [m for m in ms if m["id"] != old["id"] and m["desired"].get("role") == "replica"]
        ev = await _primary_down_evidence(ctx, old, reps)
        ctx.result["evidence"] = ev
        if ev["controller_sql"] == "ok":
            raise StepFailed("Primary SQL이 다시 응답합니다 — Failover를 중단합니다 (Switchover 사용)")
        conn = [n for n, r in ev["replicas"].items() if r.get("io") == "Yes"]
        if conn:
            raise StepFailed(f"Replica {conn}가 Primary와 연결되어 있습니다 — 중단")
        ctx.data["away"] = {m["id"]: m["host_name"] for m in reps if m["id"] != cand["id"] and "error" in ev["replicas"][m["host_name"]]}
        return f"Controller SQL: {ev['controller_sql'][:80]}; SSH: {ev['ssh'][:60]}; systemd: {ev['systemd']}; Replica IO 모두 끊김"

    async def fence(ctx: JobContext):
        ms, old, cand = ms_()
        ctx.data.update(frozen=True, old_state=old["host_state"])
        set_host_state(ctx.db, old["host_id"], "fenced", f"Failover #{ctx.job_id}: Primary 장애로 격리 — 자동 재합류 금지, '재합류' 작업으로만 복귀")
        from ..proxysql.jobs import sync_backends
        try:                        # first: from here on no application reaches it through ProxySQL, whatever happens to the node
            px = await sync_backends(ctx, int(p["cluster_id"]), shut_out=old)
        except Exception as e:  # noqa: BLE001 — the access layer must not stop a failover; the verification step tries again
            px = {"접속 계층": [f"미적용 ({e})"]}
        shut = "; 접속 계층 " + ", ".join(f"{h} {c}" for h, c in px.items()) if px else ""
        try:
            ctx.data["old_cnf"] = True
            msg = await set_cnf_role(ctx, old, "replica")
            return f"DBOC 격리 표시{shut}; {msg} (재기동되어도 read_only로 시작)"
        except Exception as e:
            return f"DBOC 격리 표시{shut}; 노드 설정 변경 불가({e}) — 노드가 돌아오면 쓰기 가능 상태로 시작할 수 있으니 재합류 전 확인 필요"

    async def drain(ctx: JobContext):
        ms, old, cand = ms_()
        st = await node_status(ctx, cand)
        io_pos = st["gtid_io_pos"]
        if io_pos and not await wait_gtid(ctx, cand, io_pos, WAIT_GTID_S):
            raise StepFailed(f"받은 트랜잭션({io_pos}) 적용이 {WAIT_GTID_S}초 안에 끝나지 않았습니다")
        st = await node_status(ctx, cand)
        ctx.result["promotion_point"] = {"gtid_binlog_state": st["gtid_binlog_state"], "gtid_current_pos": st["gtid_current_pos"],
                                         "gtid_slave_pos": st["gtid_slave_pos"]}
        return f"{cand['host_name']} relay 적용 완료: slave_pos {st['gtid_slave_pos']}"

    async def do_promote(ctx: JobContext):
        ms, old, cand = ms_()
        ctx.data.update(promote_sent=True, no_cancel=True)      # before the statement: without a reply it may still have been applied
        st = await promote(ctx, cand)
        ctx.data["promoted"] = True
        msg = await set_cnf_role(ctx, cand, "primary")
        ctx.data["cand_cnf"] = True
        c = cluster_row(ctx.db, int(p["cluster_id"]))
        d = c["desired"]
        d["last_failover"] = {"job": ctx.job_id, "old_primary_service_id": old["id"], "new_primary_service_id": cand["id"],
                              "promotion_point": ctx.result.get("promotion_point"), "at": time.time()}
        ctx.db.execute("UPDATE clusters SET desired_json=? WHERE id=?", (jdumps(d), c["id"]))
        return f"{cand['host_name']} 승격 (binlog {st['gtid_binlog_pos']}); {msg}"

    async def repoint(ctx: JobContext):
        ms, old, cand = ms_()
        done = []
        for m in ms:
            if m["id"] in (old["id"], cand["id"], *ctx.data.get("away", ())) or m["desired"].get("role") != "replica":
                continue
            await point_to(ctx, m, cand, slave_pos=None)
            done.append(m["host_name"])
        return ("재지정: " + ", ".join(done)) if done else "다른 Replica 없음"

    async def model(ctx: JobContext):
        ms, old, cand = ms_()
        _set_primary_model(ctx.db, ctx.job_id, int(p["cluster_id"]), cand["id"], [m["id"] for m in ms if m["id"] != cand["id"]], fenced=old["id"])
        _recorded(ctx)
        return f"Desired: Primary={cand['host_name']}, {old['host_name']}=fenced"

    async def verify(ctx: JobContext):
        return await _verify_cluster(ctx, int(p["cluster_id"]))

    return [Step("recheck", "장애 재확인 (Controller·SSH·Replica IO 교차)", recheck),
            Step("fence", "구 Primary 격리", fence),
            Step("drain", "후보 relay log 적용 완료 대기", drain),
            Step("promote", "후보 승격", do_promote),
            Step("repoint", "남은 Replica 재지정", repoint),
            Step("model", "토폴로지 모델 갱신", model),
            Step("verify", "검증", verify, verify=True)]


async def _fail_failure(ctx: JobContext):
    """Until the promotion was sent only the old primary was marked: take the marks back, otherwise it could neither be started
    nor failed over again. Once the candidate may be the primary, its live state decides."""
    d = ctx.data
    if not d.get("frozen"):
        return
    ms = members(ctx.db, int(ctx.params["cluster_id"]))
    old = next(m for m in ms if m["id"] == ctx.params["old_primary_service_id"])
    cand = next(m for m in ms if m["id"] == int(ctx.params["candidate_service_id"]))
    if d.get("modeled"):
        return await _done_but_unverified(ctx, cand)
    if d.get("promoted"):
        return await _promotion_stays(ctx, ms, old, cand)
    if d.get("promote_sent"):
        try:
            await _end_pending(ctx, cand)
            st = await node_status(ctx, cand)
        except StepFailed as e:
            return ctx.attention(*_unknown_failover(old["host_name"], cand["host_name"], f" ({e})"))
        if str(st["read_only"]) in ("0", "OFF"):
            return await _promotion_stays(ctx, ms, old, cand)
    # a second attempt found the mark of the first: unreachable is what the collector itself would set, and it clears it
    set_host_state(ctx.db, old["host_id"], "unreachable" if d["old_state"] == "fenced" else d["old_state"], f"Failover #{ctx.job_id} {_ended(ctx)} — 승격하지 않아 격리를 해제")
    from ..proxysql.jobs import sync_backends
    await sync_backends(ctx, int(ctx.params["cluster_id"]))
    note = ""
    if d.get("old_cnf"):
        try:
            await set_cnf_role(ctx, old, "primary")
        except Exception as e:  # noqa: BLE001 — SSH or file error: the operator has to know the line is still there
            note = f" {old['host_name']}의 {adapter.DBOC_CNF}에 read_only = ON이 남아 있을 수 있습니다({e}) — 그대로 Primary로 쓰려면 그 줄을 지우고 다시 시작하세요."
    ctx.attention(f"승격하지 않고 {_ended(ctx)} — Primary {old['host_name']} 장애가 그대로이므로 쓰기 가능한 노드가 없습니다.",
                  f"Failover 계획을 다시 만드세요. {old['host_name']}가 먼저 돌아오면 그대로 Primary입니다.{note}")


def _fail_interrupted(db, job: dict, started: set[str]):
    if not started or "model" in started:
        return None
    old, cand = _names(db, job)
    if "promote" in started:
        return _unknown_failover(old, cand)
    if "fence" in started:
        h = db.one("SELECT host_id FROM services WHERE id=?", (job["params"]["old_primary_service_id"],))
        set_host_state(db, h["host_id"], "unreachable", f"Failover #{job['id']} 중단 — 승격하지 않아 격리를 해제")
    return (f"Failover가 승격 전에 멈췄습니다 — Primary {old} 장애가 그대로이므로 쓰기 가능한 노드가 없습니다.",
            f"Failover 계획을 다시 만드세요. {old}가 먼저 돌아왔는데 읽기 전용이면 {adapter.DBOC_CNF}의 read_only = ON 줄을 지우고 서버에서 MariaDB를 다시 시작하세요."
            f" 접속 계층이 있으면 {old} 백엔드를 '복귀(ONLINE)'하세요.")


FAILOVER = JobDefinition(
    type="failover", plan=_fail_plan, steps=_fail_steps,
    title=lambda ctx: f"Failover: {ctx.params.get('cluster_name')} → {ctx.host['name'] if ctx.host else ''}",
    risk="high", requires_approval=True, changes_remote=True, on_failure=_fail_failure, on_interrupted=_fail_interrupted,
)


# ---------------------------------------------------------------------------------------------
# rejoin (fenced / stopped node back as a replica, only when its GTID history is contained)
# ---------------------------------------------------------------------------------------------

async def _rejoin_plan(ctx: JobContext) -> dict:
    p = ctx.params
    cl = cluster_row(ctx.db, int(p.get("cluster_id") or 0))
    ms = members(ctx.db, cl["id"])
    prim = primary_of(ctx.db, cl, ms)
    node = next((m for m in ms if m["id"] == int(p.get("service_id") or 0)), None)
    if not node or not prim or node["id"] == prim["id"]:
        raise PlanBlocked("재합류 대상은 현재 Primary가 아닌 구성원이어야 합니다.")
    p.update(host_id=node["host_id"], cluster_name=cl["name"])
    ctx.host = host_row(ctx.db, node["host_id"])
    ssh = await ctx.ssh()
    r = await ssh.run(f"systemctl is-active mariadb; grep -E '^read_only' {adapter.DBOC_CNF} || echo no-read-only", sudo=True, log=False)
    active = r.stdout.split()[0] if r.stdout.split() else "?"
    cnf_ro = "read_only" in r.stdout and "no-read-only" not in r.stdout
    pst = await node_status(ctx, prim)
    nst = None
    if active == "active":
        nst = await node_status(ctx, node)
    p["start_needed"] = active != "active"
    if nst and str(nst["read_only"]) in ("0", "OFF") and str(pst["read_only"]) in ("1", "ON"):
        # the recorded primary is closed and this node is open: closing it would leave no writer and hide a promotion that did happen
        found = adopt_promotion(ctx.db, cl["id"], lambda sid, t: sid == node["id"] and not nst["channels"], lambda sid, t, failover: sid == prim["id"])
        raise PlanBlocked(f"지금 쓰기를 받는 서버는 {node['host_name']}이고 {prim['host_name']}는 읽기 전용입니다 — {node['host_name']}를 Replica로 만들면 안 됩니다.",
                          [f"끝나지 않았던 작업 #{found['id']}의 승격이 적용된 것을 확인해 {node['host_name']}를 Primary로 기록했습니다. {prim['host_name']}에 '재합류'를 실행하세요."
                           if found else "어느 쪽이 실제 Primary인지 확인한 뒤 진행하세요."])
    diverged = None
    if nst:
        d = []
        prim_state = adapter.parse_gtid_state(pst["gtid_binlog_state"])
        for (dom, srv), seq in adapter.parse_gtid_state(nst["gtid_binlog_state"]).items():
            if prim_state.get((dom, srv), -1) < seq:
                d.append(f"{dom}-{srv}-{seq} (Primary는 {dom}-{srv}-{prim_state.get((dom, srv), '없음')})")
        diverged = d
        if d:
            raise PlanBlocked("이 노드에는 현재 Primary가 받지 못한 트랜잭션이 있습니다 — 단순 재합류 불가 (재시딩 필요)",
                              d + ["재시딩은 데이터 디렉터리를 보존 이동 후 Primary 스냅샷으로 다시 만드는 고위험 작업입니다."])
    return {
        "summary": f"{cl['name']}: {node['host_name']}를 Primary {prim['host_name']}의 Replica로 재합류",
        "node": {"mariadb": active, "cnf_read_only": cnf_ro, "gtid_binlog_state": nst and nst["gtid_binlog_state"]},
        "primary": {"host": prim["host_name"], "gtid_binlog_state": pst["gtid_binlog_state"]},
        "gtid_check": "노드의 모든 GTID가 Primary 이력에 포함됨 (단순 재연결 가능)" if diverged == [] else
                      "MariaDB가 꺼져 있어 기동 후 확인 — 포함되지 않으면 연결하지 않고 중단",
        "changes": ([{"kind": "config", "detail": "60-dboc.cnf role=replica (read_only=ON) — 기동 전에 기록"}] if not cnf_ro else []) +
                   ([{"kind": "systemd", "detail": "systemctl start mariadb (read_only로 기동)"}] if active != "active" else []) + [
            {"kind": "replication", "detail": f"gtid_slave_pos=자신의 binlog 위치, CHANGE MASTER → {prim['host_name']}, START SLAVE"},
            {"kind": "verify", "detail": "Primary 쓰기 → 노드 도달, errant 없음, 격리 해제"}],
        "data_impact": "데이터 삭제 없음. 갈라진 이력이 발견되면 연결하지 않고 중단합니다.",
    }


def _rejoin_steps(ctx: JobContext) -> list[Step]:
    p = ctx.params

    def ms_():
        cl = cluster_row(ctx.db, int(p["cluster_id"]))
        ms = members(ctx.db, cl["id"])
        return ms, primary_of(ctx.db, cl, ms), next(m for m in ms if m["id"] == int(p["service_id"]))

    async def config(ctx: JobContext):
        ms, prim, node = ms_()
        return await set_cnf_role(ctx, node, "replica")

    async def start(ctx: JobContext):
        ssh = await ctx.ssh()
        r = await ssh.run("systemctl is-active mariadb", log=False)
        if r.stdout.strip() == "active":
            return "이미 실행 중"
        r = await ssh.run("systemctl start mariadb", sudo=True, timeout=300)
        if not r.ok:
            j = await ssh.run("journalctl -u mariadb -n 40 --no-pager", sudo=True)
            raise StepFailed("mariadb 기동 실패", j.stdout[-1500:])
        return "mariadb 기동 (read_only)"

    async def compare(ctx: JobContext):
        ms, prim, node = ms_()
        for _ in range(15):
            try:
                nst = await node_status(ctx, node)
                break
            except StepFailed:
                await asyncio.sleep(2)
        else:
            raise StepFailed("기동 후 SQL 접속이 되지 않습니다")
        if str(nst["read_only"]) not in ("1", "ON"):
            await admin(ctx, node, "SET GLOBAL read_only=ON")
        pst = await node_status(ctx, prim)
        prim_state = adapter.parse_gtid_state(pst["gtid_binlog_state"])
        d = [f"{dom}-{srv}-{seq}" for (dom, srv), seq in adapter.parse_gtid_state(nst["gtid_binlog_state"]).items()
             if prim_state.get((dom, srv), -1) < seq]
        if d:
            raise StepFailed(f"갈라진 이력 {d} — 재합류하지 않습니다 (노드는 read_only로 남김)", "재시딩이 필요합니다.")
        ctx.data["node_pos"] = nst["gtid_binlog_pos"]
        return f"노드 GTID {nst['gtid_binlog_state']} ⊆ Primary {pst['gtid_binlog_state']}"

    async def connect(ctx: JobContext):
        ms, prim, node = ms_()
        nst = await node_status(ctx, node)
        if nst["io"] == "Yes" and nst["master_host"] == prim["address"]:
            return "이미 연결됨"
        # a demoted primary continues from its own binlog position (contained in the new primary's history)
        await point_to(ctx, node, prim, slave_pos=ctx.data.get("node_pos") or nst["gtid_current_pos"])
        return f"{node['host_name']} → {prim['host_name']} 복제 시작"

    async def model(ctx: JobContext):
        ms, prim, node = ms_()
        _set_primary_model(ctx.db, ctx.job_id, int(p["cluster_id"]), prim["id"], [m["id"] for m in ms if m["id"] != prim["id"]], rejoined=node["id"])
        set_host_state(ctx.db, node["host_id"], "operational", f"재합류 작업 #{ctx.job_id}")
        return f"{node['host_name']} role=replica, 격리 해제"

    async def verify(ctx: JobContext):
        return await _verify_cluster(ctx, int(p["cluster_id"]), only=int(p["service_id"]))

    return [Step("config", "설정 role=replica (read_only)", config), Step("start", "MariaDB 기동 (필요 시)", start),
            Step("compare", "GTID 이력 포함 여부 확인", compare), Step("connect", "복제 연결", connect),
            Step("model", "모델 갱신·격리 해제", model), Step("verify", "검증", verify, verify=True)]


REJOIN = JobDefinition(
    type="rejoin", plan=_rejoin_plan, steps=_rejoin_steps,
    title=lambda ctx: f"재합류: {ctx.host['name'] if ctx.host else ''} → {ctx.params.get('cluster_name')}",
    risk="high", requires_approval=True, changes_remote=True,
)
