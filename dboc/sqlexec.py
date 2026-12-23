"""SQL executor: TCP path from the Controller to MariaDB (separate from the SSH path, design §7.8)."""
from __future__ import annotations

import asyncio
import contextlib
import time
from dataclasses import dataclass

import pymysql
import pymysql.cursors


class SQLError(Exception):
    def __init__(self, message: str, code: int | None = None):
        super().__init__(message)
        self.code = code


class ResultUnknown(SQLError):
    """The statement was sent, and no answer says whether it was applied."""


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


def _query(host, port, user, password, sql, params, database, timeout, max_rows) -> SQLResult:
    t0 = time.monotonic()
    conn = _connect(host, port, user, password, database, timeout)
    try:
        with conn.cursor() as cur:
            try:
                cur.execute(sql, params)
            except pymysql.err.MySQLError as e:
                code = e.args[0] if e.args else None
                kind = ResultUnknown if not code or 2000 <= code < 3000 or code in _CUT_SHORT else SQLError     # 2xxx: the client's own codes
                raise kind(f"SQL 오류 {code}: {e.args[1] if len(e.args) > 1 else e}", code) from e
            cols = [d[0] for d in cur.description] if cur.description else []
            rows, truncated = [], False
            if cur.description:
                fetched = cur.fetchmany(max_rows + 1)
                truncated = len(fetched) > max_rows
                rows = [list(_jsonable(v) for v in r) for r in fetched[:max_rows]]
            warnings = None
            if cur.warning_count if hasattr(cur, "warning_count") else False:
                with contextlib.suppress(pymysql.err.MySQLError):       # the statement itself is done
                    cur.execute("SHOW WARNINGS")
                    warnings = [list(r) for r in cur.fetchall()]
            return SQLResult(cols, rows, cur.rowcount, time.monotonic() - t0, truncated, warnings)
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
                    code = e.args[0] if e.args else None
                    raise SQLError(f"SQL 오류 {code}: {e.args[1] if len(e.args) > 1 else e}", code) from e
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
    finally:
        conn.close()
    return _query(host, port, user, password, sql, None, None, timeout, max_rows)


class WriteRefused(SQLError):
    pass


async def guarded_write(host, port, user, password, sql, *, model_role=None, is_model_primary=None,
                        timeout: float = 10.0, max_rows: int = 1000) -> SQLResult:
    return await asyncio.to_thread(_guarded_write, host, port, user, password, sql, timeout, max_rows, model_role, is_model_primary)
