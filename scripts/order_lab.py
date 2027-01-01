"""Disposable order lab. No server URL, credentials or input SQL accepted.

python scripts/order_lab.py --mariadb DIR --out NEW.json [--replication]
Linux with unprivileged user/network namespaces is required for --replication.
"""
import argparse
import hashlib
import json
import os
import secrets
import signal
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from statistics import median

import pymysql
from basics_sql import Server, DBS, Wrong

COMPANY = DBS["company"]


def require(ok, context):
    if not ok:
        raise Wrong(context)


def query(c, sql, args=None):
    with c.cursor() as k:
        k.execute(sql, args)
        return list(k.fetchall())


def one(c, sql):
    return query(c, sql)[0][0]


def until(test, why):
    end = time.monotonic() + 8
    while time.monotonic() < end:
        if test():
            return
        time.sleep(.16)
    raise Wrong(why)


def joins(c, emit):
    query(c, "CREATE TEMPORARY TABLE people (id CHAR(1) PRIMARY KEY)")
    query(c, "INSERT INTO people VALUES ('A'),('B'),('C')")
    query(c, "CREATE TEMPORARY TABLE ticket (k INT PRIMARY KEY,id CHAR(1),paid INT,amount DECIMAL(8,2))")
    query(c, "INSERT INTO ticket VALUES (1,'A',1,100),(2,'A',0,50),(3,'B',0,70)")
    for clause in ("AND", "WHERE"):
        rows = query(c, f"""SELECT p.id, COUNT(t.k), COUNT(*), SUM(t.amount)
            FROM people p LEFT JOIN ticket t ON p.id=t.id {clause} t.paid=1
            GROUP BY p.id ORDER BY p.id""")
        expected = [('A', '1', '1', '100.00')]
        if clause == "AND":
            expected += [('B', '0', '1', None), ('C', '0', '1', None)]
        require(rows == expected, "LEFT JOIN counts, totals or NULL")
        emit("join", clause, len(rows), *rows[0][1:], *(rows[1][1:] if len(rows) > 1 else [None]*3),
             *(rows[2][1:] if len(rows) > 2 else [None]*3))
    require(query(c, "SELECT 0, '', NULL, 0.1+0.2") == [('0', '', None, '0.3')], "value types")
    require(sorted(query(c, "SELECT 1 UNION ALL SELECT 1 UNION ALL SELECT 0")) == [('0',), ('1',), ('1',)], "bag")
    require(query(c, "SELECT emp_id FROM employees WHERE salary=4200000 ORDER BY salary,emp_id") ==
            [('3',), ('5',)], "tie breaker")


def sessions(srv, a, emit):
    query(a, "CREATE TABLE wallet (id INT PRIMARY KEY, v INT) ENGINE=InnoDB")
    query(a, "INSERT INTO wallet VALUES (1,100),(2,100)")
    with closing(srv.connect(COMPANY)) as b:
        ia, ib = [one(c, "SELECT CONNECTION_ID()") for c in (a, b)]
        for c in (a, b):
            query(c, "SET SESSION TRANSACTION ISOLATION LEVEL REPEATABLE READ")
            query(c, "SET SESSION innodb_lock_wait_timeout=12")
            require(query(c, "SELECT @@tx_isolation,@@autocommit") == [('REPEATABLE-READ', '1')], "isolation")
        value = "SELECT v FROM wallet WHERE id=1"
        write = "UPDATE wallet SET v=v+1 WHERE id=1"
        for finish in ("COMMIT", "ROLLBACK"):
            query(a, "UPDATE wallet SET v=100")
            query(a, "START TRANSACTION")
            query(a, "UPDATE wallet SET v=200 WHERE id=1")
            query(b, "START TRANSACTION")
            query(b, "UPDATE wallet SET v=v+1 WHERE id=2")
            require(one(b, value) == '100' and one(b, "SELECT v FROM wallet WHERE id=2") == '101', "consistent read")
            emit("lock", finish, ia, ib, one(a, value), one(b, value), "read")
            with closing(srv.connect()) as obs, ThreadPoolExecutor(1) as pool:
                worker = pool.submit(query, b, write)
                try:
                    edge = """SELECT w.trx_mysql_thread_id,h.trx_mysql_thread_id
                        FROM information_schema.innodb_lock_waits l
                        JOIN information_schema.innodb_trx w ON l.requesting_trx_id=w.trx_id
                        JOIN information_schema.innodb_trx h ON l.blocking_trx_id=h.trx_id"""
                    until(lambda: (ib, ia) in query(obs, edge) and not worker.done(), "no B → A lock edge")
                    emit("lock", finish, ia, ib, one(a, value), None, "wait")
                finally:
                    query(a, finish)
            try:
                worker.result(timeout=5)
            except pymysql.OperationalError as error:
                require(finish == "COMMIT" and error.args[0] == 1020 and
                        one(b, "SELECT @@innodb_snapshot_isolation") == "1", "unexpected write conflict")
                emit("lock", finish, ia, ib, one(a, value), error.args[0], "conflict")
                query(b, "ROLLBACK")
                query(b, "START TRANSACTION")
                query(b, write)
            query(b, "COMMIT")
            require(one(a, value) == ('201' if finish == 'COMMIT' else '101'), "current write")
            emit("lock", finish, ia, ib, one(a, value), one(b, value), "end")
        query(b, "START TRANSACTION WITH CONSISTENT SNAPSHOT")
        query(a, write)
        require((one(a, value), one(b, value)) == ('102', '101'), "snapshot")
        emit("lock", "COMMIT", ia, ib, one(a, value), one(b, value), "snapshot")
        query(b, "COMMIT")
        query(b, "START TRANSACTION")
        require(one(b, value) == '102', "new transaction")
        emit("lock", "COMMIT", ia, ib, one(a, value), one(b, value), "new")
        query(b, "ROLLBACK")
        query(a, "START TRANSACTION")
        query(a, write)
        query(b, "SET SESSION innodb_lock_wait_timeout=1")
        query(b, "START TRANSACTION")
        query(b, "UPDATE wallet SET v=777 WHERE id=2")
        try:
            query(b, write)
            raise Wrong("no timeout")
        except pymysql.OperationalError as error:
            require(error.args[0] == 1205 and error.sqlstate == "HY000", "timeout")
            setting, active, previous = query(b, "SELECT @@innodb_rollback_on_timeout,@@in_transaction,v FROM wallet WHERE id=2")[0]
            require((setting, active, previous) in [('0', '1', '777'), ('1', '0', '101')], "post-timeout")
            emit("timeout", ib, error.args[0], setting, active, previous)
        finally:
            query(a, "ROLLBACK")
            query(b, "ROLLBACK")


def plans(c, emit):
    for size in (12, 100000):
        query(c, "DROP TABLE IF EXISTS bench")
        query(c, "CREATE TABLE bench (id INT PRIMARY KEY, city CHAR(2), amount INT) ENGINE=InnoDB")
        query(c, f"INSERT INTO bench SELECT seq,IF(seq%100=1,'c1','c2'),seq FROM seq_1_to_{size}")
        original = {}
        for indexed in (0, 1):
            if indexed:
                query(c, "CREATE INDEX ix_city ON bench(city)")
            for city in ("c1", "c2"):
                sql = f"SELECT COUNT(*),SUM(amount) FROM bench WHERE city='{city}'"
                values = query(c, sql)
                require(original.setdefault(city, values) == values, "index changed results")
                timings = []
                for _ in range(7):
                    start = time.perf_counter()
                    require(query(c, sql) == values, "warm read")
                    timings.append((time.perf_counter()-start)*1000)
                with c.cursor() as k:
                    def measure(prefix):
                        k.execute(prefix + sql)
                        return dict(zip((col[0] for col in k.description), k.fetchone()))
                    plan = measure("EXPLAIN ")
                    actual = measure("ANALYZE ")
                emit("plan", size, city, indexed, *values[0], plan["type"], plan["key"], plan["rows"],
                     actual["r_rows"], round(median(timings), 3))


def snapshot(c):
    tables = [t for t, in query(c, "SHOW TABLES")]
    require(set(tables) <= {"customers", "employees", "orders", "departments", "empty_log"}, f"unexpected table {tables}")
    return {t: (one_row[1], sorted(query(c, f"SELECT * FROM {t}"), key=repr))
            for t in tables for one_row in query(c, f"SHOW CREATE TABLE {t}")}


def restore(srv, c, root, emit):
    query(c, "DROP TEMPORARY TABLE people, ticket")
    query(c, "DROP TABLE bench, wallet")
    query(c, "CREATE TABLE empty_log (stamp DATETIME PRIMARY KEY) ENGINE=InnoDB")
    baseline = snapshot(c)
    total = one(c, "SELECT SUM(amount) FROM orders")
    require(len(baseline["orders"][1]) == 12, "initial orders")
    pos = query(c, "SHOW MASTER STATUS")[0][:2]
    dump = srv.dir / "orders.sql"
    with dump.open("xb") as out:
        subprocess.run([*srv.client("mariadb-dump"), "--single-transaction", "-B", COMPANY], env=srv.env, stdout=out, check=True, timeout=20)
    digest = hashlib.sha256(dump.read_bytes()).digest()
    require(dump.stat().st_size, "empty dump")
    emit("restore", "dump", 12, total, None)
    query(c, "INSERT INTO orders VALUES (1013,1,'2027-01-01',42,'완료','R13')")
    end = query(c, "SHOW MASTER STATUS")[0][:2]
    require(end[0] == pos[0] and int(end[1]) > int(pos[1]), "binlog continuity")
    query(c, "FLUSH BINARY LOGS")
    goal = snapshot(c)
    emit("restore", "commit", len(goal["orders"][1]), one(c, "SELECT SUM(amount) FROM orders"), None)
    with Server(root) as target:
        require(hashlib.sha256(dump.read_bytes()).digest() == digest, "bad file")
        emit("restore", "hash", None, None, None)
        start = time.monotonic()
        with dump.open("rb") as src:
            subprocess.run(target.client(), env=target.env, stdin=src, check=True, timeout=20)
        elapsed = lambda: round((time.monotonic()-start)*1000, 2)
        emit("restore", "load", None, None, elapsed())
        with closing(target.connect(COMPANY)) as dest:
            require(snapshot(dest) == baseline, "schema/keys/rows")
            emit("restore", "compare", one(dest,"SELECT COUNT(*) FROM orders"), one(dest,"SELECT SUM(amount) FROM orders"), elapsed())
            query(dest, "CREATE USER 'reader'@'localhost'")
            query(dest, f"GRANT SELECT ON {COMPANY}.orders TO 'reader'@'localhost'")
            lookup = "SELECT order_id FROM orders WHERE note='R13'"
            with closing(target.connect(COMPANY, "reader")) as app:
                require(one(app, "SELECT COUNT(*) FROM orders") == '12' and not query(app, lookup), "app read")
                emit("restore", "app", 12, total, elapsed())
            log = srv.dir / "data" / pos[0]
            replay = subprocess.run([srv.usr / "bin/mariadb-binlog", "--no-defaults", "--start-position="+pos[1], "--stop-position="+end[1], log],
                                    env=srv.env, stdout=subprocess.PIPE, check=True, timeout=20)
            subprocess.run(target.client(), input=replay.stdout, env=target.env, check=True, timeout=20)
            require(snapshot(dest) == goal, "point in time recovery")
            with closing(target.connect(COMPANY, "reader")) as app:
                require(query(app, lookup) == [('1013',)], "app after replay")
                emit("restore", "pitr", 13, one(app,"SELECT SUM(amount) FROM orders"), elapsed())
            query(dest, "UPDATE orders SET note='' WHERE order_id=1001")
            require(snapshot(dest) != goal, "same count damage missed")
            query(dest, "UPDATE orders SET note=NULL WHERE order_id=1001")
            require(snapshot(dest) == goal, "restore control")
            query(dest, "DROP TABLE empty_log")
            require(snapshot(dest) != goal and snapshot(c) == goal, "missing empty table or source change")
            emit("restore", "controls", 13, None, None)


def replicate(primary, root, emit):
    # A fresh lineage, one domain. Neither session may use a host default.
    with Server(root, node=102) as replica, closing(primary.connect()) as p, closing(replica.connect()) as r:
        key = secrets.token_hex(24)
        query(p, "CREATE USER 'relay'@'127.0.0.1' IDENTIFIED BY %s", (key,))
        query(p, "GRANT REPLICATION SLAVE ON *.* TO 'relay'@'127.0.0.1'")
        query(p, "CREATE DATABASE lesson")
        query(p, "CREATE TABLE lesson.requests (request_id CHAR(3) PRIMARY KEY) ENGINE=InnoDB")
        query(p, "CREATE TABLE lesson.beat (seq INT PRIMARY KEY) ENGINE=InnoDB")
        query(p, "INSERT INTO lesson.beat VALUES (1)")
        query(r, f"CHANGE MASTER TO MASTER_HOST='127.0.0.1',MASTER_PORT={int(primary.port)},MASTER_USER='relay',"
                 "MASTER_PASSWORD=%s,MASTER_USE_GTID=slave_pos,MASTER_CONNECT_RETRY=1", (key,))
        query(r, "START REPLICA")

        def synced():
            return one(r, "SELECT @@gtid_slave_pos") == one(p, "SELECT @@gtid_binlog_pos")

        def status():
            with r.cursor() as k:
                k.execute("SHOW REPLICA STATUS")
                return dict(zip((v[0] for v in k.description), k.fetchone()))

        until(synced, "initial replication")
        query(r, "STOP REPLICA SQL_THREAD")
        query(p, "START TRANSACTION")
        query(p, "INSERT INTO lesson.requests VALUES ('R13')")
        query(p, "INSERT INTO lesson.beat VALUES (2)")
        query(p, "COMMIT")
        pos = one(p, "SELECT @@gtid_binlog_pos")
        require(pos.startswith("0-101-"), "lineage")
        lookup = "SELECT @@server_id, COUNT(*) FROM lesson.requests WHERE request_id='R13'"
        require(query(p, lookup) == [('101', '1')], "commit")
        until(lambda: status()["Gtid_IO_Pos"] == pos, "receipt")
        for applied in (0, 1):
            if applied:
                query(r, "START REPLICA SQL_THREAD")
                until(synced, "apply")
            s = status()
            with closing(replica.connect()) as reader:
                node, count = query(reader, lookup)[0]
                beat = one(reader, "SELECT MAX(seq) FROM lesson.beat")
            require(s["Slave_IO_Running"] == "Yes" and s["Slave_SQL_Running"] == ("Yes" if applied else "No"),
                    "unexpected thread state")
            require((node, count, beat) == ('102', str(applied), str(applied+1)), "app target and rows")
            emit("replica", pos, s["Gtid_IO_Pos"], one(r, "SELECT @@gtid_slave_pos"), s["Slave_IO_Running"],
                 s["Slave_SQL_Running"], s["Seconds_Behind_Master"], beat, node, count)


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--mariadb", type=Path, required=True)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--replication", action="store_true")
    args = ap.parse_args()
    if args.out.exists() or os.getuid() == 0 or not __debug__:
        ap.error("use an unprivileged account and a new result path")
    if args.replication and os.environ.get("ORDER_PARENT_NET") is None:
        # Map the caller back to an unprivileged UID after bringing up only isolated loopback.
        os.execvpe("unshare", ["unshare", "-Urn", "sh", "-ec",
                    'ip link set lo up; exec unshare -U --map-user=1000 --map-group=1000 "$@"',
                    "order", sys.executable, *sys.argv], dict(os.environ, ORDER_PARENT_NET=os.readlink("/proc/self/ns/net")))

    frames = []
    start = time.monotonic()

    def emit(scene, *values):
        frame = dict(scene=scene, at=int(time.time()*1000), ms=round((time.monotonic()-start)*1000), values=values)
        frames.append(frame)
        print(scene, *values, flush=True)

    signal.signal(signal.SIGTERM, lambda *_: sys.exit(143))
    with Server(args.mariadb, node=103) as srv:
        srv.fresh(["company"])
        with closing(srv.connect(COMPANY)) as c:
            version = one(c, "SELECT VERSION()").split("-")[0]
            require(version.startswith("11.8."), "MariaDB 11.8 required")
            joins(c, emit)
            sessions(srv, c, emit)
            plans(c, emit)
            restore(srv, c, args.mariadb, emit)
    if args.replication:
        with Server(args.mariadb, node=101) as primary:
            replicate(primary, args.mariadb, emit)
    with args.out.open("x", encoding="utf8") as out:
        json.dump(dict(v=1, run=secrets.token_hex(8), engine=version, frames=frames), out, indent=1)


if __name__ == "__main__":
    main()
