"""Root of a server does not go by what the mysql account, or an option file, puts before it."""
import ast
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _texts():
    for path in sorted((ROOT / "dboc").rglob("*.py")):
        tree = ast.parse(path.read_text())
        inside = {id(v) for n in ast.walk(tree) if isinstance(n, ast.JoinedStr) for v in ast.walk(n) if v is not n}
        for n in ast.walk(tree):
            if id(n) in inside:
                continue
            if isinstance(n, ast.JoinedStr):
                yield path.relative_to(ROOT).as_posix(), "".join(v.value if isinstance(v, ast.Constant) else "{" + ast.unparse(v.value) + "}" for v in n.values)
            elif isinstance(n, ast.Constant) and isinstance(n.value, str):
                yield path.relative_to(ROOT).as_posix(), n.value


def test_the_state_file_of_galera_is_read_and_changed_as_its_owner():
    """It lies in a folder of the mysql account, which can put a link in its place: root followed it, read the file behind it and wrote it."""
    found = [(p, part) for p, t in _texts() for part in re.split(r"; |&& |\n", t)
             if re.search(r"\b(cat|cp|mv|sed|grep|chown|chmod)\b.*(\{GRASTATE\}|/var/lib/mysql/grastate\.dat)", part)]
    assert len(found) == 6, found
    for p, part in found:
        assert part.startswith(("{adapter.AS_MYSQL} cat ", "{adapter.AS_MYSQL} sed ", "{adapter.AS_MYSQL} grep ")), (p, part)


def test_the_check_server_is_stopped_as_its_own_account():
    """The number comes from a file that this account writes: as root, it could have named any process."""
    (kill,) = [t for p, t in _texts() if p.endswith("backup.py") and "p.pid" in t and "kill" in t]
    assert "{adapter.AS_MYSQL} sh -c 'kill \"$(cat \"$1\")\"' sh " in kill


def test_the_check_server_opens_no_file_outside_its_own_folder():
    (start,) = [t for p, t in _texts() if p.endswith("backup.py") and "nohup mariadbd" in t]
    assert "--secure-file-priv={q(d + '/files')}" in start
    assert any("{q(d + '/files')}" in t and "install -d" in t for p, t in _texts() if p.endswith("backup.py"))


def test_the_admin_password_of_proxysql_is_the_one_of_dboc():
    """A password in root's own option file came after it and won."""
    (command,) = [t for p, t in _texts() if p == "dboc/proxysql/jobs.py" and "--defaults-" in t and "mariadb " in t]
    assert "--defaults-file={tmp}" in command and "extra" not in command
