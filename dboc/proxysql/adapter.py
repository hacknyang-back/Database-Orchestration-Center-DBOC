"""ProxySQL adapter: repository, config file, hostgroup/rule policy and parsers. Pure functions only — the jobs
(dboc/proxysql/jobs.py) do the remote work, so everything here is unit-testable.

Facts checked on 2026-12-08 against the live repository and the 3.0.13 package:
- https://repo.proxysql.com/ProxySQL/proxysql-3.0.x/jammy/ is a flat repository (Suites: ./), InRelease signed by
  "ProxySQL Package Builder <builder@proxysql.com>", fingerprint 653F85BB38256DF8A96206C3E8CA2E8D8217C97E
  (shipped in dboc/assets/proxysql-3.0.x-keyring.gpg).
- The package's /etc/proxysql.cnf opens the admin interface on 0.0.0.0:6032 with admin:admin and monitor:monitor,
  and 3.0 also listens for PostgreSQL on 6132/6133. DBOC writes its own proxysql.cnf BEFORE installing
  (dpkg keeps it with --force-confold), so the admin interface starts on 127.0.0.1 only, PostgreSQL listeners on
  127.0.0.1, web UI/REST off. The cnf is only read when /var/lib/proxysql/proxysql.db does not exist yet.
- proxysql.service has Restart=no, but ProxySQL itself runs an angel (watchdog) process that restarts the worker
  if it dies — so a SIGKILL of the worker is not a service stop.
- The default `admin` user can only log in locally. Remote admin (Controller, ProxySQL Cluster peers) needs a
  second user listed in admin-admin_credentials.
- MariaDB Galera is monitored with INFORMATION_SCHEMA.GLOBAL_STATUS (the binary carries that query) and
  replication lag with SHOW SLAVE/REPLICA STATUS (Seconds_Behind_Master).
"""
from __future__ import annotations

import hashlib
import re
from pathlib import Path

ASSETS = Path(__file__).resolve().parent.parent / "assets"
SERIES = "3.0.x"
REPO_BASE = "https://repo.proxysql.com/ProxySQL/proxysql-3.0.x"
KEYRING_FILE = ASSETS / "proxysql-3.0.x-keyring.gpg"
SIGNING_KEY_FPR = "653F85BB38256DF8A96206C3E8CA2E8D8217C97E"
REMOTE_KEYRING = "/etc/apt/keyrings/proxysql-3.0.x.gpg"
REMOTE_SOURCES = "/etc/apt/sources.list.d/proxysql.sources"
CNF = "/etc/proxysql.cnf"
DATADIR = "/var/lib/proxysql"
SERVICE = "proxysql"
PACKAGE = "proxysql"
APP_PORT = 6033
ADMIN_PORT = 6032
MARKER = "/etc/dboc/proxysql.json"

# Hostgroups DBOC manages (one ProxySQL layer serves one database cluster).
HG = {"writer": 10, "reader": 20, "backup_writer": 30, "offline": 40}
HG_NAME = {10: "writer", 20: "reader", 30: "backup_writer", 40: "offline"}
RULE_RANGE = (100, 299)          # mysql_query_rules ids owned by DBOC; others are left alone
WRITER_HINT = "dboc:writer"      # /* dboc:writer */ in a statement pins it to the writer hostgroup

ADMIN_USER = "dboc"              # remote admin user for the Controller (secret: layer admin ref)
CLUSTER_USER = "dboc_cluster"    # ProxySQL Cluster peer user
MONITOR_USER = "dboc_pxmon"      # backend monitor account (created on every DB node)
PROBE_USER = "dboc_pxprobe"      # DBOC's own routing probe (dboc_meta.proxy_probe only)

DEFAULT_POLICY = {
    "read_split": True,          # SELECT (outside the writer-pinning rules) → reader hostgroup
    "reads_on_writer": True,     # the writer also serves reads (keeps reads alive when every replica is out)
    "max_lag_s": 10,             # replication: shun a reader whose Seconds_Behind_Master exceeds this (0 = off)
    "max_writers": 1,            # galera: nodes taking writes at once (1 avoids certification conflicts)
    "max_transactions_behind": 100,  # galera: recv queue length that takes a node out of reads
}


def keyring_bytes() -> bytes:
    return KEYRING_FILE.read_bytes()


def keyring_sha256() -> str:
    return hashlib.sha256(keyring_bytes()).hexdigest()


def render_sources(codename: str) -> str:
    return ("# Managed by HackNyang DBOC — ProxySQL official repository (flat)\n"
            "Types: deb\n"
            f"URIs: {REPO_BASE}/{codename}/\n"
            "Suites: ./\n"
            f"Signed-By: {REMOTE_KEYRING}\n")


def render_cnf(*, threads: int = 2) -> str:
    """Bootstrap config: no secrets. The default admin:admin can only log in from 127.0.0.1 and the admin
    interface itself only listens there until DBOC has replaced the credentials over a local session."""
    return f"""# Managed by HackNyang DBOC. Read by ProxySQL only when {DATADIR}/proxysql.db does not exist;
# afterwards the runtime configuration (admin interface, MEMORY -> RUNTIME -> DISK) is authoritative.
datadir="{DATADIR}"
errorlog="{DATADIR}/proxysql.log"

admin_variables=
{{
	admin_credentials="admin:admin"
	mysql_ifaces="127.0.0.1:{ADMIN_PORT}"
	pgsql_ifaces="127.0.0.1:6132"
	web_enabled=false
	restapi_enabled=false
}}

mysql_variables=
{{
	threads={int(threads)}
	max_connections=1024
	interfaces="0.0.0.0:{APP_PORT}"
	default_schema="information_schema"
	monitor_enabled=false
}}

pgsql_variables=
{{
	interfaces="127.0.0.1:6133"
}}
"""


def sq(value) -> str:
    """SQLite/ProxySQL admin string literal (values DBOC generated or validated only)."""
    return "'" + str(value).replace("'", "''") + "'"


def galera_writer_is_also_reader(policy: dict) -> int:
    # 1: writer and backup writers are readers; 2: only backup writers are readers
    return 1 if policy.get("reads_on_writer", True) else 2


def config_statements(*, topology: str, backends: list[dict], policy: dict) -> list[str]:
    """MEMORY configuration for one cluster. backends: [{service_id, address, port, primary(bool), weight, status(default ONLINE)}].
    Idempotent: DBOC-owned hostgroups/rules are replaced as a whole; anything else in ProxySQL is left alone."""
    p = {**DEFAULT_POLICY, **(policy or {})}
    hgs = ",".join(str(x) for x in HG.values())
    st = [f"DELETE FROM mysql_servers WHERE hostgroup_id IN ({hgs})",
          f"DELETE FROM mysql_replication_hostgroups WHERE writer_hostgroup={HG['writer']}",
          f"DELETE FROM mysql_galera_hostgroups WHERE writer_hostgroup={HG['writer']}"]
    lag = max(0, int(p["max_lag_s"] or 0))
    for b in backends:
        c = sq(f"dboc:service:{b['service_id']}")
        w = int(b.get("weight") or 1000)
        off = b.get("status") if b.get("status") in ("OFFLINE_HARD", "OFFLINE_SOFT") else None      # fenced / drained: stays out
        sc, sv = ("status, ", f"{sq(off)}, ") if off else ("", "")
        if topology == "replication":
            # the monitor moves servers by read_only within ~1.5 s; DBOC seeds the model's view so the first
            # requests already land right. Lag is only enforced in the reader hostgroup.
            if b.get("primary"):
                st.append(f"INSERT INTO mysql_servers(hostgroup_id, hostname, port, {sc}weight, max_replication_lag, comment) "
                          f"VALUES ({HG['writer']}, {sq(b['address'])}, {int(b['port'])}, {sv}{w}, 0, {c})")
            if b.get("primary") and not p["reads_on_writer"]:
                continue
            st.append(f"INSERT INTO mysql_servers(hostgroup_id, hostname, port, {sc}weight, max_replication_lag, comment) "
                      f"VALUES ({HG['reader']}, {sq(b['address'])}, {int(b['port'])}, {sv}{w}, {lag}, {c})")
        elif topology == "galera":
            # every Synced node has read_only=0: ProxySQL picks max_writers of them (weight DESC, hostname DESC)
            st.append(f"INSERT INTO mysql_servers(hostgroup_id, hostname, port, {sc}weight, comment) "
                      f"VALUES ({HG['writer']}, {sq(b['address'])}, {int(b['port'])}, {sv}{w}, {c})")
        else:
            st.append(f"INSERT INTO mysql_servers(hostgroup_id, hostname, port, {sc}weight, comment) "
                      f"VALUES ({HG['writer']}, {sq(b['address'])}, {int(b['port'])}, {sv}{w}, {c})")
    if topology == "replication":
        st.append(f"INSERT INTO mysql_replication_hostgroups(writer_hostgroup, reader_hostgroup, check_type, comment) "
                  f"VALUES ({HG['writer']}, {HG['reader']}, 'read_only', 'dboc')")
    elif topology == "galera":
        st.append("INSERT INTO mysql_galera_hostgroups(writer_hostgroup, backup_writer_hostgroup, reader_hostgroup, offline_hostgroup, "
                  "active, max_writers, writer_is_also_reader, max_transactions_behind, comment) "
                  f"VALUES ({HG['writer']}, {HG['backup_writer']}, {HG['reader']}, {HG['offline']}, 1, {int(p['max_writers'])}, "
                  f"{galera_writer_is_also_reader(p)}, {int(p['max_transactions_behind'])}, 'dboc')")
    st += rule_statements(p, topology)
    return st


def rule_statements(policy: dict, topology: str) -> list[str]:
    p = {**DEFAULT_POLICY, **(policy or {})}
    split = 1 if (p["read_split"] and topology in ("replication", "galera")) else 0
    w, r = HG["writer"], HG["reader"]
    rules = [
        # (id, column, regex, destination, active, comment)
        (100, "match_digest", r"^SELECT.*FOR UPDATE", w, 1, "잠금 읽기는 writer"),
        (101, "match_digest", r"^SELECT.*(LOCK IN SHARE MODE|FOR SHARE)", w, 1, "공유 잠금 읽기는 writer"),
        (102, "match_digest", r"^SELECT\s+(LAST_INSERT_ID|ROW_COUNT|FOUND_ROWS)\s*\(", w, 1, "직전 문장 결과 함수는 같은 연결(writer)"),
        (110, "match_pattern", r"/\*\s*" + re.escape(WRITER_HINT) + r"\s*\*/", w, 1, "Read-after-Write 힌트 /* dboc:writer */"),
        (200, "match_digest", r"^SELECT", r, split, "그 밖의 SELECT는 reader"),
    ]
    st = [f"DELETE FROM mysql_query_rules WHERE rule_id BETWEEN {RULE_RANGE[0]} AND {RULE_RANGE[1]}"]
    for rid, col, rx, dest, active, cm in rules:
        st.append(f"INSERT INTO mysql_query_rules(rule_id, active, {col}, destination_hostgroup, apply, comment) "
                  f"VALUES ({rid}, {active}, {sq(rx)}, {dest}, 1, {sq('dboc: ' + cm)})")
    # DBOC's probe asks every statement "which backend ran me" through @@report_host/@@hostname. ProxySQL pins a
    # session to its backend when a query reads a system variable that is not in keep_multiplexing_variables, which
    # would make the probe see one reader per session. multiplex=2 keeps multiplexing for that query only, only for
    # the probe user, and apply=0 lets the routing rules above decide the destination as for any application.
    st.append(f"INSERT INTO mysql_query_rules(rule_id, active, username, match_digest, multiplex, apply, comment) "
              f"VALUES (105, 1, {sq(PROBE_USER)}, {sq('@@(report_host|hostname)')}, 2, 0, "
              f"{sq('dboc: 프로브의 백엔드 식별(@@hostname)이 세션 고정을 일으키지 않게 (프로브 사용자 전용)')})")
    return st


def variable_statements(*, monitor_user: str, topology: str, policy: dict) -> list[tuple[str, str]]:
    """(variable_name, value) pairs; the monitor password is set separately (secret, parameterised)."""
    p = {**DEFAULT_POLICY, **(policy or {})}
    v = [("mysql-monitor_enabled", "true"),
         ("mysql-monitor_username", monitor_user),
         ("mysql-monitor_connect_interval", "10000"),
         ("mysql-monitor_ping_interval", "2000"),
         ("mysql-monitor_read_only_interval", "1500"),
         ("mysql-monitor_read_only_timeout", "800"),
         ("mysql-monitor_replication_lag_interval", "2000"),
         ("mysql-monitor_slave_lag_when_null", "60"),
         ("mysql-monitor_galera_healthcheck_interval", "2000"),
         ("mysql-monitor_galera_healthcheck_timeout", "800"),
         ("mysql-monitor_writer_is_also_reader", "true" if p["reads_on_writer"] else "false"),
         ("mysql-shun_on_failures", "3"),
         ("mysql-shun_recovery_time_sec", "5"),
         ("mysql-connect_timeout_server_max", "8000"),
         ("mysql-ping_interval_server_msec", "10000")]
    return v


def admin_credentials(local_pw: str, dboc_pw: str, cluster_pw: str) -> str:
    return f"admin:{local_pw};{ADMIN_USER}:{dboc_pw};{CLUSTER_USER}:{cluster_pw}"


_SAFE_PW = re.compile(r"^[A-Za-z0-9_\-.~^]{16,128}$")


def admin_password_ok(pw: str) -> bool:
    """admin-admin_credentials is a ';' and ':' separated list — generated passwords only, never user input."""
    return bool(_SAFE_PW.match(pw or ""))


_USER_RE = re.compile(r"^[a-z][a-z0-9_]{2,31}$")
_DB_RE = re.compile(r"^[A-Za-z0-9_]{1,64}$")


def app_user_ok(name: str) -> bool:
    return bool(_USER_RE.match(name or "")) and not name.startswith("dboc_") and name not in ("admin", ADMIN_USER, CLUSTER_USER, "monitor")


def app_db_ok(name: str) -> bool:
    return bool(_DB_RE.match(name or "")) and name.lower() not in ("mysql", "information_schema", "performance_schema", "sys", "dboc_meta")


PRIVS = {"rw": "SELECT, INSERT, UPDATE, DELETE", "ro": "SELECT"}


# ---- observation helpers -------------------------------------------------------------------------------

def runtime_view(servers: list[dict], pool: list[dict] | None = None) -> dict:
    """runtime_mysql_servers (+ stats_mysql_connection_pool) → {hostgroup_name: [{host, port, status, ...}]}."""
    pool_by = {(int(x["hostgroup"]), x["srv_host"], int(x["srv_port"])): x for x in (pool or [])}
    out: dict[str, list] = {}
    for s in servers:
        hg = int(s["hostgroup_id"])
        k = (hg, s["hostname"], int(s["port"]))
        pl = pool_by.get(k) or {}
        out.setdefault(HG_NAME.get(hg, str(hg)), []).append({
            "host": s["hostname"], "port": int(s["port"]), "status": s["status"], "weight": int(s.get("weight") or 0),
            "max_lag": int(s.get("max_replication_lag") or 0), "comment": s.get("comment"),
            "conn_used": _int(pl.get("ConnUsed")), "conn_free": _int(pl.get("ConnFree")), "conn_err": _int(pl.get("ConnERR")),
            "queries": _int(pl.get("Queries")), "latency_us": _int(pl.get("Latency_us"))})
    for v in out.values():
        v.sort(key=lambda x: (x["host"], x["port"]))
    return out


def _int(v):
    try:
        return int(v)
    except (TypeError, ValueError):
        return None


def writers(view: dict) -> list[str]:
    return [x["host"] for x in view.get("writer", []) if x["status"] == "ONLINE"]


def readers(view: dict) -> list[str]:
    return [x["host"] for x in view.get("reader", []) if x["status"] == "ONLINE"]


def instance_verdict(obs: dict | None, *, topology: str, expected_writer: str | None = None,
                     max_writers: int = 1, names: dict | None = None) -> tuple[str, str]:
    """One ProxySQL instance: (level, text). Collection failures stay 'unmeasured' — never guessed."""
    nm = (lambda h: (names or {}).get(h, h))
    if not obs:
        return "none", "관측 없음"
    if obs.get("admin_ok") is False:
        if obs.get("service") in ("inactive", "failed"):
            return "bad", f"ProxySQL 정지 (systemd {obs.get('service')})"
        return "none", "미측정 — 관리 인터페이스 응답 없음" + (f" ({obs.get('error')})" if obs.get("error") else "")
    view = obs.get("view") or {}
    ws = writers(view)
    if not ws:
        return "bad", "쓰기 대상 없음 — writer hostgroup에 ONLINE 백엔드가 없습니다 (쓰기 실패)"
    if topology == "replication" and len(ws) > 1:
        return "bad", f"writer가 {len(ws)}대 ({', '.join(map(nm, ws))}) — read_only=0 노드가 둘 이상입니다 (분할 위험)"
    if topology == "galera" and len(ws) > max_writers:
        return "warn", f"writer {len(ws)}대 ({', '.join(map(nm, ws))}) — 정책 {max_writers}대 초과 (모니터 수렴 중이거나 설정 확인 필요)"
    if expected_writer and expected_writer not in ws:
        return "warn", f"writer {', '.join(map(nm, ws))} — DBOC 모델의 Primary({nm(expected_writer)})와 다릅니다"
    # Galera: ProxySQL keeps the writers beyond max_writers as SHUNNED rows in the writer hostgroup while they serve
    # from backup_writer — that is the designed standby state, not an exclusion
    standby = {x["host"] for x in view.get("backup_writer", []) if x["status"] == "ONLINE"} if topology == "galera" else set()
    bad = [f"{nm(x['host'])}({hg} {x['status']})" for hg, xs in view.items() if hg != "offline" for x in xs
           if x["status"] != "ONLINE" and not (hg == "writer" and x["status"] == "SHUNNED" and x["host"] in standby)]
    off = [x["host"] for x in view.get("offline", [])]
    if bad or off:
        return "warn", "제외된 백엔드: " + ", ".join(bad + [f"{nm(h)}(offline)" for h in off])
    if not readers(view) and topology in ("replication", "galera"):
        return "warn", "읽기 대상 없음 — SELECT가 실패하거나 지연됩니다"
    extra = f", 대기 writer {len(standby)}대" if standby else ""
    return "good", f"정상 — writer {', '.join(map(nm, ws))}, reader {len(readers(view))}대{extra}"


def layer_verdict(levels: list[str]) -> str:
    """Several instances: the application keeps working while at least one instance is good."""
    if not levels:
        return "none"
    if all(x == "good" for x in levels):
        return "good"
    if any(x == "good" for x in levels):
        return "warn"
    if all(x == "none" for x in levels):
        return "none"
    return "bad" if any(x == "bad" for x in levels) else "warn"


def view_signature(view: dict) -> dict[str, str]:
    """host → 'hg:STATUS,…' for change detection (events)."""
    sig: dict[str, list] = {}
    for hg, xs in view.items():
        for x in xs:
            sig.setdefault(x["host"], []).append(f"{hg}:{x['status']}")
    return {h: ",".join(sorted(v)) for h, v in sig.items()}


def route_verdict(samples: list[dict], *, writer: str | None, readers_: list[str], read_split: bool) -> dict:
    """samples: [{kind: write|read|tx|lock|hint, backend: host}] from a probe session through the proxy."""
    by = {}
    for s in samples:
        by.setdefault(s["kind"], []).append(s.get("backend"))
    problems = []
    for k in ("write", "tx", "lock", "hint"):
        wrong = [b for b in by.get(k, []) if b != writer]
        if wrong:
            problems.append(f"{k}: writer({writer})가 아닌 {sorted(set(wrong))}에서 실행")
    reads = by.get("read", [])
    if read_split and reads and readers_ and not any(b in readers_ for b in reads):
        problems.append(f"read: reader {readers_}로 가지 않음 ({sorted(set(reads))})")
    if not read_split and any(b != writer for b in reads):
        problems.append("read: 읽기 분리를 껐는데 writer 밖에서 실행")
    dist = {k: {b: v.count(b) for b in sorted(set(v), key=str)} for k, v in by.items()}
    return {"ok": not problems, "problems": problems, "distribution": dist}


# ---- backup retention (phase 4) -------------------------------------------------------------------------

def prune_candidates(backups: list[dict], keep: int) -> list[int]:
    """Backups created by ONE policy, newest first by created_at. Keep the newest `keep` good ones and always
    the newest verified one (without any, the newest that at least loaded); failed/pruned rows are not counted. Manual and pre-restore backups never reach here."""
    good = sorted((b for b in backups if b.get("status") == "ok" and not b.get("pruned_at")),
                  key=lambda b: b["created_at"], reverse=True)
    keep = max(1, int(keep))
    keep_ids = {b["id"] for b in good[:keep]}
    for state in ("verified", "loaded"):
        if newest := next((b["id"] for b in good if b.get("verify_status") == state), None):
            keep_ids.add(newest)
            break
    return [b["id"] for b in good if b["id"] not in keep_ids]


def next_run(last_run: float | None, created: float, interval_min: int, now: float) -> float:
    base = last_run or created
    nxt = base + interval_min * 60
    return nxt if nxt > now - interval_min * 60 else now  # after a long Controller outage run once, not N times
