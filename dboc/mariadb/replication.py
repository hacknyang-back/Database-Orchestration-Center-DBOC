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

from .. import sqlwire
from ..db import jdumps, jloads
from ..inventory import set_host_state
from ..jobs import JobContext, JobDefinition, PlanBlocked, Step, StepFailed
from ..preflight import controller_identity, evaluate, gather_facts
from ..secrets import generate_password
from ..sqlexec import PasswordKept, SQLError, query, session
from ..ssh import SSHError, q
from ..topology import next_server_id
from . import adapter, dumpfile, signins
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
    except PasswordKept:
        return await _admin_over_ssh(ctx, m, sts)
    except SQLError as e:
        raise StepFailed(f"{m['host_name']} SQL 실패: {e}")
    if log:
        for r in res:
            if r.rows:
                ctx.log("out", "\n".join("\t".join("NULL" if v is None else str(v) for v in row) for row in r.rows[:50]))
    return res


_READS_RE = re.compile(r"\s*(SELECT|SHOW|CHECKSUM|EXPLAIN|DESC|WITH)\b", re.I)


# Root's client on the server itself. It is given SQL and nothing else, in UTF-8 (names in Korean). The client of 11.4 and later refuses a server without TLS
# even there, unless told: own_server() finds out ($t).
SOCKET = f"mariadb --batch --skip-column-names {adapter.OWN_SOCKET} $t --default-character-set=utf8mb4 {adapter.ONLY_SQL}"


_PAGE = 50_000                  # names in one answer: the size of an answer has a limit


async def tables_of(ctx: JobContext, m: dict, dbs: list[str]) -> dict:
    """{(database, name): it has rows of its own} on node m, views and sequences too: what a dump has to hold. Asked before the dump."""
    limit = (await admin(ctx, m, "SELECT @@global.sql_select_limit", log=False))[0].rows[0][0]
    if int(limit) < 2**64 - 1:
        raise StepFailed(f"{m['host_name']}: 이 서버의 sql_select_limit가 {limit}이라 덤프에서 그보다 많은 행이 잘립니다. 시작하지 않았습니다",
                         "SET GLOBAL sql_select_limit=DEFAULT를 실행하고 MariaDB 설정 파일에 그 줄이 있으면 지운 뒤 다시 실행하세요")
    out = {}
    for d in dbs:
        last, full = "", True
        while full:
            r = await admin(ctx, m, ("SELECT TABLE_NAME, TABLE_TYPE IN ('BASE TABLE','SYSTEM VERSIONED') FROM information_schema.TABLES WHERE TABLE_SCHEMA=%s "
                                     "AND CAST(TABLE_NAME AS BINARY) > CAST(%s AS BINARY) ORDER BY CAST(TABLE_NAME AS BINARY) LIMIT %s", (d, last, _PAGE)), log=False, timeout=60)
            out.update(((d, t), bool(int(own))) for t, own in r[0].rows)
            full = len(r[0].rows) == _PAGE
            last = r[0].rows[-1][0] if full else last
    return out


async def _still_there(ctx: JobContext, m: dict, missed: list) -> dict:
    """{(database, name): engine} of those that node m has now."""
    out = {}
    for d in dict.fromkeys(d for d, _ in missed):
        names = [t for x, t in missed if x == d and t is not None]
        for i in range(0, len(names), 500):
            part = names[i:i + 500]
            r = await admin(ctx, m, (f"SELECT TABLE_NAME, ENGINE FROM information_schema.TABLES WHERE TABLE_SCHEMA=%s AND TABLE_NAME IN ({','.join(['%s'] * len(part))})", (d, *part)),
                            log=False, timeout=60)
            out.update(((d, t), engine) for t, engine in r[0].rows)
    return out


async def whole_dump(ctx: JobContext, m: dict, dbs: list[str], listed: dict, path) -> list[str]:
    """The tables with rows of their own that the dump at `path` holds. Raises StepFailed, with the names, when it lacks something of `listed` that is still there."""
    gone, bare, whole = await asyncio.to_thread(dumpfile.lacks, path, dbs, listed)
    held = sorted(f"{d}.{t}" for (d, t), own in listed.items() if own and (d, t) not in gone)
    look = ("덤프한 서버의 MariaDB 설정 파일(/root/.my.cnf, /etc/mysql)에서 [client], [mysqldump], [mariadb-dump]의 ignore-table, ignore-table-data, no-data, no-create-info, where, "
            "result-file 같은 설정을 지우고 다시 실행하세요")
    if not whole:
        raise StepFailed(f"{m['host_name']}: 덤프가 끝까지 오지 않았습니다. 이 사본은 쓰지 않습니다", look)
    now = await _still_there(ctx, m, gone + bare) if gone or bare else {}           # a table dropped in the meantime is not missed
    gone = [x for x in gone if x[1] is None or x in now]
    bare = [x for x in bare if x in now]
    far = [x for x in bare if str(now[x]).upper() in dumpfile.ELSEWHERE]
    if far:
        ctx.log("warn", f"행이 다른 테이블이나 다른 서버에 있어 정의만 담긴 테이블 {len(far)}개: " + ", ".join(f"{d}.{t}" for d, t in far))
    bare = [x for x in bare if x not in far]
    said = []
    for what, part in (("통째로 빠진 테이블·뷰", gone), ("행이 빠진 테이블", bare)):
        if part:
            names = [f"{d} (DB 전체)" if t is None else f"{d}.{t}" for d, t in part]
            ctx.log("error", f"{what} {len(names)}개: " + ", ".join(names))
            said.append(f"{what} {len(names)}개: " + ", ".join(names[:20]) + (f" 외 {len(names) - 20}개 (작업 로그에 모두 있음)" if len(names) > 20 else ""))
    if said:
        raise StepFailed(f"{m['host_name']}: 덤프에서 빠진 것이 있어 이 사본을 쓰지 않습니다. " + " / ".join(said),
                         look + ". 설정이 없다면 덤프하는 동안 테이블을 지웠다 다시 만든 것일 수 있으니 한 번 더 실행하세요. S3 엔진의 테이블은 mariadb-dump가 옮기지 않습니다")
    return held


async def _admin_over_ssh(ctx: JobContext, m: dict, sts: list) -> list:
    """Statements with a password for a server whose certificate is not verified (it has no TLS, for example): by way of its own socket. They give no result,
    so whoever asked for one is told, instead of getting an empty answer."""
    if any(_READS_RE.match(s[0] if isinstance(s, tuple) else s) for s in sts):
        raise StepFailed(f"{m['host_name']}: 인증서를 확인하지 못한 서버라 비밀번호가 든 문장을 보내지 않았고, 결과를 읽는 문장은 SSH로 대신 실행하지 않습니다",
                         "서버 화면의 'DB 접속 인증서'에 나온 할 일을 먼저 하세요")
    ctx.log("warn", f"{m['host_name']}: DB 접속의 인증서를 확인하지 못해, 비밀번호가 든 문장은 TCP 대신 SSH(호스트 키 고정)로 실행합니다")
    text = "".join((s[0] % tuple(adapter.sql_quote(v) for v in s[1]) if isinstance(s, tuple) else s) + ";\n" for s in sts)
    async with await ctx.engine.ssh.connect(host_row(ctx.db, m["host_id"])) as c:
        r = await c.run(adapter.own_server(m["port"]) + SOCKET, sudo=True, input=text, log=False, timeout=60)
    if not r.ok:
        if why := adapter.socket_reason(r.stderr, m["port"]):
            raise StepFailed(f"{m['host_name']}: {why[0]}", why[1])
        raise StepFailed(f"{m['host_name']} SQL 실패(SSH): {ctx._clean(r.stderr.strip()[-400:])}")
    return []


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


_READ_ONLY = re.compile(r"^\s*read[_-]only\s*=\s*[\"']?(\w+)", re.M)
_ON = (["on"], ["1"], ["true"])


async def set_cnf_role(ctx: JobContext, m: dict, role: str, by: str = "") -> str:
    """Persist the role in 60-dboc.cnf (backup first): replica → read_only=ON; primary → no read_only line.
    Takes effect at the next restart; the live value is set separately with SET GLOBAL.
    by: the switchover or failover that closes a server which is still the primary. Its line follows its own mark, and a file that somebody else closed stays as it is."""
    async with await ctx.engine.ssh.connect(host_row(ctx.db, m["host_id"]), log=ctx.log) as c:
        r = await c.run(f"cat {adapter.DBOC_CNF}", sudo=True, log=False)
        if not r.ok:
            raise StepFailed(f"{m['host_name']}: {adapter.DBOC_CNF} 읽기 실패", r.stderr)
        if by and _READ_ONLY.findall(r.stdout.lower())[-1:] in _ON:
            return f"{m['host_name']}: 설정 파일이 이미 읽기 전용으로 시작하도록 되어 있어 그대로 둠"
        lines = [l for l in r.stdout.splitlines()
                 if not re.match(r"\s*(read[_-]only|relay_log|relay_log_recovery)\s*=", l) and not l.startswith("# Replication (role:")]
        while lines and not lines[-1].strip():
            lines.pop()
        lines += ["", f"# Replication (role: {role}{by})", *["read_only = ON"] * bool(by), "relay_log = mariadb-relay-bin", "relay_log_recovery = ON"]
        if role == "replica" and not by:
            lines.append("read_only = ON")
        new = "\n".join(lines) + "\n"
        if new == r.stdout:
            return f"{m['host_name']}: 설정 동일"
        ts = time.strftime("%Y%m%d-%H%M%S") + f"-before-{role}"         # a switchover that goes back at once writes twice in one second
        await c.run(f"install -d -m 0700 {adapter.DBOC_BACKUP_DIR} && cp -p {adapter.DBOC_CNF} {adapter.DBOC_BACKUP_DIR}/60-dboc.cnf.{ts}", sudo=True)
        await c.write_file(adapter.DBOC_CNF, new, mode="0644")
    return f"{m['host_name']}: 60-dboc.cnf role={role} (이전 파일 {adapter.DBOC_BACKUP_DIR}/60-dboc.cnf.{ts})"


async def closed_by_switchover(ctx: JobContext, m: dict) -> bool:
    """A switchover or failover closed this server for its next start and did not take that back. A line that somebody else wrote, before or since, does not count."""
    async with await ctx.engine.ssh.connect(host_row(ctx.db, m["host_id"]), log=ctx.log) as c:
        r = await c.run(f"cat {adapter.DBOC_CNF}", sudo=True, log=False)
        if not r.ok:
            raise StepFailed(f"{m['host_name']}: {adapter.DBOC_CNF} 읽기 실패", r.stderr)
        return bool(re.search(r"^# Replication \(role: replica, (?:switch|fail)over #\d+\)\nread_only = ON$", r.stdout, re.M)) and len(_READ_ONLY.findall(r.stdout)) == 1


def _line_left(old: str, e: Exception) -> tuple[str, str]:
    return (f"{old}는 지금 쓰기를 받고 있지만, {adapter.DBOC_CNF}에 교대 작업이 적은 read_only = ON이 남아 있을 수 있습니다: {e}",
            f"{old}의 {adapter.DBOC_CNF}에서 read_only = ON 줄을 지우세요(지금 다시 시작할 필요는 없습니다). 그 전에 스스로 다시 시작하면 읽기 전용으로 시작합니다 — "
            f"그때는 {old}의 MariaDB를 DBOC에서 다시 시작하세요.")


async def open_after_start(ctx: JobContext, cid: int, sid: int) -> str:
    """The primary that the operator started comes up closed when a switchover left its line in the file. The line goes last: until the server
    is open, whoever starts it next must find it closed. It is opened once: when it restarts before the line is gone it stays closed, the last step
    says so, and by then another server may be the primary."""
    prim = next(m for m in members(ctx.db, cid) if m["id"] == sid)
    try:
        closed = await closed_by_switchover(ctx, prim)
    except (StepFailed, SSHError) as e:     # the last step says whether it accepts writes
        ctx.log("warn", str(e))
        closed = False
    why = await before_opening(ctx, cid, sid) if closed else []
    if next(m for m in members(ctx.db, cid) if m["id"] == sid)["desired"].get("role") != "primary":
        raise StepFailed(f"{prim['host_name']}를 시작하는 동안 DBOC 기록의 Primary가 다른 서버로 바뀌었습니다 — 쓰기를 열지 않습니다. 클러스터 화면에 나온 다음 행동을 확인하세요")
    if why:
        raise StepFailed(f"{prim['host_name']}를 시작하는 동안 다른 서버가 쓰기를 받기 시작했습니다 — 읽기 전용으로 둡니다. " + " ".join(why))
    if not closed:
        return ""
    await set_writable(ctx, prim, True)
    try:
        return f", 쓰기 엶; {await set_cnf_role(ctx, prim, 'primary')}"
    except (StepFailed, SSHError) as e:
        raise StepFailed(*_line_left(prim["host_name"], e)) from e


async def point_to(ctx: JobContext, m: dict, source: dict, *, slave_pos: str | None, strict: bool = False) -> dict:
    """(Re)point a node at `source` with GTID. slave_pos: set gtid_slave_pos first (seeded / demoted node);
    None keeps the node's own gtid_slave_pos (a replica that just changes source). strict: see signins.guard."""
    await signins.guard(ctx, m, strict)
    pw = ctx.secrets.get(repl_ref(source["cluster_id"]))
    ctx.redact(pw)
    sts = ["SET SESSION sql_log_bin=0", "STOP ALL SLAVES", "SET GLOBAL read_only=ON"]
    if slave_pos is not None:
        sts.append((f"SET GLOBAL gtid_slave_pos=%s", (slave_pos,)))
    sts += [adapter.change_master_sql(host=source["address"], port=source["port"], password=pw), "START SLAVE"]
    try:
        await admin(ctx, m, sts)
    except SSHError as e:           # its certificate is not verified, and there is no other way in for the password
        if slave_pos is not None or not (await node_status(ctx, m))["channels"]:        # without a channel there is no account to keep
            raise StepFailed(f"{m['host_name']}: 복제 계정의 비밀번호를 안전하게 보낼 길이 없습니다(인증서를 확인하지 못했고 SSH도 되지 않음: {e})", "SSH 연결을 고친 뒤 다시 실행하세요") from e
        ctx.log("warn", f"{m['host_name']}: SSH도 되지 않아({e}), 이 서버가 이미 가진 복제 계정으로 원천만 바꿉니다")
        sts[-2] = adapter.change_master_sql(host=source["address"], port=source["port"], password=None)
        await admin(ctx, m, sts)
    st = await wait_threads(ctx, m, 30)
    if st["io"] != "Yes" or st["sql"] != "Yes":
        raise StepFailed(f"{m['host_name']}: 복제 스레드가 시작되지 않았습니다 (IO={st['io']}, SQL={st['sql']})",
                         f"IO {st['last_io_errno']}: {st['last_io_error'] or '-'} / SQL {st['last_sql_errno']}: {st['last_sql_error'] or '-'}")
    ctx.log("info", _brief(m["host_name"], st) + f" SSL={st['ssl']} verify_cert={st['ssl_verify']}")
    return st


async def _follow(ctx: JobContext, m: dict, source: dict) -> bool:
    """Point another replica at the new primary, unless it did not answer before. One that an earlier role change may have promoted is closed
    for its next start first, whatever comes after: with writes of its own it cannot follow."""
    away = m["id"] in ctx.data.get("away", ())
    if m["id"] == loose_candidate(ctx.db, m["cluster_id"]) and await _close_file(ctx, m) and not away:
        ctx.data["closed"] = m["id"]
    if not away:
        await point_to(ctx, m, source, slave_pos=None)
    return not away


async def promote(ctx: JobContext, m: dict) -> dict:
    await admin(ctx, m, ["SET SESSION sql_log_bin=0", "STOP ALL SLAVES", "RESET SLAVE ALL", "SET GLOBAL read_only=OFF"])
    st = await node_status(ctx, m)
    if st["channels"] or str(st["read_only"]) not in ("0", "OFF"):
        raise StepFailed(f"{m['host_name']}: 승격 후 상태 이상 (채널 {len(st['channels'])}개, read_only={st['read_only']})")
    return st


_PENDING_SQL = ("SELECT ID FROM information_schema.PROCESSLIST WHERE USER='dboc_admin' AND ID<>CONNECTION_ID() "
                "AND INFO LIKE 'SET GLOBAL read_only=%'")


async def _end_pending(ctx: JobContext, m: dict) -> None:
    """End a read_only statement of ours that still waits on the server: the client gave up on it, the server did not, and it
    would undo later whatever is set now."""
    r = await admin(ctx, m, _PENDING_SQL, log=False)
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
        return {"tables": {}, "verdict": "no-tables", "mismatched": [], "checked": 0}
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
            row["match"] = cs_p.get(t) is not None and all(v == cs_p.get(t) for v in row["nodes"].values())       # NULL: the table could not be read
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
    unread = [t for t in pending if None in (result[t]["primary"], *result[t]["nodes"].values())]
    if unread:
        ctx.log("error", f"체크섬을 읽지 못한 테이블(값이 NULL이거나 없음): {', '.join(unread)}")
    return {"tables": result, "verdict": verdict, "mismatched": pending, "unread": unread, "checked": len(tables)}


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
                                              "MASTER_USE_GTID=slave_pos, MASTER_SSL=1; START SLAVE. 그 전에 새 노드에서 비밀번호를 그대로 보내는 로그인 플러그인을 치움(dpkg-divert)"},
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
                cmd = (f"set -o pipefail; {dumpfile.NOW}{adapter.own_server(source['port'], 'mariadb-dump')}mariadb-dump {adapter.OWN_SOCKET} $t {dumpfile.SPEAK} --single-transaction --gtid --master-data=2 --routines --events --triggers "
                       "--hex-blob --default-character-set=utf8mb4 --databases " + " ".join(q(d) for d in dbs) + " | gzip -c")
                listed = await tables_of(ctx, source, dbs)
                d = await c.download(f"bash -c {q(cmd)}", dump, sudo=True)
            if d["exit"] != 0:
                raise StepFailed(*(adapter.socket_reason(d["stderr"], source["port"]) or dumpfile.stopped(d["stderr"]) or ("Primary 덤프 실패", d["stderr"][-800:])))
            await whole_dump(ctx, source, dbs, listed, dump)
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
        load = f'set -o pipefail; {adapter.own_server(me()["port"], loading=True)}{{ echo "SET SESSION sql_log_bin=0;"; gunzip -c; }} | mariadb --batch {adapter.OWN_SOCKET} $t {adapter.ONLY_SQL}'
        try:
            r = await ssh.upload(f"bash -c {q(load)}", dump, sudo=True)
        finally:
            dump.unlink(missing_ok=True)
        if not r.ok:
            raise StepFailed(*(adapter.socket_reason(r.stderr, me()["port"]) or ("새 노드에 덤프 적재 실패", r.stderr[-800:])))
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
        st = await point_to(ctx, target, source, slave_pos=pos, strict=True)
        return f"{target['host_name']} → {source['host_name']} IO=Yes SQL=Yes (SSL={st['ssl']})"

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
            raise StepFailed(f"체크섬 불일치(재시도 후에도 지속): {cons['mismatched']}" + (f" — 이 가운데 읽지 못한 테이블: {cons['unread']}" if cons["unread"] else ""),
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


# repl-guard: servers that replicate since before DBOC did this by itself, or where the files came back
async def _guard_plan(ctx: JobContext) -> dict:
    cl = cluster_row(ctx.db, int(ctx.params.get("cluster_id") or 0))
    if cl["topology"] != "replication" or cl["mode"] != "managed":
        raise PlanBlocked("DBOC가 관리하는 복제 클러스터에서만 합니다 (가져온 클러스터는 관찰 전용).")
    ctx.params["cluster_name"] = cl["name"]
    ms = members(ctx.db, cl["id"])
    return {"summary": f"{cl['name']}: Primary인 척하는 서버에 복제 계정의 비밀번호를 그대로 보내지 않게 함",
            "changes": [{"kind": "file", "path": f"{signins.PLUGIN_DIR}/<이름>.so", "detail": f"{m['host_name']}: 비밀번호를 그대로 보내는 로그인 플러그인({', '.join(signins.SHOWING)})을 "
                                                                                          "dpkg-divert로 <이름>.so.dboc-off로 옮김. 패키지를 업데이트해도 유지됨. 설정 파일의 plugin_dir도 함"} for m in ms],
            "data_impact": "없음", "downtime": "없음 (MariaDB를 다시 시작하지 않고 복제도 멈추지 않음)",
            "notes": ["플러그인 폴더와 상위 폴더를 root만 바꿀 수 있을 때만 옮깁니다. 하나라도 아니면 그 서버는 손대지 않고 '보호되지 않음'과 이유, 할 일을 보여 줍니다.",
                      "dboc_repl은 이 방식을 쓰지 않으므로 복제에는 영향이 없습니다. 서버의 mariadb, mariadb-dump 명령은 다른 폴더를 씁니다.",
                      "이 MariaDB가 FEDERATED나 Spider 테이블로 PAM 계정에 접속한다면 그 접속은 되지 않게 됩니다.",
                      "되돌리려면 서버에서 dpkg-divert --local --rename --remove <파일>을 실행하세요."]}


def _guard_steps(ctx: JobContext) -> list[Step]:
    async def apply(ctx: JobContext):
        done, ctx.data["open"] = [], []
        for m in members(ctx.db, int(ctx.params["cluster_id"])):        # one that is away does not keep the others waiting
            try:
                done.append(await signins.put_aside(ctx, m))
            except StepFailed as e:
                ctx.data["open"].append((str(e), e.hint))
            except SSHError as e:
                ctx.data["open"].append((f"{m['host_name']}: SSH 연결 실패({e})", "SSH 연결을 고친 뒤 다시 실행하세요"))
            except Exception as e:      # noqa: BLE001 — not foreseen; the other servers still get their turn
                ctx.data["open"].append((f"{m['host_name']}: 예상하지 못한 오류({type(e).__name__})", "다시 실행하세요. 되풀이되면 Controller의 로그를 보세요"))
        return "; ".join(done) or "막은 서버 없음"

    async def verify(ctx: JobContext):
        if ctx.data["open"]:
            raise StepFailed("; ".join(w for w, _ in ctx.data["open"]), "\n".join(dict.fromkeys(d for _, d in ctx.data["open"] if d)))
        return "모든 구성원에서 확인"

    return [Step("apply", "비밀번호를 그대로 보내는 로그인 플러그인 치우기", apply), Step("verify", "남은 서버가 없는지 확인", verify, verify=True)]


REPL_GUARD = JobDefinition(
    type="repl-guard", plan=_guard_plan, steps=_guard_steps, title=lambda ctx: f"복제 비밀번호 보호: {ctx.params.get('cluster_name')}",
    risk="low", requires_approval=True, changes_remote=True,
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
    if cand["desired"].get("role") == "fenced":
        reasons.append(f"후보 {cand['host_name']}는 격리된 서버입니다 — 먼저 '재합류'를 끝내세요")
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
    # a candidate in doubt is closed by the job before writes stop: the operator who approves has decided for the primary's data (warning below)
    reasons += _open_beside(await _open_servers(ctx, [m for m in ms if m["id"] not in (prim["id"], loose_candidate(ctx.db, cl["id"]) if m["id"] != cand["id"] else None)]))
    from ..proxysql.jobs import layers_of
    for layer in layers_of(ctx.db, cl["id"]):
        if cand["id"] in (layer["desired"].get("drained") or []):
            reasons.append(f"후보 {cand['host_name']}는 접속 계층 '{layer['name']}'에서 드레인(사용 중지) 상태 — 전환하면 그 계층에 쓰기 대상이 없습니다. 먼저 '복귀(ONLINE)'하세요")
    if reasons:
        raise PlanBlocked("Switchover 사전 조건 불충족", reasons)
    if (op := open_promotion(ctx.db, cl["id"])) and int(op["params"]["candidate_service_id"]) != cand["id"]:
        name = _names(ctx.db, op)[1]
        warnings.append(f"작업 #{op['id']}이 {name}에 보낸 승격의 결과가 정리되지 않았습니다. {prim['host_name']}의 데이터를 계속 쓰기로 정한 때만 승인하세요 — {name}만 받은 쓰기가 있으면 {name}에만 남습니다.")
    others = [m for m in ms if m["id"] not in (prim["id"], cand["id"])]
    p.update(cluster_name=cl["name"], old_primary_service_id=prim["id"])
    return {
        "summary": f"{cl['name']}: Primary {prim['host_name']} → {cand['host_name']} 계획 전환",
        "warnings": warnings,
        "current": {"primary": prim["host_name"], "gtid_binlog_pos": pst["gtid_binlog_pos"],
                    "candidate_slave_pos": cst["gtid_slave_pos"], "candidate_gtid_behind": adapter.gtid_behind(pst["gtid_binlog_pos"], cst["gtid_slave_pos"])},
        "changes": [
            {"kind": "freeze", "detail": f"{prim['host_name']}: 60-dboc.cnf role=replica (read_only=ON — 도중에 스스로 다시 시작해도 쓰기를 받지 않음. 기록하지 못하면 전환하지 않음), "
                                         "SET GLOBAL read_only=ON, GTID 위치 고정 확인 (쓰기 중단 시작)"},
            {"kind": "catch-up", "detail": f"{cand['host_name']}: MASTER_GTID_WAIT(고정 위치) — 도달하지 못하면 중단하고 설정 파일과 read_only를 되돌림"},
            {"kind": "promote", "detail": f"{cand['host_name']}: STOP SLAVE, RESET SLAVE ALL, read_only=OFF, 60-dboc.cnf role=primary"},
            {"kind": "demote", "detail": f"{prim['host_name']}: gtid_slave_pos=자신의 binlog 위치, CHANGE MASTER → {cand['host_name']}"},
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
        if str((await node_status(ctx, old))["read_only"]) not in ("0", "OFF"):      # not closed by this job: its undo must not open it
            raise StepFailed(f"현재 Primary {old['host_name']}가 이미 read_only입니다 — 이유를 확인한 뒤 다시 계획하세요")
        cst = await node_status(ctx, cand)
        if cst["io"] != "Yes" or cst["sql"] != "Yes" or cst["master_host"] != old["address"]:
            raise StepFailed(f"후보 상태 변화: IO={cst['io']} SQL={cst['sql']} source={cst['master_host']}")
        for m in ms:
            if m["id"] == loose_candidate(ctx.db, int(p["cluster_id"])) and m["id"] != cand["id"] and "read_only=OFF" in (await _open_now(ctx, m) or ""):
                await set_writable(ctx, m, False)
                ctx.log("warn", f"승격 결과를 확인하지 못한 {m['host_name']}가 쓰기를 받고 있어 먼저 닫았습니다(read_only=ON)")
        if open_ := _open_beside(await _open_servers(ctx, [m for m in ms if m["id"] != old["id"]])):
            raise StepFailed(" ".join(open_))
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
        ctx.data.update(frozen=True, old_closed=False)      # before the first change: without a reply it may still have been applied
        try:                            # first, while writes go on: from here on it cannot start writable next to the candidate, whoever starts it
            msg = await set_cnf_role(ctx, old, "replica", f", switchover #{ctx.job_id}")
        except (StepFailed, SSHError) as e:
            raise StepFailed(f"{old['host_name']}의 설정 파일을 읽기 전용으로 바꾸지 못했습니다({e}) — 전환 도중 스스로 다시 시작하면 쓰기 노드가 둘이 될 수 있어 승격하지 않습니다",
                             f"SSH 연결과 디스크를 확인한 뒤 다시 계획하세요. 고칠 수 없으면 {old['host_name']}의 MariaDB를 중지하거나 서버를 끈 뒤 Failover 계획을 만드세요. "
                             f"그 뒤에도 {old['host_name']}의 설정 파일은 쓰기 가능으로 남으니, '재합류' 전에는 켜지 마세요.") from e
        ctx.data["old_closed"] = True
        await admin(ctx, old, "SET GLOBAL read_only=ON")
        prev, stable_since = None, None
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline:
            pos = (await admin(ctx, old, "SELECT @@gtid_binlog_pos", log=False))[0].rows[0][0]
            if pos == prev:
                if time.monotonic() - stable_since >= 3:
                    ctx.data["freeze_pos"] = pos
                    return f"{old['host_name']} read_only=ON, GTID {pos} 3초간 고정; {msg}"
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
        ctx.result["promotion"] = "not-sent"
        # those that answered before: a dead one would only make the stop of writes longer
        if open_ := _open_beside(await _open_servers(ctx, [m for m in ms if m["id"] not in (old["id"], *ctx.data.get("away", ()))])):
            raise StepFailed(" ".join(open_))
        ctx.data["own_before"] = _own_writes(await node_status(ctx, cand))
        ost = await node_status(ctx, old)       # last, right before the promotion: it may have restarted by itself while the candidate caught up
        if str(ost["read_only"]) in ("0", "OFF") or ost["gtid_binlog_pos"] != ctx.data["freeze_pos"]:
            raise StepFailed(f"{old['host_name']}가 쓰기 중지 뒤에 다시 쓰기를 받았습니다 — 승격하지 않습니다",
                             "서버가 스스로 다시 시작했는지 확인한 뒤 다시 계획하세요.")
        st = await _send_promotion(ctx, cand)
        msg = await set_cnf_role(ctx, cand, "primary")
        ctx.data["cand_cnf"] = True
        return f"{cand['host_name']} 승격 (read_only=OFF, binlog {st['gtid_binlog_pos']}); {msg}"

    async def demote(ctx: JobContext):
        ms, old, cand = ms_()
        ost = await node_status(ctx, old)
        await point_to(ctx, old, cand, slave_pos=ost["gtid_binlog_pos"])
        ctx.data["demoted"] = True
        return f"{old['host_name']} → {cand['host_name']} 복제 (slave_pos={ost['gtid_binlog_pos']})"

    async def repoint(ctx: JobContext):
        ms, old, cand = ms_()
        done = []
        for m in ms:
            if m["id"] not in (old["id"], cand["id"]) and await _follow(ctx, m, cand):
                done.append(m["host_name"])
        return ("재지정: " + ", ".join(done)) if done else "다른 Replica 없음"

    async def model(ctx: JobContext):
        ms, old, cand = ms_()
        _set_primary_model(ctx.db, ctx.job_id, int(p["cluster_id"]), cand["id"], [m["id"] for m in ms if m["id"] != cand["id"]], closed=ctx.data.get("closed"))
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


def _set_primary_model(db, job_id: int, cid: int, new_primary: int, replica_ids: list[int], fenced=(), rejoined: int | None = None, closed: int | None = None):
    """fenced: these become fenced. A node that already is stays so: only its own rejoin (`rejoined`) lifts it, because only that
    compares its history and writes read_only into its config file. closed: this job did the second for a candidate in doubt."""
    with db.transaction() as db:
        keep = {r["id"] for r in db.all("SELECT id FROM services WHERE cluster_id=? AND json_extract(desired_json, '$.role')='fenced'", (cid,))}
        keep = (keep | set(fenced)) - {rejoined}
        c = db.one("SELECT desired_json FROM clusters WHERE id=?", (cid,))
        d = jloads(c["desired_json"], {}) or {}
        hist = d.get("primary_history", [])
        if d.get("primary_service_id") != new_primary and (loose := loose_candidate(db, cid)) != closed:
            keep.add(loose)     # an earlier candidate that may start writable: from here on nobody remembers it otherwise
        if d.get("primary_service_id") != new_primary:   # history records changes of primary only (rejoin keeps it)
            hist.append({"service_id": new_primary, "since": time.time(), "job": job_id})
        d.update(primary_service_id=new_primary, primary_history=hist[-20:], role_changes=int(d.get("role_changes") or 0) + 1)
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
    ro = (await node_status(ctx, prim))["read_only"]
    if str(ro) not in ("0", "OFF"):     # before the probe: dboc_admin can write in spite of read_only, and that write would be this node's alone
        raise StepFailed(f"검증 실패: Primary {prim['host_name']} read_only={ro}")
    pos = await write_probe(ctx, prim)
    pst = await node_status(ctx, prim)
    problems, ok = [], []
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
    if only is None:
        problems += await shut_returned(ctx, ms, prim)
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
        if lost := [n.removeprefix("layer:") for n, v in pf.items() if isinstance(v, dict) and not n.startswith("status:") and not v.get("followed")]:
            ctx.attention(f"DB의 역할 변경은 끝났지만, 접속 계층 {', '.join(lost)}가 쓰기를 {prim['host_name']}로 보내는 것을 확인하지 못했습니다. ProxySQL로 접속하는 앱은 쓰지 못하거나 다른 서버로 갈 수 있습니다.",
                          "접속 계층 화면에서 지금 쓰기가 가는 곳을 보고, 맞지 않으면 '재구성'을 실행하세요.")
        msg += "; 접속 계층 " + ", ".join(
            (f"{n[7:]} 백엔드 상태 {v['changed']}" if n.startswith("status:") else
             f"{n}: {'writer 전환 확인' if v.get('followed') else '미확인 ' + str(v.get('writer') or v.get('error') or '(쓰기를 보내는 곳이 없음)')} ({v.get('seconds', '-')}초)")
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
            f"아래 순서 말고는 {old}를 다른 방법으로 열지 마세요.\n"
            f"{cand}에 연결되면 — 쓰기 가능으로 관측되면 DBOC가 새 Primary로 기록합니다(클러스터 화면). 아니면 {cand}의 '재합류' 계획을 만드세요. "
            f"계획이 만들어지면 {old}의 MariaDB를 DBOC에서 다시 시작한 뒤 재합류를 승인하세요.\n"
            f"재합류가 갈라진 이력으로 거부되면 — {old}를 열지 마세요. {_took_writes(cand)}\n"
            f"{old}가 돌아오지 않으면 — Failover 계획을 만드세요. {cand}가 쓰기를 받고 있으면 DBOC가 새 Primary로 기록합니다.\n"
            f"{cand}가 돌아오지 않으면 — 그 서버가 꺼져 있고 다시 켜지지 않게 한 것을 확인하고, {cand}가 받았을 수 있는 쓰기를 잃어도 될 때만 "
            f"{old}의 MariaDB를 DBOC에서 다시 시작하세요. 그래도 읽기 전용이면 {old}의 {adapter.DBOC_CNF}에서 read_only = ON 줄을 지우고 다시 시작하세요.")


def _unknown_failover(old: str, cand: str, detail: str = "") -> tuple[str, str]:
    return (f"{cand}에 보낸 승격 명령의 결과를 확인하지 못했습니다{detail}.",
            f"아래 순서가 끝나기 전에는 구 Primary {old}를 켜지 마세요.\n"
            f"{cand}에 연결되면 — 쓰기 가능으로 관측되면 DBOC가 새 Primary로 기록합니다(클러스터 화면). 아니면 Failover 계획을 다시 만드세요.\n"
            f"Failover가 errant GTID로 거부되면 — {_took_writes(cand)}\n"
            f"{old}가 이미 돌아와 Failover가 거부되면 — {cand}의 '재합류' 계획을 만드세요. 계획이 만들어지면 {old}의 {adapter.DBOC_CNF}에서 read_only = ON 줄을 "
            f"지우고 MariaDB를 DBOC에서 다시 시작한 뒤 재합류를 승인하세요. 갈라진 이력으로 거부되면 {old}를 열지 말고 {cand}를 위와 같이 여세요.\n"
            f"{cand}가 돌아오지 않으면 — 그 서버가 꺼져 있고 다시 켜지지 않게 한 것을 확인하고, {cand}가 받았을 수 있는 쓰기를 잃어도 될 때만 "
            f"다른 후보를 직접 지정해(API의 candidate_service_id) Failover 계획을 만드세요.\n"
            f"{old}가 이미 돌아와 있고 {cand}가 돌아오지 않으면 — 같은 것을 확인한 뒤 {old}의 {adapter.DBOC_CNF}에서 read_only = ON 줄을 지우고 "
            f"MariaDB를 DBOC에서 다시 시작하세요. 접속 계층이 있으면 '재구성'도 실행하세요.")


def _both_action(old: str, cand: str) -> str:
    """The old primary took writes again while the promotion was in doubt: DBOC cannot know which data counts."""
    return (f"{old}와 {cand}가 모두 쓰기를 받았을 수 있습니다 — 어느 쪽을 쓸지 정하세요. 다른 쪽이 받은 쓰기는 그 서버에만 남습니다.\n"
            f"{old}를 계속 쓰려면 — {cand}의 MariaDB를 멈추세요(연결되지 않으면 그 서버가 다시 켜지지 않게 한 것을 확인). {old}의 MariaDB를 DBOC에서 다시 시작하고"
            f"(그래도 읽기 전용이면 {old}의 {adapter.DBOC_CNF}에서 read_only = ON 줄을 지우고 다시 시작), 접속 계층이 있으면 '재구성'을 실행하세요. {cand}에는 그 뒤에 '재합류'를 실행하세요 — {cand}만 받은 쓰기가 있으면 거절되고 재시딩(DBOC 밖에서)이 필요합니다.\n"
            f"{cand}를 계속 쓰려면 — {old}의 MariaDB를 멈추세요. {cand}가 읽기 전용이면 {cand}의 {adapter.DBOC_CNF}에서 read_only = ON 줄을 지우고 다시 시작하세요. "
            f"그다음 {cand}를 후보로 직접 지정해(API의 candidate_service_id) Failover 계획을 만들면 DBOC가 {cand}를 Primary로 기록합니다.\n"
            f"{old}의 데이터를 쓰려는데 {old}가 돌아오지 않으면 — {cand}의 MariaDB를 멈추고 {old}를 따라가던 다른 Replica를 후보로 직접 지정해 Failover 계획을 만드세요.")


def _kept_action(old: str, cand: str) -> str:
    """The operator went on with the old primary: what is left of that order."""
    return (f"{old}를 계속 쓰기로 했습니다. {cand}의 MariaDB가 실행 중이면 먼저 멈추세요. {old}가 읽기 전용이면 {old}의 {adapter.DBOC_CNF}에서 read_only = ON 줄을 지우고 MariaDB를 DBOC에서 다시 시작하세요. "
            f"접속 계층이 있으면 '재구성'을 실행하세요. 그다음 {cand}에 '재합류'를 실행하세요 — {cand}만 받은 쓰기가 있으면 거절되고 재시딩(DBOC 밖에서)이 필요합니다. "
            f"그 전에는 {cand}의 MariaDB를 시작하지 마세요 — 쓰기 가능으로 시작해 쓰기 노드가 둘이 될 수 있습니다.")


def _open_question(db, op: dict, detail: str = "") -> tuple[str, str]:
    """(why, action) of an open promotion, for a failover that meets it."""
    names = _names(db, op)
    why, action = _unknown_failover(*names, detail)
    return why, _both_action(*names) if op["result"].get("reopened") else action


def _after_promotion(old: str, cand: str, left: list[str], demoted: bool, cand_cnf: bool, proxy: bool = False, closed: bool = False) -> str:
    """What is left to do once the candidate is the recorded primary. closed: the old one is known to start read-only."""
    out = f"{', '.join(left)}에 '재합류'를 실행하세요(한 대씩)." if left else "'복제·일관성 점검'으로 복제를 확인하세요."
    if not demoted and not closed:
        out += f" 그 전에는 {old}의 MariaDB를 서버에서 직접 다시 시작하지 마세요 — 쓰기 가능으로 시작해 쓰기 노드가 둘이 될 수 있습니다."
    if not demoted and proxy:
        out += " 접속 계층은 아직 이 기록대로 바뀌지 않았습니다 — 접속 계층 '재구성'을 먼저 실행하세요."
    if not cand_cnf:
        out += (f" {cand}의 {adapter.DBOC_CNF}에 read_only = ON이 남아 있을 수 있습니다 — 그 줄을 지우지 않으면 다시 시작한 뒤 쓰기가 막힙니다"
                "(이미 막혔으면 줄을 지우고 다시 시작).")
    return out


def _reopen_action(old: str) -> str:
    return (f"{old}에 연결되면 {old}의 MariaDB를 DBOC에서 다시 시작하세요(서버 화면 → 서비스 다시 시작). "
            f"그래도 읽기 전용이면 {old}의 {adapter.DBOC_CNF}에서 read_only = ON 줄을 지우고 다시 시작하세요.")


async def _reopen(ctx: JobContext, old: dict, why: str) -> None:
    left = closed = None
    try:
        await set_writable(ctx, old, True)      # first: applications wait, and SSH may take a while
        ctx.log("warn", f"{why} — {old['host_name']} read_only=OFF 확인 (쓰기 재개).")
    except StepFailed as e:
        closed = e
    if "old_closed" in ctx.data:                # this job wrote into its file, or tried to
        try:
            if await closed_by_switchover(ctx, old):
                ctx.log("info", await set_cnf_role(ctx, old, "primary"))
                if not closed:
                    try:
                        await set_writable(ctx, old, True)      # again: with the line still there, a restart since then came up closed
                    except StepFailed as e:
                        closed = e
        except (StepFailed, SSHError) as e:
            left = e
    if closed:
        ctx.attention(f"{why} — {old['host_name']}의 쓰기를 다시 열었는지 확인하지 못했습니다: {closed}", _reopen_action(old["host_name"]))
    elif left:
        ctx.attention(*_line_left(old["host_name"], left))


async def _done_but_unverified(ctx: JobContext, cand: dict) -> None:
    try:
        open_ = str((await node_status(ctx, cand))["read_only"]) in ("0", "OFF")
    except StepFailed:
        open_ = False
    if not open_:
        return ctx.attention(f"역할 전환은 끝났지만(DBOC 기록 Primary={cand['host_name']}) 지금 {cand['host_name']}에 쓸 수 없습니다.",
                             f"{cand['host_name']}의 MariaDB 상태를 확인해 DBOC에서 다시 시작하세요. 그래도 읽기 전용이면 {adapter.DBOC_CNF}에서 read_only = ON 줄을 지우고 다시 시작하세요. 돌아오지 않으면 Failover 계획을 만드세요.")
    ctx.log("warn", f"역할 전환은 끝났고 DBOC 기록도 Primary={cand['host_name']}입니다. 마지막 검증만 마치지 못했습니다({_ended(ctx)}) — "
                    "'복제·일관성 점검'으로 확인하세요.")


async def _send_promotion(ctx: JobContext, cand: dict) -> dict:
    """promote(), marked before the statement is sent: without a reply it may still have been applied, now or later."""
    await _end_pending(ctx, cand)               # a close that nobody waits for any more would undo the promotion
    ctx.data.update(promote_sent=True, no_cancel=True)
    ctx.result["promotion"] = "unknown"
    st = await promote(ctx, cand)
    ctx.data["promoted"] = True
    ctx.result["promotion"] = "applied"
    return st


def record_promotion(db, job: dict, cid: int, cand_id: int, demoted: bool) -> None:
    """The candidate is the primary in fact: make DBOC's record say so. An old primary whose demotion did not finish is recorded as
    fenced: it may hold writes nobody else has, and after a failover its config file may still start it writable. Only 'rejoin' may bring it back."""
    ids = [r["id"] for r in db.all("SELECT id FROM services WHERE cluster_id=? AND kind='mariadb' AND id<>?", (cid, cand_id))]
    p = job["params"]
    _set_primary_model(db, job["id"], cid, cand_id, ids, fenced=({p["old_primary_service_id"]} if not demoted else set()) | {p.get("set_aside_service_id")})


async def _promotion_stays(ctx: JobContext, ms: list[dict], old: dict, cand: dict) -> None:
    """After the promotion nothing is taken back (the candidate accepts writes). Record it and list exactly what is left."""
    demoted = bool(ctx.data.get("demoted"))
    record_promotion(ctx.db, {"id": ctx.job_id, "params": ctx.params}, int(ctx.params["cluster_id"]), cand["id"], demoted)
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
    todo = {"demoted": demoted, "cand_cnf": bool(ctx.data.get("cand_cnf")), "proxy": False, "closed": bool(ctx.data.get("old_closed"))}
    ctx.result.update(left=left, todo=todo)
    from ..proxysql.jobs import sync_backends
    await sync_backends(ctx, int(ctx.params["cluster_id"]))
    try:
        now = "쓰기 가능 확인" if str((await node_status(ctx, cand))["read_only"]) in ("0", "OFF") else "지금은 읽기 전용"
    except StepFailed as e:
        now = f"지금은 연결되지 않음: {e}"
    ctx.attention(f"승격 뒤 {_ended(ctx)} — Primary는 {cand['host_name']}({now})이고 DBOC 기록도 그렇게 고쳤습니다. "
                  f"연결을 마치지 못한 서버: {', '.join(left) or '없음'}.",
                  _after_promotion(old["host_name"], cand["host_name"], left, **todo))


async def _candidate_took_writes(ctx: JobContext, ms: list[dict], old: dict, cand: dict) -> None:
    """Closed now, but it accepted writes nobody else has: it is the primary. Open it again rather than going back to the old one."""
    try:
        await set_writable(ctx, cand, True)
    except StepFailed as e:
        record_promotion(ctx.db, {"id": ctx.job_id, "params": ctx.params}, int(ctx.params["cluster_id"]), cand["id"], demoted=False)
        return ctx.attention(f"{cand['host_name']}가 승격되어 쓰기를 받은 뒤 다시 열리지 않았습니다: {e}. 새 데이터가 있는 {cand['host_name']}를 Primary로 기록했습니다.",
                             f"{cand['host_name']}에서 SET GLOBAL read_only=OFF를 실행하고 {adapter.DBOC_CNF}의 read_only = ON 줄을 지우세요. "
                             f"{old['host_name']}는 열지 말고 그 뒤에 '재합류'하세요.")
    await _promotion_stays(ctx, ms, old, cand)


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
        ctx.result["promotion"] = "closed"
        await _reopen(ctx, old, f"승격을 확인하지 못해 되돌림 ({cand['host_name']} read_only=ON 확인, 그 사이 받은 쓰기 없음)")
        if st["io"] != "Yes" or st["sql"] != "Yes":
            ctx.log("warn", f"다음 행동: {cand['host_name']}는 복제가 끊긴 상태입니다 — '재합류'로 다시 연결하세요.")
        return
    await _candidate_took_writes(ctx, ms, old, cand)


def _switch_interrupted(db, job: dict, started: set[str]):
    if "freeze" not in started or "model" in started:
        return None
    old, cand = _names(db, job)
    if "promote" in started:
        return _unknown_switch(old, cand)
    return (f"Switchover가 승격 전에 멈췄습니다 — {old}의 쓰기가 멈춘 채일 수 있습니다(쓰기 가능한 노드 없음). "
            f"지금 쓰기를 받고 있어도 스스로 다시 시작하면 읽기 전용으로 시작할 수 있습니다."), _reopen_action(old)


ROLE_JOBS = "('switchover','failover','rejoin','restore','galera-create')"     # jobs that stop or move writes


def _sent_promotion(db, cid: int) -> dict | None:
    """The last switchover/failover that is over and sent a promotion which may have been applied. result.promotion: not-sent | unknown |
    applied | closed (seen closed, without writes of its own) | settled (settle_promotion). Missing: the Controller stopped in between."""
    j = db.one("SELECT j.* FROM jobs j JOIN job_steps s ON s.job_id=j.id AND s.key='promote' WHERE j.cluster_id=? AND j.type IN ('switchover','failover') "
               "AND j.status IN ('succeeded','failed','cancelled','interrupted') AND s.status IN ('succeeded','failed','interrupted') "
               "AND COALESCE(json_extract(j.result_json, '$.promotion'), '') NOT IN ('not-sent','closed','settled') ORDER BY j.started_at DESC, j.id DESC LIMIT 1", (cid,))
    return j and {**j, "params": jloads(j["params_json"], {}) or {}, "result": jloads(j["result_json"], {}) or {}}


def _loose_promotion(db, cid: int) -> tuple[dict | None, bool]:
    """The job whose promotion was sent and whose candidate is not accounted for: it may accept writes, or start writable, while DBOC records the
    old primary. Over with a new record, with the candidate's rejoin, or once it was seen following the old primary (settle_promotion).
    True: the operator went on with the old primary (started it again after it took writes), only the candidate is left to bring back. That is
    open again when the candidate is seen writable afterwards, until it is stopped through DBOC or the old primary is started once more."""
    j = _sent_promotion(db, cid)
    if not j or j["status"] == "succeeded" or (j["status"] != "interrupted" and j["result"].get("promotion", "unknown") != "unknown"):
        return None, False                  # 1.1.0 stored no promotion state: its failed jobs are a question too
    old, cand = j["params"].get("old_primary_service_id"), int(j["params"].get("candidate_service_id") or 0)
    d = jloads(db.one("SELECT desired_json FROM clusters WHERE id=?", (cid,))["desired_json"], {}) or {}
    known = {r["id"] for r in db.all("SELECT id FROM services WHERE cluster_id=?", (cid,))}

    def done(types: str, sid, since=0, actions="'start','restart'", at="started_at") -> bool:
        return bool(db.one(f"SELECT 1 FROM jobs WHERE type='{types}' AND status='succeeded' AND {at}>? AND json_extract(params_json, '$.service_id')=? "
                           f"AND COALESCE(json_extract(params_json, '$.action'), 'restart') IN ({actions})", (max(j["finished_at"], since), sid)))
    if d.get("primary_service_id") != old or not {old, cand} <= known or done("rejoin", cand):
        return None, False
    writer = (db.one("SELECT o.ts FROM observations o JOIN services s ON s.host_id=o.host_id WHERE s.id=? AND o.name='mariadb' "
                     "AND json_extract(o.value_json, '$.read_only')='OFF'", (cand,)) or {}).get("ts") or 0
    return j, bool(j["result"].get("reopened") and done("service-control", old)
                   and (writer <= j["finished_at"] or done("service-control", old, writer) or done("service-control", cand, writer, "'stop'", "finished_at")))


def open_promotion(db, cid: int) -> dict | None:
    """The job whose promotion is still an open question."""
    j, kept = _loose_promotion(db, cid)
    return None if kept else j


def _note(db, j: dict, **result) -> None:
    j["result"].update(result)
    db.execute("UPDATE jobs SET result_json=? WHERE id=?", (jdumps(j["result"]), j["id"]))


def settle_promotion(db, cid: int) -> None:
    """After each reading of the servers: keep what it says about an open promotion, a later outage must not turn it into a question again."""
    j, kept = _loose_promotion(db, cid)
    if j:
        old, cand = j["params"]["old_primary_service_id"], int(j["params"]["candidate_service_id"])

        def seen(sid) -> dict:              # the last good reading after that job, also of a server that is gone by now
            at = {r["name"]: jloads(r["value_json"], None) for r in db.all(
                "SELECT o.name, o.value_json FROM observations o JOIN services s ON s.host_id=o.host_id WHERE s.id=? AND o.name IN ('mariadb','replication') AND o.ts>?",
                (sid, j["finished_at"]))}
            return {"read_only": (at.get("mariadb") or {}).get("read_only"), "sources": [ch.get("Master_Host") for ch in at.get("replication") or []]}
        address = db.one("SELECT h.address FROM services s JOIN hosts h ON h.id=s.host_id WHERE s.id=?", (old,))["address"]
        if seen(cand)["read_only"] == "ON" and address in seen(cand)["sources"]:
            _note(db, j, promotion="settled")
            return settle_promotion(db, cid)
        if seen(old)["read_only"] == "OFF" and not j["result"].get("reopened"):
            _note(db, j, reopened=True)     # it takes writes the candidate does not have: that one is no longer adopted by itself
            return settle_promotion(db, cid)        # decided at once when the operator had started it through DBOC
    if not j or kept:                       # no question (left): a failover's mark on the server that is still the primary is out of date
        h = db.one("SELECT s.host_id FROM clusters c JOIN services s ON s.id=json_extract(c.desired_json, '$.primary_service_id') JOIN hosts h ON h.id=s.host_id "
                   "WHERE c.id=? AND h.state='fenced' AND h.state_reason LIKE 'Failover #%'", (cid,))
        if h:
            set_host_state(db, h["host_id"], "unreachable", "그대로 Primary입니다 — Failover의 격리를 해제")       # the collector sets what it finds
        if (sent := _sent_promotion(db, cid)) and sent["status"] == "interrupted" and not {"todo", "over"} & sent["result"].keys():
            steps = {s["key"]: s["status"] for s in db.all("SELECT key, status FROM job_steps WHERE job_id=?", (sent["id"],))}
            if steps.get("model") == "pending" and db.one("SELECT 1 FROM clusters WHERE id=? AND json_extract(desired_json, '$.primary_service_id')=?",
                                                          (cid, int(sent["params"]["candidate_service_id"]))):
                _leave_rest(db, sent, cid, steps)       # the Controller died right after its failure handling had recorded the candidate
        last = _last_action(db, cid, "('switchover','failover')")
        prim = db.one("SELECT s.observed_json, s.observed_at FROM clusters c JOIN services s ON s.id=json_extract(c.desired_json, '$.primary_service_id') WHERE c.id=?", (cid,)) or {}
        o = jloads(prim.get("observed_json"), {}) or {}
        if last and not {"todo", "over"} & last["result"].keys() and o.get("sql_ok") and o.get("read_only") == "OFF" and prim["observed_at"] > last["finished_at"]:
            _note(db, last, over=True)      # it was about a cluster without a writer: a later stop must not bring the old advice back


def _last_action(db, cid: int, types: str) -> dict | None:
    """The last job of these types that left something to do; one that succeeded since then ends it."""
    j = db.one(f"SELECT id, started_at, finished_at, params_json, result_json FROM jobs WHERE cluster_id=? AND type IN {types} AND started_at IS NOT NULL AND "
               "(json_extract(result_json, '$.attention.action') IS NOT NULL OR (status='succeeded' AND type<>'rejoin')) "
               "ORDER BY COALESCE(json_extract(result_json, '$.asof'), started_at) DESC, json_extract(result_json, '$.asof') DESC, id DESC LIMIT 1", (cid,))
    j = j and {**j, "params": jloads(j["params_json"], {}) or {}, "result": jloads(j["result_json"], {}) or {}}
    return j if j and (j["result"].get("attention") or {}).get("action") else None


def promotion_action(db, cid: int) -> dict | None:
    """What is left to do about a candidate that is not accounted for: its job, the two servers of that job and the text."""
    op, kept = _loose_promotion(db, cid)
    if not op:
        return None
    text = _kept_action if kept else _both_action if op["result"].get("reopened") else _unknown_switch if op["type"] == "switchover" else _unknown_failover
    out = text(*_names(db, op))
    return {"job": op, "old": op["params"]["old_primary_service_id"], "candidate": int(op["params"]["candidate_service_id"]),
            "action": f"{out if isinstance(out, str) else out[1]} (작업 #{op['id']})"}


def open_action(db, cid: int, types: str = ROLE_JOBS) -> str | None:
    """The next action left by the job that stopped or moved the cluster's writes: an open promotion first, then the last job that left one."""
    left, last = promotion_action(db, cid), _last_action(db, cid, types)
    if left and (not left["job"]["result"].get("reopened") or not last or last["result"].get("over") or last["started_at"] <= left["job"]["started_at"]):
        return left["action"]
    j = last
    if not j or j["result"].get("over"):
        return None
    r = j["result"]
    action = r["attention"]["action"]
    if action and "todo" in r:              # name only what is still left: every rejoin since then finished a part of it
        back = {x["h"] for x in db.all("SELECT h.name AS h FROM jobs j JOIN hosts h ON h.id=j.host_id WHERE j.cluster_id=? AND j.type='rejoin' AND j.status='succeeded' "
                                             "AND j.started_at>?", (cid, r.get("asof") or j["started_at"]))}
        old, cand = _names(db, j)
        left, t = [n for n in r.get("left", []) if n not in back], r["todo"]
        action = _after_promotion(old, cand, left, t["demoted"] or old in back, t["cand_cnf"], t["proxy"], t.get("closed", False)) if left or not t["cand_cnf"] else None
    return f"{action} (작업 #{j['id']})" if action else None


def loose_candidate(db, cid: int) -> int | None:
    j, _ = _loose_promotion(db, cid)
    return int(j["params"]["candidate_service_id"]) if j else None


def adopt_promotion(db, cid: int, writable, closed, chosen: bool = False) -> dict | None:
    """The last role change ended early after its promotion was sent, and the servers now answer: record what they show.
    writable(service_id): observed after that job with read_only=OFF and no replication channel. closed(service_id, failover): observed
    read_only=ON after that job (or not answering, for the failed primary of a failover). chosen: the operator decided for this candidate,
    otherwise it is not adopted once the old primary took writes again. Returns the job, with what is left to do as `action`, when the
    record was changed."""
    j = _sent_promotion(db, cid)
    if not j or j["status"] == "succeeded" or (j["result"].get("reopened") and not chosen):
        return None
    p, steps = j["params"], {s["key"]: s["status"] for s in db.all("SELECT key, status FROM job_steps WHERE job_id=?", (j["id"],))}
    old, cand = p.get("old_primary_service_id"), int(p.get("candidate_service_id") or 0)
    d = jloads(db.one("SELECT desired_json FROM clusters WHERE id=?", (cid,))["desired_json"], {}) or {}
    if steps.get("promote") not in ("succeeded", "failed", "interrupted") or d.get("primary_service_id") != old \
            or not writable(cand, j["finished_at"]) or not closed(old, j["finished_at"], j["type"] == "failover"):
        return None
    record_promotion(db, j, cid, cand, steps.get("demote") == "succeeded")
    return {**j, "action": _leave_rest(db, j, cid, steps)}


def _leave_rest(db, j: dict, cid: int, steps: dict[str, str]) -> str:
    """The candidate is the recorded primary of a role change that ended early: store what is left to do, going by the steps that finished."""
    old, cand, names, demoted = j["params"].get("old_primary_service_id"), int(j["params"]["candidate_service_id"]), _names(db, j), steps.get("demote") == "succeeded"
    left = [r["name"] for r in db.all("SELECT s.id, h.name FROM services s JOIN hosts h ON h.id=s.host_id WHERE s.cluster_id=? AND s.id<>? ORDER BY s.id", (cid, cand))
            if (not demoted if r["id"] == old else steps.get("repoint") != "succeeded")]
    todo = {"demoted": demoted, "cand_cnf": steps.get("promote") == "succeeded" and not j["result"].get("shut"), "proxy": bool(db.one("SELECT 1 FROM proxy_layers WHERE cluster_id=?", (cid,)))}
    action = _after_promotion(*names, left, **todo)
    # as of the last job started so far: what those jobs advised is out of date, what later ones do counts
    asof = db.one("SELECT MAX(started_at) AS t FROM jobs WHERE cluster_id=?", (cid,))["t"]
    _note(db, j, promotion="applied", asof=asof, left=left, todo=todo, over=False,         # the old advice no longer fits
          attention={"why": f"승격이 적용된 것을 확인해 {names[1]}를 Primary로 기록했습니다.", "action": action})
    db.insert("INSERT INTO events(ts, source, severity, scope, title, detail) VALUES (?,?,?,?,?,?)",
              (time.time(), "collector", "warn", f"cluster:{cid}", f"끝나지 않은 역할 전환을 관측으로 확인 (작업 #{j['id']})",
               f"승격이 적용된 것을 확인해 {names[1]}를 Primary로 기록했습니다. {action}"))
    return action


SWITCHOVER = JobDefinition(
    type="switchover", plan=_switch_plan, steps=_switch_steps,
    title=lambda ctx: f"Switchover: {ctx.params.get('cluster_name')} → {ctx.host['name'] if ctx.host else ''}",
    risk="high", requires_approval=True, changes_remote=True, on_failure=_switch_failure, on_interrupted=_switch_interrupted,
)


# ---------------------------------------------------------------------------------------------
# failover (operator-guided: plan shows evidence + possible loss; human approves)
# ---------------------------------------------------------------------------------------------

_NO_CONNECTION = (0, 2002, 2003, 2005, 2006, 2013)


def _from_server(code) -> bool:
    """The server itself sent this error (too many connections, wrong password), so it runs. The client's own codes are 2xxx."""
    return bool(int(code or 0)) and not 2000 <= int(code) < 3000


def _heard(others: list[dict], source: str | None, io: str | None, errno) -> bool:
    """A replica has a link to the primary, or the primary refuses it with an error of its own. A source that is not one of the other
    members counts as the primary: it may be configured by another name."""
    return source not in {m["address"] for m in others} and (io == "Yes" or (io == "Connecting" and _from_server(errno)))


async def _rejects(m: dict, e: SQLError) -> bool:
    """It runs, but does not let DBOC in; or DBOC does not go in, because the server shows an unknown certificate (it started again and SSH is away)."""
    return _from_server(e.code) or e.code == sqlwire.UNTRUSTED and await asyncio.to_thread(sqlwire.listens, m["address"], m["port"])


async def _answers(ctx: JobContext, m: dict) -> tuple[bool, str]:
    try:
        await query(m["address"], m["port"], "dboc_admin", _admin_pw(ctx, m), "SELECT 1", timeout=3)
        return True, "ok"
    except SQLError as e:
        return await _rejects(m, e), f"실패: {e}"


async def _open_now(ctx: JobContext, m: dict, loose: int | None = None) -> str | None:
    """Why this server may be accepting writes. One that does not answer gives no reason: the operator was told that an isolated server may
    come back writable. An error from the server itself counts for one that DBOC did not close: an isolated one, or a candidate in doubt (loose)."""
    try:
        ro = (await query(m["address"], m["port"], "dboc_admin", _admin_pw(ctx, m), "SELECT @@read_only", timeout=3)).rows[0][0]
    except SQLError as e:
        return f"실행 중이지만 접속을 거절해 쓰기 가능한지 알 수 없습니다({e})" if (m["desired"].get("role") == "fenced" or m["id"] == loose) and await _rejects(m, e) else None
    return "쓰기 가능(read_only=OFF) 상태입니다" if str(ro) in ("0", "OFF") else None


async def _open_servers(ctx: JobContext, ms: list[dict]) -> dict[str, str]:
    loose = loose_candidate(ctx.db, ms[0]["cluster_id"]) if ms else None
    return {m["host_name"]: why for m, why in zip(ms, await asyncio.gather(*[_open_now(ctx, m, loose) for m in ms])) if why}


def _open_beside(open_: dict[str, str]) -> list[str]:
    """Why no switchover now: somebody else than the primary accepts writes already."""
    return [f"{n}가 {why} — 지금 Primary가 아닌 서버가 쓰기를 받고 있을 수 있어 Primary를 옮기지 않습니다. {n}에 '재합류'를 실행하거나 {n}의 MariaDB를 DBOC에서 중지한 뒤 다시 계획하세요."
            for n, why in open_.items()]


async def shut_returned(ctx: JobContext, ms: list[dict], prim: dict, old: int | None = None) -> list[str]:
    """Isolated servers (and the old primary of a failover) that came back accepting writes next to the primary: close them. Only the live value; the
    config file is the business of their rejoin. Returns why one may still be open."""
    left = []
    back = [m for m in ms if m["id"] != prim["id"] and (m["id"] == old or m["desired"].get("role") == "fenced")]
    for m, why in zip(back, await asyncio.gather(*[_open_now(ctx, m) for m in back])):
        if not why:
            continue
        try:
            await set_writable(ctx, m, False, tries=1)
            ctx.log("warn", f"격리한 {m['host_name']}가 쓰기 가능한 상태로 돌아와 있어 쓰기를 닫았습니다(read_only=ON). 그동안 {m['host_name']}만 받은 쓰기가 있으면 {m['host_name']}에만 있습니다 — "
                            f"다음 행동: {m['host_name']}에 '재합류'를 실행하세요. 갈라진 쓰기가 있으면 거절하고 알려 줍니다.")
        except StepFailed as e:
            left.append(f"{m['host_name']}가 {why}: Primary {prim['host_name']}와 함께 쓰기를 받을 수 있는데 닫지 못했습니다({e}). {m['host_name']}의 MariaDB를 지금 중지하세요")
    return left


async def before_opening(ctx: JobContext, cid: int, sid: int, close: bool = False) -> list[str]:
    """The recorded primary is about to be started, and starts writable: why not now (another member accepts writes and this one does not yet).
    close: the operator goes on with it, so a candidate that is not accounted for must not start writable any more, whoever starts it."""
    ms = members(ctx.db, cid)
    prim = next(m for m in ms if m["id"] == sid)
    if not await _open_now(ctx, prim):
        if open_ := await _open_servers(ctx, [m for m in ms if m["id"] != sid]):
            return [f"{n}가 {why} — 쓰기 노드가 둘이 될 수 있습니다. {n}의 MariaDB를 먼저 중지하세요(DBOC에서 중지하거나 서버를 끔)." for n, why in open_.items()]
    for m in ms:
        if close and m["id"] == loose_candidate(ctx.db, cid) and await _close_file(ctx, m):
            _note(ctx.db, _loose_promotion(ctx.db, cid)[0], shut=True)      # to be told if it becomes the primary after all
    return []


async def _close_file(ctx: JobContext, m: dict) -> bool:
    """A candidate that is not accounted for must not start writable any more, whoever starts it."""
    try:
        ctx.log("info", await set_cnf_role(ctx, m, "replica"))
        return True
    except Exception as e:  # noqa: BLE001 — not reachable: the plan told the operator to keep it off
        ctx.log("warn", f"{m['host_name']}의 설정 파일을 읽기 전용으로 바꾸지 못했습니다({e}) — 다시 켜지면 쓰기 가능으로 시작할 수 있습니다. '재합류' 전에는 켜지 마세요.")
        return False


async def _primary_down_evidence(ctx: JobContext, prim: dict, reps: list[dict], isolated: list[dict]) -> dict:
    ev = {"controller_sql": None, "ssh": None, "systemd": None, "replicas": {}, "isolated_writable": {}}
    ev["answers"], ev["controller_sql"] = await _answers(ctx, prim)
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
                                              "slave_pos": st["gtid_slave_pos"], "current_pos": st["gtid_current_pos"], "binlog_state": st["gtid_binlog_state"], "read_only": st["read_only"],
                                              "server_id": int(st["server_id"]), "master_host": st["master_host"],
                                              "heard": _heard(reps + isolated, st["master_host"], st["io"], st["last_io_errno"])}
        except StepFailed as e:
            ev["replicas"][m["host_name"]] = {"error": str(e)}
    ev["isolated_writable"] = await _open_servers(ctx, isolated + [m for m in reps if "error" in ev["replicas"][m["host_name"]]])
    return ev


def _last_reading(db, prim: dict) -> tuple[float, dict]:
    o = db.one("SELECT value_json, ts FROM observations WHERE host_id=? AND name='mariadb'", (prim["host_id"],))
    return (o["ts"], jloads(o["value_json"], {}) or {}) if o and o["value_json"] else (0, {})


def _second_writers(ev: dict, but: str | None) -> list[str]:
    """Why a promotion now would make two writers."""
    out = [f"{n}가 쓰기 가능(read_only=OFF) 상태입니다 — 승격하면 쓰기 노드가 둘이 됩니다. 먼저 확인하세요."
           for n, r in ev["replicas"].items() if n != but and str(r.get("read_only")) in ("0", "OFF")]
    return out + [f"{n}가 {why} — 승격하면 쓰기 노드가 둘이 될 수 있습니다. {n}의 MariaDB를 DBOC에서 중지하거나 서버를 끈 뒤 다시 계획하세요."
                  for n, why in ev["isolated_writable"].items() if n != but]


def _proven_down(ev: dict, strangers: list[str]) -> bool:
    """Something besides the Controller's own connection says that the primary is down: its server, or a replica that is trying to reach it
    and gets no connection. A stopped replica does not try, and one that fails for another reason (TLS) did reach something."""
    tries = [int(r["io_errno"] or 0) for n, r in ev["replicas"].items() if "error" not in r and n not in strangers and r["io"] == "Connecting"]
    return ev["systemd"] in ("inactive", "failed") or (bool(tries) and all(e in _NO_CONNECTION for e in tries))


def _strangers(db, cid: int, prim: dict, reps: list[dict], ev: dict) -> list[str]:
    """Reachable replicas that do not replicate from this primary: they lack what it committed, and their broken link says nothing about it.
    One that lost its channel to an earlier promotion attempt against the same primary still counts as following while it has everything
    that primary is known to have."""
    tried, (seen, last), ids = set(), _last_reading(db, prim), {m["id"]: m["host_name"] for m in reps}
    for j in db.all("SELECT j.type, j.status, j.finished_at, j.params_json, json_extract(j.result_json, '$.reopened') AS reopened, json_extract(j.result_json, '$.promotion') AS sent FROM jobs j JOIN job_steps s ON s.job_id=j.id AND s.key='promote' WHERE j.cluster_id=? "
                    "AND j.type IN ('switchover','failover') AND s.status IN ('succeeded','failed','interrupted') ORDER BY j.id DESC", (cid,)):
        p = jloads(j["params_json"], {}) or {}
        if j["status"] == "succeeded" or j["sent"] == "applied" or p.get("old_primary_service_id") != prim["id"]:
            break                           # before that somebody else was the primary
        if j["reopened"] or (j["type"] == "switchover" and j["sent"] in ("not-sent", "closed")):
            break                           # that attempt went back to a primary that worked
        cand = int(p.get("candidate_service_id") or 0)
        if seen <= (j["finished_at"] or 0) or adapter.gtid_ahead(ev["replicas"].get(ids.get(cand), {}).get("current_pos"), last.get("gtid_binlog_pos")):
            tried.add(cand)
    return [m["host_name"] for m in reps if "error" not in (r := ev["replicas"][m["host_name"]]) and r["master_host"] != prim["address"]
            and not (not r["master_host"] and m["id"] in tried)]


async def _stopped(ctx: JobContext, m: dict) -> bool:
    """Its server says that mariadbd does not run. No answer is no proof."""
    try:
        async with await ctx.engine.ssh.connect(host_row(ctx.db, m["host_id"])) as c:
            return (await c.run("systemctl is-active mariadb", log=False, timeout=10)).stdout.strip() in ("inactive", "failed")
    except Exception:  # noqa: BLE001
        return False


# A hung server does not follow SIGTERM. The stop job that systemd has by then keeps it from starting the unit again after SIGKILL
_STOP_SQL_SERVER = ("timeout 30 systemctl stop mariadb || { systemctl kill -s KILL mariadb; sleep 1; timeout 30 systemctl stop mariadb; }; systemctl is-active mariadb")


async def _stop_old(ctx: JobContext, old: dict) -> str:
    """The primary that nobody gets an answer from, on a server that can be reached: hanging, or cut off for all but the applications next to it.
    It would go on taking writes next to the new one. Returns how it went, raises unless its server says that it is stopped."""
    ctx.data["old_stopped"] = True
    try:
        async with await ctx.engine.ssh.connect(host_row(ctx.db, old["host_id"]), log=ctx.log) as c:
            await c.run(_STOP_SQL_SERVER, sudo=True, timeout=90)
    except Exception as e:  # noqa: BLE001 — the question below decides
        ctx.log("warn", f"{old['host_name']}의 MariaDB를 멈추는 명령이 끝나지 않았습니다: {e}")
    if not await _stopped(ctx, old):
        raise StepFailed(f"옛 Primary {old['host_name']}의 MariaDB가 멈춘 것을 확인하지 못했습니다 — 다시 움직이면 쓰기 노드가 둘이 되므로 승격하지 않습니다. "
                         f"{old['host_name']}의 서버를 끈 뒤 다시 계획하세요")
    return f"{old['host_name']}의 MariaDB를 멈춤(확인함)"


async def _first_candidate(ctx: JobContext, cid: int, prim: dict, reps: list[dict], ev: dict, chosen: int) -> tuple[int, str | None, int | None]:
    """An earlier promotion is still an open question: its candidate holds whatever was written since, so nobody else may be promoted unless it
    is out of the way. Returns (candidate to use, warning, service to set aside)."""
    op, kept = _loose_promotion(ctx.db, cid)
    if kept and chosen != int(op["params"]["candidate_service_id"]):
        op = None                           # decided for the old primary, unless the operator names the candidate now
    first = next((m for m in reps if op and m["id"] == int(op["params"]["candidate_service_id"])), None)
    if not first:
        return chosen, None, None
    name, r = first["host_name"], ev["replicas"][first["host_name"]]
    q_ = f"작업 #{op['id']}이 {name}에 보낸 승격의 결과가 아직 확인되지 않았습니다"
    if "error" not in r:
        if str(r["read_only"]) in ("0", "OFF") and not r["master_host"]:
            found = adopt_promotion(ctx.db, cid, lambda sid, t: True, lambda sid, t, failover: True,
                                    chosen=chosen == first["id"] and "old_primary_service_id" not in ctx.params)       # decided now, not in the job a retry repeats
            if not found:
                raise PlanBlocked(f"{q_} — {name}가 쓰기를 받고 있습니다.", [_open_question(ctx.db, op)[1]])
            raise PlanBlocked(f"{name}는 이미 승격되어 쓰기를 받고 있습니다 — Primary로 기록했습니다.", [found["action"]] + (
                [f"그 사이 {prim['host_name']}가 받은 쓰기는 {prim['host_name']}에만 남아 있습니다."] if op["result"].get("reopened") else []))
        waiting = (await admin(ctx, first, _PENDING_SQL, log=False))[0].rows
        # against the old primary only: a replica may have received these writes from the candidate
        own = adapter.errant_gtids(r["binlog_state"], r["server_id"], _last_reading(ctx.db, prim)[1].get("gtid_binlog_state") or "")
        if not waiting and not own:         # closed, nothing on its way, no writes of its own: it was not promoted
            _note(ctx.db, op, promotion="settled")
            return chosen, None, None
        if op["result"].get("reopened") and chosen != first["id"]:
            raise PlanBlocked(f"{q_} — {name}가 받은 쓰기가 있습니다.", [_open_question(ctx.db, op)[1]])
        if chosen not in (0, first["id"]):
            raise PlanBlocked(f"{q_} — {name}가 받은 쓰기를 잃지 않으려면 {name}를 후보로 하세요.")
        r["gtid_io_pos"] = r["gtid_io_pos"] or r["current_pos"]         # what it wrote itself counts as received: nobody is ahead of it for having got that
        return first["id"], None, None
    stopped = await _stopped(ctx, first)
    if not stopped and not chosen:
        raise PlanBlocked(f"{q_} — {name}가 쓰기를 받고 있을 수 있어 다른 서버를 승격하지 않습니다.", [_open_question(ctx.db, op)[1]])
    if chosen == first["id"]:
        return chosen, None, None
    if not stopped and (await _answers(ctx, first))[0]:
        raise PlanBlocked(f"{q_} — {name}가 실행 중이며 접속을 거절하고 있습니다.", [
            f"{name}가 쓰기를 받고 있을 수 있습니다. 그 오류를 먼저 해결하세요. {name}가 받은 쓰기를 잃어도 되면 {name}의 MariaDB를 DBOC에서 중지하거나 서버를 끈 뒤 다시 계획하세요."])
    ctx.params["aside_stopped"] = stopped               # the approval rests on it: checked again when the job runs
    return chosen, (f"{q_}. {name}는 " + ("지금 멈춰 있습니다(확인함)." if stopped else f"응답하지 않습니다 — 살아 있으면 쓰기 노드가 둘이 됩니다. 꺼져 있고 다시 켜지지 않는 것을 확인한 경우에만 승인하세요.")
                    + f" {name}가 받은 쓰기가 있으면 잃습니다. {name}는 격리되어 '재합류'로만 돌아옵니다."), first["id"]


async def _fail_plan(ctx: JobContext) -> dict:
    p = ctx.params
    cl = cluster_row(ctx.db, int(p.get("cluster_id") or 0))
    ms = members(ctx.db, cl["id"])
    prim = primary_of(ctx.db, cl, ms)
    if cl["topology"] != "replication" or not prim:
        raise PlanBlocked("복제 클러스터가 아닙니다.")
    reps = [m for m in ms if m["id"] != prim["id"] and m["desired"].get("role") == "replica"]
    ev = await _primary_down_evidence(ctx, prim, reps, [m for m in ms if m["desired"].get("role") == "fenced"])
    reasons = []
    fix = f"그 오류를 먼저 해결하세요. 해결할 수 없으면 {prim['host_name']}의 MariaDB를 DBOC에서 중지하거나 서버를 끈 뒤 다시 계획하세요."
    if ev["controller_sql"] == "ok":
        reasons.append(f"Controller에서 Primary {prim['host_name']} SQL 접속이 정상입니다 — 장애가 아니면 Switchover를 사용하세요.")
    elif ev["answers"]:
        reasons.append(f"Primary {prim['host_name']}가 응답합니다 — 멈춘 것이 아니라 접속을 거절하고 있습니다({ev['controller_sql']}). {fix}")
    refused = {n: r["io_errno"] for n, r in ev["replicas"].items() if r.get("heard") and r["io"] == "Connecting"}
    if refused:
        reasons.append(f"Primary {prim['host_name']}가 Replica의 연결을 거절하고 있어({', '.join(f'{n}: 오류 {e}' for n, e in refused.items())}) 실행 중인 것으로 보입니다. {fix} "
                       "이미 껐으면 잠시 뒤 다시 계획하세요.")
    connected = [n for n, r in ev["replicas"].items() if r.get("heard") and r["io"] == "Yes"]
    if connected:
        reasons.append(f"Replica {connected}의 IO 스레드가 아직 Primary와 연결되어 있습니다 — Controller 쪽 네트워크 문제일 수 있어 거부합니다.")
    alive = {n: r for n, r in ev["replicas"].items() if "error" not in r}
    if not alive:
        reasons.append("SQL로 접근 가능한 Replica가 없습니다.")
    if reasons:
        raise PlanBlocked("Failover 조건 불충족 (교차 확인)", reasons)
    # candidate: most advanced received GTID (Gtid_IO_Pos), unless the operator chose one
    by_name = {m["host_name"]: m for m in reps}
    # a retry brings the candidate the last plan chose (1.1.0 did not store who chose it)
    wanted = int(p.get("candidate_service_id") or 0) if p.get("named", "old_primary_service_id" not in p) else 0
    p["named"] = bool(wanted)
    if wanted and wanted not in {m["id"] for m in reps}:
        raise PlanBlocked("선택한 후보는 이 클러스터의 Replica가 아닙니다 — 격리된 서버는 먼저 '재합류'를 끝내야 합니다.")
    chosen, risk, aside = await _first_candidate(ctx, cl["id"], prim, reps, ev, wanted)
    strangers = _strangers(ctx.db, cl["id"], prim, reps, ev)
    ranked = sorted(alive, key=lambda n: (n not in strangers, sum(s for _, s in adapter.parse_gtid_pos(alive[n]["gtid_io_pos"] or alive[n]["slave_pos"]).values())), reverse=True)
    cand_name = next((m["host_name"] for m in reps if m["id"] == chosen), None) or ranked[0]
    if cand_name not in alive:
        raise PlanBlocked(f"선택한 후보 {cand_name}에 접근할 수 없습니다.")
    cand = by_name[cand_name]
    ce = alive[cand_name]
    best = ranked[0]
    reasons = []
    p["proven"] = _proven_down(ev, strangers)       # both checked again when the job runs
    p["said_stopped"] = ev["systemd"] in ("inactive", "failed")
    p["stop_old"] = ev["ssh"] == "ok" and not p["said_stopped"]
    if cand_name not in strangers and not p["proven"]:
        why = (f"Primary {prim['host_name']}가 정말 멈췄는지 확인되지 않습니다 — 그 서버가 정지를 알리지도, Replica가 {prim['host_name']}에 연결을 시도하다 "
               "네트워크 오류로 실패하고 있지도 않습니다.")
        if wanted:
            risk = " ".join(filter(None, [risk, f"{why} 살아 있으면 쓰기 노드가 둘이 되고, 그 쓰기는 잃습니다. {prim['host_name']}가 꺼져 있고 다시 켜지지 않는 것을 확인한 경우에만 승인하세요."]))
        else:
            reasons.append(f"{why} 복제가 멈춘 Replica가 있으면 다시 시작한 뒤 다시 계획하세요. {prim['host_name']}가 꺼져 있고 다시 켜지지 않는 것을 확인했으면 후보를 직접 지정하세요(API의 candidate_service_id).")
    if cand_name not in strangers and not ce["master_host"]:
        risk = " ".join(filter(None, [risk, f"후보 {cand_name}는 이전 승격 시도에서 복제를 끊은 뒤로 {prim['host_name']}에서 복제하지 않습니다 — 그 뒤 {prim['host_name']}가 받은 쓰기가 있으면 잃습니다."]))
    if cand_name in strangers:
        why = (f"후보 {cand_name}는 Primary {prim['host_name']}에서 복제하고 있지 않아 {prim['host_name']}가 받은 쓰기가 없고, "
               f"{prim['host_name']}가 정말 멈췄는지도 이 서버로는 확인되지 않습니다.")
        if wanted:
            risk = " ".join(filter(None, [risk, f"{why} 살아 있으면 쓰기 노드가 둘이 되고, 그 쓰기는 잃습니다. {prim['host_name']}가 꺼져 있고 다시 켜지지 않는 것을 확인한 경우에만 승인하세요."]))
        else:
            reasons.append(f"{why} {prim['host_name']}를 되살리세요. 되살릴 수 없고 그 쓰기를 잃어도 될 때만 후보를 직접 지정하세요(API의 candidate_service_id).")
    if not adapter.gtid_ahead(ce["gtid_io_pos"] or ce["slave_pos"], alive[best]["gtid_io_pos"] or alive[best]["slave_pos"]):
        reasons.append(f"선택한 후보 {cand_name}보다 {best}가 더 앞서 있습니다 — {best}를 선택하세요.")
    # errant: candidate's own-server GTIDs that no other node and the last observed primary state contain
    seen_at, lo = _last_reading(ctx.db, prim)
    err = adapter.errant_gtids(ce["binlog_state"], ce["server_id"],
                               ",".join(filter(None, [lo.get("gtid_binlog_state")] + [r["binlog_state"] for n, r in alive.items() if n != cand_name])))
    if err:
        reasons.append(f"후보 {cand_name}에 errant GTID {err} — 승격 시 다른 노드와 데이터가 갈라집니다."
                       + (f" 그래도 {cand_name}의 데이터를 쓰려면 {cand_name}의 {adapter.DBOC_CNF}에서 read_only = ON 줄을 지우고 MariaDB를 다시 시작한 뒤, {cand_name}를 후보로 직접 지정해 다시 계획하세요."
                          if cand["id"] == loose_candidate(ctx.db, cl["id"]) else ""))
    if ce["master_host"] and ce["sql"] != "Yes" and ce["gtid_io_pos"] and not adapter.gtid_ahead(ce["slave_pos"], ce["gtid_io_pos"]):
        reasons.append(f"후보 {cand_name}가 받은 쓰기를 모두 적용하지 않았고 적용(SQL 스레드)이 멈춰 있습니다 — 승격할 수 없습니다. 일부러 멈췄으면 '적용 재개'를, 오류면 '복제·일관성 점검'의 안내를 먼저 따르세요.")
    reasons += _second_writers(ev, cand_name)
    if reasons:
        raise PlanBlocked("후보 검증 실패", reasons)
    p.update(host_id=cand["host_id"], candidate_service_id=cand["id"], old_primary_service_id=prim["id"], cluster_name=cl["name"], set_aside_service_id=aside)
    ctx.host = host_row(ctx.db, cand["host_id"])
    lost = adapter.gtid_behind(lo.get("gtid_binlog_pos"), ce["gtid_io_pos"] or ce["slave_pos"])
    silent = ", ".join(n for n in ev["replicas"] if n not in alive)
    if silent:                                  # the most advanced one is chosen among those that answer
        risk = " ".join(filter(None, [risk, f"Replica {silent}에 연결되지 않아 어디까지 받았는지, 쓰기 가능한 상태인지 물어보지 못했습니다. {silent}만 받은 쓰기가 있으면 이 Failover로 잃습니다 — 되살릴 수 있으면 먼저 되살린 뒤 다시 계획하세요."]))
    if p["proven"] and ev["ssh"] != "ok":       # cut off from everyone who can be asked, a running primary looks like a dead one
        risk = " ".join(filter(None, [risk, f"옛 Primary {prim['host_name']}의 서버에 연결되지 않아 멈췄는지 직접 확인하지 못했습니다" + (f"(연결되지 않아 물어보지 못한 Replica: {silent})" if silent else "")
                                      + f". 네트워크만 끊긴 것이면 쓰기 노드가 둘이 됩니다 — {prim['host_name']}가 꺼졌는지 확인한 뒤 승인하세요."]))
    return {
        "summary": f"{cl['name']}: Primary {prim['host_name']} 장애 → {cand_name} 승격 (운영자 승인 Failover)",
        "warning": " ".join(filter(None, [risk, (
            f"옛 Primary {prim['host_name']}의 MariaDB가 응답하지 않지만 실행 중입니다. 다시 움직이면 직접 접속하는 앱의 쓰기를 받을 수 있습니다. 그래서 승격하기 전에 DBOC가 그 MariaDB를 멈춥니다"
            "(30초 안에 멈추지 않으면 강제로 끝냄). 멈춘 것을 확인하지 못하면 승격하지 않습니다."
            if p["stop_old"] else None)])) or None,
        "evidence": ev,
        "candidate": {"host": cand_name, "received": ce["gtid_io_pos"], "applied": ce["slave_pos"], "ranking": ranked},
        "data_loss": {
            "warning": "비동기 복제 Failover는 Primary에서 커밋됐지만 Replica에 전달되지 않은 마지막 트랜잭션을 잃을 수 있습니다.",
            "last_observed_primary_pos": lo.get("gtid_binlog_pos"),
            "last_observed_at": seen_at or None,
            "known_missing_transactions": lost,
            "note": "마지막 관측 이후 Primary에서 커밋된 트랜잭션 수는 확인할 수 없습니다.",
        },
        "changes": [
            {"kind": "fence", "detail": f"{prim['host_name']}: 접속 계층(ProxySQL)이 있으면 OFFLINE_HARD, DBOC에서 '격리됨' 표시, 자동 재합류 금지. SSH 가능하면 60-dboc.cnf에 read_only=ON 기록(재기동 시 쓰기 차단). "
                                         "승격 뒤에 쓰기 가능한 상태로 돌아오면 DBOC가 read_only=ON으로 닫음(다시 연결된 뒤에야 할 수 있음)"},
            {"kind": "drain", "detail": f"{cand_name}: 받은 relay log를 모두 적용(MASTER_GTID_WAIT(Gtid_IO_Pos))"},
        ] + [{"kind": "stop", "detail": f"{prim['host_name']}: systemctl stop mariadb, 30초 안에 멈추지 않으면 SIGKILL. 멈춘 것을 확인한 뒤에만 승격"}] * p["stop_old"] + [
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

    async def aside_is_off(ctx: JobContext, ms):
        for m in ms:
            if m["id"] == p.get("set_aside_service_id") and p.get("aside_stopped", True) and not await _stopped(ctx, m):
                raise StepFailed(f"{m['host_name']}가 멈춰 있는 것을 다시 확인하지 못했습니다 — 쓰기 노드가 둘이 될 수 있어 승격하지 않습니다. 다시 계획하세요")

    async def recheck(ctx: JobContext):
        ms, old, cand = ms_()
        reps = [m for m in ms if m["id"] != old["id"] and m["desired"].get("role") == "replica"]
        ev = await _primary_down_evidence(ctx, old, reps, [m for m in ms if m["desired"].get("role") == "fenced"])
        ctx.result["evidence"] = ev
        if ev["answers"]:
            raise StepFailed("Primary SQL이 다시 응답합니다 — Failover를 중단합니다 (Switchover 사용)")
        conn = [n for n, r in ev["replicas"].items() if r.get("heard")]
        if conn:
            raise StepFailed(f"Replica {conn}가 Primary와 연결되어 있습니다 — 중단")
        if p.get("proven", True) and not _proven_down(ev, _strangers(ctx.db, int(p["cluster_id"]), old, reps, ev)):
            raise StepFailed(f"{old['host_name']}가 멈췄다는 근거가 계획 뒤에 없어졌습니다 — 중단. 다시 계획하세요")
        if ev["ssh"] == "ok" and ev["systemd"] not in ("inactive", "failed") and not p.get("stop_old"):         # nobody approved to stop it, and beside it there is no promotion
            raise StepFailed(f"{old['host_name']}의 MariaDB가 응답하지 않지만 실행 중입니다. 이 계획에는 그것을 멈추는 일이 없어 승격하지 않습니다 — 다시 움직이면 쓰기 노드가 둘이 됩니다. 다시 계획하세요")
        if p.get("said_stopped") and ev["systemd"] not in ("inactive", "failed"):       # the plan has no warning because of it
            raise StepFailed(f"계획 때는 {old['host_name']}의 서버가 MariaDB 정지를 알렸지만 지금은 확인되지 않습니다 — 중단. 다시 계획하세요")
        if open_ := _second_writers(ev, cand["host_name"]):
            raise StepFailed(" ".join(open_))
        if any(m["id"] == p.get("set_aside_service_id") and "error" not in ev["replicas"][m["host_name"]] for m in reps):
            raise StepFailed("응답하지 않던 이전 승격 후보가 다시 응답합니다 — 다시 계획하세요")
        await aside_is_off(ctx, ms)
        ctx.data["away"] = {m["id"]: m["host_name"] for m in reps if m["id"] != cand["id"] and "error" in ev["replicas"][m["host_name"]]}
        return f"Controller SQL: {ev['controller_sql'][:80]}; SSH: {ev['ssh'][:60]}; systemd: {ev['systemd']}; Replica IO 모두 끊김"

    async def fence(ctx: JobContext):
        ms, old, cand = ms_()
        ctx.data.update(frozen=True, old_state=old["host_state"])
        set_host_state(ctx.db, old["host_id"], "fenced", f"Failover #{ctx.job_id}: Primary 장애로 격리 — 자동 재합류 금지, '재합류' 작업으로만 복귀")
        from ..proxysql.jobs import sync_backends
        try:                        # first: from here on no application reaches it through ProxySQL, whatever happens to the node
            px = await sync_backends(ctx, int(p["cluster_id"]), shut_out=[old] + [m for m in ms if m["id"] == p.get("set_aside_service_id")])
        except Exception as e:  # noqa: BLE001 — the access layer must not stop a failover; the verification step tries again
            px = {"접속 계층": [f"미적용 ({e})"]}
        shut = "; 접속 계층 " + ", ".join(f"{h} {c}" for h, c in px.items()) if px else ""
        for m in ms:
            if m["id"] == p.get("set_aside_service_id"):        # its file may say primary since the promotion that is in doubt
                try:
                    shut += f"; {await set_cnf_role(ctx, m, 'replica')}"
                except Exception as e:  # noqa: BLE001 — not reachable: the operator confirmed that it stays off
                    if p.get("aside_stopped", True):
                        raise StepFailed(f"{m['host_name']}의 설정 파일을 읽기 전용으로 바꾸지 못했습니다({e}) — 다시 켜지면 쓰기 노드가 둘이 될 수 있어 승격하지 않습니다. "
                                         f"그 서버를 끄고 다시 켜지지 않게 한 뒤 후보를 직접 지정해(API의 candidate_service_id) 다시 계획하세요") from e
                    ctx.log("warn", f"{m['host_name']}의 설정 파일을 바꾸지 못했습니다({e}) — 다시 켜지면 쓰기 가능으로 시작할 수 있습니다. 켜지 마세요.")
        await aside_is_off(ctx, ms)         # still off after its file was closed: from here on it can only come back read-only
        ctx.data["old_cnf"] = True
        try:
            try:
                msg = await set_cnf_role(ctx, old, "replica", f", failover #{ctx.job_id}")
            except Exception as e:  # noqa: BLE001 — once more if its server can be reached: a dropped channel is no reason to leave it open
                if ctx.result["evidence"]["ssh"] != "ok":
                    raise
                ctx.log("info", f"{old['host_name']}의 설정 파일을 바꾸지 못해 한 번 더 합니다: {e}")
                msg = await set_cnf_role(ctx, old, "replica", f", failover #{ctx.job_id}")
            msg += " (재기동되어도 read_only로 시작)"
        except Exception as e:  # noqa: BLE001
            ctx.data["starts_open"] = ctx.result["evidence"]["ssh"] == "ok"
            msg = f"노드 설정 변경 불가({e}) — 노드가 돌아오면 쓰기 가능 상태로 시작할 수 있으니 재합류 전 확인 필요"
        if p.get("said_stopped") and not await _stopped(ctx, old):    # somebody started it before its file was closed
            raise StepFailed(f"멈춰 있던 {old['host_name']}의 MariaDB가 멈춰 있는 것을 다시 확인하지 못했습니다 — 쓰기 노드가 둘이 될 수 있어 승격하지 않습니다. 다시 계획하세요")
        return f"DBOC 격리 표시{shut}; {msg}"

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

    async def stop_old(ctx: JobContext):
        """After its file was closed, so whoever starts it again finds it closed; and after the candidate has applied everything, which can fail."""
        return await _stop_old(ctx, ms_()[1])

    async def do_promote(ctx: JobContext):
        ms, old, cand = ms_()
        ctx.result["promotion"] = "not-sent"
        # applying the relay log took a while: look once more. The others first and all at once (one that does not answer takes seconds),
        # then the old primary, then the candidate, which may have a link to it that the Controller does not have
        others = [m for m in ms if m["id"] not in (old["id"], cand["id"])]

        async def link(m):
            try:
                st = await node_status(ctx, m)
            except StepFailed:
                return False
            return _heard([*others, cand], st["master_host"], st["io"], st["last_io_errno"])
        open_, *links = await asyncio.gather(_open_servers(ctx, others), *[link(m) for m in others])
        if open_:
            raise StepFailed(" ".join(f"{n}가 {why} — 쓰기 노드가 둘이 되므로 승격하지 않습니다." for n, why in open_.items()) + " 그 서버의 MariaDB를 중지하거나 서버를 끈 뒤 다시 계획하세요")
        if (await _answers(ctx, old))[0]:
            raise StepFailed("Primary SQL이 다시 응답합니다 — 승격하지 않습니다 (Switchover 사용)")
        st = await node_status(ctx, cand)
        conn = [m["host_name"] for m, y in zip([*others, cand], [*links, _heard([*others, cand], st["master_host"], st["io"], st["last_io_errno"])]) if y]
        if conn:
            ctx.data["linked"] = conn
            raise StepFailed(f"Replica {conn}가 Primary {old['host_name']}와 다시 연결되었습니다 — 승격하지 않습니다")
        if ctx.data.get("starts_open") and p.get("said_stopped") and not await _stopped(ctx, old):        # with its file open, a start since the last look opened it
            raise StepFailed(f"멈춰 있던 {old['host_name']}의 MariaDB가 멈춰 있는 것을 다시 확인하지 못했습니다 — 쓰기 노드가 둘이 될 수 있어 승격하지 않습니다. 다시 계획하세요")
        ctx.data["own_before"] = _own_writes(st)
        st = await _send_promotion(ctx, cand)
        msg = await set_cnf_role(ctx, cand, "primary")
        ctx.data["cand_cnf"] = True
        c = cluster_row(ctx.db, int(p["cluster_id"]))
        d = c["desired"]
        d["last_failover"] = {"job": ctx.job_id, "old_primary_service_id": old["id"], "new_primary_service_id": cand["id"],
                              "promotion_point": ctx.result.get("promotion_point"), "at": time.time()}
        ctx.db.execute("UPDATE clusters SET desired_json=? WHERE id=?", (jdumps(d), c["id"]))
        for why in await shut_returned(ctx, ms, cand, old["id"]):       # it may have come back since the last look; the verification looks once more
            ctx.log("warn", why)
        return f"{cand['host_name']} 승격 (binlog {st['gtid_binlog_pos']}); {msg}"

    async def repoint(ctx: JobContext):
        ms, old, cand = ms_()
        done = []
        for m in ms:
            if m["id"] not in (old["id"], cand["id"]) and m["desired"].get("role") == "replica" and await _follow(ctx, m, cand):
                done.append(m["host_name"])
        return ("재지정: " + ", ".join(done)) if done else "다른 Replica 없음"

    async def model(ctx: JobContext):
        ms, old, cand = ms_()
        _set_primary_model(ctx.db, ctx.job_id, int(p["cluster_id"]), cand["id"], [m["id"] for m in ms if m["id"] != cand["id"]], fenced={old["id"], p.get("set_aside_service_id")}, closed=ctx.data.get("closed"))
        _recorded(ctx)
        if ctx.data.get("starts_open"):         # the plan did not say so: its server could be reached
            ctx.attention(f"{old['host_name']}의 MariaDB는 멈춰 있지만 설정 파일을 읽기 전용으로 바꾸지 못했습니다. 다시 켜지면 쓰기 가능한 상태로 시작합니다.",
                          f"재합류하기 전에는 {old['host_name']}의 MariaDB를 켜지 마세요. 서버의 디스크와 {adapter.DBOC_CNF}를 확인하세요.")
        return f"Desired: Primary={cand['host_name']}, {old['host_name']}=fenced"

    async def verify(ctx: JobContext):
        return await _verify_cluster(ctx, int(p["cluster_id"]))

    return [Step("recheck", "장애 재확인 (Controller·SSH·Replica IO 교차)", recheck),
            Step("fence", "구 Primary 격리", fence),
            Step("drain", "후보 relay log 적용 완료 대기", drain),
            *([Step("stop", "구 Primary의 MariaDB 정지 확인", stop_old)] if p.get("stop_old") else []),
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
        if _own_writes(st) != d["own_before"]:
            return await _candidate_took_writes(ctx, ms, old, cand)
        ctx.result["promotion"] = "closed"
    if prev := open_promotion(ctx.db, int(ctx.params["cluster_id"])):
        # an earlier promotion may be in effect: the old primary stays shut out, everything else goes back to the record
        from ..proxysql.jobs import sync_backends
        await sync_backends(ctx, int(ctx.params["cluster_id"]), shut_out=[old])
        return ctx.attention(*_open_question(ctx.db, prev, f" (작업 #{prev['id']}). 이번 작업은 {cand['host_name']}를 승격하지 않고 {_ended(ctx)}"))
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
    if (await _answers(ctx, old))[0]:       # it is back, perhaps started read-only by the line above
        ctx.result["reopened"] = True
        return await _reopen(ctx, old, f"승격하지 않고 {_ended(ctx)}, Primary {old['host_name']}가 다시 응답함{note}")
    if d.get("linked"):
        return ctx.attention(f"승격하지 않고 {_ended(ctx)} — Replica {', '.join(d['linked'])}가 {old['host_name']}와 연결되어 있으므로 {old['host_name']}는 실행 중입니다.",
                             f"Controller와 {old['host_name']} 사이의 네트워크를 확인하세요. {old['host_name']}는 그대로 Primary입니다.{note}")
    ctx.attention(f"승격하지 않고 {_ended(ctx)} — Primary {old['host_name']} 장애가 그대로이므로 쓰기 가능한 노드가 없습니다.",
                  (f"Failover 계획을 다시 만드세요. {old['host_name']}의 MariaDB는 이 작업이 멈췄습니다(또는 멈추려 했습니다) — {old['host_name']}를 계속 쓰려면 DBOC에서 시작하세요. 그대로 Primary입니다.{note}"
                   if d.get("old_stopped") else f"Failover 계획을 다시 만드세요. {old['host_name']}가 먼저 돌아오면 그대로 Primary입니다.{note}"))


def _fail_interrupted(db, job: dict, started: set[str]):
    if not started or "model" in started:
        return None
    old, cand = _names(db, job)
    if "promote" in started:
        return _unknown_failover(old, cand)
    if prev := open_promotion(db, job["cluster_id"]):       # as in _fail_failure: the old primary stays shut out
        return _open_question(db, prev, f" (작업 #{prev['id']}). 이번 작업은 {cand}를 승격하지 않고 멈춤")
    if "fence" in started:
        h = db.one("SELECT host_id FROM services WHERE id=?", (job["params"]["old_primary_service_id"],))
        set_host_state(db, h["host_id"], "unreachable", f"Failover #{job['id']} 중단 — 승격하지 않아 격리를 해제")
    return (f"Failover가 승격 전에 멈췄습니다 — Primary {old} 장애가 그대로이므로 쓰기 가능한 노드가 없습니다.",
            f"Failover 계획을 다시 만드세요. {old}가 먼저 돌아왔는데 읽기 전용이면 {adapter.DBOC_CNF}의 read_only = ON 줄을 지우고 서버에서 MariaDB를 다시 시작하세요."
            f" 접속 계층이 있으면 {old} 백엔드를 '복귀(ONLINE)'하세요."
            + (f" {old}의 MariaDB는 이 작업이 멈췄을 수 있습니다 — {old}를 계속 쓰려면 DBOC에서 시작하세요." if job["params"].get("stop_old") else ""))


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
    # the node first: what the primary commits in between must not look like writes that only the node has
    nst = await node_status(ctx, node) if active == "active" else None
    pst = await node_status(ctx, prim)
    p["start_needed"] = active != "active"
    if nst and str(nst["read_only"]) in ("0", "OFF") and str(pst["read_only"]) in ("1", "ON"):
        # the recorded primary is closed and this node is open: closing it would leave no writer and hide a promotion that did happen
        found = adopt_promotion(ctx.db, cl["id"], lambda sid, t: sid == node["id"] and not nst["channels"], lambda sid, t, failover: sid == prim["id"])
        raise PlanBlocked(f"지금 쓰기를 받는 서버는 {node['host_name']}이고 {prim['host_name']}는 읽기 전용입니다 — {node['host_name']}를 Replica로 만들면 안 됩니다.",
                          [f"끝나지 않았던 작업 #{found['id']}의 승격이 적용된 것을 확인해 {node['host_name']}를 Primary로 기록했습니다. {found['action']}"
                           if found else _open_question(ctx.db, op)[1] if (op := open_promotion(ctx.db, cl["id"])) else "어느 쪽이 실제 Primary인지 확인한 뒤 진행하세요."])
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
        is_open = only = False
        try:                    # as the plan did: closing the only writer would hide a promotion that did happen. A primary that cannot be asked may be accepting writes
            is_open = str((await node_status(ctx, node))["read_only"]) in ("0", "OFF")
            only = is_open and str((await node_status(ctx, prim))["read_only"]) not in ("0", "OFF")
        except StepFailed:
            ctx.data["shut_blind"] = is_open
        if only:
            raise StepFailed(f"계획 뒤에 {node['host_name']}가 쓰기 가능으로 바뀌었고 Primary {prim['host_name']}는 읽기 전용입니다 — {node['host_name']}를 닫으면 쓰기 가능한 노드가 없어져 실행하지 않습니다. 다시 계획하세요")
        try:                    # first: a file that cannot be written must not leave a returned server accepting writes
            await set_writable(ctx, node, False, tries=1)
        except StepFailed as e:
            ctx.data["shut_blind"] = False
            ctx.log("info", f"지금은 쓰기를 막지 못했습니다({e}) — 기동 뒤에 다시 확인합니다.")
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
            await signins.guard(ctx, node, strict=False)
            return "이미 연결됨"
        # a demoted primary continues from its own binlog position (contained in the new primary's history)
        await point_to(ctx, node, prim, slave_pos=ctx.data.get("node_pos") or nst["gtid_current_pos"], strict=True)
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


async def _rejoin_failed(ctx: JobContext) -> None:
    if not ctx.data.get("shut_blind"):
        return
    cid = int(ctx.params["cluster_id"])
    ms = members(ctx.db, cid)
    prim, node = primary_of(ctx.db, cluster_row(ctx.db, cid), ms), next(m for m in ms if m["id"] == int(ctx.params["service_id"]))
    ctx.attention(f"쓰기를 받던 {node['host_name']}를 닫았고, 그때 Primary {prim['host_name']}에는 물어보지 못했습니다. 지금 쓰기를 받는 서버가 없을 수 있습니다.",
                  f"{prim['host_name']}를 살린 뒤 재합류를 다시 계획하세요. 살릴 수 없으면 'Failover'를 계획하세요.")


REJOIN = JobDefinition(
    type="rejoin", plan=_rejoin_plan, steps=_rejoin_steps, on_failure=_rejoin_failed,
    title=lambda ctx: f"재합류: {ctx.host['name'] if ctx.host else ''} → {ctx.params.get('cluster_name')}",
    risk="high", requires_approval=True, changes_remote=True,
)
