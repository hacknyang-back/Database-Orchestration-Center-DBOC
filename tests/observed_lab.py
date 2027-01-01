"""Check a live collector and an HTTPS UI against three disposable MariaDB processes.

Run from a checkout as an ordinary user with the same dependencies as
controller_course.py and scripts/real_nodes.py. No external target is accepted.
"""
import argparse
import os
import secrets
import socket
import sys
import tempfile
from contextlib import ExitStack
from pathlib import Path
from types import SimpleNamespace

from controller_course import ROOT, controller, session, sync_playwright

sys.path.insert(0, str(ROOT / "scripts"))
import real_nodes as nodes  # noqa: E402


def sequence(gtid):
    domain, source, number = map(int, gtid.split("-"))
    assert domain == 0 and source == 1001
    return number


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mariadb", type=Path, required=True)
    args = parser.parse_args()
    if not __debug__ or not (args.mariadb / "usr/sbin/mariadbd").is_file():
        parser.error("use normal Python and the unpacked MariaDB 11.8 directory")
    if os.getuid() != 0:
        env = {k: v for k, v in os.environ.items() if not k.startswith("DBOC_")}
        env["LAB_CALLER_NET"] = os.readlink("/proc/self/ns/net")
        os.execvpe("unshare", ["unshare", "-Urnmpf", "--mount-proc", "--kill-child",
                               sys.executable, *sys.argv], env)
    if (os.getpid() != 1 or socket.if_nameindex() != [(1, "lo")] or
            int(Path("/proc/self/uid_map").read_text().split()[1]) == 0 or
            os.environ.get("LAB_CALLER_NET", os.readlink("/proc/self/ns/net")) == os.readlink("/proc/self/ns/net")):
        parser.error("use a non-root caller and a new user, PID and network namespace")
    with tempfile.TemporaryDirectory(prefix="dboc-live-") as tmp:
        base = Path(tmp)
        lab = nodes.Lab(SimpleNamespace(code=str(ROOT), mariadb=str(args.mariadb.resolve())), base)
        try:
            # The two harnesses use different names for the same disposable state.
            (base / "state").symlink_to(base / "data")
            (base / "key").symlink_to(base / "master.key")
            lab.collect()
            with ExitStack() as stack:
                with socket.socket() as sock:
                    sock.bind(("127.0.0.1", 0))
                    port = sock.getsockname()[1]
                cred = dict(username="learner", password=secrets.token_urlsafe(24) + "!Aa8")
                srv = stack.enter_context(controller(ROOT, base, port, cred))
                pw = stack.enter_context(sync_playwright())
                browser = pw.chromium.launch(args=["--ignore-certificate-errors-spki-list=" + srv[1].pin])
                stack.callback(browser.close)
                errors = []
                compare(session(browser, srv, errors), srv[0], lab.sql)
                assert not errors, errors
        finally:
            lab.close()
            for child in [*lab.apps, *lab.procs.values()]:
                child.wait(10)


def compare(ctx, home, sql):
    p = ctx.new_page()
    p.goto(home + "#/hosts/1")
    box = p.locator("[data-observe]")
    box.locator("summary").click()
    p.wait_for_function("!!document.querySelector('[data-observe]')?.onclick")
    box.locator('[data-compare=pin]').click()
    out = box.locator("output")
    out.locator("table").wait_for()
    assert "DB #1001" in out.inner_text()

    def value(col):
        row = out.locator("tr").filter(has=p.locator("th", has_text="gtid_binlog_pos"))
        return row.locator("td").nth(col).inner_text().split()[-1]

    # Other app sessions keep writing. Bound the position and check the actual
    # request key separately instead of attributing a GTID difference to R13.
    gt = "SELECT @@global.gtid_binlog_pos"
    was = value(0)
    before = sql("db-01", gt)
    assert sequence(was) <= sequence(before)
    sql("db-01", "INSERT INTO shop.orders(id,node) VALUES ('R13','db-01')")
    after = sql("db-01", gt)
    assert sequence(before) < sequence(after)
    for _ in range(35):
        response = ctx.request.get(home + "api/hosts/1")
        assert response.ok
        current = response.json()["observations"]["mariadb"]["value"]["gtid_binlog_pos"]
        if sequence(current) >= sequence(after):
            break
        p.wait_for_timeout(600)
    else:
        raise AssertionError("no fresh collection")
    box.locator('[data-compare=again]').click()
    out.locator("table").wait_for()
    now = value(1)
    assert was == value(0) and sequence(after) <= sequence(now)
    assert "변경 · " + now in out.inner_text()
    for name in nodes.NAMES:
        assert sql(name, "SELECT COUNT(*) FROM shop.orders WHERE id='R13'") == "1"
    print("SQL collector and HTTPS", was, "->", now, "R13 present on all three instances", flush=True)


if __name__ == "__main__":
    main()
