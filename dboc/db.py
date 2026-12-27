"""Metadata store (SQLite). Lives on the Controller, outside every managed database.

The topology model follows the master design §6: Host, Service, Cluster, Replication Link
(and later Galera Group / Traffic Endpoint). Desired state lives on clusters/services as JSON,
observed state is written by the collector and discovery.
"""
from __future__ import annotations

import json
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any, Iterable

SCHEMA_VERSION = 1

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (k TEXT PRIMARY KEY, v TEXT NOT NULL);

CREATE TABLE IF NOT EXISTS users (
  id INTEGER PRIMARY KEY,
  username TEXT NOT NULL UNIQUE,
  pw_hash TEXT NOT NULL,
  role TEXT NOT NULL CHECK (role IN ('admin','operator','instructor','student')),
  created_at REAL NOT NULL,
  disabled INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS sessions (
  token_hash TEXT PRIMARY KEY,
  user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  created_at REAL NOT NULL,
  expires_at REAL NOT NULL
);

-- Encrypted secrets (SSH private keys, DB passwords). Ciphertext only; master key lives elsewhere.
CREATE TABLE IF NOT EXISTS secrets (
  id INTEGER PRIMARY KEY,
  kind TEXT NOT NULL,
  ref TEXT NOT NULL UNIQUE,
  ciphertext BLOB NOT NULL,
  created_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS ssh_credentials (
  id INTEGER PRIMARY KEY,
  name TEXT NOT NULL UNIQUE,
  key_type TEXT NOT NULL,
  public_key TEXT NOT NULL,
  fingerprint TEXT NOT NULL,
  secret_ref TEXT NOT NULL,
  origin TEXT NOT NULL,            -- generated | imported
  created_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS hosts (
  id INTEGER PRIMARY KEY,
  name TEXT NOT NULL UNIQUE,
  address TEXT NOT NULL UNIQUE,
  ssh_port INTEGER NOT NULL DEFAULT 22,
  ssh_user TEXT NOT NULL,
  credential_id INTEGER REFERENCES ssh_credentials(id),
  site TEXT NOT NULL DEFAULT 'default',
  lab_safe INTEGER NOT NULL DEFAULT 0,
  hostkey_type TEXT,
  hostkey_fingerprint TEXT,
  hostkey_public TEXT,
  hostkey_trusted_at REAL,
  state TEXT NOT NULL DEFAULT 'registered',
  state_reason TEXT,
  state_changed_at REAL,
  facts_json TEXT,
  preflight_json TEXT,
  preflight_at REAL,
  created_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS host_events (
  id INTEGER PRIMARY KEY,
  host_id INTEGER NOT NULL REFERENCES hosts(id) ON DELETE CASCADE,
  ts REAL NOT NULL,
  from_state TEXT,
  to_state TEXT NOT NULL,
  reason TEXT
);

-- The certificate each SQL port shows, as its server says over SSH (dbcert.py).
CREATE TABLE IF NOT EXISTS server_certs (
  host_id INTEGER NOT NULL REFERENCES hosts(id) ON DELETE CASCADE,
  port INTEGER NOT NULL,
  fingerprint TEXT,                -- SHA-256; '' = the server has no TLS; NULL = never read
  previous TEXT,
  checked_at REAL,                 -- last time SSH confirmed it
  changed_at REAL,
  error TEXT,                      -- why it is refused, or could not be read
  error_at REAL,
  PRIMARY KEY (host_id, port)
);

CREATE TABLE IF NOT EXISTS clusters (
  id INTEGER PRIMARY KEY,
  name TEXT NOT NULL UNIQUE,
  topology TEXT NOT NULL,          -- standalone | replication | galera ...
  origin TEXT NOT NULL,            -- deployed | imported
  mode TEXT NOT NULL,              -- managed | observe
  automation_level TEXT NOT NULL DEFAULT 'L0',
  support_tier TEXT,
  desired_json TEXT,
  observed_json TEXT,
  created_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS services (
  id INTEGER PRIMARY KEY,
  cluster_id INTEGER REFERENCES clusters(id) ON DELETE CASCADE,
  host_id INTEGER NOT NULL REFERENCES hosts(id),
  kind TEXT NOT NULL,              -- mariadb | proxysql | garbd ...
  port INTEGER NOT NULL,
  version TEXT,
  datadir TEXT,
  server_id INTEGER,
  gtid_domain_id INTEGER,
  mode TEXT NOT NULL,              -- managed | observe
  monitor_user TEXT,               -- SQL account used by the collector
  monitor_secret_ref TEXT,
  admin_user TEXT,                 -- NULL for observe-only services
  admin_secret_ref TEXT,
  desired_json TEXT,
  observed_json TEXT,
  observed_at REAL,
  created_at REAL NOT NULL,
  UNIQUE (host_id, kind, port)
);

CREATE TABLE IF NOT EXISTS replication_links (
  id INTEGER PRIMARY KEY,
  cluster_id INTEGER NOT NULL REFERENCES clusters(id) ON DELETE CASCADE,
  source_service_id INTEGER NOT NULL REFERENCES services(id),
  target_service_id INTEGER NOT NULL REFERENCES services(id),
  channel TEXT NOT NULL DEFAULT '',
  desired_json TEXT,
  observed_json TEXT
);

CREATE TABLE IF NOT EXISTS jobs (
  id INTEGER PRIMARY KEY,
  type TEXT NOT NULL,
  title TEXT NOT NULL,
  status TEXT NOT NULL,
  host_id INTEGER REFERENCES hosts(id),
  cluster_id INTEGER REFERENCES clusters(id),
  params_json TEXT NOT NULL,
  plan_json TEXT,
  risk TEXT NOT NULL DEFAULT 'low',
  requires_approval INTEGER NOT NULL DEFAULT 0,
  created_by TEXT NOT NULL,
  created_at REAL NOT NULL,
  approved_by TEXT,
  approved_at REAL,
  started_at REAL,
  finished_at REAL,
  error TEXT,
  result_json TEXT
);

CREATE TABLE IF NOT EXISTS job_steps (
  id INTEGER PRIMARY KEY,
  job_id INTEGER NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
  seq INTEGER NOT NULL,
  key TEXT NOT NULL,
  title TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'pending',
  outcome TEXT,
  started_at REAL,
  finished_at REAL,
  detail TEXT,
  UNIQUE (job_id, seq)
);

CREATE TABLE IF NOT EXISTS job_logs (
  id INTEGER PRIMARY KEY,
  job_id INTEGER NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
  step_seq INTEGER,
  ts REAL NOT NULL,
  level TEXT NOT NULL,
  message TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS job_logs_job ON job_logs(job_id, id);

CREATE TABLE IF NOT EXISTS metrics (
  host_id INTEGER NOT NULL,
  ts REAL NOT NULL,
  name TEXT NOT NULL,
  value REAL
);
CREATE INDEX IF NOT EXISTS metrics_q ON metrics(host_id, name, ts);

-- Latest value of every observed item, with its source, time and failure reason (design §7.7).
CREATE TABLE IF NOT EXISTS observations (
  host_id INTEGER NOT NULL,
  name TEXT NOT NULL,
  value_json TEXT,
  source TEXT NOT NULL,
  ts REAL NOT NULL,
  error TEXT,
  PRIMARY KEY (host_id, name)
);

-- Backup catalog (design §7.9): files live on the Controller (off-node); verification is recorded separately.
CREATE TABLE IF NOT EXISTS backups (
  id INTEGER PRIMARY KEY,
  cluster_id INTEGER REFERENCES clusters(id) ON DELETE SET NULL,
  service_id INTEGER,
  source_host TEXT,
  kind TEXT NOT NULL,              -- logical
  purpose TEXT NOT NULL DEFAULT 'manual',   -- manual | pre-restore
  status TEXT NOT NULL,            -- running | ok | failed
  created_at REAL NOT NULL,
  finished_at REAL,
  path TEXT,
  size INTEGER,
  gtid TEXT,
  manifest_json TEXT,
  verify_status TEXT NOT NULL DEFAULT 'unverified',   -- unverified | loaded (contents not compared) | verified | failed
  verified_at REAL,
  verify_detail TEXT,
  job_id INTEGER,
  verify_job_id INTEGER
);

-- Phase 4: the application access layer (ProxySQL) in front of ONE database cluster. Kept apart from
-- `services`, which every MariaDB code path reads as "a database member".
CREATE TABLE IF NOT EXISTS proxy_layers (
  id INTEGER PRIMARY KEY,
  name TEXT NOT NULL UNIQUE,
  cluster_id INTEGER NOT NULL REFERENCES clusters(id),
  kind TEXT NOT NULL DEFAULT 'proxysql',
  desired_json TEXT,               -- policy, hostgroups, users, secret refs (never secrets)
  observed_json TEXT,              -- collector: per-instance runtime view, verdicts, recent events
  created_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS proxy_instances (
  id INTEGER PRIMARY KEY,
  layer_id INTEGER NOT NULL REFERENCES proxy_layers(id) ON DELETE CASCADE,
  host_id INTEGER NOT NULL REFERENCES hosts(id),
  port INTEGER NOT NULL DEFAULT 6033,
  admin_port INTEGER NOT NULL DEFAULT 6032,
  version TEXT,
  desired_json TEXT,
  observed_json TEXT,
  observed_at REAL,
  created_at REAL NOT NULL,
  UNIQUE (host_id, port)
);

-- Operational events (state transitions seen by the collector): one timeline across hosts, clusters, proxies.
CREATE TABLE IF NOT EXISTS events (
  id INTEGER PRIMARY KEY,
  ts REAL NOT NULL,
  source TEXT NOT NULL,            -- proxysql | galera | replication | backup | scheduler
  severity TEXT NOT NULL,          -- info | warn | bad | good
  scope TEXT NOT NULL,             -- e.g. 'cluster:1', 'proxy:1', 'host:3'
  title TEXT NOT NULL,
  detail TEXT
);
CREATE INDEX IF NOT EXISTS events_ts ON events(ts);

-- Scheduled logical backups with retention (applies ONLY to backups this policy created).
CREATE TABLE IF NOT EXISTS backup_policies (
  id INTEGER PRIMARY KEY,
  cluster_id INTEGER NOT NULL REFERENCES clusters(id) ON DELETE CASCADE,
  enabled INTEGER NOT NULL DEFAULT 1,
  interval_min INTEGER NOT NULL,
  keep INTEGER NOT NULL,
  verify INTEGER NOT NULL DEFAULT 1,
  created_by TEXT NOT NULL,
  created_at REAL NOT NULL,
  last_run_at REAL,
  last_job_id INTEGER,
  next_run_at REAL
);

CREATE TABLE IF NOT EXISTS retired_deployments (
  deployment_uuid TEXT PRIMARY KEY,
  retired_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS audit_log (
  id INTEGER PRIMARY KEY,
  ts REAL NOT NULL,
  actor TEXT NOT NULL,
  action TEXT NOT NULL,
  target TEXT,
  detail TEXT
);
CREATE TRIGGER IF NOT EXISTS audit_no_update BEFORE UPDATE ON audit_log
  BEGIN SELECT RAISE(ABORT, 'audit_log is append-only'); END;
CREATE TRIGGER IF NOT EXISTS audit_no_delete BEFORE DELETE ON audit_log
  BEGIN SELECT RAISE(ABORT, 'audit_log is append-only'); END;
"""


class Database:
    """Thin, thread-safe wrapper. SQLite calls are short; the lock keeps the event loop simple."""

    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.path = path
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(str(path), check_same_thread=False, isolation_level=None)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute("PRAGMA foreign_keys=ON")
        self._conn.execute("PRAGMA busy_timeout=5000")
        with self._lock:
            self._conn.executescript(SCHEMA)
            self._conn.execute("INSERT OR IGNORE INTO meta(k, v) VALUES ('schema_version', ?)", (str(SCHEMA_VERSION),))
            # additive column migrations (never drop or rewrite existing data)
            for table, col, ddl in (("backups", "policy_id", "INTEGER"), ("backups", "pruned_at", "REAL")):
                have = {r[1] for r in self._conn.execute(f"PRAGMA table_info({table})")}
                if col not in have:
                    self._conn.execute(f"ALTER TABLE {table} ADD COLUMN {col} {ddl}")
            # up to 1.3.2 a backup was called verified although nothing had been compared, or not every table
            self._conn.execute("UPDATE backups SET verify_status='loaded' WHERE verify_status='verified' AND json_valid(verify_detail) "
                               "AND COALESCE(json_extract(verify_detail, '$.checksum_compared'), 0)<MAX(1, COALESCE(json_extract(verify_detail, '$.tables_restored'), 1))")
        try:
            path.chmod(0o600)
        except OSError:
            pass

    def execute(self, sql: str, params: Iterable[Any] = ()) -> sqlite3.Cursor:
        with self._lock:
            return self._conn.execute(sql, tuple(params))

    def insert(self, sql: str, params: Iterable[Any] = ()) -> int:
        with self._lock:
            return self._conn.execute(sql, tuple(params)).lastrowid

    def one(self, sql: str, params: Iterable[Any] = ()) -> dict | None:
        with self._lock:
            row = self._conn.execute(sql, tuple(params)).fetchone()
        return dict(row) if row else None

    def all(self, sql: str, params: Iterable[Any] = ()) -> list[dict]:
        with self._lock:
            return [dict(r) for r in self._conn.execute(sql, tuple(params)).fetchall()]

    def transaction(self):
        return _Tx(self)

    def audit(self, actor: str, action: str, target: str | None = None, detail: Any = None) -> None:
        if detail is not None and not isinstance(detail, str):
            detail = json.dumps(detail, ensure_ascii=False)
        self.insert("INSERT INTO audit_log(ts, actor, action, target, detail) VALUES (?,?,?,?,?)",
                    (time.time(), actor, action, target, detail))


class _Tx:
    def __init__(self, db: Database):
        self.db = db

    def __enter__(self):
        self.db._lock.acquire()
        try:
            self.db._conn.execute("BEGIN IMMEDIATE")
        except BaseException:       # locked file: __exit__ will not run, so nobody else would ever release the lock
            self.db._lock.release()
            raise
        return self.db

    def __exit__(self, exc_type, exc, tb):
        try:
            self.db._conn.execute("ROLLBACK" if exc_type else "COMMIT")
        finally:
            self.db._lock.release()
        return False


def jloads(s: str | None, default: Any = None) -> Any:
    if not s:
        return default
    return json.loads(s)


def jdumps(o: Any) -> str:
    return json.dumps(o, ensure_ascii=False, default=str)
