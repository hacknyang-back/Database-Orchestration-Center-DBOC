"""Stand-in MariaDB, ProxySQL and SSH for tests that drive the REAL app, job engine and SQLite.

Real: dboc.app.create_app, plans, steps, failure handling, the SQLite model, the collector's SQL pass, the pinning of certificates (dbcert.Trust).
Stand-in: sqlwire.Wire (the one seam every SQL path uses) and SSHManager.connect.
A result obtained here proves the Controller's decisions only, never how MariaDB, Galera or ProxySQL behave.

What keeps the stand-in honest:
- every remote statement and command is recorded in `World.trace`;
- a statement, command or address nobody scripted is an error AND is kept in `World.unscripted`, which the `lab` fixture
  asserts to be empty (product code catches broad exceptions in several places, so raising alone would be hidden);
- a fault says whether the statement was refused (not applied), lost (applied, no reply) or late (applied after the job ended);
- writable nodes are counted from the nodes themselves after every change (`World.max_writers`), never from DBOC's records.
Waiting is virtual: the job modules sleep on a clock that jumps. Addresses are 192.0.2.0/24 (documentation range).
"""
from __future__ import annotations

import asyncio
import gzip
import hashlib
import json
import os
import re
import shlex
import sqlite3
import threading
import time

import httpx
import pymysql
import pytest

from dboc import app as app_mod
from dboc import db as db_mod
from dboc import dbcert, sqlwire
from dboc.config import Settings
from dboc.db import jdumps, jloads
from dboc.jobs import FINAL
from dboc.mariadb import adapter, backup, deploy, galera, replication, service, signins
from dboc.proxysql import jobs as proxy_jobs
from dboc.ssh import CommandResult, SSHConnection, SSHError

CNF = adapter.DBOC_CNF
SYSTEM = ["information_schema", "mysql", "performance_schema", "sys"]
STATUS_COLS = ["Connection_name", "Slave_IO_Running", "Slave_SQL_Running", "Master_Host", "Gtid_IO_Pos", "Last_IO_Errno", "Last_IO_Error",
               "Last_SQL_Errno", "Last_SQL_Error", "Seconds_Behind_Master", "Master_SSL_Allowed", "Master_SSL_Verify_Server_Cert"]


def _no_way_round(*a, **k):
    raise AssertionError("product code opens database connections with sqlwire.Wire only")


class Unscripted(Exception):
    pass


class ControllerDied(BaseException):
    """The Controller process is gone: nothing after this point may reach a node or the database file."""


def gtid(d: dict) -> str:
    return ",".join(f"{dom}-{srv}-{seq}" for dom, (srv, seq) in sorted(d.items()))


def lost_connection():
    return pymysql.err.OperationalError(2013, "Lost connection to MySQL server during query")


class Clock:
    """time + asyncio for the job modules: sleeping only moves the clock."""

    def __init__(self):
        self.offset = 0.0

    def monotonic(self):
        return time.monotonic() + self.offset

    def time(self):
        return time.time() + self.offset

    async def sleep(self, s, *_):
        self.offset += max(0.0, float(s))
        await asyncio.sleep(0)


class _Shim:
    def __init__(self, real, **over):
        self.__dict__.update(over, _real=real)

    def __getattr__(self, name):
        return getattr(self._real, name)


class Node:
    """One MariaDB server, reduced to what the Controller reads or changes."""

    def __init__(self, world, name, addr, sid):
        self.w, self.name, self.addr, self.sid = world, name, addr, sid
        self.up = self.reach = self.ssh_up = True        # mariadbd runs / Controller reaches SQL / Controller reaches SSH
        self.island = False                              # no other server reaches it, and it reaches none
        self.tls = True
        self.disk_ro = False                             # its file system is read-only (or full): nothing can be written
        self.read_only = 0
        self.log: list[tuple] = []                       # binlog: (domain, server_id, seq)
        self.slave: dict = {}                            # gtid_slave_pos
        self.channel: dict | None = None
        self.lagging = False                             # receives events but does not apply them
        self.stuck = False                               # its process cannot be ended, not even with SIGKILL (it waits for a disk)
        self.files = {CNF: f"[mariadb]\nserver_id = {sid}\n"}
        self.data = {"dboc_meta": {}, "shop": {"orders": []}}
        self.pid = 1000 + sid
        self.plugins, self.loaded = list(signins.SHOWING), []        # sign-ins that show the password: in its plugin folder / in the memory of the running server
        self.scratch, self.scratch_mute = None, False            # the throwaway instance of a verification; it does not answer when it is asked for its tables
        self.socket_port = None                                  # root's socket leads to the DB of this port instead ("none": nobody answers)
        self.plugin_dir, self.unsafe = signins.PLUGIN_DIR + "/", None       # as the running server says it; what is wrong with the folder
        self.leaves_out, self.without_rows, self.breaks_off, self.engine, self.select_limit, self.as_of = set(), set(), False, {}, 2**64 - 1, False    # what root's [mysqldump] does to a dump; engines but InnoDB
        self.versioned: set = set()                      # names of its system-versioned tables
        self.accounts: set = set()                       # application accounts: (user, host)
        self.sessions: list[tuple] = []                  # open connections of applications: (user, host)
        self.waiting: dict[int, tuple] = {}              # connection id -> statement the client gave up on, still pending here

    @property
    def cert(self):
        """A new one at every start, as MariaDB 11.8 makes them; None: no TLS."""
        return sqlwire.fingerprint(f"{self.name} {self.pid}".encode()) if self.tls else None

    @property
    def writable(self):
        return self.up and not self.read_only

    def binlog(self) -> dict:
        return {d: (s, q) for d, s, q in self.log}

    def state(self) -> str:
        top = {}
        for d, s, n in self.log:
            top[(d, s)] = max(n, top.get((d, s), 0))
        return ",".join(f"{d}-{s}-{n}" for (d, s), n in sorted(top.items()))

    def write(self, change=None):
        """One committed transaction. change: ('ins', id) | ('load', {db: tables}) | None (no application rows)."""
        g = (0, self.sid, max([q for _, _, q in self.log] or [0]) + 1)
        self.log.append(g)
        self.w.changes[g] = change
        self._apply(change)
        self.w.replicate()
        return g

    def _apply(self, change):
        if change and change[0] == "ins":
            self.data["shop"]["orders"].append(change[1])
        elif change:
            self.data.update(json.loads(json.dumps(change[1])))

    def pull(self):
        """Apply what the source has after our gtid_slave_pos. Own events are skipped (replicate_same_server_id=0); an
        out-of-order GTID stops the SQL thread (gtid_strict_mode=ON); an unknown position stops the IO thread (1236)."""
        ch, src = self.channel, self.w.nodes.get(self.channel["master"])
        if not (self.up and src and src.up and ch["io"] == "Yes") or self.island or src.island:
            return
        start = 0
        if self.slave.get(0):
            pos = (0, *self.slave[0])
            if pos not in src.log:
                ch.update(io="No", io_errno=1236, io_error=f"GTID {pos} is not in the source's binlog")
                return
            start = src.log.index(pos) + 1
        ch["io_pos"] = gtid(src.binlog())
        if ch["sql"] != "Yes" or self.lagging:
            return
        for d, s, seq in src.log[start:]:
            if s != self.sid:
                top = max([x[2] for x in self.log if x[0] == d] or [0])
                if seq <= top:
                    ch.update(sql="No", sql_errno=1950, sql_error=f"GTID {d}-{s}-{seq} out of order (binlog is at {top})")
                    return
                self.log.append((d, s, seq))
                self._apply(self.w.changes.get((d, s, seq)))
            self.slave[d] = (s, seq)

    def restart(self):
        """mariadbd starts again: runtime variables come from the config file."""
        self.up, self.pid, self.waiting, self.loaded = True, self.pid + 1, {}, []
        self.read_only = int(bool(re.search(r"^read[_-]only *= *[\"']?ON", self.files[CNF], re.M)))
        self.w.changed(self, "restart")


class Proxy:
    """One ProxySQL admin interface. Its monitor looks at read_only every 1.5 s, so a role change is seen with a delay."""

    def __init__(self, world, name, addr):
        self.w, self.name, self.addr = world, name, addr
        self.up = self.reach = self.ssh_up = True
        self.cert = sqlwire.fingerprint(name.encode())   # kept in a file
        self.memory: list[dict] = []                     # mysql_servers: {hg, host, port, status}
        self.loaded: list[dict] = []
        self.users: dict = {}                            # mysql_users in MEMORY: name -> comment (a "dboc" one is ours)
        self.live_users: set = set()                     # the same at RUNTIME
        self.seen, self.polled = {}, -9e9

    def runtime(self) -> list[tuple]:
        now = self.w.clock.monotonic()
        if now - self.polled >= 1.5:
            self.polled, self.seen = now, {n.addr: n.writable and n.reach for n in self.w.nodes.values()}
        out = []
        for host, port, st in sorted({(r["host"], r["port"], r["status"]) for r in self.loaded}):
            if st == "ONLINE" and self.seen.get(host):
                out.append((10, host, port, st))
            if st != "OFFLINE_HARD":        # as 3.0.9 shows it: loaded, such a server is gone from the RUNTIME table
                out.append((20, host, port, st))
        return out

    def writers(self) -> list[str]:
        """Names of the nodes application writes would be sent to right now."""
        self.polled = -9e9
        return [self.w.nodes[h].name for hg, h, _, st in self.runtime() if hg == 10 and st == "ONLINE"]

    def status(self, addr) -> set[str]:
        return {r["status"] for r in self.loaded if r["host"] == addr}


class World:
    def __init__(self):
        self.clock = Clock()
        self.nodes, self.proxies = {}, {}
        self.changes: dict[tuple, object] = {}
        self.trace: list[tuple] = []                     # (target name, text, step of the running job) of every remote operation
        self.step = lambda: None
        self.unscripted: list[tuple] = []
        self.cert_reads: list[str] = []                  # not in `trace`: they happen in between, not as a step of a job
        self.faults: list[dict] = []
        self.history: list[str] = []
        self.max_writers = 0
        self.traffic = False                             # an application commits on every writable node after each operation
        self.acked: list[tuple] = []
        self.dead = False
        self.on_death = lambda: None
        self.lock = threading.RLock()
        self._conn = 100
        self.during_dump = None
        self.by = None                                   # (statement, step) of the Controller that is being applied right now; None: nobody asked the Controller
        self.looks: dict[str, int] = {}                  # node -> length of the trace when the Controller last turned to it, with or without an answer
        self.on_change = None                            # called after every change of who is writable

    # ---- state ------------------------------------------------------------------------------------------
    def writers(self) -> list[str]:
        return [n.name for n in self.nodes.values() if n.writable]

    def changed(self, node, what):
        self.history.append(f"{node.name}: {what} -> writable {self.writers()}")
        self.max_writers = max(self.max_writers, len(self.writers()))
        if self.on_change:
            self.on_change(node)

    def set_read_only(self, node, on):
        node.read_only = int(on)
        self.changed(node, f"read_only={'ON' if on else 'OFF'}")

    def replicate(self):
        for _ in self.nodes:
            for n in self.nodes.values():
                if n.channel:
                    n.pull()

    def links(self):
        for n in self.nodes.values():
            if n.channel and n.channel["io"] in ("Yes", "Connecting"):
                src = self.nodes.get(n.channel["master"])
                n.channel["io"] = "Yes" if src and src.up and not n.channel.get("blocked") and not n.island and not src.island else "Connecting"     # blocked: only this link fails
        self.replicate()

    def app_write(self, node, row=None):
        self.acked.append(node.write(("ins", row if row is not None else len(self.changes))))

    def lost_writes(self, node) -> list[tuple]:
        have = set(node.log)
        return [g for g in self.acked if g not in have]

    # ---- faults -----------------------------------------------------------------------------------------
    def fault(self, mode, *, node=None, match=None, at=None, nth=1, times=1, call=None):
        """mode: refused | lost | late | cut | cut-lost | crash | died | died-lost | call (run `call`, then go on normally).
        Chosen by position in the trace (`at`) or by target and text."""
        self.faults.append(dict(mode=mode, node=node, match=re.compile(match) if match else None, at=at, nth=nth, times=times, call=call))

    def _pick(self, target, text):
        for f in self.faults:
            if not f["times"] or (f["at"] is not None and f["at"] != len(self.trace) - 1) \
                    or (f["node"] and f["node"] is not target) or (f["match"] and not f["match"].search(text)):
                continue
            f["nth"] -= 1
            if f["nth"] <= 0:
                f["times"] -= 1
                return f
        return None

    def operation(self, target, text, apply, *, fail, conn=None):
        """Every remote operation passes here once: record it, apply it, apply the fault planned for it."""
        with self.lock:
            if self.dead:
                raise ControllerDied()
            self.trace.append((target.name, text, self.step()))
            self.looks[target.name] = len(self.trace)
            real, asked = apply, (text, self.trace[-1][2])

            def apply():
                self.by = asked
                try:
                    return real()
                finally:
                    self.by = None
            f = self._pick(target, text)
            mode = f["mode"] if f else None
            if mode == "call":
                f["call"]()
            elif mode == "died":
                self._die()
            elif mode == "refused":
                raise fail()
            elif mode == "late" and conn is not None and isinstance(target, Node):
                target.waiting[conn] = (text, apply)
                raise fail()
            elif mode == "cut":
                target.reach = target.ssh_up = False
                raise fail()
            elif mode == "crash":
                target.up = False
                self.changed(target, "crash")
                self.links()
                raise fail()
            out = apply()
            if self.traffic:
                for n in self.nodes.values():
                    if n.writable:
                        self.app_write(n)
            if mode == "died-lost":
                self._die()
            if mode == "cut-lost":
                target.reach = target.ssh_up = False
            if mode in ("lost", "cut-lost", "late"):
                raise fail()
            return out

    def _die(self):
        self.dead = True
        self.on_death()
        raise ControllerDied()

    def aftermath(self, stay_down=()):
        """What happens later without DBOC: pending statements take effect, links come back, stopped servers start again."""
        for n in self.nodes.values():
            for _, apply in list(n.waiting.values()):
                try:
                    apply()
                except pymysql.err.Error:
                    pass                    # it failed on the server; nobody is left to hear about it
            n.waiting = {}
            n.reach = n.ssh_up = True
            n.island = False
            if not n.up and n.name not in stay_down:
                n.restart()
        for p in self.proxies.values():
            p.reach = p.ssh_up = True
        self.links()

    def missing(self, target, text):
        self.unscripted.append((getattr(target, "name", target), text))
        raise Unscripted(f"{getattr(target, 'name', target)}: {text[:200]}")


# ---- SQL ------------------------------------------------------------------------------------------------

class Cursor:
    def __init__(self, conn):
        self.conn, self.description, self.rows, self.rowcount = conn, None, [], 0

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False

    def mogrify(self, sql, params=None):
        return sql.replace("%s", "{}").format(*[repr(p) for p in params]) if params else sql

    def execute(self, sql, params=None):
        c = self.conn
        text = self.mogrify(sql, params)
        if not c.pin and not c.own:
            raise sqlwire.NotVerified()

        def apply():
            if getattr(c.target, "pid", None) != c.pid:     # a restart ends every connection
                raise lost_connection()
            return (mariadb if isinstance(c.target, Node) else proxysql)(c.w, c.target, sql, params, text, c.id)
        if not c.target.up:
            raise lost_connection()
        res = c.w.operation(c.target, text, apply, fail=lost_connection, conn=c.id)
        cols, rows = res or (None, [])
        self.description = [(x,) for x in cols] if cols else None
        self.rows, self.rowcount = [tuple(r) for r in rows], len(rows)

    def fetchall(self):
        out, self.rows = self.rows, []
        return tuple(out)

    def fetchone(self):
        return self.rows.pop(0) if self.rows else None

    def fetchmany(self, n):
        out, self.rows = self.rows[:n], self.rows[n:]
        return tuple(out)


class Connection:
    own = False

    def __init__(self, world, target, pin=None):
        world._conn += 1
        self.pin, self.seen = pin, target.cert
        self.w, self.target, self.id, self.pid = world, target, world._conn, getattr(target, "pid", None)

    def cursor(self, *_):
        return Cursor(self)

    def close(self):
        pass


def _checksum(rows):
    return int(hashlib.sha256(json.dumps(rows).encode()).hexdigest()[:8], 16)


def _tables(node, dbs=None):
    return [(d, t) for d in sorted(node.data) if dbs is None or d in dbs for t in sorted(node.data[d])]


def _idents(text):
    return re.findall(r"`([^`]+)`\.`([^`]+)`", text)


def mariadb(w, n, sql, params, text, conn):
    w.links()
    if m := re.match(r"CREATE USER IF NOT EXISTS '(\w+)'@'([^']+)'", sql):
        n.accounts.add(m.groups())
    if m := re.match(r"DROP USER IF EXISTS '(\w+)'@'([^']+)'$", sql):         # an open connection stays
        n.accounts.discard(m.groups())
        return None
    if m := re.match(r"KILL USER '(\w+)'@'([^']+)'$", sql):
        n.sessions = [x for x in n.sessions if x != m.groups()]
        return None
    if sql.startswith("SELECT COUNT(*) FROM mysql.user WHERE User="):
        return ["n"], [[sum(u == params[0] for u, _ in n.accounts)]]
    if sql.startswith("SET SESSION") or sql.startswith(("CREATE USER", "ALTER USER", "GRANT ", "CREATE DATABASE IF NOT EXISTS dboc_meta", "CREATE TABLE IF NOT EXISTS dboc_meta.")):
        return None
    if sql in ("SET GLOBAL read_only=ON", "SET GLOBAL read_only=OFF"):
        return w.set_read_only(n, sql.endswith("ON"))
    if sql == "SELECT @@read_only":
        return ["r"], [[n.read_only]]
    if sql.startswith("SELECT @@server_id, @@read_only"):
        pos, slave = gtid(n.binlog()), gtid(n.slave)
        cur = n.binlog() if n.binlog().get(0, (0, 0))[1] >= n.slave.get(0, (0, 0))[1] else n.slave
        return ["v"] * 10, [[n.sid, n.read_only, pos, n.state(), slave, gtid(cur), 0, 1, 1, "11.8.10-MariaDB-log"]]
    if sql == "SHOW ALL REPLICAS STATUS":
        c = n.channel
        return STATUS_COLS, [["", c["io"], c["sql"], c["master"], c.get("io_pos") or gtid(n.slave), c.get("io_errno", 0), c.get("io_error", ""),
                              c.get("sql_errno", 0), c.get("sql_error", ""), 0 if c["io"] == c["sql"] == "Yes" else None, "Yes", "No"]] if c else []
    if sql == "STOP ALL SLAVES":
        if n.channel:
            n.channel.update(io="No", sql="No")
        return None
    if sql == "RESET SLAVE ALL":
        n.channel = None
        return None
    if sql.startswith("SET GLOBAL gtid_slave_pos="):
        n.slave = adapter.parse_gtid_pos(params[0])
        return None
    if sql.startswith("CHANGE MASTER TO"):
        n.channel = {"master": re.search(r"MASTER_HOST='([^']+)'", sql).group(1), "io": "No", "sql": "No"}
        return None
    if sql in ("START SLAVE", "START SLAVE SQL_THREAD", "STOP SLAVE SQL_THREAD"):
        if not n.channel:
            raise pymysql.err.OperationalError(1200, "The server is not configured as slave")
        if sql.startswith("START"):
            for k in ("sql_errno", "sql_error", "io_errno", "io_error"):
                n.channel.pop(k, None)
        if sql == "START SLAVE":
            n.channel["io"] = "Yes"
        n.channel["sql"] = "No" if sql.startswith("STOP") else "Yes"
        return w.links()
    if sql == "SELECT MASTER_GTID_WAIT(%s, %s)":
        ok = adapter.gtid_ahead(gtid(n.slave), params[0])
        if not ok:
            w.clock.offset += params[1]
        return ["r"], [[0 if ok else -1]]
    if sql in ("SELECT @@gtid_binlog_pos", "SELECT @@gtid_slave_pos"):
        return ["p"], [[gtid(n.binlog() if "binlog" in sql else n.slave)]]
    if sql.startswith("INSERT INTO dboc_meta.deploy_check"):
        n.write()
        return None
    if sql == "SELECT 1":
        return ["1"], [[1]]
    if sql == "SELECT @@plugin_dir":
        return ["d"], [[n.plugin_dir]]
    if sql.startswith("SELECT VERSION(), (SELECT VARIABLE_VALUE"):
        return ["v", "u"], [["11.8.10-MariaDB-log", "5"]]
    if sql.startswith("SELECT ID FROM information_schema.PROCESSLIST"):
        return ["ID"], [[i] for i, (what, _) in n.waiting.items() if i != conn and what.startswith("SET GLOBAL read_only=")]
    if re.fullmatch(r"KILL \d+", sql):
        n.waiting.pop(int(sql.split()[1]), None)
        return None
    # ---- data (backup, restore, consistency)
    if sql.startswith("SELECT SCHEMA_NAME FROM information_schema.SCHEMATA"):
        return ["s"], [[x] for x in sorted([*n.data] + ([] if "NOT IN" in sql else SYSTEM))]
    if sql.startswith("SELECT TABLE_SCHEMA, TABLE_NAME FROM information_schema.TABLES"):
        return ["s", "t"], [(d, t) for d, t in _tables(n, params or None) if t not in n.versioned]
    if sql.startswith("SELECT TABLE_NAME, TABLE_TYPE IN "):
        d, after, most = params
        return ["t", "own"], [(t, 1) for t in sorted((t for _, t in _tables(n, [d])), key=str.encode) if t.encode() > after.encode()][:most]
    if sql == "SELECT @@global.sql_select_limit":
        return ["n"], [[n.select_limit]]
    if sql.startswith("SELECT TABLE_NAME, ENGINE "):
        return ["t", "e"], [(t, n.engine.get(t, "InnoDB")) for _, t in _tables(n, params[:1]) if t in params[1:]]
    if sql.startswith("CHECKSUM TABLE "):
        return ["Table", "Checksum"], [[f"{d}.{t}", _checksum(n.data[d][t])] for d, t in _idents(sql)]
    if sql.startswith("SELECT COUNT(*) FROM `"):
        d, t = _idents(sql)[0]
        return ["n"], [[len(n.data[d][t])]]
    # ---- collector
    if sql.startswith("SELECT VARIABLE_NAME, VARIABLE_VALUE FROM information_schema.GLOBAL_VARIABLES"):
        return ["k", "v"], [["VERSION", "11.8.10-MariaDB-log"], ["READ_ONLY", "ON" if n.read_only else "OFF"], ["SERVER_ID", str(n.sid)], ["WSREP_ON", "OFF"],
                            ["GTID_BINLOG_POS", gtid(n.binlog())], ["GTID_BINLOG_STATE", n.state()], ["GTID_SLAVE_POS", gtid(n.slave)], ["LOG_BIN", "ON"]]
    if sql.startswith("SELECT VARIABLE_NAME, VARIABLE_VALUE FROM information_schema.GLOBAL_STATUS"):
        return ["k", "v"], [["UPTIME", "100"]]
    if sql.startswith("SELECT source_server_id, ts, seq"):
        return ["a", "b", "c", "d"], []
    return w.missing(n, text)


def proxysql(w, p, sql, params, text, conn):
    if sql == "SELECT 1":
        return ["1"], [[1]]
    if sql.startswith("SELECT DISTINCT hostname, port, status FROM mysql_servers"):
        return ["hostname", "port", "status"], sorted({(r["host"], r["port"], r["status"]) for r in p.memory})
    if sql.startswith("SELECT DISTINCT hostname, port, status FROM runtime_mysql_servers"):
        return ["hostname", "port", "status"], sorted({r[1:] for r in p.runtime()})
    if sql.startswith("SELECT hostgroup_id, hostname, port, status, weight, max_replication_lag, comment FROM runtime_mysql_servers"):
        return ["hostgroup_id", "hostname", "port", "status", "weight", "max_replication_lag", "comment"], [(*r, 1000, 0, "") for r in p.runtime()]
    if sql.startswith("SELECT hostgroup, srv_host"):
        return ["hostgroup", "srv_host", "srv_port", "status", "ConnUsed", "ConnFree", "ConnOK", "ConnERR", "Queries", "Latency_us"], []
    if sql.startswith("SELECT COUNT(*) FROM mysql_servers WHERE hostname="):
        return ["n"], [[sum(r["host"] == params[0] and r["port"] == int(params[1]) for r in p.memory)]]
    if sql.startswith("SELECT COUNT(*) FROM runtime_mysql_servers WHERE hostname="):
        return ["n"], [[sum(1 for _, h, _, st in p.runtime() if h == params[0] and st == params[2])]]
    if sql.startswith("UPDATE mysql_servers SET status="):
        for r in p.memory:
            if r["host"] == params[1] and r["port"] == int(params[2]):
                r["status"] = params[0]
        return None
    if sql == "LOAD MYSQL SERVERS TO RUNTIME":
        p.loaded = [dict(r) for r in p.memory]
        return None
    if sql.startswith("DELETE FROM mysql_servers WHERE hostgroup_id IN"):
        p.memory = []
        return None
    m = re.match(r"INSERT INTO mysql_servers\(([^)]*)\) VALUES \(([^)]*)\)", sql)
    if m:
        d = dict(zip([c.strip() for c in m.group(1).split(",")], [v.strip().strip("'") for v in m.group(2).split(",")]))
        p.memory.append({"hg": int(d["hostgroup_id"]), "host": d["hostname"], "port": int(d["port"]), "status": d.get("status", "ONLINE")})
        return None
    if sql == "DELETE FROM mysql_users WHERE username=%s":
        p.users.pop(params[0], None)
        return None
    if sql == "DELETE FROM mysql_users WHERE comment='dboc'":
        p.users = {u: c for u, c in p.users.items() if c != "dboc"}
        return None
    if sql.startswith("INSERT INTO mysql_users("):
        p.users[params[0]] = "dboc"
        return None
    if sql == "LOAD MYSQL USERS TO RUNTIME":
        p.live_users = set(p.users)
        return None
    if sql.startswith("SELECT COUNT(*) FROM runtime_mysql_users WHERE username="):
        name = params[0] if params else re.search(r"username='(\w+)'", sql)[1]
        return ["n"], [[int(name in p.live_users)]]
    if re.match(r"UPDATE global_variables|LOAD |SAVE |DELETE FROM |INSERT INTO (mysql_replication_hostgroups|mysql_galera_hostgroups|mysql_query_rules|proxysql_servers|mysql_users)\(", sql):
        return None
    return w.missing(p, text)


# ---- SSH ------------------------------------------------------------------------------------------------

class Ssh:
    def __init__(self, world, target, log):
        self.w, self.n, self.log, self._log, self.verify = world, target, log, log, {}

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_):
        await self.close()

    async def close(self):
        pass

    def _op(self, text, apply):
        def fail():
            return SSHError("other", "SSH 채널 오류: connection lost")
        if not self.n.ssh_up:
            raise fail()
        return self.w.operation(self.n, "ssh: " + text, apply, fail=fail)

    async def run(self, command, *, sudo=False, input=None, timeout=120.0, log=True, log_input=False):
        if command.startswith("sh -c 'set -e; umask 077; t="):          # what write_file sends
            path = shlex.split(command)[4]
            out = self._op(f"write {path}", lambda: self._write(path, input))
        elif command.endswith(replication.SOCKET) and isinstance(self.n, Node):        # root over the socket
            out = self._op("sql " + input, lambda: self._sql(input))
        elif command == "sh -s" and input == signins.LOOK:
            out = self._op("look at the plugin folder", lambda: self._unsafe() or f"dirs={signins.PLUGIN_DIR}:\npid={self.n.pid if self.n.up else 0}\ndone=look\n")
        elif command == "sh -s" and input == signins.MOVE:
            out = self._op("put sign-ins aside", lambda: self._unsafe() or self._put_aside())
        else:
            out = self._op(command, lambda: self._run(command))
        return out if isinstance(out, CommandResult) else CommandResult(command, 0, out or "", "", 0.0)

    write_file = SSHConnection.write_file       # the real one

    def _sql(self, text):
        for sql in text.strip().split(";\n"):
            m = re.match(r"(SET GLOBAL gtid_slave_pos=)'(.*)'$", sql)
            mariadb(self.w, self.n, m[1] + "%s" if m else sql.rstrip(";"), (m[2],) if m else None, sql, 0)

    def _unsafe(self):
        return self.n.unsafe and f"error={self.n.unsafe}\ntodo=chown\n"

    def _put_aside(self):
        n = self.n
        if not n.disk_ro:
            n.plugins = []
        return (("note=dpkg-divert: error: Read-only file system\n" if n.disk_ro else "") + f"dirs={signins.PLUGIN_DIR}:\nleft={' '.join(n.plugins)}\nsince=t{n.pid}\n"
                f"pid={n.pid if n.up else 0}\nloaded={' '.join(n.loaded) if n.up else ''}\ndone=1\n")

    def _write(self, path, content):
        if self.n.disk_ro:
            return CommandResult(path, 2, "", f"sh: 1: cannot create {path}.dboc-tmp.1: Read-only file system", 0.0)
        self.n.files[path] = content

    def _run(self, c):
        w, n = self.w, self.n
        active = "active" if n.up else "inactive"
        if c == f"cat {CNF}":
            return n.files[CNF]
        if c.startswith("systemctl is-active mariadb; systemctl show mariadb -p MainPID"):
            return f"{active}\n{n.pid if n.up else 0}\n"
        if c.startswith("systemctl is-active mariadb; grep -E '^read_only'"):
            return f"{active}\n" + ("read_only = ON\n" if "\nread_only = ON" in n.files[CNF] else "no-read-only\n")
        if c == "systemctl is-active mariadb":
            return active + "\n"
        if c.startswith("systemctl show mariadb -p ActiveState"):
            return f"ActiveState={active}\nSubState={'running' if n.up else 'dead'}\nMainPID={n.pid if n.up else 0}\nNRestarts=0\n"
        if c in ("systemctl start mariadb", "systemctl restart mariadb"):
            n.restart()
            w.links()
            return ""
        if c.startswith("timeout 30 systemctl stop mariadb ||"):
            if n.up and not n.stuck:
                n.up = False
                w.changed(n, "stop")
                w.links()
            return "active\n" if n.up else "inactive\n"
        if c == "systemctl stop mariadb":
            n.up = False
            w.changed(n, "stop")
            w.links()
            return ""
        if c.startswith("ss -Htln 'sport = :3306'"):
            return "1\n" if n.up else "0\n"
        if c == "date +%s":
            return str(int(w.clock.time()))
        if c.startswith("install -d -m 0700"):
            return ""
        if c.startswith("ask() {") and c.endswith("; true"):    # which server the socket leads to
            return CommandResult(c, 1, "", f"dboc-socket: {n.socket_port}\n", 0.0) if n.socket_port else ""
        # ---- throwaway verification instance
        if c.startswith("df -Pk /var/lib"):
            return "50000000\n/usr/bin/mariadb-install-db\n/usr/sbin/mariadbd\n"
        if "mariadb-install-db --no-defaults" in c:
            n.scratch = {}
            return "ok"
        if c.startswith(("nohup mariadbd", "mariadb-admin --no-defaults", "rm -rf --one-file-system")):
            return ""
        if c.startswith("test -e "):
            return "removed\n"
        if "SELECT VERSION()" in c:
            return "11.8.10-MariaDB\n"
        tables = [(d, t) for d in sorted(n.scratch or {}) for t in sorted(n.scratch[d], key=str.lower)]          # in the order of the server's collation
        if "information_schema.TABLES" in c and n.scratch_mute:
            return CommandResult(c, 1, "", "ERROR 2002 (HY000): Can't connect to local server through socket", 0.0)
        if "CONCAT(TABLE_SCHEMA" in c:
            return "".join(f"{d}.{t}\n" for d, t in tables)
        if "HEX(TABLE_SCHEMA)" in c:
            return "".join(f"{d.encode().hex().upper()}\t{t.encode().hex().upper()}\t{'SYSTEM VERSIONED' if t in n.versioned else 'BASE TABLE'}\n" for d, t in tables)
        if "CHECKSUM TABLE" in c:
            return "".join(f"{d}.{t}\t{_checksum(n.scratch[d][t])}\n" for d, t in _idents(c))
        if "SELECT COUNT(*) FROM" in c:
            return "".join(f"{len(n.scratch[d][t])}\n" for d, t in _idents(c))
        return w.missing(n, "ssh: " + c)

    async def download(self, command, local_path, *, sudo=False, timeout=3600.0):
        def dump():
            db = re.findall(r"--databases (\w+)", command)[-1]        # before it stands the question which server this is
            if self.w.during_dump:
                self.w.during_dump(self.n)
            if self.n.as_of:
                return {"size": 0, "sha256": hashlib.sha256(b"").hexdigest(), "exit": 1, "stderr": "dboc-as-of\n"}
            blob = gzip.compress(self._dump(db).encode())
            with open(local_path, "wb") as f:
                f.write(blob)
            return {"size": len(blob), "sha256": hashlib.sha256(blob).hexdigest(), "exit": 0, "stderr": ""}
        return self._op("download " + command, dump)

    def _dump(self, db):
        """What the program says of itself in a dump, and the rows in one line of our own."""
        n, out = self.n, ["--", f"-- Current Database: `{db}`", "--"]
        tables = {t: rows for t, rows in n.data[db].items() if t not in n.leaves_out}
        for t in tables:
            out += ["--", f"-- Table structure for table `{t}`", "--"] + ["--", f"-- Dumping data for table `{t}`", "--"] * (t not in n.without_rows)
        return "\n".join([*out, json.dumps({db: tables})] + ["-- Dump completed"] * (not n.breaks_off)) + "\n"

    async def upload(self, command, local_path, *, sudo=False, timeout=3600.0, prefix=b""):
        with open(local_path, "rb") as f:
            content = json.loads(next(x for x in gzip.decompress(f.read()).splitlines() if x.startswith(b"{")))

        def load():
            if "/s.sock" in command:
                self.n.scratch.update(content)
            elif self.n.socket_port:
                return CommandResult(command, 1, "", f"dboc-socket: {self.n.socket_port}\n", 0.0)
            else:                                        # root over the socket: read_only does not stop it, and it is binlogged
                self.n.write(("load", content))
            return CommandResult(command, 0, "", "", 0.0)
        return self._op("upload " + command, load)


# ---- the Controller -------------------------------------------------------------------------------------

def _no_sync(connect):
    """Throwaway database files: do not wait for the disk. Only the speed changes (a stopped process still leaves what it committed)."""
    if getattr(connect, "no_sync", False):
        return connect

    class Conn(sqlite3.Connection):
        def execute(self, sql, *a):
            return super().execute("PRAGMA synchronous=OFF" if sql.startswith("PRAGMA synchronous") else sql, *a)

    def fast(*a, **k):
        c = connect(*a, factory=Conn, **k)
        c.execute("PRAGMA synchronous")
        return c
    fast.no_sync = True
    return fast


class CertSsh:
    """The connection that asks a server for its certificate (dbcert.SCRIPT)."""
    def __init__(self, world, target):
        self.w, self.n = world, target

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_):
        pass

    async def run(self, command, **_):
        assert command == dbcert.SCRIPT.replace("PORT", "3306" if isinstance(self.n, Node) else "6032"), command
        self.w.cert_reads.append(self.n.name)
        out = "unread connect:errno=111" if not self.n.up else f"sha256 Fingerprint={self.n.cert}" if self.n.cert else "no-tls"
        return CommandResult(command, 0, out + "\n", "", 0.0)


class Lab:
    """A throwaway Controller (real app) wired to a World. Everything runs on one event loop owned by the test."""

    def __init__(self, tmp, mp, light=False):
        """light: services and restart recovery without the web application (for tests that start hundreds of Controllers)."""
        self.w, self.tmp, self.mp, self.light = World(), tmp, mp, light
        self.loop = asyncio.new_event_loop()
        self.n, self.sid, self.hid, self.cid, self.layer = {}, {}, {}, None, None
        clk = self.w.clock
        fake_time, fake_aio = _Shim(time, monotonic=clk.monotonic, time=clk.time), _Shim(asyncio, sleep=clk.sleep)
        for m in (backup, deploy, galera, replication, service, proxy_jobs):
            mp.setattr(m, "time", fake_time)
            mp.setattr(m, "asyncio", fake_aio)
        mp.setattr(sqlwire, "Wire", self._sql_connect)
        mp.setattr(sqlwire, "trust", None)               # boot() sets it; gone with the test
        mp.setattr(sqlwire, "listens", lambda host, port: (t := self.w.nodes[host]).up and t.reach)
        mp.setattr(dbcert, "time", _Shim(time, time=clk.time))
        mp.setattr(pymysql, "connect", _no_way_round)
        mp.setattr(db_mod.sqlite3, "connect", _no_sync(sqlite3.connect))
        self.settings = Settings(data_dir=tmp / "data", master_key_path=tmp / "master.key", listen_host="127.0.0.1", listen_port=1, controller_ip="192.0.2.10")
        mp.setattr(backup, "settings", self.settings)    # backup_root() must stay inside this scenario
        self.boot()

    def boot(self):
        if self.light:
            self.svc = app_mod.build_services(self.settings)
        else:
            if getattr(self, "app", None) and (held := getattr(self.app.state, "lock", None)) is not None:
                os.close(held)          # the one before is a dead process: the kernel has let go of its lock
                self.app.state.lock = None
            self.app = app_mod.create_app(self.settings, start_background=False)
            self.svc = self.app.state.svc
        self.svc.ssh.connect = self._ssh_connect
        self.svc.trust.ssh_connect = self._cert_ssh
        # A dead controller writes nothing more. Another simulated worker may
        # still be inside SQLite, so close under the same lock as db.one().
        db = self.svc.db

        def stop_controller():
            with db._lock:
                db._conn.close()

        self.w.dead, self.w.on_death = False, stop_controller
        self.w.step = lambda: (self.svc.db.one("SELECT key FROM job_steps WHERE status='running' ORDER BY id DESC LIMIT 1") or {}).get("key")
        self._http = None
        if self.light:
            self.svc.jobs.recover_after_restart()       # all the lifespan does without background tasks
        else:
            self._life = self.app.router.lifespan_context(self.app)
            self.run(self._life.__aenter__())

    def close(self):
        if not self.w.dead:
            if not self.light:
                self.run(self._life.__aexit__(None, None, None))
            self.svc.db._conn.close()
        self.loop.run_until_complete(self.loop.shutdown_default_executor())
        self.loop.close()

    def run(self, coro):
        return self.loop.run_until_complete(coro)

    def _sql_connect(self, host=None, port=None, connect_timeout=None, pin=None, met=None, **_):
        w = self.w
        t = w.proxies.get(host) if port == 6032 else w.nodes.get(host)
        if w.dead:
            raise ControllerDied()
        if t is None:
            w.missing(f"{host}:{port}", "connect")
        w.looks[t.name] = len(w.trace)
        if not (t.up and t.reach):
            w.clock.offset += (connect_timeout or 0) if not t.reach else 0
            raise pymysql.err.OperationalError(2003, f"Can't connect to MySQL server on '{host}'")
        if pin and pin != t.cert:
            raise sqlwire.OtherCertificate(t.cert)
        if pin and met:
            met()
        return Connection(w, t, pin)

    async def _cert_ssh(self, host):
        return CertSsh(self.w, (await self._ssh_connect(host)).n)

    async def _ssh_connect(self, host, log=None):
        t = self.w.nodes.get(host["address"]) or self.w.proxies.get(host["address"])
        if self.w.dead:
            raise ControllerDied()
        if t is None:
            self.w.missing(host["address"], "ssh connect")
        if not t.ssh_up:
            self.w.clock.offset += 10
            raise SSHError("unreachable", f"{host['address']}:22 연결 불가")
        return Ssh(self.w, t, log)

    # ---- model ------------------------------------------------------------------------------------------
    def cluster(self, names=("db-01", "db-02", "db-03"), proxies=0, name="shop", guarded=True):
        """Registered, managed servers: the first is the primary, the others replicate from it. Returns the cluster id. guarded: 'repl-guard' has run there."""
        db, now, w = self.svc.db, time.time() - 60, self.w
        if not self.svc.secrets.exists("sshkey:syn"):
            self.svc.secrets.put("sshkey:syn", "ssh_private_key", "synthetic")
            db.insert("INSERT INTO ssh_credentials(name, key_type, public_key, fingerprint, secret_ref, origin, created_at) "
                      "VALUES ('k','ed25519','ssh-ed25519 AAAA','SHA256:x','sshkey:syn','generated',?)", (now,))
        topo = "replication" if len(names) > 1 else "standalone"
        cid = db.insert("INSERT INTO clusters(name, topology, origin, mode, created_at) VALUES (?,?,'deployed','managed',?)", (name, topo, now))

        def host(nm, addr):
            self.hid[nm] = db.insert("INSERT INTO hosts(name, address, ssh_port, ssh_user, credential_id, hostkey_public, hostkey_fingerprint, state, created_at) "
                                     "VALUES (?,?,22,'dboc',1,'ssh-ed25519 AAAA','SHA256:h','operational',?)", (nm, addr, now))
            return self.hid[nm]
        for i, nm in enumerate(names):
            k = len(w.nodes) + 1
            n = self.n[nm] = w.nodes[f"192.0.2.{20 + k}"] = Node(w, nm, f"192.0.2.{20 + k}", 1000 + k)
            for a in ("monitor", "admin"):
                self.svc.secrets.put(f"db:{k}:dboc_{a}", "db_password", f"synthetic-{a}-{k}")
            role = "primary" if i == 0 else "replica"
            desired = {"status": "deployed"} | ({"role": role} if len(names) > 1 else {})
            self.sid[nm] = db.insert("INSERT INTO services(cluster_id, host_id, kind, port, server_id, gtid_domain_id, mode, monitor_user, monitor_secret_ref, admin_user, "
                                     "admin_secret_ref, version, datadir, desired_json, observed_json, created_at) VALUES (?,?,'mariadb',3306,?,0,'managed','dboc_monitor',?,"
                                     "'dboc_admin',?,'11.8.10-MariaDB','/var/lib/mysql',?,?,?)",
                                     (cid, host(nm, n.addr), n.sid, f"db:{k}:dboc_monitor", f"db:{k}:dboc_admin", jdumps(desired), jdumps({"sql_ok": True}), now))
            if guarded:
                n.plugins = []
                signins.record(db, self.hid[nm], signins.GUARD, {})
            if i:
                n.read_only, n.channel = 1, {"master": self.n[names[0]].addr, "io": "Yes", "sql": "Yes"}
                n.files[CNF] += "read_only = ON\n"
        db.execute("UPDATE clusters SET desired_json=? WHERE id=?", (jdumps({"primary_service_id": self.sid[names[0]]} if len(names) > 1 else {}), cid))
        self.svc.secrets.put(f"cluster:{cid}:dboc_repl", "db_password", "synthetic-repl")
        for row in (1, 2, 3):
            w.app_write(self.n[names[0]], row)
        w.max_writers = max(w.max_writers, 1)
        if proxies:
            self.layer = db.insert("INSERT INTO proxy_layers(name, cluster_id, desired_json, created_at) VALUES ('px',?,?,?)",
                                   (cid, jdumps({"status": "active", "topology": topo, "users": [], "policy": {}}), now))
            for i in range(1, proxies + 1):
                p = self.n[f"px-0{i}"] = w.proxies[f"192.0.2.{40 + i}"] = Proxy(w, f"px-0{i}", f"192.0.2.{40 + i}")
                db.insert("INSERT INTO proxy_instances(layer_id, host_id, port, admin_port, created_at) VALUES (?,?,6033,6032,?)", (self.layer, host(p.name, p.addr), now))
                p.memory = [{"hg": 20, "host": self.n[x].addr, "port": 3306, "status": "ONLINE"} for x in names]
                p.loaded = [dict(r) for r in p.memory]
            for what in ("admin", "monitor", "probe", "cluster"):
                self.svc.secrets.put(f"proxy:{self.layer}:{what}", "proxysql_password", f"synthetic-{what}-0123456789")
        self.cid = self.cid or cid
        self.collect()
        return cid

    def primary(self, cid=None) -> str | None:
        """The name of the primary according to DBOC."""
        d = jloads(self.svc.db.one("SELECT desired_json FROM clusters WHERE id=?", (cid or self.cid,))["desired_json"], {})
        return {v: k for k, v in self.sid.items()}.get(d.get("primary_service_id"))

    def role(self, name) -> str | None:
        return jloads(self.svc.db.one("SELECT desired_json FROM services WHERE id=?", (self.sid[name],))["desired_json"], {}).get("role")

    def collect(self):
        """One real SQL collection pass (monitor account)."""
        saved, self.w.traffic = self.w.traffic, False
        self.run(self.svc.collector.collect_sql_all())
        self.w.traffic = saved

    def alerts(self) -> list[dict]:
        """What the cluster screen shows after the next collection."""
        self.collect()
        obs = jloads(self.svc.db.one("SELECT observed_json FROM clusters WHERE id=?", (self.cid,))["observed_json"], {}) or {}
        return (obs.get("replication") or {}).get("alerts") or []

    # ---- jobs -------------------------------------------------------------------------------------------
    def plan(self, job_type, **params) -> int:
        return self.run(self.svc.jobs.create(job_type, params, "admin1"))

    def finish(self, jid) -> dict:
        """Approve when needed and wait. Returns the job row with parsed result, steps and log text."""
        async def go():
            j = self.svc.db.one("SELECT j.*, h.name AS host_name FROM jobs j LEFT JOIN hosts h ON h.id=j.host_id WHERE j.id=?", (jid,))
            if j["status"] == "awaiting-approval":
                self.svc.jobs.approve(jid, "admin1", j["host_name"])
            await self.svc.jobs.wait(jid)
        try:
            self.run(go())
        except BaseException:       # `finally` blocks of the product may replace ControllerDied by an error of the closed database
            if not self.w.dead:
                raise
            return {"id": jid, "status": "controller-died"}
        return self.job(jid)

    def go(self, job_type, **params) -> dict:
        return self.finish(self.plan(job_type, **params))

    def job(self, jid) -> dict:
        db = self.svc.db
        j = db.one("SELECT * FROM jobs WHERE id=?", (jid,))
        assert j["status"] in FINAL or j["status"] == "awaiting-approval", j["status"]
        j["result"], j["plan"] = jloads(j["result_json"], {}) or {}, jloads(j["plan_json"], {})
        j["steps"] = {s["key"]: s["status"] for s in db.all("SELECT key, status FROM job_steps WHERE job_id=? ORDER BY seq", (jid,))}
        j["log"] = "\n".join(r["message"] for r in db.all("SELECT message FROM job_logs WHERE job_id=? AND level IN ('info','warn','error') ORDER BY id", (jid,)))
        return j

    def switchover(self, to="db-02"):
        return self.go("switchover", cluster_id=self.cid, candidate_service_id=self.sid[to])

    def tick(self, now=None):
        """One scheduler round, including the jobs it starts."""
        async def go():
            await self.svc.scheduler.tick(now)
            while self.svc.jobs._tasks:
                await asyncio.gather(*self.svc.jobs._tasks.values())
        self.run(go())

    def events(self, title) -> list[dict]:
        return self.svc.db.all("SELECT * FROM events WHERE title LIKE ? ORDER BY id", (f"%{title}%",))

    # ---- HTTP -------------------------------------------------------------------------------------------
    def api(self, method, path, body=None):
        if self._http is None:
            self._http = httpx.AsyncClient(transport=httpx.ASGITransport(app=self.app, raise_app_exceptions=False), base_url="https://testserver",
                                           headers={"X-DBOC": "1"})
            pw = "correct horse battery"
            self.svc.auth.create_user("admin1", pw, "admin")
            assert self.run(self._http.post("/api/login", json={"username": "admin1", "password": pw})).status_code == 200
        return self.run(self._http.request(method, path, json=body if method != "GET" else None))


@pytest.fixture
def lab(tmp_path, monkeypatch):
    lb = Lab(tmp_path, monkeypatch)
    yield lb
    unscripted = list(lb.w.unscripted)
    lb.close()
    assert unscripted == [], "a statement, command or address the stand-in does not know was used"
