"""A replica does not show the password of the replication account to whoever answers as its primary: the sign-ins that would are put aside on the server.
The script runs for real (sh, dpkg-divert with its own database); what MariaDB does without the files was seen on 11.8.10, see docs/VERIFICATION.md."""
import mmap
import os
import shutil
import subprocess

import pytest

from dboc.jobs import PlanBlocked
from dboc.mariadb import signins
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
        self.real, self.tell = tmp / "real", str(self.dir)

    def run(self, script=signins.SCRIPT):
        for name, text in (("mariadb", f"echo {self.tell}/"), ("systemctl", f'case "$*" in *MainPID*) echo MainPID={self.pid};; *) echo ActiveEnterTimestamp=Fri;; esac')):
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
    assert out == {"dir": str(box.dir), "left": "", "since": "Fri", "pid": "0", "loaded": "", "done": "1"}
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
    (box.bin / "dpkg-divert").write_text("#!/bin/sh\necho clash; exit 2\n")
    (box.bin / "dpkg-divert").chmod(0o755)
    out = box.run()
    assert out["left"].split() == ["caching_sha2_password", "dialog", "gssapi_new", "mysql_clear_password", "sha256_password"] and out["note"] == "clash"


def test_collector_sees_the_same_without_root(box):
    seen = lambda: box.run(signins.COLLECT.replace(signins.PLUGIN_DIR, str(box.dir))).get(signins.LEFT)
    assert "dialog" in seen().split() and "client_ed25519" not in seen().split()
    box.run()
    assert seen() == ""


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
