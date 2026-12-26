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
    return adapter.OWN_SOCKET if code.endswith("OWN_SOCKET") else "@SQL" if code.endswith("ONLY_SQL") else "«»"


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


# text that a person reads (a plan, a manifest), not a command; and the one that connects to nothing
SHOWN = re.compile(r"mariadb-dump --single-transaction (--gtid --master-data=2 \(DB|--routines --events --triggers --hex-blob \(DB)|mariadb «» PID=|mariadb-dump --print-defaults")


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
    assert len(found) == 14 and sum(c[2].startswith("mariadb-dump ") for c in found) == 3, found            # the search itself finds every one, the dumps too (16 until 1.3.2: three calls of backup.compare became one)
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
    from dboc.mariadb import adapter, deploy, replication
    ran = []

    class Conn:
        async def __aenter__(self): return self
        async def __aexit__(self, *_): pass

        async def run(self, command, **k):
            ran.append((command, k["input"]))
            return SimpleNamespace(ok=True, stdout="", stderr="")

    async def ssh(*_a, **_k): return Conn()
    ctx = SimpleNamespace(log=lambda *_: None, ssh=ssh, params={"port": 3307, "server_id": 7}, db=SimpleNamespace(one=lambda *_: {"id": 1}), engine=SimpleNamespace(ssh=SimpleNamespace(connect=ssh)))
    if name.startswith("deploy"):
        asyncio.run(deploy.local_sql(ctx, "SET @a=1;"))
    else:
        asyncio.run(replication._admin_over_ssh(ctx, {"host_name": "db-01", "host_id": 1, "port": 3307}, ["SET @a=1"]))
    (command, text), = ran
    assert set(OWN) <= set(command.split("; esac; ")[-1].split()) and " $t " in command.split("; esac; ")[-1] and adapter.own_server(3307) in command and text.removeprefix("EXECUTE IMMEDIATE IF(@@server_id=7,'DO 0',CONCAT('dboc-other-server ',@@server_id));\n") == "SET @a=1;" + ("\n" if name.startswith("rep") else "")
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
# stands in for both programs: signs in as this server allows (TLS: any, required, none), says which port it has reached, and writes down what it was given
me=$(basename "$0"); in=; [ "$me" = mariadb ] && in=$(cat)
kind=run; case "$*$in" in *dboc-port=*|*GLOBAL_VARIABLES*) kind=ask;; esac
echo "$me $*" >> "$LOG.$kind"
case " $* " in *" --skip-ssl "*) tls=no;; *) tls=yes;; esac
if [ -z "$REACHED" ] || [ "$TLS$tls" = requiredno ] || [ "$TLS$tls" = noneyes ]; then echo "ERROR 1045 (28000): Access denied" >&2; exit 1; fi
if [ "$kind" = ask ]; then
  if [ "$me" = mariadb ]; then echo "$PRINTED"; else echo "INSERT INTO \`GLOBAL_VARIABLES\` VALUES ('REPORT_PORT','1'),('PORT','$REACHED'),('PORT_X','2');"; fi
elif [ "$me" = mariadb ]; then echo "$in" >> "$LOG"; else echo DUMPED; fi
"""


@pytest.fixture
def client(tmp_path):
    """Runs a command as SSHConnection does on a server where root's programs reach the DB of port `reached` (none: they cannot sign in)."""
    from dboc.ssh import q
    for name in ("mariadb", "mariadb-dump"):
        (tmp_path / name).write_text(SH.replace("#!/bin/sh\n", '#!/bin/sh\n[ "$1" = --print-defaults ] && exit 0\n', 1))        # it tells its options and connects to nothing
        (tmp_path / name).chmod(0o755)
    log = tmp_path / "log"

    def run(command, reached, how="none", feed=b"INSERT 1;\n", tls="any", close=True):
        for f in tmp_path.glob("log*"):
            f.unlink()
        printed = PRINTED[how].replace("@.", reached + ".")
        p = subprocess.Popen(["sh", "-c", f"bash -c {q(command)}"], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                             env={"PATH": f"{tmp_path}:/usr/bin:/bin", "LOG": str(log), "REACHED": reached, "PRINTED": printed, "TLS": tls, "LC_ALL": "C.UTF-8"})
        try:
            if close:
                p.stdin.write(feed)      # as upload() does: when the other side has gone, this fails
                p.stdin.close()
            code = p.wait(timeout=10)
            run.out = p.stdout.read()
            return code, p.stderr.read().decode(), log.read_text() if log.exists() else ""
        finally:
            p.kill(), p.stdout.close(), p.stderr.close()
            if not p.stdin.closed:
                p.stdin.close()
    run.said = lambda kind: (tmp_path / f"log.{kind}").read_text().splitlines() if (tmp_path / f"log.{kind}").exists() else []
    return run


def _in_code(file, start):
    """The command as the job writes it: the f-string of that file which starts so, with port 3307 for the server's own."""
    from dboc.mariadb import adapter, dumpfile
    from dboc.ssh import q
    where = {"adapter": adapter, "dumpfile": dumpfile, "q": q, "prim": lambda: {"port": 3307}, "me": lambda: {"port": 3307}, "source": {"port": 3307}, "d": "shop", "dbs": ["shop"]}
    tree = ast.parse((ROOT / "dboc/mariadb" / file).read_text())
    found = [n.value for n in ast.walk(tree) if isinstance(n, ast.Assign) and ast.unparse(n.targets[0]) == start and "own_server(" in ast.unparse(n.value)]
    assert len(found) == 1
    return eval(compile(ast.Expression(found[0]), file, "eval"), where).replace("gunzip -c", "cat").replace("gzip -c", "cat")


def _load(file="backup.py"):
    return _in_code(file, "load")


def _why(err):
    from dboc.mariadb import adapter
    return adapter.socket_reason(err, 3307)


@pytest.mark.parametrize("how", PRINTED)
def test_the_right_server_is_not_refused_whatever_the_output_looks_like(client, how):
    """`table`, `verbose` or `tee` in root's option file changed what the client prints, and a good server was taken for another one."""
    code, err, log = client(_load(), "3307", how)
    assert code == 0 and log.endswith("INSERT 1;\n") and not err and _why(err) is None, err


@pytest.mark.parametrize("how", PRINTED)
@pytest.mark.parametrize("reached", ["3306", "33070", "330", "13307"])
def test_nothing_is_sent_to_another_server_of_the_same_machine(client, reached, how):
    """Two servers on one machine: the socket can be the other one's, and a restore went into it."""
    code, err, log = client(_load(), reached, how)
    why, action = _why(err)
    assert code == 1 and not log and f"포트 {reached}의 DB" in why and "포트 3307" in why and "socket=" in action, err


@pytest.mark.parametrize("file", ["backup.py", "replication.py"])
@pytest.mark.parametrize("name", ["load", "cmd"])
@pytest.mark.parametrize("tls", ["any", "required", "none"])
def test_the_question_and_the_command_sign_in_the_same_way(client, file, name, tls):
    """A root that must use TLS did not answer the question, which was asked without, and the restore went to that server all the same. A server without TLS answered,
    and then the dump failed. What the answer came with is what the command gets."""
    command = _in_code(file, name)
    code, err, _ = client(command, "3307", tls=tls)
    asked, (ran,) = client.said("ask"), client.said("run")
    program = "mariadb" if name == "load" else "mariadb-dump"
    assert code == 0 and not err and {x.split()[0] for x in (*asked, ran)} == {program}, err
    assert ("--skip-ssl" in ran.split()) == ("--skip-ssl" in asked[-1].split()) == (tls != "required")
    code, err, log = client(command, "3306", tls=tls)
    assert code == 1 and not log and not client.said("run") and "포트 3306의 DB" in _why(err)[0], err


@pytest.mark.parametrize("name", ["load", "cmd"])
def test_without_an_answer_nothing_runs_and_the_program_s_own_words_arrive(client, name):
    code, err, log = client(_in_code("backup.py", name), "")
    why, action = _why(err)
    assert code == 1 and not log and not client.said("run") and "확인하지 못해" in why and "ERROR 1045 (28000): Access denied" in action


def test_the_question_of_the_dump_locks_nothing(client):
    """With master-data in root's [mysqldump], a dump without --single-transaction takes a lock on every table and waits for the longest write; the writes that come
    after it wait as well."""
    for file in ("backup.py", "replication.py"):
        client(_in_code(file, "cmd"), "3307")
        assert all("--single-transaction" in x.split() for x in client.said("ask") + client.said("run"))


def test_both_answers_arrive_when_neither_way_goes(client):
    """On a server without TLS the second try only says that TLS is missing. That the password is wrong was said by the first."""
    client("true", "")
    command = _in_code("backup.py", "load")
    code, err, _ = client(command, "")
    assert code == 1 and err.count("ERROR 1045") == 2, err


def test_the_question_takes_the_way_of_the_input():
    """execute= or one-database in root's [mysql] makes the client pass over what it is given; asked in the same way, it gives no answer, and the job stops
    instead of reporting a restore that did not happen."""
    from dboc.mariadb import adapter
    text = adapter.own_server(3307)
    assert " -e " not in text and "--execute" not in text and "USE information_schema;" in text and "| mariadb " in text


def test_the_reason_arrives_when_the_file_is_large(client):
    """The Controller is still sending: when the server stopped at once, sending broke off and the reason was lost."""
    code, err, log = client(_load(), "3306", feed=b"INSERT 1;\n" * 500_000)
    assert code == 1 and not log and _why(err)


@pytest.mark.parametrize("name", ["load", "cmd"])
def test_the_question_itself_stays_on_the_socket(client, name):
    client(_in_code("backup.py", name), "3307")
    assert client.said("ask") and all(set(OWN) <= set(a.split()) for a in client.said("ask"))


def test_the_seed_of_a_replica(client):
    code, _, log = client(_load("replication.py"), "3307")
    assert code == 0 and log.endswith("SET SESSION sql_log_bin=0;\nINSERT 1;\n")


@pytest.mark.parametrize("file", ["backup.py", "replication.py"])
def test_a_dump_does_not_wait_for_input(client, file):
    """Nothing is sent on standard input during a download, and it stays open: whoever reads it waits for an hour."""
    assert client(_in_code(file, "cmd"), "3306", close=False)[0] == 1 and client.out == b""
    assert client(_in_code(file, "cmd"), "3307", close=False)[0] == 0 and client.out == b"DUMPED\n"


def test_a_file_is_given_to_the_client_as_sql_and_nothing_else():
    """The client obeys lines of its own in what it is given: \\! runs a command and LOAD DATA LOCAL reads a file, as root of this server. --skip-force: an error ends it."""
    only = {"--binary-mode", "--local-infile=0", "--skip-force"}
    given = [t for _, _, t, before in _calls() if before.rstrip().endswith("|")] + [t for p, _, t, _ in _calls() if p.endswith("replication.py") and "--default-character-set" in t and "dump" not in t]
    assert len(given) >= 5, given
    from dboc.mariadb import adapter
    assert only <= set(adapter.ONLY_SQL.split()) and all("@SQL" in t or only <= set(t.split()) for t in given), given


def test_who_asks_first():
    """Every job that reads or writes a server in use asks before it, and for the port of the server that it is about; not the
    restore check (its own server, by its own socket)."""
    asked = [(p.split("/")[-1], text.split()[0], re.findall(r"<ASKED: (.*?)>; ", before)) for p, _, text, before in _calls()
             if p.startswith("dboc/mariadb/") and "--no-defaults" not in text and not p.endswith("adapter.py")]
    assert sorted(asked) == [("backup.py", "mariadb", ["prim()['port'], loading=True"]), ("backup.py", "mariadb-dump", ["source['port'], 'mariadb-dump'"]), ("deploy.py", "mariadb", ["ctx.params['port']"]),
                             ("replication.py", "mariadb", []), ("replication.py", "mariadb", ["me()['port'], loading=True"]), ("replication.py", "mariadb-dump", ["source['port'], 'mariadb-dump'"])]
    assert "adapter.own_server(m[\"port\"]) + SOCKET" in (ROOT / "dboc/mariadb/replication.py").read_text()        # the one without a question above


# ---- the deploy ------------------------------------------------------------------------------------------------------------------

def _deploy(client, reached, changed=True, sent=None, refuses=None, **k):
    """The steps of a deploy that send SQL, on a server where root's client reaches the DB of port `reached`; the new DB has 3307."""
    import asyncio
    from types import SimpleNamespace
    from dboc.jobs import StepFailed
    from dboc.mariadb import deploy
    done, store = [], {}

    async def run(command, *, input=None, **_):
        if input and sent is not None:
            sent.append((command[-20:], input))
        if input and refuses:
            return SimpleNamespace(ok=False, stdout="", stderr=refuses)
        if command.startswith(("systemctl", "ss ", "journalctl")):
            done.append(command)
            return SimpleNamespace(ok=True, stdout="0.0.0.0" if command.startswith("ss ") else "active\n", stderr="")
        code, err, log = client(command, reached, feed=(input or "").encode(), **k)
        done.extend(["SQL"] * bool(log))
        return SimpleNamespace(ok=code == 0, stdout=client.out.decode(), stderr=err)

    async def ssh(): return SimpleNamespace(run=run)
    secrets = SimpleNamespace(exists=store.__contains__, get=store.get, put=lambda ref, kind, value: store.update({ref: value}))
    ctx = SimpleNamespace(params={"port": 3307, "controller_ip": "192.0.2.9", "deployment_uuid": "u", "server_id": 7, "bind_address": "192.0.2.1", "datadir": "/x"}, host={"name": "n"}, ssh=ssh,
                          log=lambda *_: None, redact=lambda *_: None, secrets=secrets, data={"config_changed": changed}, result={}, db=None, job_id=1)
    for step in deploy._steps(ctx):
        if step.key in ("service", "security", "accounts"):
            try:
                asyncio.run(step.fn(ctx))
            except StepFailed as e:
                return step.key, e, done, store
    return None, None, done, store


def test_a_deploy_writes_nothing_to_another_db(client):
    """socket= in root's [mysql] can name the DB that was there before. The deploy made its accounts there, and took the anonymous user and the empty `test` away."""
    step, e, done, store = _deploy(client, "3306")
    assert step == "security" and "포트 3306의 DB" in str(e) and "포트 3307" in str(e) and "socket=" in e.hint
    assert "SQL" not in done and not store


def test_a_deploy_asks_for_the_server_id_in_the_connection_that_writes(client):
    """Another DB can have the same port number: a container with a socket folder on this server, another address. The id is this deploy's own."""
    for step, sql in _deploy(client, "3307", sent=(sent := [])) and sent:
        assert (sql.startswith("EXECUTE IMMEDIATE IF(@@server_id=7,'DO 0',CONCAT('dboc-other-server ',@@server_id));\n")), (step, sql)
    assert len(sent) >= 4


def test_a_deploy_names_the_other_server(client):
    step, e, done, store = _deploy(client, "3307", refuses="ERROR 1064 (42000) at line 1: You have an error in your SQL syntax; ... near 'dboc-other-server 1' at line 1")
    assert step == "security" and "server_id 1" in str(e) and "socket=" in e.hint and not store


def test_a_deploy_reaches_its_own_db(client):
    for tls in ("any", "required", "none"):
        step, e, done, store = _deploy(client, "3307", tls=tls)
        assert step is None and done.count("SQL") >= 4 and len(store) == 2, (tls, step, e)


def test_a_retry_restarts_the_new_db_when_the_other_one_answers(client):
    """The question whether the settings are in force is no reason to stop: the service is this deploy's own whatever the socket says. The step after it stops."""
    step, _, done, store = _deploy(client, "3306", changed=False)
    assert step == "security" and "systemctl restart mariadb" in done and "SQL" not in done and not store
