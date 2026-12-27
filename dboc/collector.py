"""Collector (design §7.7). Observation only — it never changes a node.

- OS over SSH every `collect_os_interval` s; MariaDB over SQL (monitor account) every
  `collect_sql_interval` s. Hosts are collected in parallel (bounded by SSH_SLOTS).
- Every observation carries source, timestamp and failure reason. A failed collection is stored
  as "unmeasured" (error set, value NULL), never as 0.
- Health derives from consecutive failures, not a single miss (design §7.8).
- One deliberate write: on a replication cluster's primary DBOC upserts its own row in
  dboc_meta.heartbeat every `HB_INTERVAL` s (design §7.10), as dboc_admin, and only while the node is
  read_only=0 (checked inside the statement). Replicas are read with the monitor account only.
"""
from __future__ import annotations

import asyncio
import logging
import time

from .db import Database, jdumps, jloads
from .inventory import set_host_state
from .secrets import SecretStore
from .sqlexec import LOOK_S, SQLError, looks, query
from .ssh import SSHError, SSHManager
from .mariadb import adapter, signins

log = logging.getLogger("dboc.collector")

HB_INTERVAL = 2.0
HB_SQL = ("INSERT INTO dboc_meta.heartbeat (source_server_id, source_host, ts, seq) "
          "SELECT @@server_id, COALESCE(@@report_host, @@hostname), UTC_TIMESTAMP(6), 1 FROM DUAL WHERE @@read_only = 0 "
          "ON DUPLICATE KEY UPDATE source_host=VALUES(source_host), ts=VALUES(ts), seq=seq+1")
HB_READ = "SELECT source_server_id, ts, seq, UTC_TIMESTAMP(6) FROM dboc_meta.heartbeat"
LAG_ALERT_S = 30
SSH_SLOTS = 4          # of the shared SSH connections (Settings.ssh_max_concurrency): dead servers hold a slot until they time out, and jobs must still get one
HB_S = 6                # all of one heartbeat: the others wait for it
PROXY_INTERVAL = 5.0   # ProxySQL admin is cheap to read; routing changes within seconds during failovers

OS_SCRIPT = r"""
set +e
echo "loadavg=$(cut -d' ' -f1-3 /proc/loadavg)"
echo "cpus=$(nproc)"
awk '/^(MemTotal|MemAvailable|SwapTotal|SwapFree):/{gsub(":","",$1); print tolower($1)"_kb="$2}' /proc/meminfo
echo "uptime_s=$(cut -d' ' -f1 /proc/uptime)"
echo "epoch=$(date +%s.%N)"
df -Pk / | awk 'NR==2{print "root_fs_total_kb="$2; print "root_fs_used_kb="$3}'
[ -d /var/lib/mysql ] && df -Pk /var/lib/mysql | awk 'NR==2{print "data_fs_total_kb="$2; print "data_fs_used_kb="$3}'
systemctl show mariadb -p ActiveState -p SubState -p MainPID -p NRestarts -p ActiveEnterTimestamp 2>/dev/null | sed 's/^/systemd_/'
TZ=UTC systemctl show mariadb -p ActiveEnterTimestamp 2>/dev/null | sed 's/^/systemd_Utc/'
read cpu u n s i w x y z rest < /proc/stat; echo "cpu_ticks=$u $n $s $i $w $x $y $z"
""" + signins.COLLECT


def _num(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


class Collector:
    def __init__(self, db: Database, secrets: SecretStore, ssh: SSHManager, sql_interval: float, os_interval: float,
                 retention_hours: int):
        self.db, self.secrets, self.ssh = db, secrets, ssh
        self.sql_interval, self.os_interval = sql_interval, os_interval
        self.retention = retention_hours * 3600
        self._prev_sql: dict[int, tuple[float, dict]] = {}
        self._prev_cpu: dict[int, list[int]] = {}
        self._ssh_fail: dict[int, int] = {}
        self._sql_fail: dict[int, int] = {}
        self.ssh_slots = asyncio.Semaphore(SSH_SLOTS)
        self._tasks: list[asyncio.Task] = []
        self.last_cycle: dict[str, float] = {}
        self._hb: dict[int, dict] = {}          # service_id -> heartbeat rows read on that node
        self._db_obs: dict[int, dict] = {}      # service_id -> last good mariadb observation
        self._wsrep: dict[int, dict] = {}       # service_id -> wsrep status of the last good cycle (only wsrep_on=ON)
        self.hb_errors: dict[int, str] = {}

    def drop_history(self, host_ids=(), service_ids=()) -> None:
        """Forget the previous samples of unregistered servers / database services. SQLite hands a freed id to the next
        row, whose first interval must not be computed against the old object's counters or observations."""
        for hid in host_ids:
            for table in (self._prev_sql, self._prev_cpu, self._ssh_fail, self._sql_fail):
                table.pop(hid, None)
        for sid in service_ids:
            for table in (self._hb, self._db_obs, self._wsrep, self.hb_errors):
                table.pop(sid, None)

    # ---- storage -------------------------------------------------------
    def _observe(self, host_id: int, name: str, value, source: str, error: str | None = None, ts: float | None = None):
        self.db.execute("INSERT INTO observations(host_id, name, value_json, source, ts, error) VALUES (?,?,?,?,?,?) "
                        "ON CONFLICT(host_id, name) DO UPDATE SET value_json=excluded.value_json, source=excluded.source, "
                        "ts=excluded.ts, error=excluded.error",
                        (host_id, name, None if value is None else jdumps(value), source, ts or time.time(), error))

    def _metric(self, host_id: int, name: str, value, ts: float):
        if value is not None:
            self.db.execute("INSERT INTO metrics(host_id, ts, name, value) VALUES (?,?,?,?)", (host_id, ts, name, float(value)))

    # ---- loops ---------------------------------------------------------
    def start(self):
        self._tasks = [asyncio.create_task(self._loop(self.collect_os_all, self.os_interval, "os")),
                       asyncio.create_task(self._loop(self.collect_sql_all, self.sql_interval, "sql")),
                       asyncio.create_task(self._loop(self.prune, 600, "prune")),
                       asyncio.create_task(self._loop(self.write_heartbeats, HB_INTERVAL, "heartbeat")),
                       asyncio.create_task(self._loop(self.collect_proxies, PROXY_INTERVAL, "proxy"))]

    async def collect_proxies(self):
        from .proxysql.observe import collect
        await collect(self)

    async def stop(self):
        for t in self._tasks:
            t.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)

    async def _loop(self, fn, interval, name):
        await asyncio.sleep(2)
        while True:
            t0 = time.monotonic()
            try:
                await fn()
            except Exception:
                log.exception("collector %s cycle failed", name)
            self.last_cycle[name] = time.time()
            self.last_cycle[name + "_duration"] = time.monotonic() - t0
            await asyncio.sleep(max(1.0, interval - (time.monotonic() - t0)))

    async def prune(self):
        self.db.execute("DELETE FROM metrics WHERE ts < ?", (time.time() - self.retention,))

    def _os_targets(self):
        return self.db.all("SELECT * FROM hosts WHERE hostkey_public IS NOT NULL AND credential_id IS NOT NULL "
                           "AND state NOT IN ('registered','checking','blocked')")

    async def collect_os_all(self):
        await asyncio.gather(*(self.collect_os(h) for h in self._os_targets()), return_exceptions=True)

    async def collect_sql_all(self):
        svcs = self.db.all("SELECT s.*, h.address, h.state AS host_state FROM services s JOIN hosts h ON h.id=s.host_id "
                           "WHERE s.kind='mariadb' AND s.monitor_secret_ref IS NOT NULL")
        svcs = [s for s in svcs if (jloads(s["desired_json"], {}) or {}).get("status") not in ("deploying", "converting")]
        await asyncio.gather(*(self.collect_sql(s) for s in svcs), return_exceptions=True)
        try:
            self.replication_pass()
        except Exception:
            log.exception("replication pass failed")
        try:
            await self.keep_isolated_closed()
        except Exception:
            log.exception("keeping isolated servers closed failed")
        try:
            self.galera_pass()
        except Exception:
            log.exception("galera pass failed")

    async def keep_isolated_closed(self):
        """A server that a role change isolated came back accepting writes while the recorded primary does so too: close it (read_only=ON). This does not
        prevent the two writers, it ends them with the first reading instead of when somebody looks. Everything else is reported, not touched: a server
        that a person opened, a candidate whose promotion is in doubt (whose data counts is the operator's question, and closing it would be an answer),
        and an isolated one while the primary takes no writes (it may be the only one that works)."""
        from .mariadb.replication import _PENDING_SQL
        for c in self.db.all("SELECT id, desired_json FROM clusters WHERE topology='replication' AND mode='managed'"):
            pid = (jloads(c["desired_json"], {}) or {}).get("primary_service_id")
            svcs = self.db.all("SELECT s.*, h.address, h.name AS host_name FROM services s JOIN hosts h ON h.id=s.host_id WHERE s.cluster_id=?", (c["id"],))
            seen = {s["id"]: o.get("read_only") for s in svcs if (o := jloads(s["observed_json"], {}) or {}).get("sql_ok")}
            for s in svcs:
                if seen.get(pid) != "OFF" or seen.get(s["id"]) != "OFF" or s["id"] == pid or not s["admin_secret_ref"] \
                        or (jloads(s["desired_json"], {}) or {}).get("role") != "fenced":
                    continue
                try:
                    pw = self.secrets.get(s["admin_secret_ref"])
                    if (await query(s["address"], s["port"], "dboc_admin", pw, _PENDING_SQL, timeout=5)).rows:
                        log.warning("isolated server %s: read_only=ON still waits there behind a lock", s["host_name"])
                        continue
                    await query(s["address"], s["port"], "dboc_admin", pw, "SET GLOBAL read_only=ON", timeout=5)
                except SQLError as e:           # the alert of the replication pass stands
                    log.warning("isolated server %s accepts writes and could not be closed: %s", s["host_name"], e)
                    continue
                self.db.insert("INSERT INTO events(ts, source, severity, scope, title, detail) VALUES (?,?,?,?,?,?)",
                               (time.time(), "collector", "bad", f"cluster:{c['id']}", f"격리한 {s['host_name']}의 쓰기를 닫음",
                                f"격리한 {s['host_name']}가 쓰기 가능한 상태로 돌아와 Primary와 함께 쓰기를 받고 있어 read_only=ON으로 닫았습니다. 닫기 전에 {s['host_name']}가 받은 쓰기는 그 서버에만 있습니다. "
                                f"다음 행동: {s['host_name']}에 직접 접속하는 앱이 있는지 확인하고 '재합류'를 실행하세요. 갈라진 쓰기가 있으면 거절하고 알려 줍니다."))

    # ---- heartbeat (primary write) -------------------------------------
    def _primaries(self) -> list[dict]:
        out = []
        for c in self.db.all("SELECT id, desired_json FROM clusters WHERE topology='replication' AND mode='managed'"):
            pid = (jloads(c["desired_json"], {}) or {}).get("primary_service_id")
            s = pid and self.db.one("SELECT s.*, h.address, h.state AS host_state FROM services s JOIN hosts h ON h.id=s.host_id WHERE s.id=?", (pid,))
            if s and s["admin_secret_ref"] and s["host_state"] not in ("fenced", "maintenance"):
                out.append(s)
        return out

    async def write_heartbeats(self):
        async def one(s):
            try:
                await query(s["address"], s["port"], "dboc_admin", self.secrets.get(s["admin_secret_ref"]), HB_SQL, timeout=3, until=time.monotonic() + HB_S)
                self.hb_errors.pop(s["id"], None)
            except Exception as e:  # recorded, shown in the replication view; never retried aggressively
                self.hb_errors[s["id"]] = f"{time.strftime('%H:%M:%S')} {e}"
        await asyncio.gather(*(one(s) for s in self._primaries()), return_exceptions=True)

    # ---- OS ------------------------------------------------------------
    async def collect_os(self, host: dict):
        hid = host["id"]
        now = time.time()
        try:
            async with self.ssh_slots, await self.ssh.connect(host) as c:
                t0 = time.time()
                r = await c.run("bash -s", input=OS_SCRIPT, timeout=20)
                rtt = time.time() - t0
        except SSHError as e:
            n = self._ssh_fail[hid] = self._ssh_fail.get(hid, 0) + 1
            self._observe(hid, "ssh", None, "ssh", f"{e.kind}: {e}")
            if e.kind == "hostkey_mismatch":
                set_host_state(self.db, hid, "fenced", f"호스트 키 불일치 — 연결 차단 ({e})")
            elif n >= 3 and host["state"] not in ("configuring", "fenced"):
                set_host_state(self.db, hid, "unreachable", f"SSH 연속 {n}회 실패: {e}")
            return
        self._ssh_fail[hid] = 0
        kv = dict(l.split("=", 1) for l in r.stdout.splitlines() if "=" in l)
        self._observe(hid, "ssh", {"ok": True, "rtt_ms": round(rtt * 1000, 1)}, "ssh")
        la = (kv.get("loadavg") or "").split()
        load1 = _num(la[0]) if la else None
        mem_total, mem_avail = _num(kv.get("memtotal_kb")), _num(kv.get("memavailable_kb"))
        mem_pct = round(100 * (1 - mem_avail / mem_total), 1) if mem_total and mem_avail is not None else None
        swap_total, swap_free = _num(kv.get("swaptotal_kb")), _num(kv.get("swapfree_kb"))
        swap_used = (swap_total - swap_free) if swap_total is not None and swap_free is not None else None
        root_pct = _pct(kv.get("root_fs_used_kb"), kv.get("root_fs_total_kb"))
        data_pct = _pct(kv.get("data_fs_used_kb"), kv.get("data_fs_total_kb"))
        cpu_pct = None
        ticks = [int(x) for x in (kv.get("cpu_ticks") or "").split() if x.isdigit()]
        if ticks:
            prev = self._prev_cpu.get(hid)
            self._prev_cpu[hid] = ticks
            if prev and len(prev) == len(ticks):
                d = [a - b for a, b in zip(ticks, prev)]
                total = sum(d)
                idle = d[3] + d[4]
                cpu_pct = round(100 * (total - idle) / total, 1) if total > 0 else None
        skew = None
        if kv.get("epoch"):
            skew = round(float(kv["epoch"]) - (t0 + rtt / 2), 3)
        os_obs = {"load": la, "cpus": _num(kv.get("cpus")), "cpu_pct": cpu_pct, "mem_total_kb": mem_total,
                  "mem_avail_kb": mem_avail, "mem_used_pct": mem_pct, "swap_used_kb": swap_used,
                  "root_fs_used_pct": root_pct, "data_fs_used_pct": data_pct, "uptime_s": _num(kv.get("uptime_s")),
                  "clock_skew_s": skew}
        self._observe(hid, "os", os_obs, "ssh:/proc,df")
        sd = {k[len("systemd_"):]: v for k, v in kv.items() if k.startswith("systemd_")}
        self._observe(hid, "systemd_mariadb", sd or None, "ssh:systemctl", None if sd else "unit 없음")
        signins.seen(self.db, hid, kv)
        for name, v in (("load1", load1), ("cpu_pct", cpu_pct), ("mem_used_pct", mem_pct), ("root_fs_used_pct", root_pct),
                        ("data_fs_used_pct", data_pct)):
            self._metric(hid, name, v, now)
        if host["state"] == "unreachable":
            has_svc = self.db.one("SELECT 1 AS x FROM services WHERE host_id=?", (hid,))
            set_host_state(self.db, hid, "operational" if has_svc else "ready", "SSH 재연결")

    # ---- SQL -----------------------------------------------------------
    async def collect_sql(self, svc: dict):
        now, until = time.time(), time.monotonic() + LOOK_S
        try:
            pw = self.secrets.get(svc["monitor_secret_ref"])

            def wsrep(got):             # Galera judgment only with wsrep_on=ON
                return "SHOW GLOBAL STATUS LIKE 'wsrep%'" if not isinstance(got[0], SQLError) and str(_kv(got[0]).get("wsrep_on")).upper() in ("ON", "1") else None
            v, st, rr, ws, hb = await looks(svc["address"], svc["port"], svc["monitor_user"], pw,
                                            [adapter.variables_sql(), adapter.status_sql(), "SHOW ALL REPLICAS STATUS", wsrep, HB_READ], timeout=4, until=until)
            for basic in (v, st):
                if isinstance(basic, SQLError):
                    raise basic
            v, st = _kv(v), _kv(st)
            channels, ch_err = (None, str(rr)) if isinstance(rr, SQLError) else ([dict(zip(rr.columns, row)) for row in rr.rows], None)
            ws, ws_err = (None, str(ws)) if isinstance(ws, SQLError) else (ws and _kv(ws), None)
            self._wsrep[svc["id"]] = {"status": ws, "error": ws_err, "ts": time.time()}
            if isinstance(hb, SQLError):
                self._hb[svc["id"]] = {"rows": {}, "now": None, "read_at": time.time(), "error": str(hb)}
            else:
                self._hb[svc["id"]] = {"rows": {int(r[0]): {"ts": _epoch(r[1]), "seq": int(r[2])} for r in hb.rows},
                                       "now": _epoch(hb.rows[0][3]) if hb.rows else None, "read_at": time.time(), "error": None}
        except Exception as e:
            # a failed cycle invalidates every cached reading of this node (never show the last value as current)
            self._hb.pop(svc["id"], None)
            self._db_obs.pop(svc["id"], None)
            self._wsrep.pop(svc["id"], None)
            with self.db.transaction():
                self._store_sql_failure(svc, e, now)
            return
        with self.db.transaction():             # one commit: with many servers the commits were a large part of the round
            self._store_sql(svc, v, st, channels, ch_err, now)

    def _store_sql_failure(self, svc: dict, e: Exception, now: float):
        hid = svc["host_id"]
        n = self._sql_fail[hid] = self._sql_fail.get(hid, 0) + 1
        self._observe(hid, "sql", None, f"sql:{svc['monitor_user']}", str(e))
        self.db.execute("UPDATE services SET observed_json=json_set(COALESCE(observed_json,'{}'), '$.sql_ok', json('false'), "
                        "'$.sql_error', ?), observed_at=? WHERE id=?", (str(e), now, svc["id"]))
        if n >= 3 and svc["host_state"] not in ("maintenance", "configuring", "unreachable", "fenced"):
            sd = self.db.one("SELECT value_json FROM observations WHERE host_id=? AND name='systemd_mariadb'", (hid,))
            active = (jloads(sd["value_json"]) or {}).get("ActiveState") if sd and sd["value_json"] else None
            set_host_state(self.db, hid, "failed" if active not in ("active", None) else "warning",
                           f"SQL 연속 {n}회 실패 (systemd={active or '미측정'}): {e}")

    def _store_sql(self, svc: dict, v: dict, st: dict, channels: list | None, ch_err: str | None, now: float):
        hid = svc["host_id"]
        self._sql_fail[hid] = 0
        self._observe(hid, "sql", {"ok": True}, f"sql:{svc['monitor_user']}")
        stn = {k: _num(x) for k, x in st.items()}
        prev = self._prev_sql.get(hid)
        self._prev_sql[hid] = (now, stn)
        qps = None
        if prev and stn.get("uptime") is not None and prev[1].get("uptime") is not None and stn["uptime"] >= prev[1]["uptime"]:
            dt = now - prev[0]
            # A restart inside the interval resets Questions while Uptime can still grow (seen on DB-01):
            # require the server to have been up for the whole interval and the counter not to go back.
            if dt > 0 and stn["uptime"] >= dt and stn.get("questions") is not None and prev[1].get("questions") is not None \
                    and stn["questions"] >= prev[1]["questions"]:
                qps = round((stn["questions"] - prev[1]["questions"]) / dt, 2)
        hit = bp_hit_ratio(prev[1] if prev else None, stn)
        maxc = _num(v.get("max_connections"))
        conn_pct = round(100 * stn["threads_connected"] / maxc, 1) if maxc and stn.get("threads_connected") is not None else None
        db_obs = {"version": v.get("version"), "uptime_s": stn.get("uptime"), "threads_connected": stn.get("threads_connected"),
                  "threads_running": stn.get("threads_running"), "max_connections": maxc, "connections_pct": conn_pct,
                  "qps": qps, "aborted_connects": stn.get("aborted_connects"), "slow_queries": stn.get("slow_queries"),
                  "bp_hit_pct": hit, "row_lock_waits": stn.get("innodb_row_lock_waits"), "deadlocks": stn.get("innodb_deadlocks"),
                  "read_only": v.get("read_only"), "server_id": v.get("server_id"), "log_bin": v.get("log_bin"),
                  "gtid_binlog_pos": v.get("gtid_binlog_pos"), "gtid_current_pos": v.get("gtid_current_pos"),
                  "gtid_domain_id": v.get("gtid_domain_id"), "binlog_format": v.get("binlog_format"),
                  "bind_address": v.get("bind_address"), "datadir": v.get("datadir"), "report_host": v.get("report_host"),
                  "wsrep_on": v.get("wsrep_on"), "hostname": v.get("hostname"), "gtid_slave_pos": v.get("gtid_slave_pos"),
                  "gtid_binlog_state": v.get("gtid_binlog_state"), "log_slave_updates": v.get("log_slave_updates")}
        self._db_obs[svc["id"]] = db_obs
        self._observe(hid, "mariadb", db_obs, f"sql:{svc['monitor_user']}@{svc['address']}:{svc['port']}")
        self._observe(hid, "replication", channels, "sql:SHOW ALL REPLICAS STATUS", ch_err)
        for name, val in (("qps", qps), ("threads_connected", stn.get("threads_connected")),
                          ("threads_running", stn.get("threads_running")), ("bp_hit_pct", hit)):
            self._metric(hid, name, val, now)
        from .topology import compute_role
        observed = {"sql_ok": True, "version": v.get("version"), "server_id": v.get("server_id"),
                    "read_only": v.get("read_only"), "replica_channels": channels or [], "wsrep_on": v.get("wsrep_on"),
                    "gtid_binlog_pos": v.get("gtid_binlog_pos")}
        topo = self.db.one("SELECT topology FROM clusters WHERE id=?", (svc["cluster_id"],)) if svc["cluster_id"] else None
        observed["role"] = compute_role(observed, topo["topology"] if topo else None)
        self.db.execute("UPDATE services SET observed_json=json_patch(COALESCE(observed_json,'{}'), ?), observed_at=?, version=? "
                        "WHERE id=?", (jdumps({**observed, "sql_error": None}), now, v.get("version"), svc["id"]))
        if svc["host_state"] in ("warning", "failed") :
            set_host_state(self.db, hid, "operational", "SQL 수집 정상 복귀")


def _kv(r) -> dict:
    return {str(row[0]).lower(): row[1] for row in r.rows}


def _epoch(v) -> float | None:
    """DATETIME read as naive UTC (written/read with UTC_TIMESTAMP) -> epoch seconds."""
    import datetime as _dt
    if v is None:
        return None
    if isinstance(v, str):
        v = _dt.datetime.fromisoformat(v)
    return v.replace(tzinfo=_dt.timezone.utc).timestamp()


def replica_lag(primary_sid: int, prim_hb: dict | None, rep_hb: dict | None) -> dict:
    """Heartbeat lag = primary's latest heartbeat ts − the newest one the replica has applied (both written by
    the primary's clock, so node clock skew cancels). Resolution is the heartbeat interval."""
    out = {"hb_lag_s": None, "hb_seq_behind": None, "hb_age_s": None, "hb_error": None}
    if not rep_hb or rep_hb.get("error"):
        out["hb_error"] = (rep_hb or {}).get("error") or "미측정"
        return out
    r = rep_hb["rows"].get(primary_sid)
    p = (prim_hb or {}).get("rows", {}).get(primary_sid)
    if r and rep_hb.get("now") is not None:
        out["hb_age_s"] = round(rep_hb["now"] - r["ts"], 3)   # includes the replica-vs-primary clock skew
    if r and p:
        out["hb_lag_s"] = round(max(0.0, p["ts"] - r["ts"]), 3)
        out["hb_seq_behind"] = max(0, p["seq"] - r["seq"])
    elif not r:
        out["hb_error"] = "이 Replica에 현재 Primary의 하트비트 행이 아직 없음"
    return out


def bp_hit_ratio(prev: dict | None, cur: dict) -> float | None:
    """Buffer pool hit ratio over the last interval. Since-startup counters are not usable: on
    MariaDB 11.8 Innodb_buffer_pool_reads (pages loaded at startup) can exceed read_requests
    (observed 185 vs 93 on DB-01), which gave a negative ratio. No requests in the interval,
    a counter reset, or reads > requests → None ('미측정'), never a made-up number."""
    if not prev:
        return None
    k1, k2 = "innodb_buffer_pool_read_requests", "innodb_buffer_pool_reads"
    if None in (prev.get(k1), prev.get(k2), cur.get(k1), cur.get(k2)):
        return None
    d_req, d_reads = cur[k1] - prev[k1], cur[k2] - prev[k2]
    if d_req <= 0 or d_reads < 0 or d_reads > d_req:
        return None
    return round(100 * (1 - d_reads / d_req), 2)


def _pct(used, total):
    u, t = _num(used), _num(total)
    return round(100 * u / t, 1) if u is not None and t else None


def prune_lag_observations(db) -> list[int]:
    """Delete replication_lag observations of hosts that are not a replica of a replication cluster right now."""
    keep = set()
    for c in db.all("SELECT * FROM clusters WHERE topology='replication'"):
        pid = (jloads(c["desired_json"], {}) or {}).get("primary_service_id")
        keep |= {r["host_id"] for r in db.all("SELECT host_id FROM services WHERE cluster_id=? AND id<>?", (c["id"], pid or -1))}
    gone = [r["host_id"] for r in db.all("SELECT host_id FROM observations WHERE name='replication_lag'") if r["host_id"] not in keep]
    for h in gone:
        db.execute("DELETE FROM observations WHERE host_id=? AND name='replication_lag'", (h,))
    return gone


def _writers(self, c: dict, svcs: list[dict]) -> list[dict]:
    """Managed replication clusters: exactly the model's primary must accept writes. Returns alerts; first completes the record of a
    role change that ended early, once the servers show that its promotion happened. Silent while such a job runs."""
    from .mariadb.replication import ROLE_JOBS, adopt_promotion, open_action, promotion_action, settle_promotion
    if c["mode"] != "managed" or self.db.one(f"SELECT 1 FROM jobs WHERE cluster_id=? AND status IN ('running','verifying') AND type IN {ROLE_JOBS}", (c["id"],)):
        return []
    obs = {s["id"]: jloads(s["observed_json"], {}) or {} for s in svcs}
    at = {s["id"]: s["observed_at"] or 0 for s in svcs}

    def ro(sid):                    # "ON" | "OFF" | None (no current reading)
        return obs[sid].get("read_only") if sid in obs and obs[sid].get("sql_ok") else None
    settle_promotion(self.db, c["id"])
    job = adopt_promotion(self.db, c["id"],
                          lambda sid, t: ro(sid) == "OFF" and not obs[sid].get("replica_channels") and at[sid] > t,
                          lambda sid, t, failover: at.get(sid, 0) > t and (ro(sid) == "ON" or (failover and ro(sid) is None)))
    if job:
        c["desired_json"] = self.db.one("SELECT desired_json FROM clusters WHERE id=?", (c["id"],))["desired_json"]
        for s in svcs:
            s["desired_json"] = self.db.one("SELECT desired_json FROM services WHERE id=?", (s["id"],))["desired_json"]
    names = {s["id"]: s["host_name"] for s in svcs}
    pid = (jloads(c["desired_json"], {}) or {}).get("primary_service_id")
    writable = [sid for sid in names if ro(sid) == "OFF"]
    out = []
    for sid in writable:
        if sid != pid:
            two = pid in writable
            out.append({"level": "bad", "host": names[sid], "what": "쓰기 가능한 노드가 둘 이상" if two else "Primary가 아닌 노드가 쓰기 가능",
                        "why": f"DBOC 기록의 Primary는 {names.get(pid)}입니다. " + ("두 노드가 각각 쓰기를 받으면 데이터가 갈라집니다." if two else ""),
                        "action": f"애플리케이션이 {names[sid]}에 쓰지 않는지 확인하고 '재합류' 계획으로 갈라진 쓰기가 있는지 확인하세요."})
    if ro(pid) == "ON":
        todo = open_action(self.db, c["id"]) or (
            f"{names[pid]}의 MariaDB를 DBOC에서 다시 시작하세요. 그래도 읽기 전용이면 그 서버의 {adapter.DBOC_CNF}에 read_only = ON 줄이 있는지 확인하세요.")
        # a fenced server that came back writable: opening the primary next to it would make two
        shut = ", ".join(names[s["id"]] for s in svcs if s["id"] in writable and (jloads(s["desired_json"], {}) or {}).get("role") == "fenced")
        if shut or not writable:
            out.append({"level": "bad", "host": names[pid], "what": "Primary가 읽기 전용" if shut else "쓰기 가능한 노드 없음", "why": "Primary가 읽기 전용(read_only=ON)입니다.",
                        "action": f"먼저 격리된 {shut}의 MariaDB를 DBOC에서 중지하세요. 그다음 — {todo} 마지막으로 {shut}에 '재합류'를 실행하세요." if shut else todo})
    left = promotion_action(self.db, c["id"])
    if left and not any(left["action"] in a["action"] for a in out):
        cand = names[left["candidate"]]
        out.append({"level": "warn", "host": cand, "what": "끝나지 않은 역할 전환", "why": f"{cand}에 승격 명령을 보냈지만 Primary로 기록되지 않았습니다.", "action": left["action"]})
    return out


def _repl_pass(self):
    """Per replication cluster: lag signals per replica (separate values, never merged), alerts, metrics."""
    now = time.time()
    # replication_lag belongs to replicas only: a node that is now a Primary (after a switchover/failover) or is no longer
    # in a replication cluster (Galera, removed) would otherwise keep its last replica reading forever and be reported
    # as a stale observation. Replicas keep theirs even when collection fails, so a real gap still shows as stale.
    from .mariadb.replication import open_action, promotion_action
    prune_lag_observations(self.db)
    for c in self.db.all("SELECT * FROM clusters WHERE topology='replication'"):
        svcs = self.db.all("SELECT s.*, h.name AS host_name, h.address, h.state AS host_state FROM services s "
                           "JOIN hosts h ON h.id=s.host_id WHERE s.cluster_id=?", (c["id"],))
        writer_alerts = _writers(self, c, svcs)
        pid = (jloads(c["desired_json"], {}) or {}).get("primary_service_id")
        prim = next((s for s in svcs if s["id"] == pid), None)
        if not prim:
            continue
        p_obs = self._db_obs.get(prim["id"]) if (jloads(prim["observed_json"], {}) or {}).get("sql_ok") else None
        # server_id can be unknown (an imported Primary reporting 0/none): heartbeat rows are keyed by it, so lag stays
        # unmeasured instead of one cluster stopping the pass for every cluster.
        p_sid = int(prim["server_id"]) if prim["server_id"] is not None else None
        reps, alerts = {}, writer_alerts
        for s in svcs:
            if s["id"] == pid:
                continue
            role = (jloads(s["desired_json"], {}) or {}).get("role")
            o = jloads(s["observed_json"], {}) or {}
            ob = self._db_obs.get(s["id"]) if o.get("sql_ok") else None
            ch = (o.get("replica_channels") or [None])[0] if o.get("sql_ok") else None
            item = {"host": s["host_name"], "host_id": s["host_id"], "service_id": s["id"], "role": role,
                    "sql_ok": bool(o.get("sql_ok")), "sql_error": o.get("sql_error"), "observed_at": s["observed_at"]}
            if ch:
                item.update(io=ch.get("Slave_IO_Running"), sql=ch.get("Slave_SQL_Running"), source=ch.get("Master_Host"),
                            sbm=_num(ch.get("Seconds_Behind_Master")), io_errno=int(ch.get("Last_IO_Errno") or 0),
                            io_error=ch.get("Last_IO_Error"), sql_errno=int(ch.get("Last_SQL_Errno") or 0),
                            sql_error_text=ch.get("Last_SQL_Error"), gtid_io_pos=ch.get("Gtid_IO_Pos"),
                            ssl=ch.get("Master_SSL_Allowed"), ssl_verify=ch.get("Master_SSL_Verify_Server_Cert"),
                            master_last_event_time=ch.get("Master_last_event_time"),
                            slave_last_event_time=ch.get("Slave_last_event_time"),
                            master_slave_time_diff=_num(ch.get("Master_Slave_time_diff")))
            if ob:
                item.update(gtid_slave_pos=ob.get("gtid_slave_pos"), read_only=ob.get("read_only"))
                item["gtid_behind"] = adapter.gtid_behind(p_obs.get("gtid_binlog_pos"), ob.get("gtid_slave_pos")) if p_obs else None
                item["errant"] = adapter.errant_gtids(ob.get("gtid_binlog_state"), int(s["server_id"]),
                                                      p_obs.get("gtid_binlog_state")) if p_obs and s["server_id"] is not None else None
            if item["sql_ok"] and ob:
                item.update(replica_lag(p_sid, self._hb.get(pid), self._hb.get(s["id"])))
            else:
                item.update(hb_lag_s=None, hb_seq_behind=None, hb_age_s=None, hb_error="미측정 (SQL 수집 실패)")
            reps[s["host_name"]] = item
            if role == "fenced":
                left = promotion_action(self.db, c["id"])           # about two other servers: nothing for this one
                own = not left or s["id"] in (left["old"], left["candidate"])
                alerts.append({"level": "warn", "host": s["host_name"], "what": "격리된 구 Primary",
                               "why": "Failover나 끝나지 않은 Switchover 뒤에는 자동 재합류하지 않습니다."
                                      + (f" 이 서버에만 있는 쓰기: {', '.join(item['errant'])}" if item.get("errant") else ""), "action": (own and open_action(self.db, c["id"], "('switchover','failover')")) or "노드 복구 후 '재합류' 작업"})
                continue
            if not item["sql_ok"]:
                alerts.append({"level": "bad", "host": s["host_name"], "what": "Replica SQL 수집 실패", "why": item.get("sql_error"),
                               "action": "서버 상세에서 서비스 상태 확인"})
            elif not ch:
                alerts.append({"level": "bad", "host": s["host_name"], "what": "복제 채널 없음", "why": "Replica로 설계됐지만 복제가 구성되어 있지 않음",
                               "action": "작업 이력 확인"})
            else:
                if item["sql"] != "Yes":
                    alerts.append({"level": "bad", "host": s["host_name"], "what": "SQL 스레드 정지",
                                   "why": f"{item['sql_errno']}: {item['sql_error_text'] or '-'}", "action": "오류 원인 확인. 건너뛰기는 불일치를 인정하는 조치"})
                if item["io"] != "Yes":
                    alerts.append({"level": "bad" if item["io"] == "No" else "warn", "host": s["host_name"],
                                   "what": f"IO 스레드 {item['io']}", "why": f"{item['io_errno']}: {item['io_error'] or '-'}",
                                   "action": "Primary 상태·네트워크·dboc_repl 계정 확인"})
                if c["mode"] == "managed" and (open_ := signins.alert(self.db, s["host_id"], s["host_name"])):
                    alerts.append(open_)
                if c["mode"] == "managed" and item["source"] != prim["address"]:
                    alerts.append({"level": "bad", "host": s["host_name"], "what": "Primary가 아닌 서버에서 복제 중", "why": f"현재 원본 {item['source']}, Primary {prim['address']}",
                                   "action": f"{s['host_name']}에 '재합류'를 실행하세요"})
                lag = max([x for x in (item.get("hb_lag_s"), item.get("sbm")) if x is not None], default=None)
                if lag is not None and lag > LAG_ALERT_S:
                    alerts.append({"level": "warn", "host": s["host_name"], "what": f"복제 지연 {lag:.0f}초",
                                   "why": f"하트비트 {item.get('hb_lag_s')}s, SBM {item.get('sbm')}, GTID {item.get('gtid_behind')}건",
                                   "action": "Replica 부하·I/O 확인"})
                if item.get("errant"):
                    alerts.append({"level": "bad", "host": s["host_name"], "what": "errant GTID", "why": ", ".join(item["errant"]),
                                   "action": "이 노드를 승격하지 마세요. 원인 확인 후 재시딩 검토"})
            for name, val in (("repl_hb_lag", item.get("hb_lag_s")), ("repl_sbm", item.get("sbm")), ("repl_gtid_behind", item.get("gtid_behind"))):
                self._metric(s["host_id"], name, val, now)
            self._observe(s["host_id"], "replication_lag", item, "sql:SHOW ALL REPLICAS STATUS + dboc_meta.heartbeat")
        prim_ok = bool((jloads(prim["observed_json"], {}) or {}).get("sql_ok"))
        active = [r for r in reps.values() if r.get("role") == "replica"]
        if not prim_ok:
            others = {s["address"] for s in svcs if s["id"] != pid}
            active = [r for r in active if r.get("source") not in others]       # one that follows another replica says nothing about the primary
            down_view = [r for r in active if r.get("sql_ok") and r.get("io") not in ("Yes", None)]
            linked = any(r.get("io") == "Yes" for r in active)
            alerts.insert(0, {"level": "bad", "host": prim["host_name"], "what": "Primary SQL 수집 실패",
                              "why": ("Replica는 아직 Primary와 연결됨 — Controller 쪽 경로 문제일 수 있음" if linked
                                      else "Replica IO 스레드도 모두 끊김 — Primary 장애 가능성 높음" if active and len(down_view) == len(active)
                                      else "Primary와 연결된 것으로 확인된 Replica가 없음 — Primary 장애인지 Controller 쪽 문제인지 알 수 없음"),
                              "action": "Controller↔Primary 네트워크 확인 (Failover 금지)" if linked
                                        else "클러스터 화면에서 장애 근거 확인 후 Failover 계획 검토"})
        if self.hb_errors.get(pid):
            alerts.append({"level": "warn", "host": prim["host_name"], "what": "하트비트 기록 실패", "why": self.hb_errors[pid],
                           "action": "Primary 상태 확인"})
        obs = {"ts": now, "primary": {"host": prim["host_name"], "service_id": pid, "sql_ok": prim_ok,
                                      "gtid_binlog_pos": (p_obs or {}).get("gtid_binlog_pos"), "read_only": (p_obs or {}).get("read_only"),
                                      "heartbeat": (self._hb.get(pid) or {}).get("rows", {}).get(p_sid),
                                      "heartbeat_error": self.hb_errors.get(pid)},
               "replicas": reps, "alerts": alerts, "heartbeat_interval_s": HB_INTERVAL}
        self.db.execute("UPDATE clusters SET observed_json=? WHERE id=?", (jdumps({"replication": obs}), c["id"]))


Collector.replication_pass = _repl_pass


GALERA_KEYS = ("wsrep_cluster_status", "wsrep_cluster_size", "wsrep_cluster_state_uuid", "wsrep_cluster_conf_id",
               "wsrep_local_state", "wsrep_local_state_comment", "wsrep_ready", "wsrep_connected", "wsrep_last_committed",
               "wsrep_flow_control_paused", "wsrep_local_cert_failures", "wsrep_local_bf_aborts", "wsrep_local_recv_queue",
               "wsrep_local_send_queue", "wsrep_incoming_addresses", "wsrep_desync_count", "wsrep_evs_state",
               "wsrep_provider_version", "wsrep_flow_control_sent", "wsrep_replicated", "wsrep_received")


def _galera_pass(self):
    """Per Galera cluster: member view (observed only, unmeasured stays unmeasured), quorum verdict, alerts and a
    state-change history (persisted in the cluster's observed_json, last 50)."""
    from .mariadb.galera import node_healthy, quorum
    now = time.time()
    for c in self.db.all("SELECT * FROM clusters WHERE topology='galera'"):
        svcs = self.db.all("SELECT s.*, h.name AS host_name, h.address, h.state AS host_state, h.id AS hid FROM services s "
                           "JOIN hosts h ON h.id=s.host_id WHERE s.cluster_id=? ORDER BY s.id", (c["id"],))
        prev = (jloads(c["observed_json"], {}) or {}).get("galera") or {}
        prev_nodes = prev.get("nodes") or {}
        events = list(prev.get("events") or [])
        nodes, alerts, view = {}, [], {}
        for s in svcs:
            o = jloads(s["observed_json"], {}) or {}
            d = jloads(s["desired_json"], {}) or {}
            sd_row = self.db.one("SELECT value_json, ts FROM observations WHERE host_id=? AND name='systemd_mariadb'", (s["hid"],))
            sd = jloads(sd_row["value_json"], {}) if sd_row and sd_row["value_json"] else None
            w = self._wsrep.get(s["id"]) if o.get("sql_ok") else None
            st = (w or {}).get("status")
            item = {"host": s["host_name"], "host_id": s["hid"], "service_id": s["id"], "sql_ok": bool(o.get("sql_ok")),
                    "sql_error": o.get("sql_error"), "wsrep_on": o.get("wsrep_on"), "status_error": (w or {}).get("error"),
                    "systemd": (sd or {}).get("ActiveState"), "systemd_sub": (sd or {}).get("SubState"),
                    "host_state": s["host_state"], "converting": d.get("status") == "converting", "observed_at": s["observed_at"]}
            if st:
                item.update({k[6:]: st.get(k) for k in GALERA_KEYS})
                item["healthy"] = node_healthy(st)
            else:
                item["healthy"] = None   # unmeasured — not "down"
            nodes[s["host_name"]] = item
            view[s["host_name"]] = {"status": st, "stopped": (not item["sql_ok"]) and item["systemd"] in ("inactive", "failed")}
            for k, val in (("galera_recv_queue", _num((st or {}).get("wsrep_local_recv_queue"))),
                           ("galera_fc_paused", _num((st or {}).get("wsrep_flow_control_paused")))):
                self._metric(s["hid"], k, val, now)
            # history: membership / state transitions as seen by DBOC (sampling interval applies)
            sig = [item.get("cluster_status") if st else ("미측정" if not item["sql_ok"] else "wsrep 상태 없음"),
                   item.get("local_state_comment"), item.get("cluster_size")]
            item["sig"] = sig
            prev_sig = (prev_nodes.get(s["host_name"]) or {}).get("sig")
            if prev_sig is not None and sig != prev_sig:
                events.append({"ts": now, "host": s["host_name"], "from": prev_sig, "to": sig, "systemd": item["systemd"]})
                bad = sig[0] != "Primary" or (sig[1] and sig[1] != "Synced")
                self.db.insert("INSERT INTO events(ts, source, severity, scope, title, detail) VALUES (?,?,?,?,?,?)",
                               (now, "galera", "warn" if bad else "good", f"cluster:{c['id']}", f"{s['host_name']} Galera 상태 변화",
                                f"{' / '.join(str(x) for x in prev_sig)} → {' / '.join(str(x) for x in sig)} (systemd {item['systemd']})"))
        qv = quorum(len(svcs), view)
        if qv["verdict"] == "split":
            alerts.append({"level": "bad", "what": "서로 다른 Primary Component 관측 (split-brain 의심)",
                           "why": f"Primary 구성원 {qv['primary_members']}의 클러스터 UUID/구성 ID가 다름", "action": "쓰기 중단, 네트워크·구성 확인"})
        elif qv["verdict"] == "all-stopped":
            alerts.append({"level": "bad", "what": "전 구성원 정지", "why": f"systemd inactive: {qv['stopped']}",
                           "action": "'Galera 복구(부트스트랩)' — 가장 앞선 노드만 부트스트랩"})
        elif qv["verdict"] in ("no-primary", "no-primary-partial"):
            alerts.append({"level": "bad", "what": "Primary Component 없음 (쿼럼 상실)",
                           "why": f"non-Primary {qv['non_primary']}, 미측정 {qv['unmeasured']}", "action": "'Galera 복구(부트스트랩)' 계획에서 근거 확인"})
        elif qv["verdict"] == "degraded":
            alerts.append({"level": "warn", "what": f"구성원 일부만 Primary ({qv['component_size']}/{qv['expected']})",
                           "why": f"Primary {qv['primary_members']}", "action": "빠진 노드의 서비스 상태 확인 후 시작(IST/SST로 합류)"})
        for n, it in nodes.items():
            if it["converting"]:
                continue
            if not it["sql_ok"]:
                alerts.append({"level": "bad" if it["systemd"] not in ("active",) else "warn", "host": n,
                               "what": "SQL 수집 실패" + (f" (systemd {it['systemd']})" if it["systemd"] else ""),
                               "why": it["sql_error"], "action": "서버 상세에서 서비스 상태 확인"})
            elif it.get("cluster_status") and it["cluster_status"] != "Primary":
                alerts.append({"level": "bad", "host": n, "what": f"non-Primary ({it['cluster_status']})",
                               "why": "이 노드는 쿼럼을 가진 구성에 속하지 않아 쿼리를 거부합니다", "action": "다른 노드 상태 확인"})
            elif it.get("local_state_comment") and it["local_state_comment"] != "Synced":
                alerts.append({"level": "warn", "host": n, "what": f"상태 {it['local_state_comment']}",
                               "why": "상태 전송(donor/joiner) 중이거나 desync", "action": "전송 완료 대기"})
            fc = _num(it.get("flow_control_paused"))
            if fc is not None and fc > 0.1:
                alerts.append({"level": "warn", "host": n, "what": f"흐름 제어 {fc:.2f}",
                               "why": "느린 노드 때문에 클러스터 쓰기가 멈춘 비율(마지막 FLUSH STATUS 이후)", "action": "수신 큐가 큰 노드 확인"})
        obs = {"ts": now, "nodes": nodes, "quorum": qv, "alerts": alerts, "events": events[-50:]}
        self.db.execute("UPDATE clusters SET observed_json=? WHERE id=?", (jdumps({"galera": obs}), c["id"]))


Collector.galera_pass = _galera_pass
