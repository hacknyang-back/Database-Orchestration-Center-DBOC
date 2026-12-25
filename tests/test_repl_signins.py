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
    """A server's plugin folder. mariadb and systemctl are stand-ins, all else is what the server has."""
    def __init__(self, tmp):
        self.dir, self.bin, self.adm, self.pid = tmp / "plugin", tmp / "bin", tmp / "adm", 0
        for d in (self.dir, self.bin, self.adm):
            d.mkdir()
        (self.adm / "diversions").touch()
        (tmp / "real").mkdir()
        for n in (*signins.SHOWING, "client_ed25519", "parsec", "gssapi_new"):
            (tmp / "real" / f"{n}.so").write_bytes(CLIENT)
            (self.dir / f"{n}.so").symlink_to(f"../real/{n}.so")        # as Ubuntu has them
        (self.dir / "server_audit.so").write_bytes(b"\x7fELF no client \xff")
        self.real, self.tell, self.conf, self.std = tmp / "real", None, None, self.dir     # plugin_dir as the running server and as its option files say it; the folder of the package

    def run(self, script=signins.SCRIPT):
        script = script.replace(signins.PLUGIN_DIR, str(self.std))
        for name, text in (("mariadb", f"echo {self.tell or self.std}/" if self.pid else "exit 1"), ("my_print_defaults", f"echo --plugin-dir={self.conf}" if self.conf else "exit 0"), ("systemctl", f'case "$*" in *MainPID*) echo MainPID={self.pid};; *) echo ActiveEnterTimestamp=Fri;; esac')):
            (self.bin / name).write_text(f"#!/bin/sh\n{text}\n")
            (self.bin / name).chmod(0o755)
        r = subprocess.run(["sh", "-s"], input=script, capture_output=True, text=True,
                           env={"PATH": f"{self.bin}:/usr/sbin:/usr/bin:/sbin:/bin", "LC_ALL": "C", "DPKG_ADMINDIR": str(self.adm)})
        assert r.stderr == ""
        return dict(l.split("=", 1) for l in r.stdout.splitlines())

    def there(self):
        return sorted(p.name for p in self.dir.iterdir())


@pytest.fixture
def box(tmp_path):
    if not shutil.which("dpkg-divert"):
        pytest.skip("not a Debian or Ubuntu system")
    return Box(tmp_path)


def test_script_puts_every_sign_in_aside_that_may_show_the_password(box):
    out = box.run()
    assert out == {"dir": str(box.dir), "dirs": f"{box.dir}:", "left": "", "since": "Fri", "pid": "0", "loaded": "", "done": "1"}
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
    """plugin_dir is another one: both are done, and the collector finds nothing that the job has left."""
    other = tmp_path / "other"
    shutil.copytree(box.dir, other, symlinks=True)
    box.std, box.tell, box.pid = tmp_path / "nothing", str(other), os.getpid()
    out = box.run()
    assert out["dir"].rstrip("/") == str(other) and out["left"] == "" and not (other / "dialog.so").exists() and (box.dir / "dialog.so").is_symlink()
    box.std, box.conf = box.dir, str(other)
    assert "dialog" in box.run(signins.COLLECT)[signins.LEFT].split()
    out = box.run()
    assert out["left"] == "" and box.run(signins.COLLECT)[signins.LEFT] == ""
    (other / "dialog.so").write_bytes(CLIENT)
    assert box.run(signins.COLLECT)[signins.LEFT].split() == ["dialog"]


def test_script_does_not_guess_the_folder_of_a_running_server(box):
    box.pid, box.tell = os.getpid(), "ERROR"
    out = box.run()
    assert "done" not in out and "묻지 못함" in out["error"] and (box.dir / "dialog.so").exists()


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


def test_the_collector_does_not_call_a_folder_clean_that_it_cannot_read(box, tmp_path):
    if os.geteuid() == 0:
        pytest.skip("root")
    box.dir.chmod(0o311)
    out = box.run(signins.COLLECT)
    box.dir.chmod(0o755)
    assert out == {signins.LEFT: "", signins.UNREAD: "1"} and signins.UNREAD not in box.run(signins.COLLECT)


# ---- jobs (stand-in servers) ----------------------------------------------------------------------------

def _before(lab, *names):
    """What the collector reads over SSH on servers of an earlier version."""
    for n in names:
        signins.record(lab.svc.db, lab.hid[n], signins.LEFT, lab.n[n].plugins)


def _said(lab):
    return [(a["host"], a["what"], a["action"]) for a in lab.alerts() if "비밀번호 보호" in a["what"]]


def test_servers_of_an_earlier_version_are_shown_until_the_job_ran(lab):
    lab.cluster()
    assert _said(lab) == []                 # not read yet
    _before(lab, "db-01", "db-02", "db-03")
    assert [h for h, *_ in _said(lab)] == ["db-02", "db-03"]
    pids = [n.pid for n in lab.n.values()]
    j = lab.go("repl-guard", cluster_id=lab.cid)
    assert j["status"] == "succeeded", j
    assert all(n.plugins == [] for n in lab.n.values()) and pids == [n.pid for n in lab.n.values()]
    assert _said(lab) == []


def test_one_server_that_is_away_or_cannot_be_changed_does_not_keep_the_others(lab):
    lab.cluster()
    _before(lab, "db-02", "db-03")
    lab.n["db-01"].ssh_up, lab.n["db-02"].disk_ro = False, True
    j = lab.go("repl-guard", cluster_id=lab.cid)
    assert j["status"] == "failed" and lab.n["db-03"].plugins == []
    assert "db-01: SSH" in j["log"] + str(j["result"]) and "db-02" in j["log"] + str(j["result"])
    assert [h for h, *_ in _said(lab)] == ["db-02"]


def test_a_server_that_has_loaded_one_is_shown_until_it_started_again(lab):
    lab.cluster()
    n = lab.n["db-02"]
    n.loaded = ["dialog"]
    j = lab.go("repl-guard", cluster_id=lab.cid)
    assert j["status"] == "failed" and "다시 시작" in str(j["result"]) + j["log"]
    state = lambda: signins.record(lab.svc.db, lab.hid["db-02"], "systemd_mariadb", {"MainPID": str(n.pid), "ActiveEnterTimestamp": f"t{n.pid}"})
    state()
    [(host, what, todo)] = _said(lab)
    assert host == "db-02" and "끝나지 않음" in what and "다시 시작" in todo
    n.restart()
    n.channel.update(io="Yes", sql="Yes")
    state()
    assert _said(lab) == []


@pytest.mark.parametrize("ssh_up", [True, False])
def test_switchover_protects_the_servers_it_points_and_is_not_stopped_by_it(lab, ssh_up):
    lab.cluster()
    lab.n["db-03"].ssh_up = ssh_up
    j = lab.switchover("db-02")
    assert j["status"] == "succeeded", j
    assert lab.n["db-01"].plugins == [] and lab.n["db-03"].plugins == ([] if ssh_up else list(signins.SHOWING))
    assert ssh_up or "복제 비밀번호 보호" in j["log"]
    order = [str(x) for x in lab.w.trace]
    assert next(i for i, x in enumerate(order) if "db-01" in x and "put sign-ins aside" in x) < next(i for i, x in enumerate(order) if "db-01" in x and "CHANGE MASTER" in x)


def test_a_server_that_comes_back_gets_no_password_without_it(lab):
    lab.cluster()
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
    lab.cluster()
    r = lab.api("POST", f"/api/clusters/{lab.cid}/repl-guard", {})
    assert r.status_code == 200 and lab.job(r.json()["id"])["status"] == "awaiting-approval"
    assert "dpkg-divert" in str(lab.job(r.json()["id"])["plan"])


def test_a_server_that_is_down_is_not_called_protected(lab):
    lab.cluster()
    lab.n["db-03"].up = False
    j = lab.go("repl-guard", cluster_id=lab.cid)
    assert j["status"] == "failed" and "꺼져 있어" in j["log"] + str(j["result"]) and lab.n["db-02"].plugins == []


def test_a_role_change_goes_on_when_the_finding_cannot_be_stored(lab, monkeypatch):
    lab.cluster()

    def full(*_):
        raise sqlite3.OperationalError("database is locked")
    monkeypatch.setattr(signins, "record", full)
    j = lab.switchover("db-02")
    assert j["status"] == "succeeded" and "저장하지 못했습니다" in j["log"], j


def test_files_that_a_package_update_would_bring_back_are_not_called_protected(lab, monkeypatch):
    lab.cluster()
    put = fakes.Ssh._put_aside
    monkeypatch.setattr(fakes.Ssh, "_put_aside", lambda self: put(self).replace("done=1", "loose=dialog\ndone=1"))
    j = lab.go("repl-guard", cluster_id=lab.cid)
    assert j["status"] == "failed" and "업데이트하면 돌아옵니다" in j["log"] + str(j["result"])


def test_a_folder_that_the_collector_cannot_read_counts_as_open_until_the_job_ran(lab):
    lab.cluster()
    look = lambda: signins.seen(lab.svc.db, lab.hid["db-02"], {signins.LEFT: "", signins.UNREAD: "1"})
    look()
    assert [h for h, *_ in _said(lab)] == ["db-02"]
    assert lab.go("repl-guard", cluster_id=lab.cid)["status"] == "succeeded"
    look()
    assert _said(lab) == []


def test_an_error_that_nobody_foresaw_stops_no_role_change_and_no_other_server(lab, monkeypatch):
    lab.cluster()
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


def test_the_hint_names_the_login_when_mariadb_could_not_be_asked(lab, monkeypatch):
    lab.cluster()
    monkeypatch.setattr(fakes.Ssh, "_put_aside", lambda self: "error=실행 중인 MariaDB에 플러그인 폴더를 묻지 못함\ntodo=이 서버에서 sudo mariadb로 접속되는지 확인하고\n")
    j = lab.go("repl-guard", cluster_id=lab.cid)
    assert j["status"] == "failed" and "sudo mariadb로 접속되는지 확인하고 다시 실행하세요" in j["log"] + str(j["result"])
