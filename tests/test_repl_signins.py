"""A replica does not show the password of the replication account to whoever answers as its primary: the sign-ins that would are put aside on the server.
The script runs for real (sh, dpkg-divert with its own database); what MariaDB does without the files was seen on 11.8.10, see docs/VERIFICATION.md."""
import mmap
import os
import shutil
import sqlite3
import subprocess

import pytest

from dboc.jobs import PlanBlocked
from dboc.mariadb import signins
import fakes
from fakes import lab  # noqa: F401

CLIENT = b"\x7fELF _mysql_client_plugin_declaration_ \xff"


class Box:
    """A server's plugin folder. systemctl and the option files are stand-ins, and stat says that root owns what this test has made (`others`: another account
    does), all else is what the server has."""
    def __init__(self, tmp):
        self.dir, self.bin, self.adm, self.pid = tmp / "plugin", tmp / "bin", tmp / "adm", 0
        self.tmp, self.others = tmp, set()
        for d in (self.dir, self.bin, self.adm):
            d.mkdir()
        (self.adm / "diversions").touch()
        (tmp / "real").mkdir()
        for n in (*signins.SHOWING, "client_ed25519", "parsec", "gssapi_new"):
            (tmp / "real" / f"{n}.so").write_bytes(CLIENT)
            (self.dir / f"{n}.so").symlink_to(f"../real/{n}.so")        # as Ubuntu has them
        (self.dir / "server_audit.so").write_bytes(b"\x7fELF no client \xff")
        self.real, self.conf, self.std = tmp / "real", None, self.dir        # plugin_dir of the option files; the folder of the package
        for f in (tmp, *tmp.rglob("*")):
            if not f.is_symlink():
                f.chmod(0o755 if f.is_dir() else 0o644)

    def run(self, script=None):
        script = (script or signins.MOVE).replace(signins.PLUGIN_DIR, str(self.std))
        above = "|".join(map(str, self.tmp.parents))
        for name, text in (("mariadb", f"touch {self.tmp}/asked; echo {self.dir}/"), ("my_print_defaults", f"echo '--plugin-dir={self.conf}'" if self.conf else "exit 0"),
                           ("systemctl", f'case "$*" in *MainPID*) echo MainPID={self.pid};; *) echo ActiveEnterTimestamp=Fri;; esac'),
                           ("stat", f"""for f; do :; done
echo "$f" >>{self.tmp}/looked
case $f in {above}) echo 0:drwxr-xr-x; exit;; {"|".join(f"'{o}'" for o in self.others) or "-"}) as=999;; *) as=0;; esac
/usr/bin/stat "$@" | sed "s/^{os.getuid()}:/$as:/" """)):
            (self.bin / name).write_text(f"#!/bin/sh\n{text}\n")
            (self.bin / name).chmod(0o755)
        r = subprocess.run(["sh", "-s"], input=script, capture_output=True, text=True,
                           env={"PATH": f"{self.bin}:/usr/sbin:/usr/bin:/sbin:/bin", "LC_ALL": "C", "DPKG_ADMINDIR": str(self.adm)})
        assert r.stderr == "" and not (self.tmp / "asked").exists()         # root asks the running server nothing
        return dict(l.split("=", 1) for l in r.stdout.splitlines())

    def there(self):
        return sorted(p.name for p in self.dir.iterdir())


@pytest.fixture
def box(tmp_path):
    if not shutil.which("dpkg-divert"):
        pytest.skip("not a Debian or Ubuntu system")
    old = os.umask(0o022)       # as root has it
    yield Box(tmp_path)
    os.umask(old)


def test_script_puts_every_sign_in_aside_that_may_show_the_password(box):
    out = box.run()
    assert out == {"dirs": f"{box.dir}:", "left": "", "since": "Fri", "pid": "0", "loaded": "", "done": "1"}
    assert [n for n in box.there() if n.endswith(".so")] == ["client_ed25519.so", "parsec.so", "server_audit.so"]
    assert (box.dir / "dialog.so.dboc-off").read_bytes() == CLIENT
    before = box.there()
    assert box.run()["left"] == "" and box.there() == before             # again changes nothing


def test_script_covers_a_file_that_is_not_there_yet_and_one_that_came_back(box):
    (box.dir / "dialog.so").unlink()
    box.run()
    assert f"{box.dir}/dialog.so\n{box.dir}/dialog.so.dboc-off" in (box.adm / "diversions").read_text()       # for a package that brings it later
    (box.dir / "dialog.so.dboc-off").write_bytes(b"of the package")
    (box.dir / "dialog.so").write_bytes(b"copied by hand")
    assert box.run()["left"] == ""
    assert (box.dir / "dialog.so.dboc-off").read_bytes() == b"of the package"
    assert [p.read_bytes() for p in box.dir.glob("dialog.so.dboc-off-*")] == [b"copied by hand"]


def test_script_says_what_the_running_server_has_loaded(box):
    maps = []
    for n in ("dialog", "client_ed25519", "gssapi_new"):
        with open(box.real / f"{n}.so", "rb") as f:
            maps.append(mmap.mmap(f.fileno(), 0, prot=mmap.PROT_READ))
    box.pid = os.getpid()
    assert box.run()["loaded"].split() == ["dialog", "gssapi_new"]
    for m in maps:
        m.close()
    assert box.run()["loaded"] == ""


def test_script_does_not_call_unreadable_memory_clean(box):
    box.pid = 1
    if os.access("/proc/1/maps", os.R_OK) and os.geteuid() == 0:
        pytest.skip("root")
    (box.bin / "cat").write_text("#!/bin/sh\nexit 1\n")
    (box.bin / "cat").chmod(0o755)
    out = box.run()
    assert "done" not in out and "메모리" in out["error"]


def test_script_reports_what_it_could_not_move(box):
    for n, text in (("dpkg-divert", '[ "$1" = --truename ] && echo "$2" || echo clash; exit 2'), ("mv", "echo no >&2; exit 1")):
        (box.bin / n).write_text(f"#!/bin/sh\n{text}\n")
        (box.bin / n).chmod(0o755)
    out = box.run()
    assert out["left"].split() == ["caching_sha2_password", "dialog", "gssapi_new", "mysql_clear_password", "sha256_password"] and out["note"] in ("clash", "no")
    (box.bin / "mv").unlink()
    out = box.run()
    assert out["left"] == "" and out["loose"] and out["done"] == "1"        # a package update would bring them back


def test_script_does_not_take_a_broken_dpkg_for_a_registration(box):
    (box.bin / "dpkg-divert").write_text("#!/bin/sh\necho 'unrecoverable fatal error' >&2; exit 2\n")
    (box.bin / "dpkg-divert").chmod(0o755)
    out = box.run()
    assert out["left"] == "" and out["loose"] and "fatal" in out["note"]


def test_collector_sees_the_same_without_root(box):
    seen = lambda: box.run(signins.COLLECT).get(signins.LEFT)
    assert "dialog" in seen().split() and "client_ed25519" not in seen().split()
    box.run()
    assert seen() == ""


def test_script_and_collector_look_at_the_same_folders(box, tmp_path):
    """The option files name another one: both are done, and the collector finds nothing that the job has left."""
    other = tmp_path / "other"
    shutil.copytree(box.dir, other, symlinks=True)
    box.conf = f"{other}/"
    assert "dialog" in box.run(signins.COLLECT)[signins.LEFT].split()
    out = box.run()
    assert out["dirs"] == f"{other}:{box.dir}:" and out["left"] == "" and not (other / "dialog.so").exists() and not (box.dir / "dialog.so").exists()
    assert box.run(signins.COLLECT)[signins.LEFT] == ""
    (other / "dialog.so").write_bytes(CLIENT)
    assert box.run(signins.COLLECT)[signins.LEFT].split() == ["dialog"]


def _untouched(box, before):
    return box.there() == before and (box.adm / "diversions").read_text() == ""


def test_looking_changes_nothing(box):
    before = box.there()
    out = box.run(signins.LOOK)
    assert out == {"dirs": f"{box.dir}:", "pid": "0", "done": "look"} and _untouched(box, before)


@pytest.mark.parametrize("wrong, says", [
    ("folder others write", "쓸 수 있음"), ("folder group writes", "쓸 수 있음"), ("folder of another", "root가 아님"), ("folder is a link", "링크"),
    ("parent others write", "쓸 수 있음"), ("parent of another", "root가 아님"), ("parent is a link", "링크"),
    ("dots", "경로"), ("a space", "경로"), ("not a folder", "폴더가 아니")])
def test_script_touches_nothing_when_another_account_could_change_a_folder(box, tmp_path, wrong, says):
    """One wrong folder is enough: the right one is left alone too."""
    up, d = tmp_path / "up", tmp_path / "up" / "plug"
    up.mkdir(mode=0o755)
    shutil.copytree(box.dir, d, symlinks=True)
    up.chmod(0o755), d.chmod(0o755)
    box.conf = d
    if wrong.endswith("write") or wrong.endswith("writes"):
        (up if "parent" in wrong else d).chmod(0o757 if "others" in wrong else 0o775)
    elif wrong.endswith("of another"):
        box.others.add(up if "parent" in wrong else d)
    elif wrong == "folder is a link":
        box.conf = tmp_path / "link"
        box.conf.symlink_to(d)
    elif wrong == "parent is a link":
        (tmp_path / "link").symlink_to(up)
        box.conf = tmp_path / "link" / "plug"
    elif wrong == "dots":
        box.conf = f"{up}/../up/plug"
    elif wrong == "a space":
        box.conf = f"{up}/a b"
    else:
        box.conf = up / "file"
        box.conf.write_text("")
    before, there = box.there(), sorted(p.name for p in d.iterdir())
    for script in (signins.LOOK, signins.MOVE):
        out = box.run(script)
        assert "done" not in out and says in out["error"] and out["todo"], out
        assert _untouched(box, before) and sorted(p.name for p in d.iterdir()) == there


@pytest.mark.parametrize("name", ["dialog.so.dboc-off", "pam_unix.so.dboc-off-1766600000", "dialog.so.dpkg-divert.tmp", "dialog.so.dboc-off.dpkg-divert.tmp", "new.so"])
def test_what_another_account_has_left_in_the_folder_leads_root_nowhere(box, tmp_path, name):
    """The folder belonged to mysql once, and what it put there is still there."""
    victim, system = tmp_path / "shadow", tmp_path / "security"
    victim.write_text("important\n")
    system.mkdir()
    (box.dir / name).symlink_to(system if "off-" in name or name.endswith("off") else victim)
    box.others.add(box.dir / name)
    before = box.there()
    out = box.run()
    assert "done" not in out and "root가 만들지 않은 파일" in out["error"] and _untouched(box, before)
    assert victim.read_text() == "important\n" and list(system.iterdir()) == []


def test_a_link_where_dpkg_writes_is_never_followed(box, tmp_path):
    victim = tmp_path / "shadow"
    victim.write_text("important\n")
    (box.dir / "dialog.so.dpkg-divert.tmp").symlink_to(victim)
    assert "done" not in box.run() and victim.read_text() == "important\n"


def test_folders_are_looked_at_from_the_top(box):
    """Only then does what has passed stay true: nobody but root can replace a folder in a folder that only root may change."""
    box.run(signins.LOOK)
    looked = (box.tmp / "looked").read_text().splitlines()
    want = [str(p) for p in reversed((box.dir / "x").parents)]
    assert looked[:len(want)] == want


def test_a_folder_that_is_not_there_is_left_out(box, tmp_path):
    box.conf = tmp_path / "none" / "plugin"
    out = box.run()
    assert out["done"] == "1" and out["left"] == "" and not (box.dir / "dialog.so").exists()


def test_an_unknown_plugin_is_registered_when_dpkg_works_again(box):
    broken = box.bin / "dpkg-divert"
    broken.write_text("#!/bin/sh\necho broken >&2; exit 2\n")
    broken.chmod(0o755)
    box.run()
    assert not (box.dir / "gssapi_new.so").exists()
    broken.unlink()
    out = box.run()
    assert out["done"] == "1" and "loose" not in out and f"{box.dir}/gssapi_new.so\n" in (box.adm / "diversions").read_text()


@pytest.mark.parametrize("how", ["moved back by hand", "stopped before the file was moved"])
def test_script_repairs_a_diversion_whose_file_has_its_old_name(box, how):
    """dpkg-divert writes its list first and moves the file then; and it does nothing about a diversion that it knows."""
    box.run()
    (box.dir / "dialog.so.dboc-off").rename(box.dir / "dialog.so")
    assert box.run()["left"] == "" and (box.dir / "dialog.so.dboc-off").read_bytes() == CLIENT and not (box.dir / "dialog.so").exists()


def test_the_client_library_and_a_plugin_of_the_server_that_uses_it_are_no_sign_in(box):
    both = b"\x7fELF _maria_plugin_declarations_ _mysql_client_plugin_declaration_ \xff"
    (box.dir / "ha_other.so").write_bytes(both)
    (box.real / "libmariadb.so.3").write_bytes(CLIENT)
    maps = []
    for p in (box.dir / "ha_other.so", box.real / "libmariadb.so.3"):
        with open(p, "rb") as f:
            maps.append(mmap.mmap(f.fileno(), 0, prot=mmap.PROT_READ))
    box.pid = os.getpid()
    out = box.run()
    assert out["loaded"] == out["left"] == "" and (box.dir / "ha_other.so").exists()
    for m in maps:
        m.close()


def test_a_file_name_cannot_speak_for_the_script(box):
    for n in ("x\\nleft=\\nloaded=.so", "y\nleft=\nloose=z.so", "evil server_audit.so", "-n.so", "client_ed25519.so.other.so"):
        (box.dir / n).write_bytes(CLIENT)
    seen = box.run(signins.COLLECT)[signins.LEFT].split()
    assert {"dialog", "-n", "client_ed25519.so.other", "evil?server_audit"} <= set(seen) and len(seen) == 10
    out = box.run()
    assert out["left"] == "" and out["done"] == "1" and [n for n in box.there() if n.endswith(".so")] == ["client_ed25519.so", "parsec.so", "server_audit.so"]


# ---- jobs (stand-in servers) ----------------------------------------------------------------------------

def _before(lab, *names):
    """What the collector reads over SSH on servers of an earlier version."""
    for n in names:
        signins.record(lab.svc.db, lab.hid[n], signins.LEFT, lab.n[n].plugins)


def _said(lab):
    return [(a["host"], a["why"], a["action"]) for a in lab.alerts() if a["what"] == "복제 비밀번호가 보호되지 않음"]


def test_servers_of_an_earlier_version_are_shown_until_the_job_ran(lab):
    lab.cluster(guarded=False)
    assert [h for h, *_ in _said(lab)] == ["db-02", "db-03"]        # nobody has looked yet
    _before(lab, "db-01", "db-02", "db-03")
    assert [h for h, *_ in _said(lab)] == ["db-02", "db-03"]
    pids = [n.pid for n in lab.n.values()]
    j = lab.go("repl-guard", cluster_id=lab.cid)
    assert j["status"] == "succeeded", j
    assert all(n.plugins == [] for n in lab.n.values()) and pids == [n.pid for n in lab.n.values()]
    assert _said(lab) == []


def test_one_server_that_is_away_or_cannot_be_changed_does_not_keep_the_others(lab):
    lab.cluster(guarded=False)
    _before(lab, "db-02", "db-03")
    lab.n["db-01"].ssh_up, lab.n["db-02"].disk_ro = False, True
    j = lab.go("repl-guard", cluster_id=lab.cid)
    assert j["status"] == "failed" and lab.n["db-03"].plugins == []
    assert "db-01: SSH" in j["log"] + str(j["result"]) and "db-02" in j["log"] + str(j["result"])
    assert [h for h, *_ in _said(lab)] == ["db-02"]


def test_a_server_that_has_loaded_one_is_shown_until_it_started_again(lab):
    lab.cluster(guarded=False)
    n = lab.n["db-02"]
    n.loaded = ["dialog"]
    j = lab.go("repl-guard", cluster_id=lab.cid)
    assert j["status"] == "failed" and "다시 시작" in str(j["result"]) + j["log"]
    state = lambda: signins.record(lab.svc.db, lab.hid["db-02"], "systemd_mariadb", {"MainPID": str(n.pid), "ActiveEnterTimestamp": f"t{n.pid}"})
    state()
    [(host, why, todo)] = _said(lab)
    assert host == "db-02" and "이미 읽어 들였습니다" in why and "다시 시작" in todo
    n.restart()
    n.channel.update(io="Yes", sql="Yes")
    state()
    assert _said(lab) == []


@pytest.mark.parametrize("until, now, still", [
    ("Fri 2026-12-25 10:00:00 UTC", {"ActiveEnterTimestamp": "Fri 2026-12-25 19:00:00 KST", "UtcActiveEnterTimestamp": "Fri 2026-12-25 10:00:00 UTC"}, True),      # the time zone of the server was changed
    ("Fri 2026-12-25 10:00:00 UTC", {"ActiveEnterTimestamp": "Fri 2026-12-25 20:00:00 KST", "UtcActiveEnterTimestamp": "Fri 2026-12-25 11:00:00 UTC"}, False),
    ("Fri 2026-12-25 10:00:00 UTC", {"ActiveEnterTimestamp": "Fri 2026-12-25 19:00:00 KST"}, True),        # collected before the update of DBOC
    ("Fri 2026-12-25 19:00:00 KST", {"ActiveEnterTimestamp": "Fri 2026-12-25 19:00:00 KST", "UtcActiveEnterTimestamp": "Fri 2026-12-25 10:00:00 UTC"}, True),      # stored by 1.2.3
    ("Fri 2026-12-25 19:00:00 KST", {"ActiveEnterTimestamp": "Fri 2026-12-25 20:00:00 KST", "UtcActiveEnterTimestamp": "Fri 2026-12-25 11:00:00 UTC"}, False)])
def test_the_alert_goes_when_the_server_started_again_and_not_with_its_time_zone(lab, until, now, still):
    lab.cluster()
    db, h = lab.svc.db, lab.hid["db-02"]
    signins.record(db, h, signins.LEFT, [])
    signins.record(db, h, signins.GUARD, {"why": "w", "todo": "t", "until": ["7", until]})
    signins.record(db, h, "systemd_mariadb", {"MainPID": "7", **now})
    assert bool(signins.alert(db, h, "db-02")) == still


def test_a_server_that_started_again_during_the_look_is_not_called_protected(lab):
    """What was checked was the process before."""
    lab.cluster(guarded=False)
    n = lab.n["db-02"]
    lab.w.fault("call", node=n, match="put sign-ins aside", call=n.restart)
    j = lab.go("repl-guard", cluster_id=lab.cid)
    assert j["status"] == "failed" and "확인하는 동안 MariaDB가 다시 시작" in str(j["result"]) + j["log"], j
    assert [h for h, *_ in _said(lab)] == ["db-02"]


@pytest.mark.parametrize("ssh_up", [True, False])
def test_switchover_protects_the_servers_it_points_and_is_not_stopped_by_it(lab, ssh_up):
    lab.cluster(guarded=False)
    lab.n["db-03"].ssh_up = ssh_up
    j = lab.switchover("db-02")
    assert j["status"] == "succeeded", j
    assert lab.n["db-01"].plugins == [] and lab.n["db-03"].plugins == ([] if ssh_up else list(signins.SHOWING))
    assert ssh_up or "복제 비밀번호 보호" in j["log"]
    order = [str(x) for x in lab.w.trace]
    assert next(i for i, x in enumerate(order) if "db-01" in x and "put sign-ins aside" in x) < next(i for i, x in enumerate(order) if "db-01" in x and "CHANGE MASTER" in x)


def test_a_server_that_comes_back_gets_no_password_without_it(lab):
    lab.cluster(guarded=False)
    lab.n["db-03"].loaded, lab.n["db-03"].channel = ["dialog"], None
    j = lab.go("rejoin", cluster_id=lab.cid, service_id=lab.sid["db-03"])
    assert j["status"] == "failed" and not [x for x in lab.w.trace if "CHANGE MASTER" in str(x)], j
    lab.n["db-03"].restart()
    assert lab.go("rejoin", cluster_id=lab.cid, service_id=lab.sid["db-03"])["status"] == "succeeded"
    assert lab.n["db-03"].plugins == []


def test_only_for_replication_that_dboc_runs(lab):
    lab.cluster(("db-01",))
    with pytest.raises(PlanBlocked):
        lab.plan("repl-guard", cluster_id=lab.cid)
    assert lab.api("POST", f"/api/clusters/{lab.cid}/repl-guard", {}).status_code == 409


def test_over_http(lab):
    lab.cluster(guarded=False)
    r = lab.api("POST", f"/api/clusters/{lab.cid}/repl-guard", {})
    assert r.status_code == 200 and lab.job(r.json()["id"])["status"] == "awaiting-approval"
    assert "dpkg-divert" in str(lab.job(r.json()["id"])["plan"])


def test_a_server_that_is_down_is_not_called_protected(lab):
    lab.cluster(guarded=False)
    lab.n["db-03"].up = False
    j = lab.go("repl-guard", cluster_id=lab.cid)
    assert j["status"] == "failed" and "꺼져 있어" in j["log"] + str(j["result"]) and lab.n["db-02"].plugins == [] and lab.n["db-03"].plugins


def test_a_role_change_goes_on_when_the_finding_cannot_be_stored(lab, monkeypatch):
    lab.cluster(guarded=False)

    def full(*_):
        raise sqlite3.OperationalError("database is locked")
    monkeypatch.setattr(signins, "record", full)
    j = lab.switchover("db-02")
    assert j["status"] == "succeeded" and "저장하지 못했습니다" in j["log"], j


def test_files_that_a_package_update_would_bring_back_are_not_called_protected(lab, monkeypatch):
    lab.cluster(guarded=False)
    put = fakes.Ssh._put_aside
    monkeypatch.setattr(fakes.Ssh, "_put_aside", lambda self: put(self).replace("done=1", "loose=dialog\ndone=1"))
    j = lab.go("repl-guard", cluster_id=lab.cid)
    assert j["status"] == "failed" and "업데이트하면 돌아옵니다" in j["log"] + str(j["result"])


def test_what_the_job_has_found_stays_until_it_runs_again(lab):
    """The collector is not root. That it sees nothing does not mean that nothing is there."""
    lab.cluster(guarded=False)
    n = lab.n["db-02"]
    n.unsafe = "/srv/plugins: 다른 계정이 쓸 수 있음"
    j = lab.go("repl-guard", cluster_id=lab.cid)
    assert j["status"] == "failed" and n.plugins and lab.n["db-03"].plugins == []
    signins.seen(lab.svc.db, lab.hid["db-02"], {signins.LEFT: ""})
    [(host, why, todo)] = _said(lab)
    assert host == "db-02" and "/srv/plugins" in why and "chown" in todo
    n.unsafe = None
    assert lab.go("repl-guard", cluster_id=lab.cid)["status"] == "succeeded" and _said(lab) == []


@pytest.mark.parametrize("says", ["/tmp/evil/", "/usr/lib/mysql/plugin/../../evil", "plugin", None, "/x\nleft="])
def test_the_folder_that_the_running_server_names_is_only_compared(lab, says):
    lab.cluster(guarded=False)
    n = lab.n["db-02"]
    n.plugin_dir = says
    j = lab.go("repl-guard", cluster_id=lab.cid)
    assert j["status"] == "failed" and n.plugins and lab.n["db-03"].plugins == []        # not touched
    [(host, why, todo)] = _said(lab)
    assert host == "db-02" and "답한 폴더" in why and "plugin_dir" in todo and "\n" not in why
    assert not [x for x in lab.w.trace if "db-02" in str(x) and "put sign-ins aside" in str(x)]
    assert not [x for x in lab.w.trace if "evil" in str(x)]                              # the script never hears of it


def test_an_error_that_nobody_foresaw_stops_no_role_change_and_no_other_server(lab, monkeypatch):
    lab.cluster(guarded=False)
    put = signins.put_aside

    async def broken(ctx, m):
        if m["host_name"] == "db-03":
            raise BrokenPipeError("geheim")
        return await put(ctx, m)
    monkeypatch.setattr(signins, "put_aside", broken)
    j = lab.go("repl-guard", cluster_id=lab.cid)
    assert j["status"] == "failed" and "db-03: 예상하지 못한 오류(BrokenPipeError)" in j["log"] + str(j["result"]) and lab.n["db-02"].plugins == []
    j = lab.switchover("db-02")
    assert j["status"] == "succeeded" and "BrokenPipeError" in j["log"] and "geheim" not in j["log"], j
