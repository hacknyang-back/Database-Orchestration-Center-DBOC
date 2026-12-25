"""Root's client on a server talks to that server and to no other. An option file of root (host=, protocol=tcp) or MYSQL_HOST in /etc/environment sent the statements
of a job, passwords and dumps included, over TCP to the address that stood there: seen with the programs of MariaDB 11.8.10. What stands on the command line wins."""
import ast
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
OWN = ("--host=localhost", "--protocol=socket")
# not "systemctl show mariadb -p …" or "journalctl -u mariadb -n …"
CALL = re.compile(r"(?<![\w/.-])(?<!show )(?<!-u )mariadb(?:-dump|-admin)? (?=-)[^|;>]*")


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
                yield path.relative_to(ROOT).as_posix(), n.lineno, m[0]


# text that a person reads (a plan, a manifest), not a command
SHOWN = re.compile(r"mariadb-dump --single-transaction (--gtid --master-data=2 \(DB|--routines --events --triggers --hex-blob \(DB)")


def test_every_client_on_a_server_is_told_to_stay_on_its_own_socket():
    found = [c for c in _commands() if not SHOWN.match(c[2])]
    assert len(found) >= 13, found            # the search itself still finds them
    # ProxySQL's admin port has no socket: there the address stands on the command line, and is this server's own
    loose = [c for c in found if not (set(OWN) <= set(c[2].split()) or "-h127.0.0.1" in c[2].split())]
    assert not loose, "\n".join(map(str, loose))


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
        asyncio.run(replication._admin_over_ssh(ctx, {"host_name": "db-01", "host_id": 1}, ["SET @a=1"]))
    (command, text), = ran
    assert set(OWN) <= set(command.split()) and text == "SET @a=1;" + ("\n" if name.startswith("rep") else "")
    assert "--no-defaults" not in command      # root's password can stand in its option file
