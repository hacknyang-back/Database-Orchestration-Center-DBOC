#!/usr/bin/env python3
"""Runs every SQL statement of the course "DB 기초" on a real MariaDB that is thrown away, and keeps what came out.

    python scripts/basics_sql.py make  --mariadb DIR     run everything, write dboc/static/basics/results/*.json
    python scripts/basics_sql.py check --mariadb DIR     run everything again, compare with those files letter by letter

DIR: where the packages of MariaDB 11.8 were unpacked (dpkg -x each .deb DIR), so that DIR/usr/sbin/mariadbd exists.

The server is a process of this user in a new temporary folder: its own data, its own socket, networking disabled by default, no root. It is stopped and its folder
removed at the end. A MariaDB that already runs on this machine is not touched. Every example starts from fresh practice data, so none changes the next one.
The statements are in scripts/basics_examples.py; the screen reads both statement and result from the files written here, so they cannot differ.
The five files a student downloads are run here too, through the mariadb client, in both ways a student would run them."""
import argparse
import datetime
import json
import os
import shlex
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
from basics_examples import EXAMPLES  # noqa: E402

BASICS = ROOT / "dboc/static/basics"
FACTS = ROOT / "tests/basics_facts.json"       # unit F: no lesson shows it yet
DBS = {"company": "hacknyang_company_lab", "academy": "hacknyang_academy_lab"}


class Wrong(Exception):
    pass


class Server:
    def __init__(self, unpacked: Path, *, node=None):
        self.node = node
        self.practice = BASICS / "sql"
        self.usr, self.proc = unpacked.resolve() / "usr", None
        if not (self.usr / "sbin/mariadbd").is_file():
            sys.exit(f"no usr/sbin/mariadbd in {unpacked}")
        self.dir = Path(tempfile.mkdtemp(prefix="basics-", dir="/tmp"))       # a socket path has to be short
        self.sock = self.dir / "s"
        libs = [str(self.usr / "lib/x86_64-linux-gnu"), str(self.usr.parent / "lib/x86_64-linux-gnu")]
        (self.dir / ".my.cnf").write_text(f"[client]\nprotocol=socket\nsocket={self.sock}\nuser=root\ndefault-character-set=utf8mb4\n")
        self.env = {"PATH": f"{self.usr}/bin:/usr/bin:/bin", "LD_LIBRARY_PATH": ":".join(libs), "HOME": str(self.dir), "LANG": "C.UTF-8", "TZ": "Asia/Seoul"}

    def __enter__(self):
        try:
            data, share = self.dir / "data", self.usr / "share"
            subprocess.run([self.usr / "bin/mariadb-install-db", "--no-defaults", f"--basedir={self.usr}", f"--datadir={data}", "--auth-root-authentication-method=normal",
                            "--skip-test-db"], env=self.env, check=True, capture_output=True, text=True)
            with socket.socket() as s:
                s.bind(("127.0.0.1", 0))
                self.port = s.getsockname()[1]
            options = ["--skip-networking"]
            if self.node is not None:
                options.extend([f"--server-id={self.node}", "--log-bin=lesson", "--binlog-format=ROW", "--gtid-strict-mode"])
                if self.node == 101:  # only in an isolated loopback namespace, see order_lab
                    if (not os.environ.get("ORDER_PARENT_NET") or
                            os.readlink("/proc/self/ns/net") == os.environ["ORDER_PARENT_NET"] or
                            socket.if_nameindex() != [(1, "lo")]):
                        raise Wrong("replication needs a dedicated network namespace")
                    options.remove("--skip-networking")
            self.log = open(self.dir / "log", "wb")
            # nothing but places is set: every other setting is the default of MariaDB
            self.proc = subprocess.Popen([self.usr / "sbin/mariadbd", "--no-defaults", f"--basedir={self.usr}", f"--datadir={data}", f"--socket={self.sock}", f"--port={self.port}",
                                          "--bind-address=127.0.0.1", f"--pid-file={self.dir / 'pid'}", f"--lc-messages-dir={share / 'mysql'}", *options],
                                         env=self.env, cwd=self.dir, stdout=self.log, stderr=self.log)
            for _ in range(300):
                if self.proc.poll() is not None:
                    raise Wrong("the server did not start:\n" + (self.dir / "log").read_text(errors="replace")[-2000:])
                try:
                    self.connect().close()
                    return self
                except Exception:  # noqa: BLE001 — not listening yet
                    time.sleep(0.1)
            raise Wrong("the server does not answer")
        except BaseException:
            self.__exit__()
            raise

    def __exit__(self, *_):
        if self.proc and self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(30)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait()
        if hasattr(self, "log"):
            self.log.close()
        shutil.rmtree(self.dir)

    def connect(self, db=None, user="root", password=""):
        import pymysql
        # conv={}: values stay the text the server sent, and NULL stays None. autocommit=None: the server's own default
        return pymysql.connect(unix_socket=str(self.sock), user=user, password=password, database=db, charset="utf8mb4", conv={}, autocommit=None, read_timeout=120)

    def client(self, name="mariadb"):
        # Ignore host-wide client sections, including host, init-command and protocol.
        if name not in ("mariadb", "mariadb-dump"):
            raise Wrong("unexpected client")
        return [str(self.usr / "bin" / name), f"--defaults-file={self.dir}/.my.cnf"]

    def sh(self, command, stdin=None):
        program, _, args = command.partition(" ")
        command = shlex.join(self.client(program)) + " " + args
        return subprocess.run(["bash", "-c", command], cwd=self.dir, env=self.env, input=stdin, capture_output=True, text=True, timeout=300)

    def file(self, name, interactive=False):
        """One of the downloaded files through the client: `mariadb < file`, or `source file` typed inside the client (which goes on after an error)."""
        path = self.practice / name
        return self.sh("mariadb --force" if interactive else "mariadb < " + shlex.quote(str(path)), f"source {path}\n" if interactive else None)

    def fresh(self, needs):
        c = self.connect()
        with c.cursor() as k:
            k.execute("SHOW DATABASES")
            for (name,) in k.fetchall():
                if name in DBS.values():
                    k.execute(f"DROP DATABASE `{name}`")
            k.execute("SELECT User, Host FROM mysql.user WHERE User LIKE 'lab%'")
            for user, host in k.fetchall():
                k.execute(f"DROP USER '{user}'@'{host}'")
        c.close()
        for name in needs:
            r = self.file({"index": "index-lab.sql"}.get(name, f"{name}.sql"))
            if r.returncode:
                raise Wrong(f"{name}: {r.stderr}")


def text(v):
    return v.decode("utf-8", "replace") if isinstance(v, bytes) else v


def run_sql(conn, sql):
    import pymysql
    try:
        with conn.cursor() as k:
            k.execute(sql)
            if k.description:
                return {"columns": [d[0] for d in k.description], "rows": [[text(v) for v in r] for r in k.fetchall()]}
            word = sql.split()[0].upper()
            return {"changed": k.rowcount} if word in ("INSERT", "UPDATE", "DELETE") else {"done": True}
    except pymysql.MySQLError as e:
        print(f"expected-error check {e.args[0]} / {e.sqlstate} · {sql.split()[0]} · {e.args[1][:90]}", flush=True)
        return {"error": {"code": e.args[0], "message": e.args[1]}}


TRX_CACHE = 0.15      # InnoDB fills INNODB_TRX again only when nobody has read it for 0.1 s: asked faster than that, it shows the old picture for ever


def waiting(admin):
    with admin.cursor() as k:
        k.execute("SELECT COUNT(*) FROM information_schema.INNODB_TRX WHERE trx_state = 'LOCK WAIT'")
        return int(k.fetchone()[0]) > 0


def run_example(srv, ex):
    srv.fresh((ex["db"], *ex["needs"]))
    conns, threads, out, admin = {}, {}, [], srv.connect()

    def join(who):
        if who in threads:
            worker = threads.pop(who)
            worker.join(60)
            if worker.is_alive():
                raise Wrong(f"unfinished session {who}")

    try:
        for i, st in enumerate(ex["steps"]):
            where = f"{ex['id']} step {i + 1}"
            who = st.get("who", "A")
            join(st.get("after"))
            join(who)
            rec = {"who": who} if any("who" in s for s in ex["steps"]) and "sh" not in st else {}
            if st.get("user"):
                rec["user"] = st["user"]
            out.append(rec)
            if "sh" in st:
                r = srv.sh(st["sh"])
                rec.update(sh=st["sh"], exit=r.returncode)
                if r.returncode:
                    raise Wrong(f"{where}: {r.stderr}")
                continue
            rec["sql"] = st["sql"]
            if who not in conns:
                conns[who] = srv.connect(None if ex["outside"] else DBS[ex["db"]], st.get("user", "root"), "only-in-this-lab" if "user" in st else "")
            if st.get("waits"):
                rec["waited"] = True
                t = threads[who] = threading.Thread(target=lambda r=rec, c=conns[who], q=st["sql"]: r.update(run_sql(c, q)), daemon=True)
                t.start()
                end = time.time() + 5
                while not (seen := waiting(admin)) and t.is_alive() and time.time() < end:
                    time.sleep(TRX_CACHE)
                if not seen:
                    raise Wrong(f"{where}: was not seen waiting")
            else:
                rec.update(run_sql(conns[who], st["sql"]))
            if st.get("timed"):        # run once more for each time that is kept: the first run has brought the pages into memory
                rec["ms"] = []
                for _ in range(st["timed"]):
                    t0 = time.perf_counter()
                    again = run_sql(conns[who], st["sql"])
                    rec["ms"].append(f"{(time.perf_counter() - t0) * 1000:.1f}")
                    if again.get("rows") != rec.get("rows"):
                        raise Wrong(f"{where}: gives something else when it is run again")
            if st.get("vary"):
                rec["vary"] = list(st["vary"])
            if st.get("loose"):
                rec["loose"] = True
        for who in list(threads):
            join(who)
        for i, (st, rec) in enumerate(zip(ex["steps"], out)):
            got = rec.get("error", {}).get("code")
            if got != st.get("err"):
                raise Wrong(f"{ex['id']} step {i + 1}: expected {st.get('err') or 'no error'}, got {rec.get('error') or 'no error'}\n{st.get('sql')}")
            if "rows" in st and len(rec["rows"]) != st["rows"]:
                raise Wrong(f"{ex['id']} step {i + 1}: expected {st['rows']} lines, got {len(rec['rows'])}")
        return out
    finally:
        for c in (*conns.values(), admin):
            c.close()


# ---- the files a student downloads: made once, stopped the second time, removed only by the reset file ----
def state(srv):
    c = srv.connect()
    with c.cursor() as k:
        k.execute("SELECT TABLE_SCHEMA, TABLE_NAME FROM information_schema.TABLES WHERE TABLE_SCHEMA NOT IN ('information_schema','performance_schema','sys') AND TABLE_TYPE = 'BASE TABLE'"
                  " AND TABLE_NAME NOT IN ('innodb_table_stats','innodb_index_stats','gtid_slave_pos','transaction_registry','general_log','slow_log','table_stats','column_stats','index_stats')")
        names = sorted(k.fetchall())
        seen = {}
        for db, t in names:
            k.execute(f"CHECKSUM TABLE `{db}`.`{t}`")
            seen[f"{db}.{t}"] = k.fetchone()[1]
        k.execute("SHOW DATABASES")
        seen["databases"] = sorted(r[0] for r in k.fetchall())
    c.close()
    return seen


def refused(r, why):
    """The client prints the statement that failed and then the error. The error must be the last line, the statement short, and nothing may claim to have been made."""
    lines = [x for x in r.stderr.splitlines() if x.strip()]
    return bool(lines) and lines[-1].startswith("ERROR 1644") and why in lines[-1] and len(lines) <= 6 and not r.stdout.strip()


def check_files(srv):
    done = []

    def ok(what, cond, r=None):
        if not cond:
            raise Wrong(f"file: {what}" + (f"\n{r.stdout}{r.stderr}" if r else ""))
        done.append(what)

    c = srv.connect()
    with c.cursor() as k:
        k.execute("CREATE DATABASE somebody_else")
        k.execute("CREATE TABLE somebody_else.t (id INT PRIMARY KEY)")
        k.execute("INSERT INTO somebody_else.t VALUES (1), (2)")
    for typed in (False, True):
        way = "source" if typed else "<"
        srv.fresh(())
        nothing = state(srv)
        r = srv.file("index-lab.sql", typed)
        ok(f"index-lab.sql without the database stops ({way})", refused(r, "먼저 돌리세요") and state(srv) == nothing, r)
        for name, db in DBS.items():
            r = srv.file(f"{name}.sql", typed)
            ok(f"{name}.sql makes only its database ({way})", r.returncode == 0 and set(state(srv)["databases"]) - set(nothing["databases"]) == {db}, r)
            with c.cursor() as k:      # a student has changed something in between
                k.execute(f"UPDATE {db}.{'orders SET amount = 7' if name == 'company' else 'class_flat SET course_name = 0'}")
                k.execute(f"{'DELETE FROM ' + db + '.orders WHERE order_id = 1001' if name == 'company' else 'DELETE FROM ' + db + '.enrollments'}")
                k.execute("COMMIT")
            before = state(srv)
            r = srv.file(f"{name}.sql", typed)
            ok(f"{name}.sql a second time stops, says so in a few lines and changes nothing ({way})", refused(r, "이미 있습니다") and (typed or r.returncode == 1) and state(srv) == before, r)
            if name == "company":
                r = srv.file("index-lab.sql", typed)
                ok(f"index-lab.sql makes 100000 lines ({way})", "100000" in r.stdout and set(state(srv)) - set(before) == {f"{db}.index_lab"}, r)
                before = state(srv)
                r = srv.file("index-lab.sql", typed)
                ok(f"index-lab.sql a second time stops, says so in a few lines and changes nothing ({way})", refused(r, "이미 있습니다") and state(srv) == before, r)
            r = srv.file(f"{name}-reset.sql", typed)
            ok(f"{name}-reset.sql removes only its database ({way})", r.returncode == 0 and state(srv) == nothing, r)
    with c.cursor() as k:
        k.execute("DROP DATABASE somebody_else")
    c.close()
    return done


# ---- the result files ----
def dump(doc):
    """One line per step and per result line, so that a change can be read in a diff."""
    def flat(v):
        return json.dumps(v, ensure_ascii=False)
    out = [f'{{"unit": {flat(doc["unit"])}, "server": {flat(doc["server"])}, "made": {flat(doc["made"])},', f' "use": {flat(doc.get("use", {}))},', ' "examples": {']
    for n, (key, steps) in enumerate(doc["examples"].items()):
        out.append(f' {flat(key)}: [')
        for m, st in enumerate(steps):
            head = flat({k: v for k, v in st.items() if k != "rows"})
            tail = "," if m < len(steps) - 1 else ""
            if "rows" in st:
                rows = ",\n".join("   " + flat(r) for r in st["rows"])
                out.append(f'  {head[:-1]}, "rows": [' + (f"\n{rows}\n  ]" if st["rows"] else "]") + "}" + tail)
            else:
                out.append(f"  {head}{tail}")
        out.append(" ]" + ("," if n < len(doc["examples"]) - 1 else ""))
    return "\n".join(out) + "\n}}\n"


def masked(doc):
    doc = json.loads(json.dumps(doc))
    for steps in doc["examples"].values():
        for st in steps:
            at = [st["columns"].index(c) for c in st.get("vary", ())]
            for r in st.get("rows", ()):
                for i in at:
                    r[i] = "*"
            if "ms" in st:
                st["ms"] = len(st["ms"])
            if st.get("loose"):
                st["rows"].sort(key=str)
    return doc


def path_of(unit):
    return FACTS if unit == "F" else BASICS / "results" / f"{unit}.json"


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("do", choices=["make", "check"])
    ap.add_argument("--mariadb", required=True, type=Path)
    ap.add_argument("--downloads", type=Path, help="use the five browser downloads after byte comparison")
    ap.add_argument("--only", help="one unit, for example S04: quicker while a lesson is being written")
    a = ap.parse_args()
    ids = [e["id"] for e in EXAMPLES]
    if len(ids) != len(set(ids)):
        sys.exit("a number is used twice")
    units, bad = {}, 0
    count = {"rows": 0, "changed": 0, "done": 0, "error": 0, "sh": 0}
    with Server(a.mariadb) as srv:
        if a.downloads:
            srv.practice = srv.dir / "downloads"
            srv.practice.mkdir()
            for source in (BASICS / "sql").glob("*.sql"):
                expected = source.read_bytes()
                with (a.downloads / source.name).open("rb") as f:
                    blob = f.read(len(expected) + 1)
                if blob != expected:
                    raise Wrong(f"download differs: {source.name}")
                (srv.practice / source.name).write_bytes(blob)
        c = srv.connect()
        with c.cursor() as k:
            k.execute("SELECT VERSION()")
            version = k.fetchone()[0].split("-")[0]       # without the name of the Linux it was packed for
        c.close()
        print(f"MariaDB {version}, private socket")
        for ex in EXAMPLES:
            if a.only and ex["unit"] != a.only:
                continue
            try:
                steps = run_example(srv, ex)
            except Wrong as e:
                bad += 1
                print(f"WRONG  {e}")
                continue
            for st in steps:
                count[next(k for k in count if k in st)] += 1
            units.setdefault(ex["unit"], {})[ex["id"]] = steps
        try:
            files = [] if a.only else check_files(srv)
        except Wrong as e:
            bad += 1
            files = []
            print(f"WRONG  {e}")
    for unit, examples in units.items():
        p = path_of(unit)
        old = json.loads(p.read_text()) if p.exists() else None
        doc = {"unit": unit, "server": f"MariaDB {version}", "made": old["made"] if old else datetime.date.today().isoformat(),
               # which database an example is typed in: the pages say it
               "use": {db: ids for db in DBS.values() if (ids := [x["id"] for x in EXAMPLES if x["unit"] == unit and DBS[x["db"]] == db])}, "examples": examples}
        same = old is not None and dump(masked(doc)) == dump(masked(old)) and p.read_text() == dump(old)
        if a.do == "make" and not same and not bad:
            doc["made"] = datetime.date.today().isoformat()
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(dump(doc))
        if a.do == "check" and not same:
            bad += 1
            print(f"DIFFERS  {p.relative_to(ROOT)}")
            for key in sorted(set(examples) | set(old["examples"] if old else ())):
                if old is None or masked(doc)["examples"].get(key) != masked(old)["examples"].get(key):
                    print(f"         {key}")
        n = sum(len(s) for s in examples.values())
        print(f"{unit}: {len(examples)} examples, {n} statements" + (", same as the file" if same else ""))
    print(f"statements {sum(count.values())}: results {count['rows']}, changes {count['changed']}, other {count['done']}, expected errors {count['error']}, shell {count['sh']}; "
          f"files {len(files)} checks; wrong {bad}")
    sys.exit(1 if bad else 0)


if __name__ == "__main__":
    main()
