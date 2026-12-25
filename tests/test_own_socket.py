"""Root's client on a server talks to that server and to no other. An option file of root (host=, protocol=tcp) or MYSQL_HOST in /etc/environment sent the statements
of a job, passwords and dumps included, over TCP to the address that stood there: seen with the programs of MariaDB 11.8.10. What stands on the command line wins."""
import ast
import re
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
OWN = ("--host=localhost", "--protocol=socket")
# a client program where a command stands: at the start of a line, after | ; & ( { ! ` ' " or X=y, or after a word such as sudo; not a sentence
# ("mariadb 재시작 실패"), and not mariadb-install-db, which starts a server of its own and signs in nowhere. A program whose name is put together or
# stands in a variable is not seen.
CALL = re.compile(r"(?m)(?:^\s*|[|;&({!`'\"]\s*|\b[A-Z_]+=\S*\s+|\b(?:sudo|env|nohup|nice|xargs|if|while|then|do|else|exec|timeout\s+\S+)\s+)(?:/[\w./-]+/)?((?:mariadb|mysql)(?!-install-db|-server|d\b)(?:-?[a-z]+)?(?:$|\s+(?![가-힣])[^|;>)]*))")


def _field(code, adapter):
    """What stands for a field of an f-string: the socket options as they are, own_server(…) as "<ASKED: port>; " (it ends a command), anything else as «»."""
    if m := re.fullmatch(r"(?:adapter\.)?own_server\((.*)\)", code):
        return f"<ASKED: {m[1]}>; "
    return adapter.OWN_SOCKET if code.endswith("OWN_SOCKET") else "«»"


def _commands():
    """Every call of a client program in the code: (file, line, text, what stands before it in the same string)."""
    from dboc.mariadb import adapter
    for path in sorted((ROOT / "dboc").rglob("*.py")):
        tree = ast.parse(path.read_text())
        inside = {id(v) for n in ast.walk(tree) if isinstance(n, ast.JoinedStr) for v in ast.walk(n) if v is not n}
        docs = {id(n.body[0].value) for n in ast.walk(tree) if isinstance(n, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and n.body and isinstance(n.body[0], ast.Expr)}
        for n in ast.walk(tree):
            if id(n) in inside or id(n) in docs:
                continue
            if isinstance(n, ast.JoinedStr):
                text = "".join(v.value if isinstance(v, ast.Constant) else _field(ast.unparse(v.value), adapter) for v in n.values)
            elif isinstance(n, ast.Constant) and isinstance(n.value, str):
                text = n.value
            else:
                continue
            for m in CALL.finditer(text):
                if m[0].strip() != text.strip() or " " in m[1].strip():        # a name on its own is a package, a service, an account
                    yield path.relative_to(ROOT).as_posix(), n.lineno, m[1].strip(), text[:m.start(1)]


# text that a person reads (a plan, a manifest), not a command
SHOWN = re.compile(r"mariadb-dump --single-transaction (--gtid --master-data=2 \(DB|--routines --events --triggers --hex-blob \(DB)|mariadb «» PID=")


def _loose(found):
    """The calls that could reach another server. The last option wins, so there is one host and one protocol, and they are the right ones. ProxySQL's admin port
    has no socket: only there an address stands on the command line, and it is this server's own."""
    out = []
    for path, line, text, *_ in found:
        words = [w for w in text.split() if re.match(r"--(ho|prot)|-[A-Za-z]*h", w)]
        if words != list(OWN) and not (path == "dboc/proxysql/jobs.py" and words == ["-h127.0.0.1"] and "-P«»" in text.split()):
            out.append((path, line, text))
    return out


def _calls():
    return [c for c in _commands() if not SHOWN.match(c[2])]


def test_every_client_on_a_server_is_told_to_stay_on_its_own_socket():
    found = _calls()
    assert len(found) >= 15 and sum(c[2].startswith("mariadb-dump ") for c in found) == 2, found            # the search itself still finds them, the dumps too
    assert not _loose(found), "\n".join(map(str, _loose(found)))


@pytest.mark.parametrize("text", ["mariadb --batch", "gunzip -c | mariadb  --batch", "mariadb shop -e 'SELECT 1'", "/usr/bin/mariadb --batch", "mysql --batch", "mysqldump --databases a", "mariadb-check -A",
                                  "x; mariadb-upgrade", "sudo mysqladmin shutdown", "mariadb -h127.0.0.1 -P1 --batch", "mariadb --host=localhost --protocol=socket --host=10.0.0.1 --batch", "mariadb --protocol=socket",
                                  "set -e\nmariadb --batch", "x=`mariadb -e 'SELECT 1'`", "timeout 5 mariadb --batch", "nice mariadb-dump a", "xargs mariadb -e", "if mariadb -e 'SELECT 1'; then", "! mariadb -e 'SELECT 1'",
                                  "LC_ALL=C mariadb --batch", "bash -c 'mariadb --batch'", "mariadb --host=localhost --protocol=socket -Bh10.0.0.1", "<ASKED: port>; mariadb-dump --databases a"])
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


# what the client of MariaDB 11.8.10 prints for the question, with --batch --skip-column-names on the command line and this option in root's [mysql] or [client]
ECHO = "SELECT CONCAT('dboc-port=',@@port,'.')"
PRINTED = {
    "none": "dboc-port=@.",
    "table": "+----------------+\n| dboc-port=@. |\n+----------------+",
    "vertical": "*************************** 1. row ***************************\ndboc-port=@.",
    "verbose": f"--------------\n{ECHO}\n--------------\n\ndboc-port=@.",
    "html": "<TABLE BORDER=1><TR><TD>dboc-port=@.</TD></TR></TABLE>",
    "xml": f'<?xml version="1.0"?>\n\n<resultset statement="{ECHO}\n" xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance">\n  <row>\n\t<field name="{ECHO[7:]}">dboc-port=@.</field>\n  </row>\n</resultset>',
    "tee": "Logging to file '/root/3306.log'\ndboc-port=@.",
}
SH = r"""#!/bin/sh
# stands in for the client: says which port it has reached, and writes down what it was given
case "$*" in *@@port*) cat; echo "$*" > "$LOG.asked"; [ -z "$REACHED" ] && { echo "$PRINTED"; echo "ERROR 1045" >&2; exit 1; }; echo "$PRINTED"; exit 0;; esac
echo "$0 $*" | sed 's#.*/##' >> "$LOG"; cat >> "$LOG"
"""


@pytest.fixture
def client(tmp_path):
    """Runs a command as SSHConnection does on a server where root's client reaches the DB of port `reached` (none: it cannot sign in)."""
    from dboc.ssh import q
    (tmp_path / "mariadb").write_text(SH)
    (tmp_path / "mariadb").chmod(0o755)
    log = tmp_path / "log"

    def run(command, reached, how="none", feed=b"INSERT 1;\n"):
        log.unlink(missing_ok=True)
        printed = PRINTED[how].replace("@.", reached + ".") if reached else "Logging to file '/root/3306.log'" if how == "tee" else ""
        p = subprocess.Popen(["sh", "-c", f"bash -c {q(command)}"], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                             env={"PATH": f"{tmp_path}:/usr/bin:/bin", "LOG": str(log), "REACHED": reached, "PRINTED": printed, "LC_ALL": "C.UTF-8"})
        p.stdin.write(feed)              # as upload() does: when the other side has gone, this fails and its message is lost
        p.stdin.close()
        err = p.stderr.read().decode()
        p.stdout.close(), p.stderr.close()
        return p.wait(timeout=30), err, log.read_text() if log.exists() else ""
    run.asked = lambda: (tmp_path / "log.asked").read_text()
    return run


def _in_code(file, start):
    """The command as the job writes it: the f-string of that file which starts so, with port 3307 for the server's own."""
    from dboc.mariadb import adapter
    from dboc.ssh import q
    where = {"adapter": adapter, "q": q, "prim": lambda: {"port": 3307}, "me": lambda: {"port": 3307}, "source": {"port": 3307}, "d": "shop", "dbs": ["shop"]}
    tree = ast.parse((ROOT / "dboc/mariadb" / file).read_text())
    found = [n.value for n in ast.walk(tree) if isinstance(n, ast.Assign) and ast.unparse(n.targets[0]) == start and "own_server(" in ast.unparse(n.value)]
    assert len(found) == 1
    return eval(compile(ast.Expression(found[0]), file, "eval"), where)


def _load(file="backup.py"):
    return _in_code(file, "load").replace("gunzip -c", "cat")


@pytest.mark.parametrize("how", PRINTED)
def test_the_right_server_is_not_refused_whatever_the_output_looks_like(client, how):
    """`table`, `verbose` or `tee` in root's option file changed what the client prints, and a good server was taken for another one."""
    code, err, log = client(_load(), "3307", how)
    assert code == 0 and log.endswith("INSERT 1;\n") and not err, err


@pytest.mark.parametrize("how", PRINTED)
@pytest.mark.parametrize("reached", ["3306", "33070", "330", "13307"])
def test_nothing_is_sent_to_another_server_of_the_same_machine(client, reached, how):
    """Two servers on one machine: the socket can be the other one's, and a restore went into it."""
    code, err, log = client(_load(), reached, how)
    assert code == 1 and not log and f"포트 {reached}의 DB" in err and "포트 3307" in err and "socket=" in err, err


@pytest.mark.parametrize("how", ["none", "tee"])
def test_a_question_without_an_answer_stops_nothing(client, how):
    """The password can stand where only the dump program reads it. The command itself says why it fails."""
    code, _, log = client(_load(), "", how)
    assert code == 0 and log.endswith("INSERT 1;\n")


def test_the_reason_arrives_when_the_file_is_large(client):
    """The Controller is still sending: when the server stopped at once, sending broke off and the reason was lost."""
    code, err, log = client(_load(), "3306", feed=b"INSERT 1;\n" * 500_000)
    assert code == 1 and not log and "할 일" in err


def test_the_question_itself_stays_on_the_socket(client):
    client(_load(), "3307")
    asked = client.asked().split()
    assert set(OWN) <= set(asked) and "--skip-ssl" in asked        # a server without TLS answers too
    assert client.asked().strip().endswith("-e " + ECHO)               # with both marks: a table has a border after the number


def test_the_seed_of_a_replica_stops_too(client):
    assert client(_load("replication.py"), "3306")[0::2] == (1, "")
    code, _, log = client(_load("replication.py"), "3307")
    assert code == 0 and log.endswith("SET SESSION sql_log_bin=0;\nINSERT 1;\n")


@pytest.mark.parametrize("file", ["backup.py", "replication.py"])
def test_a_dump_stops_at_once_and_does_not_wait_for_input(client, tmp_path, file):
    """Nothing is sent on standard input during a download, and it stays open: whoever reads it waits for an hour."""
    from dboc.ssh import q
    (tmp_path / "mariadb-dump").write_text("#!/bin/sh\necho DUMPED\n")
    (tmp_path / "mariadb-dump").chmod(0o755)
    for reached, code in (("3306", 1), ("3307", 0)):
        p = subprocess.Popen(["sh", "-c", f"bash -c {q(_in_code(file, 'cmd').replace('gzip -c', 'cat'))}"], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                             env={"PATH": f"{tmp_path}:/usr/bin:/bin", "LOG": str(tmp_path / "log"), "REACHED": reached, "PRINTED": f"dboc-port={reached}.", "LC_ALL": "C.UTF-8"})
        try:
            assert p.wait(timeout=10) == code
            assert (p.stdout.read(), "할 일" in p.stderr.read().decode()) == ((b"", True) if code else (b"DUMPED\n", False))
        finally:
            p.kill(), p.stdin.close(), p.stdout.close(), p.stderr.close()


def test_who_asks_first():
    """Every job that reads or writes a server in use asks before it, and for the port of the server that it is about; not the deploy (no other server can be there)
    nor the restore check (its own server, by its own socket)."""
    asked = [(p.split("/")[-1], text.split()[0], re.findall(r"<ASKED: (.*?)>; ", before)) for p, _, text, before in _calls()
             if p.startswith("dboc/mariadb/") and "--no-defaults" not in text and "@@port" not in text]
    assert sorted(asked) == [("backup.py", "mariadb", ["prim()['port'], loading=True"]), ("backup.py", "mariadb-dump", ["source['port']"]), ("deploy.py", "mariadb", []),
                             ("replication.py", "mariadb", []), ("replication.py", "mariadb", ["me()['port'], loading=True"]), ("replication.py", "mariadb-dump", ["source['port']"])]
    assert "adapter.own_server(m[\"port\"]) + SOCKET" in (ROOT / "dboc/mariadb/replication.py").read_text()        # the one without a question above
