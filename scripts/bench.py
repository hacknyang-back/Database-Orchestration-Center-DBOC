"""How heavy is the Controller? Start time, memory, CPU while nobody does anything, one collection, the screens. Against stand-in servers.

  python scripts/bench.py run --code A [--code B ...] [--servers 5,20,50] [--rounds 3] [--idle 60] [--history 24] [--json out.json]

--code is a checkout of DBOC; name=path gives it a name. Several are measured in turn (A B, B A, A B ...), each in its own process with its own throwaway
data, so that a slower minute of this computer hits both. The table says "같음" unless the ranges of the rounds do not touch.

The stand-ins speak the real protocols (MariaDB's with TLS and a password challenge, SSH) on 127.77.0.x, in processes of their own: the CPU they use is not
counted. They answer from memory, so the numbers are the Controller's share, not what a real MariaDB takes. Nothing leaves this computer."""
from __future__ import annotations

import argparse
import asyncio
import datetime
import hashlib
import json
import os
import re
import resource
import shutil
import socket
import socketserver
import ssl
import statistics
import struct
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
from pathlib import Path

SQL_PORT, SSH_PORT, WEB_PORT = 33306, 33022, 33004
PER_CLUSTER = 5                     # one primary and four replicas
PASSWORD = "bench-only-password"


def address(i: int) -> str:
    return f"127.77.{i // 200}.{i % 200 + 1}"


# ---- stand-in servers -----------------------------------------------------------------------------------

def lenenc(b: bytes) -> bytes:
    n = len(b)
    return (bytes([n]) if n < 251 else b"\xfc" + struct.pack("<H", n) if n < 65536 else b"\xfd" + struct.pack("<I", n)[:3]) + b


class Sql(socketserver.BaseRequestHandler):
    """The part of the MariaDB protocol that DBOC's client uses."""

    def packet(self):
        head = self.read(4)
        self.seq = head[3] + 1
        return self.read(int.from_bytes(head[:3], "little"))

    def read(self, n):
        out = b""
        while len(out) < n:
            b = self.sock.recv(n - len(out))
            if not b:
                raise ConnectionError
            out += b
        return out

    def framed(self, *payloads):
        out = b""
        for p in payloads:
            out += len(p).to_bytes(3, "little") + bytes([self.seq & 255]) + p
            self.seq += 1
        return out

    def handle(self):
        self.sock, self.seq = self.request, 0
        self.sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        caps = 0x81FFFFFF & ~0x20 | 0x800          # everything but compression, TLS included
        hello = (b"\x0a5.5.5-11.8.10-MariaDB-log\0" + struct.pack("<I", threading.get_ident() & 0xFFFFFF) + b"12345678\0" + struct.pack("<H", caps & 0xFFFF) + b"\x2d"
                 + struct.pack("<H", 2) + struct.pack("<H", caps >> 16 & 0xFFFF) + bytes([21]) + bytes(10) + b"123456789012\0" + b"mysql_native_password\0")
        try:
            self.sock.sendall(self.framed(hello))
            p = self.packet()
            if len(p) == 32:
                self.sock = self.server.tls.wrap_socket(self.sock, server_side=True)
                self.packet()
            self.sock.sendall(self.framed(self.ok()))
            while True:
                p = self.packet()
                self.seq = 1
                if p[0] == 1:
                    return
                self.sock.sendall(self.answer(p[1:].decode("utf-8", "replace")) if p[0] == 3 else self.framed(self.ok()))
        except (ConnectionError, OSError, ssl.SSLError):
            pass

    @staticmethod
    def ok():
        return b"\0\0\0\x02\0\0\0"

    def answer(self, sql):
        res = self.server.node.answer(sql)
        if res is None:
            return self.framed(self.ok())
        cols, rows = res
        eof = b"\xfe\0\0\x02\0"
        defs = [b"".join(lenenc(x) for x in (b"def", b"", b"", b"", c.encode(), c.encode())) + b"\x0c" + struct.pack("<HIBHB", 45, 1024, 253, 0, 0) + b"\0\0" for c in cols]
        return self.framed(bytes([len(cols)]), *defs, eof, *[b"".join(b"\xfb" if v is None else lenenc(str(v).encode()) for v in r) for r in rows], eof)


class Listener(socketserver.ThreadingTCPServer):
    allow_reuse_address = daemon_threads = True
    request_queue_size = 128


class StandIn:
    """A healthy member of a replication cluster whose numbers go up."""

    def __init__(self, i: int):
        self.i, self.addr, self.sid, self.primary = i, address(i), 1001 + i, address(i - i % PER_CLUSTER)
        self.first = self.primary == self.addr
        self.t0 = time.time()

    def answer(self, sql):
        now, n = time.time(), int(time.time() - self.t0) * 7 + 1000
        pos, src = f"0-{1001 + self.i - self.i % PER_CLUSTER}-{n}", 1001 + self.i - self.i % PER_CLUSTER
        if "GLOBAL_VARIABLES" in sql and sql.startswith("SELECT"):
            v = {"VERSION": "11.8.10-MariaDB-log", "READ_ONLY": "OFF" if self.first else "ON", "SERVER_ID": self.sid, "WSREP_ON": "OFF", "GTID_BINLOG_POS": pos, "GTID_BINLOG_STATE": pos,
                 "GTID_SLAVE_POS": "" if self.first else pos, "GTID_CURRENT_POS": pos, "LOG_BIN": "ON", "MAX_CONNECTIONS": 151, "GTID_DOMAIN_ID": 0, "BINLOG_FORMAT": "MIXED",
                 "HOSTNAME": f"bench-{self.i:02d}", "DATADIR": "/var/lib/mysql/", "BIND_ADDRESS": "0.0.0.0", "REPORT_HOST": f"bench-{self.i:02d}", "LOG_SLAVE_UPDATES": "ON"}
            return ["VARIABLE_NAME", "VARIABLE_VALUE"], list(v.items())
        if "GLOBAL_STATUS" in sql and sql.startswith("SELECT"):
            s = {"UPTIME": int(now - self.t0) + 86400, "QUESTIONS": n * 3, "THREADS_CONNECTED": 12, "THREADS_RUNNING": 2, "ABORTED_CONNECTS": 0, "SLOW_QUERIES": 1,
                 "INNODB_BUFFER_POOL_READ_REQUESTS": n * 90, "INNODB_BUFFER_POOL_READS": n, "INNODB_ROW_LOCK_WAITS": 0, "INNODB_DEADLOCKS": 0}
            return ["VARIABLE_NAME", "VARIABLE_VALUE"], list(s.items())
        if sql.startswith("SHOW ALL REPLICAS STATUS"):
            c = {"Connection_name": "", "Slave_IO_Running": "Yes", "Slave_SQL_Running": "Yes", "Master_Host": self.primary, "Gtid_IO_Pos": pos, "Last_IO_Errno": 0, "Last_IO_Error": "",
                 "Last_SQL_Errno": 0, "Last_SQL_Error": "", "Seconds_Behind_Master": 0, "Master_SSL_Allowed": "Yes", "Master_SSL_Verify_Server_Cert": "No"}
            return list(c), [] if self.first else [list(c.values())]
        if "dboc_meta.heartbeat" in sql and sql.startswith("SELECT"):
            at = datetime.datetime.fromtimestamp(now, datetime.timezone.utc).strftime("%Y-%m-%d %H:%M:%S.%f")
            return ["source_server_id", "ts", "seq", "now"], [[src, at, n, at]]
        if sql.startswith(("SELECT", "SHOW")):
            return ["x"], [["0"]]
        return None


OS = """loadavg=0.10 0.12 0.09
cpus=2
memtotal_kb=2000000
memavailable_kb=1200000
swaptotal_kb=0
swapfree_kb=0
uptime_s=86400.00
epoch={now}
root_fs_total_kb=20000000
root_fs_used_kb=8000000
data_fs_total_kb=20000000
data_fs_used_kb=8000000
systemd_ActiveState=active
systemd_SubState=running
systemd_MainPID=900
systemd_NRestarts=0
systemd_ActiveEnterTimestamp=Sun 2026-01-04 00:00:00 UTC
cpu_ticks={ticks} 0 100 9000 0 0 0 0
"""


def serve(count: int, ready: Path) -> None:
    import asyncssh
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
    from cryptography.x509.oid import NameOID
    tmp = ready.parent
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)          # what MariaDB makes for itself
    name, now = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "bench")]), datetime.datetime.now(datetime.timezone.utc)
    cert = x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key()).serial_number(1).not_valid_before(now - datetime.timedelta(days=1)) \
        .not_valid_after(now + datetime.timedelta(days=30)).sign(key, hashes.SHA256())
    (tmp / "sql.pem").write_bytes(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())
                                  + cert.public_bytes(serialization.Encoding.PEM))
    tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    tls.load_cert_chain(tmp / "sql.pem")
    print_ = ":".join(f"{b:02X}" for b in hashlib.sha256(cert.public_bytes(serialization.Encoding.DER)).digest())
    for i in range(count):
        s = Listener((address(i), SQL_PORT), Sql)
        s.tls, s.node = tls, StandIn(i)
        threading.Thread(target=s.serve_forever, daemon=True).start()
    host_key, t0 = asyncssh.generate_private_key("ssh-ed25519"), time.time()

    class NoQuestions(asyncssh.SSHServer):
        def begin_auth(self, username):
            return False

    async def command(process):
        c = process.command or ""
        if c.endswith("bash -s"):
            await process.stdin.read()
        process.stdout.write(f"sha256 Fingerprint={print_}\n" if "openssl s_client" in c else OS.format(now=time.time(), ticks=int((time.time() - t0) * 10)) if c.endswith("bash -s") else "active\n")
        process.exit(0)

    async def main():
        for i in range(count):
            await asyncssh.create_server(NoQuestions, address(i), SSH_PORT, server_host_keys=[host_key], process_factory=command)
        ready.write_text(json.dumps({"public": host_key.export_public_key("openssh").decode().strip(), "fingerprint": host_key.get_fingerprint("sha256")}))
        await asyncio.Event().wait()
    asyncio.run(main())


# ---- inside the measured Controller's own Python path -------------------------------------------------------

def settings_from(data: Path):
    from dboc.config import Settings
    return Settings(data_dir=data, master_key_path=data / "master.key", listen_host="127.0.0.1", listen_port=WEB_PORT, controller_ip="127.0.0.1")


def fill(data: Path, count: int, hours: float, servers: dict) -> None:
    """The model of `count` managed servers, as DBOC keeps it, and `hours` of measured values."""
    import asyncssh
    from dboc.app import build_services
    svc = build_services(settings_from(data))
    db, now = svc.db, time.time()
    key = asyncssh.generate_private_key("ssh-ed25519")
    svc.secrets.put("sshkey:bench", "ssh_private_key", key.export_private_key("openssh").decode())
    db.insert("INSERT INTO ssh_credentials(name, key_type, public_key, fingerprint, secret_ref, origin, created_at) VALUES ('bench','ssh-ed25519','-','-','sshkey:bench','generated',?)", (now,))
    names, cid = [], None
    for i in range(count):
        if i % PER_CLUSTER == 0:
            cid = db.insert("INSERT INTO clusters(name, topology, origin, mode, created_at) VALUES (?,'replication','deployed','managed',?)", (f"bench-{i // PER_CLUSTER}", now))
        hid = db.insert("INSERT INTO hosts(name, address, ssh_port, ssh_user, credential_id, hostkey_type, hostkey_public, hostkey_fingerprint, hostkey_trusted_at, state, created_at) "
                        "VALUES (?,?,?,'bench',1,'ssh-ed25519',?,?,?,'operational',?)", (f"bench-{i:02d}", address(i), SSH_PORT, servers["public"], servers["fingerprint"], now, now))
        for who in ("monitor", "admin"):
            svc.secrets.put(f"db:{hid}:dboc_{who}", "db_password", PASSWORD)
        sid = db.insert("INSERT INTO services(cluster_id, host_id, kind, port, server_id, gtid_domain_id, mode, monitor_user, monitor_secret_ref, admin_user, admin_secret_ref, version, datadir, "
                        "desired_json, observed_json, created_at) VALUES (?,?,'mariadb',?,?,?,'managed','dboc_monitor',?,'dboc_admin',?,'11.8.10-MariaDB','/var/lib/mysql',?,'{}',?)",
                        (cid, hid, SQL_PORT, 1001 + i, cid, f"db:{hid}:dboc_monitor", f"db:{hid}:dboc_admin", json.dumps({"status": "deployed", "role": "replica" if i % PER_CLUSTER else "primary"}), now))
        if i % PER_CLUSTER == 0:
            db.execute("UPDATE clusters SET desired_json=? WHERE id=?", (json.dumps({"primary_service_id": sid}), cid))
        names.append(hid)
    with db.transaction() as t:         # the values of the last hours, as often as the collector writes them
        for hid in names:
            for kinds, every in ((("qps", "threads_connected", "threads_running", "bp_hit_pct", "repl_hb_lag", "repl_sbm", "repl_gtid_behind"), 10),
                                 (("load1", "cpu_pct", "mem_used_pct", "root_fs_used_pct", "data_fs_used_pct"), 30)):
                n = int(hours * 3600 / every)
                t._conn.executemany("INSERT INTO metrics(host_id, ts, name, value) VALUES (?,?,?,?)", ((hid, now - k * every, m, 1.0) for k in range(n) for m in kinds))
    svc.auth.create_user("bench", PASSWORD, "admin")
    db._conn.close()


def cpu() -> float:
    u = resource.getrusage(resource.RUSAGE_SELF)
    return u.ru_utime + u.ru_stime


def collect(data: Path, passes: int) -> dict:
    """One pass of the collector over all servers, alone in a process."""
    from dboc.app import build_services
    svc = build_services(settings_from(data))
    out = {}

    async def main():
        await svc.collector.collect_sql_all()               # the first one also reads the certificates over SSH
        await svc.collector.collect_os_all()
        for name, fn in (("sql", svc.collector.collect_sql_all), ("os", svc.collector.collect_os_all), ("heartbeat", svc.collector.write_heartbeats), ("prune", svc.collector.prune)):
            wall, used, stall = [], [], []
            for _ in range(passes):
                worst, stop = [0.0], False

                async def watch():          # how long the screens would wait for the event loop
                    while not stop:
                        t = time.perf_counter()
                        await asyncio.sleep(.002)
                        worst[0] = max(worst[0], time.perf_counter() - t - .002)
                w = asyncio.create_task(watch())
                await asyncio.sleep(0)
                t0, c0 = time.perf_counter(), cpu()
                await fn()
                wall.append(time.perf_counter() - t0)
                used.append(cpu() - c0)
                stop = True
                await w
                stall.append(worst[0])
            out[name] = {"wall_ms": 1000 * statistics.median(wall), "cpu_ms": 1000 * statistics.median(used), "loop_blocked_ms": 1000 * statistics.median(stall)}
        bad = svc.db.one("SELECT COUNT(*) AS n FROM observations WHERE error IS NOT NULL")["n"]
        assert not bad, svc.db.all("SELECT * FROM observations WHERE error IS NOT NULL LIMIT 3")
    asyncio.run(main())
    svc.db._conn.close()
    return out


# ---- the measurement ------------------------------------------------------------------------------------

def proc(pid: int) -> tuple[float, float]:
    """(CPU seconds, memory in MB: what is its own plus its share of the rest)"""
    f = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()
    pss = re.search(r"^Pss:\s+(\d+)", Path(f"/proc/{pid}/smaps_rollup").read_text(), re.M)
    return (int(f[11]) + int(f[12])) / os.sysconf("SC_CLK_TCK"), int(pss[1]) / 1024


class Browser:
    def __init__(self, cert: Path):
        ctx = ssl.create_default_context(cafile=str(cert))          # the one that this Controller has made for itself
        self.open_ = urllib.request.build_opener(urllib.request.HTTPSHandler(context=ctx), urllib.request.HTTPCookieProcessor())

    def __call__(self, path, body=None):
        r = urllib.request.Request(f"https://127.0.0.1:{WEB_PORT}{path}", data=json.dumps(body).encode() if body else None, headers={"X-DBOC": "1", "Content-Type": "application/json"})
        with self.open_.open(r, timeout=60) as a:
            return a.read()


SCREENS = {"overview": ["/api/overview", "/api/hosts", "/api/clusters", "/api/topology/validate"], "servers": ["/api/hosts"], "clusters": ["/api/clusters", "/api/hosts", "/api/clusters/1/replication"],
           "server": ["/api/hosts/1", "/api/hosts/1/metrics?name=qps&minutes=60"], "events": ["/api/events"]}


def one(code: Path, count: int, idle: float, hours: float, tmp: Path) -> dict:
    env = {**os.environ, "PYTHONPATH": str(code), "PYTHONDONTWRITEBYTECODE": "1"}
    me = [sys.executable, str(Path(__file__).resolve())]
    data = tmp / "data"
    data.mkdir()
    ready = tmp / "ready.json"
    stand_ins = subprocess.Popen([*me, "serve", str(count), str(ready)])
    try:
        while not ready.exists() or not ready.read_text():
            time.sleep(.05)
            assert stand_ins.poll() is None, "the stand-in servers did not start"
        run = lambda *a: subprocess.run([*me, *map(str, a)], env=env, cwd=code, check=True, capture_output=True, text=True).stdout  # noqa: E731
        run("fill", data, count, hours, ready)
        out = {"collect": json.loads(run("collect", data, 7).splitlines()[-1])}
        web = {**env, "DBOC_DATA_DIR": str(data), "DBOC_MASTER_KEY": str(data / "master.key"), "DBOC_PORT": str(WEB_PORT), "DBOC_CONTROLLER_IP": "127.0.0.1", "DBOC_LISTEN": "127.0.0.1"}
        with open(tmp / "web.log", "w") as log:
            t0 = time.perf_counter()
            p = subprocess.Popen([sys.executable, "-m", "dboc.main"], env=web, cwd=code, stdout=log, stderr=log)
        try:
            cert = data / "tls" / "cert.pem"
            while not (cert.exists() and cert.read_text().rstrip().endswith("END CERTIFICATE-----")):
                assert p.poll() is None, (tmp / "web.log").read_text()[-2000:]
                time.sleep(.01)
            b = Browser(cert)
            while True:
                try:
                    b("/api/setup")
                    break
                except OSError:
                    assert p.poll() is None, (tmp / "web.log").read_text()[-2000:]
                    time.sleep(.01)
            out["start_s"] = time.perf_counter() - t0
            time.sleep(15)              # the first round of everything
            b("/api/login", {"username": "bench", "password": PASSWORD})
            c0, t0 = proc(p.pid)[0], time.perf_counter()
            time.sleep(idle)
            c1, mem = proc(p.pid)
            out["idle_cpu_pct"], out["memory_mb"] = 100 * (c1 - c0) / (time.perf_counter() - t0), mem
            out["screens"] = {}
            for name, paths in SCREENS.items():
                took = []
                for _ in range(15):
                    t = time.perf_counter()
                    for path in paths:
                        b(path)
                    took.append(1000 * (time.perf_counter() - t))
                    time.sleep(.05)
                out["screens"][name] = {"median_ms": statistics.median(took), "worst_ms": max(took)}
            out["memory_after_mb"] = proc(p.pid)[1]
        finally:
            p.terminate()
            p.wait(20)
        return out
    finally:
        stand_ins.terminate()
        stand_ins.wait(20)


def flat(d: dict, at="") -> dict:
    return {k2: v2 for k, v in d.items() for k2, v2 in (flat(v, f"{at}{k}.") if isinstance(v, dict) else {f"{at}{k}": v}).items()}


def table(res: dict, names: list[str], counts: list[int]) -> str:
    out = ["| 서버 | 항목 | " + " | ".join(names) + (" | 차이 |" if len(names) == 2 else " |"), "|" + " --- |" * (2 + len(names) + (len(names) == 2))]
    for n in counts:
        rounds = {c: [flat(r) for r in res[c][str(n)]] for c in names}
        for k in rounds[names[0]][0]:
            vs = {c: [r[k] for r in rounds[c]] for c in names}
            cells = [f"{statistics.median(v):.1f} ({min(v):.1f}~{max(v):.1f})" if max(v) >= 10 else f"{statistics.median(v):.2f} ({min(v):.2f}~{max(v):.2f})" for v in vs.values()]
            if len(names) == 2:
                a, b = vs.values()
                apart = max(b) < min(a) or max(a) < min(b)
                cells.append(f"{100 * (statistics.median(b) / statistics.median(a) - 1):+.0f}%" if apart and statistics.median(a) and len(a) > 1 else "같음 (범위가 겹침)" if len(a) > 1 else "한 번만 잼")
            out.append(f"| {n} | {k} | " + " | ".join(cells) + " |")
    return "\n".join(out)


def run(a) -> None:
    codes = {}
    for c in a.code:
        name, _, path = c.rpartition("=")
        path = Path(path).resolve()
        codes[name or path.name] = path
    counts = [int(x) for x in a.servers.split(",")]
    res = {c: {str(n): [] for n in counts} for c in codes}
    for r in range(a.rounds):
        for n in counts:
            for c in (list(codes) if r % 2 == 0 else reversed(list(codes))):
                tmp = Path(tempfile.mkdtemp(prefix="dboc-bench-"))
                try:
                    res[c][str(n)].append(one(codes[c], n, a.idle, a.history, tmp))
                finally:
                    shutil.rmtree(tmp)
                print(f"[{r + 1}/{a.rounds}] {c}, {n}대", file=sys.stderr, flush=True)
    versions = {c: (p / "VERSION").read_text().strip() for c, p in codes.items()}
    out = {"at": time.strftime("%Y-%m-%d %H:%M"), "computer": {"cpus": os.cpu_count(), "python": sys.version.split()[0], "kernel": os.uname().release}, "versions": versions,
           "rounds": a.rounds, "idle_s": a.idle, "history_h": a.history, "results": res}
    if a.json:
        Path(a.json).write_text(json.dumps(out, ensure_ascii=False, indent=1) + "\n")
    print(table(res, list(codes), counts))


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="do", required=True)
    r = sub.add_parser("run")
    r.add_argument("--code", action="append", required=True)
    r.add_argument("--servers", default="5,20,50")
    r.add_argument("--rounds", type=int, default=3)
    r.add_argument("--idle", type=float, default=60)
    r.add_argument("--history", type=float, default=24)
    r.add_argument("--json")
    for name, args in (("serve", ("count", "ready")), ("fill", ("data", "count", "hours", "servers")), ("collect", ("data", "passes"))):      # used by `run`
        s = sub.add_parser(name)
        for x in args:
            s.add_argument(x)
    a = ap.parse_args()
    if a.do == "run":
        run(a)
    elif a.do == "serve":
        serve(int(a.count), Path(a.ready))
    elif a.do == "fill":
        fill(Path(a.data), int(a.count), float(a.hours), json.loads(Path(a.servers).read_text()))
    else:
        print(json.dumps(collect(Path(a.data), int(a.passes))))
