"""Root's client on a server talks to that server and to no other. An option file of root (host=, protocol=tcp) or MYSQL_HOST in /etc/environment sent the statements
of a job, passwords and dumps included, over TCP to the address that stood there: seen with the programs of MariaDB 11.8.10. What stands on the command line wins."""
import ast
import re
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
OWN = ("--host=localhost", "--protocol=socket")
# a client program where a command stands: at the start, after | ; & ( { or after a word such as sudo; not a sentence ("mariadb 재시작 실패"), and not
# mariadb-install-db, which starts a server of its own and signs in nowhere
CALL = re.compile(r"(?:^|[|;&({]\s*|\b(?:sudo|env|nohup|then|do|else|exec)\s+)(?:/[\w./-]+/)?((?:mariadb|mysql)(?!-install-db|d\b)(?:-?[a-z]+)?(?:$|\s+(?![가-힣])[^|;>)]*))")


def _commands():
    """Every call of a client program in the code: (file, line, text). In an f-string, {adapter.OWN_SOCKET} is written out and other fields become «»."""
    from dboc.mariadb import adapter
    for path in sorted((ROOT / "dboc").rglob("*.py")):
        tree = ast.parse(path.read_text())
        inside = {id(v) for n in ast.walk(tree) if isinstance(n, ast.JoinedStr) for v in ast.walk(n) if v is not n}
        docs = {id(n.body[0].value) for n in ast.walk(tree) if isinstance(n, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and n.body and isinstance(n.body[0], ast.Expr)}
        for n in ast.walk(tree):
            if id(n) in inside or id(n) in docs:
                continue
            if isinstance(n, ast.JoinedStr):
                text = "".join(v.value if isinstance(v, ast.Constant) else getattr(adapter, "OWN_SOCKET", "«»") if ast.unparse(v.value).endswith("OWN_SOCKET") else "«»" for v in n.values)
            elif isinstance(n, ast.Constant) and isinstance(n.value, str):
                text = n.value
            else:
                continue
            for m in CALL.finditer(text):
                if m[0].strip() != text.strip() or " " in m[1].strip():        # a name on its own is a package, a service, an account
                    yield path.relative_to(ROOT).as_posix(), n.lineno, m[1].strip()


# text that a person reads (a plan, a manifest), not a command
SHOWN = re.compile(r"mariadb-dump --single-transaction (--gtid --master-data=2 \(DB|--routines --events --triggers --hex-blob \(DB)|mariadb «» PID=")


def _loose(found):
    """The calls that could reach another server. The last option wins, so there is one host and one protocol, and they are the right ones. ProxySQL's admin port
    has no socket: only there an address stands on the command line, and it is this server's own."""
    out = []
    for path, line, text in found:
        words = [w for w in text.split() if re.match(r"--(ho|prot)|-h", w)]
        if words != list(OWN) and not (path == "dboc/proxysql/jobs.py" and words == ["-h127.0.0.1"] and "-P«»" in text.split()):
            out.append((path, line, text))
    return out


def _calls():
    return [c for c in _commands() if not SHOWN.match(c[2])]


def test_every_client_on_a_server_is_told_to_stay_on_its_own_socket():
    found = _calls()
    assert len(found) >= 13, found            # the search itself still finds them
    assert not _loose(found), "\n".join(map(str, _loose(found)))


@pytest.mark.parametrize("text", ["mariadb --batch", "gunzip -c | mariadb  --batch", "mariadb shop -e 'SELECT 1'", "/usr/bin/mariadb --batch", "mysql --batch", "mysqldump --databases a", "mariadb-check -A",
                                  "x; mariadb-upgrade", "sudo mysqladmin shutdown", "mariadb -h127.0.0.1 -P1 --batch", "mariadb --host=localhost --protocol=socket --host=10.0.0.1 --batch", "mariadb --protocol=socket"])
def test_the_search_sees_a_call_without_it(text):
    m = CALL.search(text)
    assert m and _loose([("dboc/mariadb/service.py", 1, m[1])])


@pytest.mark.parametrize("name", ["deploy.local_sql", "replication._admin_over_ssh"])
def test_the_command_that_runs(name):
    import asyncio
    from types import SimpleNamespace
    from dboc.mariadb import deploy, replication
    ran = []

    class Conn:
        async def __aenter__(self): return self
        async def __aexit__(self, *_): pass

        async def run(self, command, **k):
            ran.append((command, k["input"]))
            return SimpleNamespace(ok=True, stdout="", stderr="")

    async def ssh(*_a, **_k): return Conn()
    ctx = SimpleNamespace(log=lambda *_: None, ssh=ssh, db=SimpleNamespace(one=lambda *_: {"id": 1}), engine=SimpleNamespace(ssh=SimpleNamespace(connect=ssh)))
    if name.startswith("deploy"):
        asyncio.run(deploy.local_sql(ctx, "SET @a=1;"))
    else:
        asyncio.run(replication._admin_over_ssh(ctx, {"host_name": "db-01", "host_id": 1, "port": 3307}, ["SET @a=1"]))
    (command, text), = ran
    assert set(OWN) <= set(command.split("; esac; ")[-1].split()) and text == "SET @a=1;" + ("\n" if name.startswith("rep") else "")
    assert "--no-defaults" not in command      # root's password can stand in its option file


SH = r"""#!/bin/sh
# stands in for the client: says which port it has reached, and writes down what it was given
case "$*" in *"SELECT @@port"*) [ -z "$REACHED" ] && { echo "ERROR 1045" >&2; exit 1; }; cat; echo "$REACHED"; exit 0;; esac
echo "$0 $*" | sed 's#.*/##' >> "$LOG"; cat >> "$LOG"
"""


@pytest.mark.parametrize("reached, sent", [("3307", True), ("", True), ("3306", False)])
def test_nothing_is_sent_to_another_server_of_the_same_machine(tmp_path, reached, sent):
    """Two servers on one machine: the socket can be the other one's, and a restore went into it. When the question itself gets no answer, the command goes on and says why it fails."""
    from dboc.mariadb import adapter
    from dboc.ssh import q
    (tmp_path / "mariadb").write_text(SH)
    (tmp_path / "mariadb").chmod(0o755)
    load = f"set -o pipefail; {adapter.own_server(3307)}cat | mariadb --batch {adapter.OWN_SOCKET}"
    r = subprocess.run(["sh", "-c", f"bash -c {q(load)}"], input="INSERT 1;\n", text=True, capture_output=True, env={"PATH": f"{tmp_path}:/usr/bin:/bin", "LOG": str(tmp_path / "log"), "REACHED": reached, "LC_ALL": "C.UTF-8"})
    log = (tmp_path / "log").read_text() if (tmp_path / "log").exists() else ""
    if sent:
        assert r.returncode == 0 and log.endswith("INSERT 1;\n"), r
    else:
        assert r.returncode == 1 and not log and "포트 3306" in r.stderr and "포트 3307" in r.stderr and "socket=" in r.stderr


def test_who_asks_first():
    """Every job that reads or writes a server in use asks; not the deploy (no other server can be there) nor the restore check (its own server, by its own socket)."""
    src = {p: (ROOT / "dboc/mariadb" / p).read_text() for p in ("replication.py", "backup.py")}
    assert src["replication.py"].count("adapter.own_server(") == 3 and src["backup.py"].count("adapter.own_server(") == 2
