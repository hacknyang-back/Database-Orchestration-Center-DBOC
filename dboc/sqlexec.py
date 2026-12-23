"""SQL executor: TCP path from the Controller to MariaDB (separate from the SSH path, design §7.8)."""
from __future__ import annotations

import asyncio
import contextlib
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass

import pymysql
import pymysql.cursors


class SQLError(Exception):
    def __init__(self, message: str, code: int | None = None):
        super().__init__(message)
        self.code = code


class ResultUnknown(SQLError):
    """The statement was sent, and no answer says whether it was applied."""


class StatementError(SQLError):
    """The server answered the statement with an error. What it had done before that can stay (DROP TABLE a, b; CALL)."""


# Statements people type run here: slow ones take these threads, not the default ones that jobs and the collector share.
CONSOLE = ThreadPoolExecutor(8, thread_name_prefix="sql-console")

_CUT_SHORT = (1053, 1180, 1927)     # from the server, but no verdict on the statement: shutdown, error during COMMIT, connection killed


@dataclass
class SQLResult:
    columns: list[str]
    rows: list[list]
    rowcount: int
    duration: float
    truncated: bool = False
    warnings: list | None = None


def _connect(host: str, port: int, user: str, password: str, database: str | None, timeout: float):
    try:
        return pymysql.connect(host=host, port=port, user=user, password=password, database=database,
                               connect_timeout=min(timeout, 10), read_timeout=timeout * 3, write_timeout=timeout * 3,
                               charset="utf8mb4", autocommit=True, cursorclass=pymysql.cursors.Cursor,
                               client_flag=0)  # no CLIENT.MULTI_STATEMENTS: one statement per call
    except pymysql.err.OperationalError as e:
        code = e.args[0] if e.args else None
        raise SQLError(f"MariaDB 접속 실패 {user}@{host}:{port} — {e.args[1] if len(e.args) > 1 else e}", code) from e


def _failed(e: Exception, kind=SQLError) -> SQLError:
    code = e.args[0] if e.args else None
    return kind(f"SQL 오류 {code}: {e.args[1] if len(e.args) > 1 else e}", code)


def _query(host, port, user, password, sql, params, database, timeout, max_rows, hold=True) -> SQLResult:
    """hold=False: rows past max_rows are read, so that the statement ends, but not kept."""
    t0 = time.monotonic()
    conn = _connect(host, port, user, password, database, timeout)
    try:
        with conn.cursor(None if hold else pymysql.cursors.SSCursor) as cur:
            try:
                cur.execute(sql, params)
                fetched = cur.fetchmany(max_rows + 1) if cur.description else []
                while not hold and cur.description and cur.fetchone() is not None:
                    pass
            except pymysql.err.MySQLError as e:
                code = e.args[0] if e.args else None        # 2xxx: the driver's own codes; some of its errors have only a text
                answered = isinstance(code, int) and code and not 2000 <= code < 3000 and code not in _CUT_SHORT
                raise _failed(e, StatementError if answered else ResultUnknown) from e
            cols = [d[0] for d in cur.description] if cur.description else []
            rows, truncated = [], False
            if cur.description:
                truncated = len(fetched) > max_rows
                rows = [list(_jsonable(v) for v in r) for r in fetched[:max_rows]]
            warnings, done = None, cur.rowcount
            if cur.warning_count if hasattr(cur, "warning_count") else False:
                with contextlib.suppress(pymysql.err.MySQLError):       # the statement itself is done
                    cur.execute("SHOW WARNINGS")
                    warnings = [list(r) for r in cur.fetchall()]
            return SQLResult(cols, rows, len(rows) if cols and not hold else done, time.monotonic() - t0, truncated, warnings)
    finally:
        conn.close()


_MOST_BYTES = 8 * 2 ** 20


def read_only(host, port, user, password, sql, max_rows=1000) -> SQLResult:
    """One read of the console. No more of the result is read than is shown: a LIMIT of its own can ask for a whole table."""
    t0 = time.monotonic()
    conn = _connect(host, port, user, password, None, 10)
    try:
        with conn.cursor(pymysql.cursors.SSCursor) as cur:
            cur.execute("SET SESSION max_statement_time=30, sql_select_limit=1001")
            cur.execute("START TRANSACTION READ ONLY")
            cur.execute(sql)
            cols, rows, size = [d[0] for d in cur.description or []], [], 0
            while cols and (row := cur.fetchone()) is not None:
                if len(rows) == max_rows or size > _MOST_BYTES:
                    cur.connection = None       # closing the cursor would read the rest; closing the connection ends it
                    return SQLResult(cols, rows, len(rows), time.monotonic() - t0, True)
                rows.append([_jsonable(v) for v in row])
                size += sum(len(v) for v in row if isinstance(v, (str, bytes)))
            rc = len(rows) if cols else cur.rowcount
            cur.execute("ROLLBACK")
            return SQLResult(cols, rows, rc, time.monotonic() - t0)
    except pymysql.err.MySQLError as e:
        raise _failed(e) from e
    finally:
        conn.close()


def _jsonable(v):
    if isinstance(v, (bytes, bytearray)):
        try:
            return v.decode("utf-8")
        except UnicodeDecodeError:
            return "0x" + v.hex()
    if v is None or isinstance(v, (int, float, str, bool)):
        return v
    return str(v)


async def query(host: str, port: int, user: str, password: str, sql: str, params=None, *,
                database: str | None = None, timeout: float = 5.0, max_rows: int = 1000) -> SQLResult:
    return await asyncio.to_thread(_query, host, port, user, password, sql, params, database, timeout, max_rows)


async def query_kv(host, port, user, password, sql, **kw) -> dict:
    r = await query(host, port, user, password, sql, **kw)
    return {str(row[0]).lower(): row[1] for row in r.rows}


def _session(host, port, user, password, statements, timeout) -> list[SQLResult]:
    conn = _connect(host, port, user, password, None, timeout)
    out = []
    try:
        with conn.cursor() as cur:
            for st in statements:
                sql, params = (st if isinstance(st, tuple) else (st, None))
                t0 = time.monotonic()
                try:
                    cur.execute(sql, params)
                except pymysql.err.MySQLError as e:
                    raise _failed(e) from e
                cols = [d[0] for d in cur.description] if cur.description else []
                rows = [list(_jsonable(v) for v in r) for r in cur.fetchall()] if cur.description else []
                out.append(SQLResult(cols, rows, cur.rowcount, time.monotonic() - t0))
        return out
    finally:
        conn.close()


async def session(host: str, port: int, user: str, password: str, statements: list, *, timeout: float = 10.0) -> list[SQLResult]:
    """Several statements on ONE connection (session variables such as sql_log_bin=0 carry over)."""
    return await asyncio.to_thread(_session, host, port, user, password, statements, timeout)


def write_block_reason(*, model_role: str | None, is_model_primary: bool | None, read_only, channels: int) -> str | None:
    """Why a console write must NOT run on this node (None = allowed).
    The console writes as dboc_admin, which holds READ ONLY ADMIN and so bypasses read_only: on a replica
    the write would succeed, land in that node's own binlog as an errant GTID and break a later
    promotion/repoint. So writes go only to the node that is the write source in BOTH the model and live state."""
    if channels:
        return f"이 노드는 복제 채널 {channels}개가 있는 Replica입니다 — 쓰기는 Primary에서만 실행합니다 (errant GTID 방지)."
    if str(read_only).upper() in ("1", "ON"):
        return "이 노드는 read_only=ON입니다 — DBOC 관리 계정은 read_only를 우회하므로 콘솔 쓰기를 거부합니다."
    if model_role in ("replica", "fenced") or is_model_primary is False:
        return f"DBOC 모델에서 이 노드의 역할은 '{model_role}'입니다 (현재 Primary 아님) — 쓰기를 거부합니다."
    return None


def _guarded_write(host, port, user, password, sql, timeout, max_rows, model_role, is_model_primary) -> SQLResult:
    conn = _connect(host, port, user, password, None, timeout)
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT @@read_only")
            ro = cur.fetchone()[0]
            cur.execute("SHOW ALL REPLICAS STATUS")
            n = len(cur.fetchall())
            why = write_block_reason(model_role=model_role, is_model_primary=is_model_primary, read_only=ro, channels=n)
            if not why and model_role == "galera":
                cur.execute("SHOW GLOBAL STATUS WHERE Variable_name IN ('wsrep_ready','wsrep_cluster_status','wsrep_local_state_comment')")
                ws = {str(k).lower(): v for k, v in cur.fetchall()}
                if ws.get("wsrep_ready") != "ON" or ws.get("wsrep_cluster_status") != "Primary":
                    why = (f"이 Galera 노드는 쓰기를 받을 수 없습니다 (cluster_status={ws.get('wsrep_cluster_status')}, "
                           f"ready={ws.get('wsrep_ready')}, {ws.get('wsrep_local_state_comment')}) — Primary Component의 Synced 노드에서 실행하세요.")
            if why:
                raise WriteRefused(why)
    except pymysql.err.MySQLError as e:
        raise _failed(e) from e
    finally:
        conn.close()
    return _query(host, port, user, password, sql, None, None, timeout, max_rows, hold=False)


class WriteRefused(SQLError):
    pass


async def guarded_write(host, port, user, password, sql, *, model_role=None, is_model_primary=None,
                        timeout: float = 10.0, max_rows: int = 1000) -> SQLResult:
    return await asyncio.get_running_loop().run_in_executor(CONSOLE, _guarded_write, host, port, user, password, sql, timeout, max_rows, model_role, is_model_primary)
