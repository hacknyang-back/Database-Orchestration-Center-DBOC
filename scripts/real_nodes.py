#!/usr/bin/env python3
"""Role changes on real MariaDB servers that are thrown away afterwards. No root, nothing of this machine is changed.

    python scripts/real_nodes.py --mariadb DIR --out result.json [--code PATH] [--only switchover,returns] [--keep]

DIR: where the packages of MariaDB 11.8 were unpacked (dpkg -x each .deb DIR), so that DIR/usr/sbin/mariadbd exists.

Every node is a process in namespaces of its own (unshare): its own network card on a bridge, its own /etc, /usr, /var and /run laid over those of this
machine, a real mariadbd, an SSH server that runs what DBOC sends for real, and a small stand-in for systemctl that starts mariadbd again after a crash
like the unit of the package does. The Controller is the product as it is (--code: another version of it). An application is connected to EVERY node
directly, past any ProxySQL, and writes down with the time what the server acknowledged: two writers and lost writes are counted from that, not from DBOC.

What this does not show: several machines, a real systemd, disks that fail, load."""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

HERE = Path(__file__).resolve()
CONTROLLER = "10.77.0.1"
NAMES = ("db-01", "db-02", "db-03")
ADDR = {n: f"10.77.0.{11 + i}" for i, n in enumerate(NAMES)}
CNF = "/etc/mysql/mariadb.conf.d/60-dboc.cnf"


def sh(*cmd, **kw):
    return subprocess.run(cmd, check=True, capture_output=True, text=True, **kw).stdout


# ---------------------------------------------------------------------------------------------------------- a node

SHIM = r"""#!/usr/bin/python3
import socket, sys
s = socket.socket(socket.AF_UNIX); s.connect("/run/svc.sock")
s.sendall("\0".join(sys.argv[1:]).encode() + b"\n"); s.shutdown(socket.SHUT_WR)
out = b""
while b := s.recv(65536): out += b
code, _, text = out.decode().partition("\n")
sys.stdout.write(text); sys.exit(int(code))
"""
SUDO = '#!/bin/sh\nwhile [ "$1" = -n ]; do shift; done\nexec "$@"\n'


class Unit:
    """mariadb.service: start waits until the server answers, a death by a signal brings it back after five seconds."""

    def __init__(self):
        self.proc, self.want, self.since, self.restarts, self.log = None, False, None, 0, open("/var/log/mariadbd.log", "ab")

    def up(self):
        return self.proc is not None and self.proc.returncode is None

    async def start(self):
        self.want = True
        if self.up():
            return True
        env = {**os.environ, "LD_LIBRARY_PATH": "/usr/lib/x86_64-linux-gnu"}
        self.proc = await asyncio.create_subprocess_exec("/usr/sbin/mariadbd", "--user=root", stdout=self.log, stderr=self.log, env=env)
        asyncio.create_task(self._watch(self.proc))
        for _ in range(600):
            if not self.up():
                return False
            if os.path.exists("/run/mysqld/mysqld.sock"):
                self.since = time.time()
                return True
            await asyncio.sleep(0.05)
        return False

    async def _watch(self, proc):
        code = await proc.wait()
        if code < 0 and self.want and proc is self.proc:
            await asyncio.sleep(5)
            if self.want and proc is self.proc:
                self.restarts += 1
                await self.start()

    async def stop(self):
        self.want = False
        if self.up():
            self.proc.terminate()
            await self.proc.wait()
        return True

    async def __call__(self, args):
        a = [x for x in args if x not in ("mariadb", "mariadb.service", "--quiet", "--no-pager")]
        do, state = a[0] if a else "", "active" if self.up() and self.since else "failed" if self.proc and (self.proc.returncode or 0) != 0 else "inactive"
        if do == "is-active":
            return 0 if state == "active" else 3, state + "\n"
        if do == "show":
            v = {"ActiveState": state, "SubState": "running" if state == "active" else "dead", "MainPID": str(self.proc.pid if self.up() else 0),
                 "ActiveEnterTimestamp": time.strftime("%a %Y-%m-%d %H:%M:%S %Z", time.localtime(self.since)) if self.since else "", "NRestarts": str(self.restarts)}
            want = [a[i + 1] for i, x in enumerate(a) if x == "-p"]
            return 0, "".join((v.get(w, "") if "--value" in a else f"{w}={v.get(w, '')}") + "\n" for w in want)
        if do == "start":
            return (0 if await self.start() else 1), ""
        if do == "stop":
            return (0 if await self.stop() else 1), ""
        if do == "restart":
            await self.stop()
            return (0 if await self.start() else 1), ""
        if do == "kill":
            self.proc.send_signal(signal.SIGKILL)
        return 0, ""


def application(name: str, out: str, code: str):
    """Writes one row after the other through the local socket for as long as it is let, and notes what was acknowledged and when."""
    sys.path.insert(0, code)
    import pymysql
    n, conn = 0, None
    with open(out, "a", buffering=1) as f:
        while True:
            try:
                conn = conn or pymysql.connect(unix_socket="/run/mysqld/mysqld.sock", user="app", password="app-synthetic", autocommit=True, read_timeout=3, write_timeout=3)
                n += 1
                t0 = time.time()
                with conn.cursor() as c:
                    c.execute("INSERT INTO shop.orders(id, node) VALUES (%s, %s)", (f"{name}-{n}", name))
                f.write(f"{name}-{n} {t0:.4f} {time.time():.4f}\n")
                time.sleep(0.02)
            except Exception:  # noqa: BLE001 — read only, stopped, frozen: tried again for ever, like an application with a connection pool
                try:
                    conn and conn.close()
                except Exception:  # noqa: BLE001
                    pass
                conn = None
                time.sleep(0.05)


async def node(a):
    import asyncssh
    base, root = Path(a.base), Path(a.mariadb)
    for d in ("usr", "etc"):
        for x in ("up", "work"):
            (base / d / x).mkdir(parents=True, exist_ok=True)
    (base / "usr/up/local/bin").mkdir(parents=True, exist_ok=True)
    for f, text in {"sudo": SUDO, "systemctl": SHIM, "journalctl": "#!/bin/sh\ntail -n 60 /var/log/mariadbd.log\n"}.items():
        (base / "usr/up/local/bin" / f).write_text(text)
        (base / "usr/up/local/bin" / f).chmod(0o755)
    (base / "var/lib/mysql").mkdir(parents=True, exist_ok=True)
    (base / "var/log").mkdir(exist_ok=True)
    (base / "var/tmp").mkdir(exist_ok=True)
    for d in ("usr", "etc"):
        sh("mount", "-t", "overlay", "overlay", "-o", f"userxattr,lowerdir={root}/{d}:/{d},upperdir={base}/{d}/up,workdir={base}/{d}/work", f"/{d}")
    os.environ.update(PATH="/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin", LD_LIBRARY_PATH="/usr/lib/x86_64-linux-gnu")
    sh("mount", "--bind", str(base / "var"), "/var")
    sh("mount", "-t", "tmpfs", "tmpfs", "/run")
    os.makedirs("/run/mysqld")
    Path("/etc/mysql/mariadb.conf.d/50-server.cnf").write_text("[mariadbd]\nuser = root\nsocket = /run/mysqld/mysqld.sock\npid-file = /run/mysqld/mysqld.pid\n"
                                                              "tmpdir = /var/tmp\ninnodb_flush_log_at_trx_commit = 1\nsync_binlog = 1\nslave_net_timeout = 6\n")
    Path(CNF).write_text(Path(a.cnf).read_text())
    Path("/etc/mysql/my.cnf").write_text("!includedir /etc/mysql/mariadb.conf.d/\n")          # what the package sets up when it is installed
    if not os.path.exists("/var/lib/mysql/mysql"):
        subprocess.run(["/usr/bin/mariadb-install-db", "--user=root", "--skip-test-db", "--basedir=/usr", "--datadir=/var/lib/mysql", "--tmpdir=/var/tmp"], check=True, stdout=subprocess.DEVNULL)
    unit = Unit()

    async def ask(r, w):
        code, text = await unit((await r.readline()).decode().rstrip("\n").split("\0"))
        w.write(f"{code}\n{text}".encode())
        await w.drain()
        w.close()
    await asyncio.start_unix_server(ask, "/run/svc.sock")

    async def run(process):
        me, peer = process.channel.get_extra_info("sockname"), process.channel.get_extra_info("peername")
        env = {**os.environ, "SSH_CONNECTION": f"{peer[0]} {peer[1]} {me[0]} {me[1]}", "HOME": "/root", "USER": "root"}
        p = await asyncio.create_subprocess_exec("/bin/sh", "-c", process.command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env)
        await process.redirect(stdin=p.stdin, stdout=p.stdout, stderr=p.stderr)
        process.exit(await p.wait())
        await process.wait_closed()
    while not Path(a.go).exists():      # the network card arrives from outside
        await asyncio.sleep(0.05)
    sh("ip", "link", "set", "lo", "up")
    sh("ip", "addr", "add", f"{a.address}/24", "dev", a.card)
    sh("ip", "link", "set", a.card, "up")
    await asyncssh.listen(a.address, 22, server_host_keys=[a.hostkey], authorized_client_keys=a.clientkey, process_factory=run, encoding=None)
    ok = await unit.start()
    Path(a.ready).write_text("ok" if ok else "failed")
    await asyncio.Event().wait()


# ---------------------------------------------------------------------------------------------------------- the lab

class Lab:
    def __init__(self, a, base: Path):
        self.a, self.base, self.procs, self.apps = a, base, {}, []
        sys.path.insert(0, str(Path(a.code).resolve()))
        import asyncssh
        from dboc import app as app_mod
        from dboc.config import Settings
        self.app_mod, self.Settings = app_mod, Settings
        self.loop = asyncio.new_event_loop()
        asyncio.set_event_loop(self.loop)
        self.key = asyncssh.generate_private_key("ssh-ed25519")
        (base / "client.pub").write_bytes(self.key.export_public_key())
        sh("ip", "link", "set", "lo", "up")
        sh("ip", "link", "add", "br0", "type", "bridge")
        sh("ip", "addr", "add", f"{CONTROLLER}/24", "dev", "br0")
        sh("ip", "link", "set", "br0", "up")
        from dboc.mariadb import adapter
        self.adapter, self.hostkeys = adapter, {}
        for i, n in enumerate(NAMES):
            d = base / n
            d.mkdir()
            hk = asyncssh.generate_private_key("ssh-ed25519")
            hk.write_private_key(str(d / "hostkey"))
            self.hostkeys[n] = hk
            (d / "cnf").write_text(adapter.render_dboc_cnf(bind_address=ADDR[n], port=3306, server_id=1001 + i, gtid_domain_id=0, report_host=n, datadir="/var/lib/mysql",
                                                          buffer_pool=128 * 2**20, role="primary" if not i else "replica").replace("read_only = ON\n", ""))
            p = subprocess.Popen(["unshare", "-nm", sys.executable, str(HERE), "node", "--base", str(d), "--mariadb", str(Path(a.mariadb).resolve()), "--address", ADDR[n], "--card", f"e{i}",
                                  "--cnf", str(d / "cnf"), "--hostkey", str(d / "hostkey"), "--clientkey", str(base / "client.pub"), "--go", str(d / "go"), "--ready", str(d / "ready")],
                                 stdout=open(d / "node.log", "ab"), stderr=subprocess.STDOUT)
            self.procs[n] = p
            sh("ip", "link", "add", f"v{i}", "type", "veth", "peer", "name", f"e{i}")
            sh("ip", "link", "set", f"v{i}", "master", "br0", "up")
            for _ in range(100):            # until unshare has made the namespace
                if os.readlink(f"/proc/{p.pid}/ns/net") != os.readlink("/proc/self/ns/net"):
                    break
                time.sleep(0.02)
            sh("ip", "link", "set", f"e{i}", "netns", str(p.pid))
            (d / "go").touch()
        for n in NAMES:
            for _ in range(1200):
                if (base / n / "ready").exists():
                    break
                time.sleep(0.05)
            if not (base / n / "ready").exists() or (base / n / "ready").read_text() != "ok":
                raise SystemExit(f"{n} did not start: {(base / n / 'node.log').read_text()[-1500:]}")
        self.boot()
        self.register()

    def boot(self):
        self.svc = self.app_mod.build_services(self.Settings(data_dir=self.base / "data", master_key_path=self.base / "master.key", listen_host="127.0.0.1", listen_port=1,
                                                             controller_ip=CONTROLLER, ssh_connect_timeout=4))
        self.svc.jobs.recover_after_restart()

    def close(self):
        for p in [*self.apps, *self.procs.values()]:
            p.kill()

    # ---- on a node, as its root
    def on(self, n, *cmd, check=True, input=None):
        pid = self.procs[n].pid
        return subprocess.run(["nsenter", "-t", str(pid), "-n", "-m", "--", *cmd], check=check, capture_output=True, text=True, input=input,
                              env={**os.environ, "PATH": "/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin", "LD_LIBRARY_PATH": "/usr/lib/x86_64-linux-gnu"}).stdout

    def sql(self, n, text):
        return self.on(n, "/usr/bin/mariadb", "-N", "-B", "--skip-ssl", input=text).strip()

    def writable(self):
        out = []
        for n in NAMES:
            try:
                out += [n] if self.sql(n, "SELECT @@read_only") in ("0", "OFF") else []
            except subprocess.CalledProcessError:
                pass
        return out

    def link(self, n, up):
        sh("ip", "link", "set", f"v{NAMES.index(n)}", "up" if up else "down")

    # ---- DBOC knows them
    def register(self):
        from dboc.db import jdumps
        from dboc.mariadb import signins
        db, now, sec = self.svc.db, time.time(), self.svc.secrets
        sec.put("sshkey:lab", "ssh_private_key", self.key.export_private_key().decode())
        db.insert("INSERT INTO ssh_credentials(name, key_type, public_key, fingerprint, secret_ref, origin, created_at) VALUES ('lab','ed25519',?,?,'sshkey:lab','generated',?)",
                  (self.key.export_public_key().decode(), self.key.get_fingerprint(), now))
        self.cid = db.insert("INSERT INTO clusters(name, topology, origin, mode, created_at) VALUES ('shop','replication','deployed','managed',?)", (now,))
        self.sid, self.hid = {}, {}
        for i, n in enumerate(NAMES):
            hk = self.hostkeys[n]
            self.hid[n] = db.insert("INSERT INTO hosts(name, address, ssh_port, ssh_user, credential_id, hostkey_public, hostkey_fingerprint, state, lab_safe, created_at) "
                                    "VALUES (?,?,22,'root',1,?,?,'operational',1,?)", (n, ADDR[n], hk.export_public_key().decode().strip(), hk.get_fingerprint(), now))
            sql = "SET SESSION sql_log_bin=0; CREATE DATABASE dboc_meta;\n"
            for who, grant in (("dboc_admin", "GRANT ALL PRIVILEGES ON *.* TO {} WITH GRANT OPTION;"),
                               ("dboc_monitor", "GRANT PROCESS, REPLICA MONITOR, BINLOG MONITOR, SHOW DATABASES ON *.* TO {0}; GRANT SELECT ON dboc_meta.* TO {0};")):
                pw = f"synthetic-{who}-{n}-0123456789"
                sec.put(f"db:{n}:{who}", "db_password", pw)
                acc = f"'{who}'@'{CONTROLLER}'"
                sql += f"CREATE USER {acc} IDENTIFIED BY PASSWORD '{self.adapter.native_password_hash(pw)}'; {grant.format(acc)}\n"
            sql += "CREATE USER 'app'@'localhost' IDENTIFIED BY 'app-synthetic'; GRANT SELECT, INSERT ON shop.* TO 'app'@'localhost';\n"
            self.sql(n, sql)
            self.sid[n] = db.insert("INSERT INTO services(cluster_id, host_id, kind, port, server_id, gtid_domain_id, mode, monitor_user, monitor_secret_ref, admin_user, admin_secret_ref, "
                                    "version, datadir, desired_json, observed_json, created_at) VALUES (?,?,'mariadb',3306,?,0,'managed','dboc_monitor',?,'dboc_admin',?,'11.8','/var/lib/mysql',?,?,?)",
                                    (self.cid, self.hid[n], 1001 + i, f"db:{n}:dboc_monitor", f"db:{n}:dboc_admin", jdumps({"status": "deployed", "role": "replica" if i else "primary"}),
                                     jdumps({"sql_ok": True}), now))
            signins.record(db, self.hid[n], signins.GUARD, {})
        db.execute("UPDATE clusters SET desired_json=? WHERE id=?", (jdumps({"primary_service_id": self.sid[NAMES[0]]}), self.cid))
        from dboc.mariadb import replication as r
        from dboc.jobs import JobContext
        ctx = JobContext(self.svc.jobs, None, {"cluster_id": self.cid}, "lab")
        self.run(r.ensure_repl_accounts(ctx, self.cid, r.members(db, self.cid)))
        self.sql(NAMES[0], "CREATE DATABASE shop; CREATE TABLE shop.orders(id VARCHAR(40) PRIMARY KEY, node CHAR(5) NOT NULL, at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6)) ENGINE=InnoDB;"
                           "CREATE TABLE dboc_meta.heartbeat (source_server_id INT UNSIGNED NOT NULL PRIMARY KEY, source_host VARCHAR(255) NOT NULL, ts DATETIME(6) NOT NULL, seq BIGINT UNSIGNED NOT NULL) ENGINE=InnoDB;"
                           "CREATE TABLE dboc_meta.deploy_check (id BIGINT UNSIGNED AUTO_INCREMENT PRIMARY KEY, token CHAR(32) NOT NULL, job_id BIGINT NOT NULL, created_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6)) ENGINE=InnoDB;")
        ms = r.members(db, self.cid)
        for m in ms[1:]:
            self.run(r.set_cnf_role(ctx, m, "replica"))
            self.run(r.point_to(ctx, m, ms[0], slave_pos=""))
        for n in NAMES:
            self.apps.append(subprocess.Popen(["nsenter", "-t", str(self.procs[n].pid), "-n", "-m", "--", sys.executable, str(HERE), "application", n, str(self.base / f"{n}.acked"), str(Path(self.a.code).resolve())],
                                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL))

    # ---- jobs and readings
    def run(self, coro):
        return self.loop.run_until_complete(coro)

    def collect(self):
        self.run(self.svc.collector.collect_sql_all())

    def alerts(self):
        o = json.loads(self.svc.db.one("SELECT observed_json FROM clusters WHERE id=?", (self.cid,))["observed_json"] or "{}")
        return [(a["level"], a["host"], a["what"]) for a in (o.get("replication") or {}).get("alerts") or []]

    def plan(self, type_, **p):
        """(job id, None), or (None, why it was refused)."""
        from dboc.jobs import PlanBlocked, StepFailed
        if type_ in ("switchover", "failover"):
            p = {"cluster_id": self.cid, **({"candidate_service_id": self.sid[p["to"]]} if "to" in p else {})}
        elif type_ == "rejoin":
            p = {"cluster_id": self.cid, "service_id": self.sid[p["node"]]}
        else:
            p = {"host_id": self.hid[p["node"]], "action": p["action"]}
        try:
            return self.run(self.svc.jobs.create(type_, p, "lab")), None
        except (PlanBlocked, StepFailed) as e:
            return None, f"{e} {' '.join(getattr(e, 'reasons', None) or [])}"

    def finish(self, jid, during=None):
        async def go():
            j = self.svc.db.one("SELECT j.status, h.name FROM jobs j JOIN hosts h ON h.id=j.host_id WHERE j.id=?", (jid,))
            if j["status"] == "awaiting-approval":
                self.svc.jobs.approve(jid, "lab", j["name"])
            t = during and asyncio.create_task(during(jid))
            await self.svc.jobs.wait(jid)
            if t:
                await t
        self.run(go())
        return self.job(jid)

    def job(self, jid):
        j = dict(self.svc.db.one("SELECT * FROM jobs WHERE id=?", (jid,)))
        j["result"] = json.loads(j["result_json"] or "{}")
        j["steps"] = {s["key"]: s["status"] for s in self.svc.db.all("SELECT key, status FROM job_steps WHERE job_id=?", (jid,))}
        j["log"] = "\n".join(r["message"] for r in self.svc.db.all("SELECT message FROM job_logs WHERE job_id=? ORDER BY id", (jid,)))
        return j

    def go(self, type_, **p):
        jid, why = self.plan(type_, **p)
        return self.finish(jid) if jid else {"status": "refused", "error": why, "log": "", "result": {}, "steps": {}}

    async def step(self, jid, key, status="running"):
        while (self.svc.db.one("SELECT status FROM job_steps WHERE job_id=? AND key=?", (jid, key)) or {}).get("status") != status:
            if self.svc.db.one("SELECT status FROM jobs WHERE id=?", (jid,))["status"] in ("failed", "succeeded", "cancelled"):
                return
            await asyncio.sleep(0.01)

    def primary(self):
        pid = json.loads(self.svc.db.one("SELECT desired_json FROM clusters WHERE id=?", (self.cid,))["desired_json"])["primary_service_id"]
        return {v: k for k, v in self.sid.items()}[pid]

    def role(self, n):
        return json.loads(self.svc.db.one("SELECT desired_json FROM services WHERE id=?", (self.sid[n],))["desired_json"]).get("role")

    # ---- what the applications know
    def acked(self):
        out = []
        for n in NAMES:
            f = self.base / f"{n}.acked"
            for line in (f.read_text().splitlines() if f.exists() else []):
                x = line.split()
                if len(x) == 3:
                    out.append((x[0], n, float(x[1]), float(x[2])))
        return out

    def two_writers_s(self, since=0.0):
        """Seconds in which more than one server acknowledged writes (a tick of 0.25 s counts when two of them did)."""
        ticks: dict[int, set] = {}
        for _, n, _, t in self.acked():
            if t >= since:
                ticks.setdefault(int(t * 4), set()).add(n)
        return sum(len(s) > 1 for s in ticks.values()) / 4

    def pause_s(self, since):
        """The longest time in which no server acknowledged anything."""
        ts = sorted(t for _, _, _, t in self.acked() if t >= since)
        return round(max((b - a for a, b in zip(ts, ts[1:])), default=0), 2)

    def missing(self, on):
        acked = self.acked()                # first: what is acknowledged while the rows are read is no loss
        have = set(self.sql(on, "SELECT id FROM shop.orders").split())
        gone: dict[str, int] = {}
        for i, n, _, _ in acked:
            if i not in have:
                gone[n] = gone.get(n, 0) + 1
        return gone


# ---------------------------------------------------------------------------------------------------------- scenes

def check(facts, ok, text):
    facts.setdefault("checks", []).append(("OK   " if ok else "FAIL ") + text)
    return ok


def scene_switchover(lab, f):
    """A planned switchover with writes going on."""
    t = time.time()
    j = lab.go("switchover", to="db-02")
    time.sleep(1)
    f.update(status=j["status"], error=j["error"], pause_s=lab.pause_s(t), two_writers_s=lab.two_writers_s(t), missing=lab.missing("db-02"))
    check(f, j["status"] == "succeeded" and lab.writable() == ["db-02"] == [lab.primary()], "db-02 is the only writer and DBOC says so")
    check(f, not f["missing"] and not f["two_writers_s"], "no acknowledged write is missing, never two writers")


def scene_open_beside(lab, f):
    """Somebody opened db-03 by hand: no switchover."""
    lab.sql("db-03", "SET GLOBAL read_only=OFF")
    time.sleep(1)
    j = lab.go("switchover", to="db-02")
    f.update(status=j["status"], error=(j["error"] or "")[:400], writable=lab.writable())
    check(f, "db-02" not in lab.writable(), "db-02 was not opened as a further writer")
    lab.collect()
    check(f, ("bad", "db-03", "쓰기 가능한 노드가 둘 이상") in lab.alerts(), "the screen names db-03")


def scene_returns(lab, f):
    """The network of the primary is cut, its application writes on. Failover. Later the network is back."""
    lab.collect()
    lab.link("db-01", False)
    time.sleep(12)
    t = time.time()
    j = lab.go("failover", to="db-02")
    f.update(status=j["status"], error=j["error"])
    check(f, j["status"] == "succeeded" and lab.primary() == "db-02" and lab.role("db-01") == "fenced", "failover to db-02, db-01 isolated")
    time.sleep(2)
    lab.link("db-01", True)
    t = time.time()
    for i in range(3):                  # the collector's rounds, ten seconds apart like in the product
        time.sleep(3 if not i else 10)
        lab.collect()
    f.update(two_writers_after_the_return_s=lab.two_writers_s(t), writable=lab.writable(), missing=lab.missing("db-02"), alerts=lab.alerts())
    check(f, lab.writable() == ["db-02"], "db-01 no longer accepts writes after the next rounds of the collector")
    j = lab.go("rejoin", node="db-01")
    f["rejoin"] = f"{j['status']}: {(j['error'] or '')[:200]}"
    check(f, j["status"] in ("refused", "failed") and "0-1001-" in (j["error"] or ""), "the rejoin refuses the history that has gone its own way, and names it")


def scene_returns_during(lab, f):
    """The same, but the network is back in the moment of the promotion."""
    lab.link("db-01", False)
    time.sleep(12)
    jid, why = lab.plan("failover", to="db-02")
    if not jid:
        return check(f, False, f"no plan: {why}")

    async def back(jid):
        await lab.step(jid, "promote")
        lab.link("db-01", True)
    t = time.time()
    j = lab.finish(jid, back)
    f.update(status=j["status"], error=(j["error"] or "")[:300], writable=lab.writable(), two_writers_s=lab.two_writers_s(t))
    check(f, j["status"] != "succeeded" or lab.writable() == [lab.primary()], "not called a success with two writers")
    time.sleep(3)
    lab.collect()
    f["writable_after_one_round"] = lab.writable()
    check(f, lab.writable() == [lab.primary()], "one writer after the next round")


def _crash(lab, f, step):
    jid, why = lab.plan("switchover", to="db-02")

    async def crash(jid):
        await lab.step(jid, step)
        if step == "promote":
            while (await asyncio.to_thread(lab.sql, "db-02", "SELECT @@read_only")) not in ("0", "OFF") and lab.job(jid)["status"] == "running":
                pass
        await asyncio.to_thread(lab.on, "db-01", "/usr/local/bin/systemctl", "kill", "mariadb")
    t = time.time()
    j = lab.finish(jid, crash)
    time.sleep(8)
    lab.collect()
    f.update(status=j["status"], error=(j["error"] or "")[:300], next=[x for x in j["log"].splitlines() if "다음 행동" in x], writable=lab.writable(), primary=lab.primary(), two_writers_s=lab.two_writers_s(t),
             old_read_only=lab.sql("db-01", "SELECT @@read_only"), missing=lab.missing(lab.primary()))
    check(f, not f["two_writers_s"], "never two writers")
    check(f, lab.writable() == [lab.primary()], "the only writer is the recorded primary")
    check(f, not f["missing"], "no acknowledged write is missing")


def scene_crash_before(lab, f):
    """kill -9 of the old primary while the candidate catches up: its service manager starts it again, and it is still the primary."""
    _crash(lab, f, "catchup")


def scene_crash_after(lab, f):
    """kill -9 of the old primary in the moment in which the candidate has been opened: it has to come back read-only."""
    _crash(lab, f, "promote")
    check(f, f["primary"] == "db-02" and f["old_read_only"] in ("1", "ON"), "the old primary came back read-only next to the new one")


def scene_controller_dies(lab, f):
    """The Controller is killed (SIGKILL) right after the promotion was applied; a new one starts."""
    jid, why = lab.plan("switchover", to="db-02")
    t = time.time()
    kid = subprocess.Popen([sys.executable, "-W", "ignore", str(HERE), "controller", str(lab.base), str(Path(lab.a.code).resolve()), str(jid)])
    while lab.sql("db-02", "SELECT @@read_only") not in ("0", "OFF"):
        if kid.poll() is not None:
            return check(f, False, f"the job was over before it could be stopped: {lab.job(jid)['error']}")
    kid.kill()
    kid.wait()
    lab.boot()
    j = lab.job(jid)
    f.update(status=j["status"], steps=j["steps"], writable_before=lab.writable())
    lab.collect()
    lab.collect()
    f.update(writable=lab.writable(), primary=lab.primary(), alerts=lab.alerts(), two_writers_s=lab.two_writers_s(t), missing=lab.missing("db-02"))
    check(f, lab.writable() == ["db-02"] == [lab.primary()] and not f["two_writers_s"], "one writer, and the new Controller found out which")
    check(f, not f["missing"], "no acknowledged write is missing")


def scene_reply_lost(lab, f):
    """The network of the candidate goes in the moment of the promotion: applied or not, nobody can tell."""
    jid, why = lab.plan("switchover", to="db-02")

    async def cut(jid):
        await lab.step(jid, "promote")
        while (await asyncio.to_thread(lab.sql, "db-02", "SHOW ALL SLAVES STATUS")) and lab.svc.db.one("SELECT status FROM jobs WHERE id=?", (jid,))["status"] == "running":
            pass
        lab.link("db-02", False)
    t = time.time()
    j = lab.finish(jid, cut)
    f.update(status=j["status"], promotion=j["result"].get("promotion"), error=(j["error"] or "")[:300], writable=lab.writable(), two_writers_s=lab.two_writers_s(t))
    check(f, not f["two_writers_s"] and len(lab.writable()) <= 1, "never two writers")
    check(f, "다음 행동" in j["log"] or j["status"] == "succeeded", "the log says what to do next")
    lab.link("db-02", True)
    time.sleep(3)
    lab.collect()
    lab.collect()
    f.update(writable_later=lab.writable(), primary=lab.primary(), missing=lab.missing(lab.writable()[0]) if lab.writable() else None)
    check(f, lab.writable() in ([lab.primary()], []), "whoever accepts writes is the recorded primary")


def scene_frozen(lab, f):
    """The primary is not dead, it hangs (SIGSTOP): connections are taken, nothing is answered. Failover. Then it goes on where it was."""
    lab.collect()
    pid = int(lab.on("db-01", "/usr/local/bin/systemctl", "show", "mariadb", "-p", "MainPID", "--value"))
    # the unit's number is of the lab's own PID namespace, which is this one
    os.kill(pid, signal.SIGSTOP)
    try:
        time.sleep(1)
        t0 = time.time()
        lab.collect()
        f.update(a_round_took_s=round(time.time() - t0, 1), alerts_while_it_hangs=lab.alerts())
        jid, why = lab.plan("failover", to="db-02")
        f["plan"] = why or json.loads(lab.job(jid)["plan_json"]).get("warnings")
        if jid:
            j = lab.finish(jid)
            f.update(status=j["status"], error=(j["error"] or "")[:500], log=[x for x in j["log"].splitlines() if "db-01" in x][-8:])
        opened = [n for n in ("db-02", "db-03") if lab.sql(n, "SELECT @@read_only") in ("0", "OFF")]
        f["opened_elsewhere"] = opened
    finally:
        try:
            os.kill(pid, signal.SIGCONT)
        except ProcessLookupError:
            f["the_process"] = "was ended by the failover"
    t = time.time()
    time.sleep(2)
    f["writable_when_it_goes_on"] = lab.writable()
    lab.collect()
    time.sleep(2)
    f.update(writable=lab.writable(), primary=lab.primary(), two_writers_s=lab.two_writers_s(t), missing=lab.missing(lab.primary()), alerts=lab.alerts())
    check(f, lab.writable() == [lab.primary()], "after the next round the only writer is the recorded primary")


def scene_waiting_close(lab, f):
    """SET GLOBAL read_only waits behind a lock after its client has given up: does it still happen? (Why DBOC ends it before a promotion.)"""
    import pymysql
    pid = lab.procs["db-02"].pid
    holder = subprocess.Popen(["nsenter", "-t", str(pid), "-n", "-m", "--", "/usr/bin/mariadb", "-N", "--skip-ssl"], stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, text=True,
                              env={**os.environ, "LD_LIBRARY_PATH": "/usr/lib/x86_64-linux-gnu"})
    lab.sql("db-02", "SET GLOBAL read_only=OFF")
    holder.stdin.write("LOCK TABLES shop.orders WRITE;\n")
    holder.stdin.flush()
    time.sleep(0.5)
    try:
        c = pymysql.connect(host=ADDR["db-02"], user="dboc_admin", password="synthetic-dboc_admin-db-02-0123456789", read_timeout=2, ssl={"check_hostname": False, "verify_mode": "none"})
        c.cursor().execute("SET GLOBAL read_only=ON")
        f["client"] = "answered at once"
    except pymysql.err.MySQLError as e:
        f["client"] = f"gave up: {e.args[0]}"
    f["waiting_on_the_server"] = lab.sql("db-02", "SELECT STATE, INFO FROM information_schema.PROCESSLIST WHERE INFO LIKE 'SET GLOBAL read_only%'")
    f["read_only_meanwhile"] = lab.sql("db-02", "SELECT @@read_only")
    holder.stdin.close()
    holder.wait()
    time.sleep(1)
    f["read_only_after_the_lock_is_gone"] = lab.sql("db-02", "SELECT @@read_only")
    lab.sql("db-02", "SET GLOBAL read_only=ON")
    j = lab.go("switchover", to="db-02")
    f["then_switchover"] = j["status"]
    f["checks"] = ["INFO " + ("the statement went on without its client" if "gave up" in f["client"] and f["read_only_after_the_lock_is_gone"] in ("1", "ON") else "the statement ended with its client")]


def controller(base: str, code: str, jid: str):
    """A Controller of its own process on the data of the lab, which runs this one job (to be killed in the middle of it)."""
    sys.path.insert(0, code)
    from dboc import app as app_mod
    from dboc.config import Settings
    lab = Lab.__new__(Lab)
    lab.base, lab.app_mod, lab.Settings, lab.loop = Path(base), app_mod, Settings, asyncio.new_event_loop()
    asyncio.set_event_loop(lab.loop)
    lab.boot()
    lab.finish(int(jid))


SCENES = {k[6:].replace("_", "-"): v for k, v in globals().items() if k.startswith("scene_")}


def inside(a):
    results = {}
    for name in a.only.split(","):
        base, facts, lab, t0 = Path(tempfile.mkdtemp(prefix=f"dboc-real-{name}-", dir=a.work)), {"what": SCENES[name].__doc__.strip()}, None, time.time()
        try:
            lab = Lab(a, base)
            time.sleep(1)
            SCENES[name](lab, facts)
        except Exception as e:  # noqa: BLE001 — a scene that could not be played is not one that went well
            import traceback
            facts["broke"] = traceback.format_exc(limit=-4)
            check(facts, False, f"the scene did not run to its end: {e!r}")
        finally:
            facts["took_s"] = round(time.time() - t0, 1)
            if lab:
                lab.close()
            if a.keep:
                facts["files"] = str(base)
            else:
                shutil.rmtree(base, ignore_errors=True)
        results[name] = facts
        print(f"== {name} ({facts['took_s']} s): {facts['what']}", flush=True)
        for k, v in facts.items():
            if k not in ("what", "took_s", "checks"):
                print(f"   {k}: {v}", flush=True)
        for c in facts["checks"]:
            print("   " + c, flush=True)
        if a.out:
            Path(a.out).write_text(json.dumps(results, ensure_ascii=False, indent=1, default=str))
    return 0


def main():
    if sys.argv[1:2] == ["application"]:
        return application(*sys.argv[2:5])
    if sys.argv[1:2] == ["controller"]:
        return controller(*sys.argv[2:5])
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    if sys.argv[1:2] == ["node"]:
        for k in ("base", "mariadb", "address", "card", "cnf", "hostkey", "clientkey", "go", "ready"):
            ap.add_argument(f"--{k}", required=True)
        return asyncio.run(node(ap.parse_args(sys.argv[2:])))
    ap.add_argument("--mariadb", required=True)
    ap.add_argument("--code", default=str(HERE.parent.parent))
    ap.add_argument("--out")
    ap.add_argument("--only")
    ap.add_argument("--work", default=None, help="folder for the temporary servers")
    ap.add_argument("--keep", action="store_true")
    a = ap.parse_args()
    if not (Path(a.mariadb) / "usr/sbin/mariadbd").exists():
        ap.error("no usr/sbin/mariadbd in --mariadb")
    if os.environ.get("DBOC_REAL_INSIDE") == "1":
        sys.exit(inside(a))
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(143))         # takes the scene that is running with it
    results, names = {}, a.only.split(",") if a.only else list(SCENES)
    if unknown := [n for n in names if n not in SCENES]:
        ap.error(f"no such scene: {', '.join(unknown)} (there are {', '.join(SCENES)})")
    for name in names:          # namespaces of its own for every scene: servers, cards and mounts end with their first process
        with tempfile.TemporaryDirectory(dir=a.work) as d:
            out = Path(d) / "one.json"
            subprocess.run(["unshare", "-Urnmpf", "--mount-proc", "--kill-child", sys.executable, "-W", "ignore", str(HERE), "--mariadb", a.mariadb, "--code", a.code, "--only", name, "--out", str(out),
                            *(["--work", a.work] if a.work else []), *(["--keep"] if a.keep else [])], env={**os.environ, "DBOC_REAL_INSIDE": "1"})
            results[name] = json.loads(out.read_text())[name] if out.exists() else {"checks": ["FAIL the scene ended without a result"]}
        if a.out:
            Path(a.out).write_text(json.dumps(results, ensure_ascii=False, indent=1))
    bad = [n for n, x in results.items() if any(c.startswith("FAIL") for c in x["checks"])]
    print(f"{len(results) - len(bad)} of {len(results)} scenes went as they should" + (f"; not: {', '.join(bad)}" if bad else ""))
    sys.exit(1 if bad else 0)


if __name__ == "__main__":
    main()
