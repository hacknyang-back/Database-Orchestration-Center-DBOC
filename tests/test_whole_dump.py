"""A copy that lacks a table is no backup. ignore-table= in root's [mysqldump] left a table out, and the program ended without an error: seen with the programs of
MariaDB 11.8.10. The lines below stand in the dumps of that version as they are here."""
import gzip

import pytest

from fakes import lab  # noqa: F401

HEAD = "-- MariaDB dump 10.20-11.8.10-MariaDB, for debian-linux-gnu (x86_64)\n--\n-- Host: localhost    Database: d1\n"
END = "-- Dump completed on 2026-12-25 12:27:54\n"


def table(name, rows="INSERT INTO `x` VALUES\n(1);\n", quote="`", where=None):
    n = f"{quote}{name}{quote}"
    return (f"--\n-- Table structure for table {n}\n--\n\nCREATE TABLE {n} (\n  `i` int(11)\n);\n" +
            ("" if rows is None else f"--\n-- Dumping data for table {n}\n--\n" + (f"-- WHERE:  {where}\n" if where else "") + rows))


def view(name):
    return f"--\n-- Temporary table structure for view `{name}`\n--\n", f"--\n-- Final view structure for view `{name}`\n--\n"


def dump(tmp_path, *parts, end=END, db="`d1`"):
    p = tmp_path / "x.sql.gz"
    p.write_bytes(gzip.compress((HEAD + f"--\n-- Current Database: {db}\n--\n\nUSE `d1`;\n" + "".join(parts) + end).encode()))
    return p


LISTED = {("d1", "w"): True, ("d1", "한글 `표"): True, ("d1", "old"): True, ("d1", "sq"): False, ("d1", "vw"): False}
SEQ = "--\n-- Sequence structure for `sq`\n--\n"
PARTS = [SEQ, table("w"), table("한글 ``표"), table("old"), view("vw")[0], f"--\n-- Current Database: `d1`\n--\n{view('vw')[1]}"]


def lacks(path, listed=LISTED, dbs=("d1",)):
    from dboc.mariadb import dumpfile
    return dumpfile.lacks(path, dbs, listed)


def test_a_whole_dump_lacks_nothing(tmp_path):
    assert lacks(dump(tmp_path, *PARTS)) == ([], [], True)
    assert lacks(dump(tmp_path, *PARTS, end="-- Dump completed\n")) == ([], [], True)         # skip-dump-date


@pytest.mark.parametrize("gone", range(5))
def test_what_was_left_out_is_named(tmp_path, gone):
    name = list({"sq": 0, "w": 1, "한글 `표": 2, "old": 3, "vw": 5})[gone]
    at = [0, 1, 2, 3, 5][gone]
    assert lacks(dump(tmp_path, *PARTS[:at], *PARTS[at + 1:])) == ([("d1", name)], [], True)


def test_a_table_without_its_rows_is_named_and_an_empty_one_is_not(tmp_path):
    """ignore-table-data=, no-data; an empty table says that its rows were asked for."""
    assert lacks(dump(tmp_path, SEQ, table("w", None), *PARTS[2:])) == ([], [("d1", "w")], True)
    assert lacks(dump(tmp_path, SEQ, table("w", ""), *PARTS[2:])) == ([], [], True)


def test_a_table_with_some_of_its_rows_is_named(tmp_path):
    """where="1 LIMIT 1000" in the option file: the program says so, in a line of its own."""
    assert lacks(dump(tmp_path, SEQ, table("w", where="1 LIMIT 1000"), *PARTS[2:])) == ([], [("d1", "w")], True)


def test_rows_without_their_table(tmp_path):
    """no-create-info"""
    only = "--\n-- Dumping data for table `w`\n--\nINSERT INTO `w` VALUES\n(1);\n"
    assert lacks(dump(tmp_path, SEQ, only, *PARTS[2:])) == ([("d1", "w")], [], True)


def test_a_dump_that_broke_off_or_went_elsewhere(tmp_path):
    assert lacks(dump(tmp_path, *PARTS, end=""))[2] is False
    (tmp_path / "x.sql.gz").write_bytes(gzip.compress(b""))
    assert lacks(tmp_path / "x.sql.gz", {})[2] is False


def test_the_quotes_of_the_program_and_a_line_break_in_a_name(tmp_path):
    """compatible=ansi, skip-quote-names; a name with a line break goes on in the next line, after a "-- " of its own."""
    assert lacks(dump(tmp_path, table("w", quote='"'), db='"d1"'), {("d1", "w"): True}) == ([], [], True)
    assert lacks(dump(tmp_path, table("w"), db="d1"), {("d1", "w"): True}) == ([], [], True)
    assert lacks(dump(tmp_path, table("n\n-- l")), {("d1", "n\nl"): True}) == ([], [], True)


def stored(body, end=";;"):
    """A trigger, procedure or event as the program writes it: the text of its author, line by line, between two delimiters."""
    return f"/*!50003 SET sql_mode = '' */ ;\nDELIMITER {end}\nCREATE DEFINER=`root`@`localhost` PROCEDURE `p`()\nBEGIN\n{body}\nEND {end}\nDELIMITER ;\n"


@pytest.mark.parametrize("end", [";;", ";;;"])
@pytest.mark.parametrize("line", ["-- WHERE: the last day only", "-- Current Database: another", "-- Dumping data for table `w is slow", "--\n-- Dumping data for table `w is slow",
                                  "--\n-- Current Database: `other`\n--", "--\n-- WHERE:  x"])
def test_a_comment_in_a_stored_program_is_not_the_word_of_the_dump(tmp_path, line, end):
    """Every backup of a sound server failed where a procedure held such a line."""
    assert lacks(dump(tmp_path, *PARTS[:2], stored(line, end), *PARTS[2:], stored(line, end))) == ([], [], True)


def test_a_dump_quoted_in_a_stored_program_hides_nothing(tmp_path):
    quoted = stored(table("old") + END)
    assert lacks(dump(tmp_path, *PARTS[:3], quoted, *PARTS[4:])) == ([("d1", "old")], [], True)
    assert lacks(dump(tmp_path, *PARTS, quoted, end=""))[2] is False


def test_a_line_of_a_text_that_looks_like_a_mark(tmp_path):
    """The program puts "--" on the line before each mark; the text of a view goes over several lines and has no delimiter."""
    text = "/*!50001 VIEW `vw` AS select 1 AS `a\n-- Dumping data for table `zz` */;\n-- WHERE: x\n"
    assert lacks(dump(tmp_path, *PARTS, text)) == ([], [], True)


def test_a_long_row_is_not_held_in_memory(tmp_path):
    import tracemalloc
    p = dump(tmp_path, SEQ, table("w", "INSERT INTO `w` VALUES\n('" + "가" * 10_000_000 + "\\n-- WHERE: x');\n"), *PARTS[2:])
    tracemalloc.start()
    try:
        assert lacks(p) == ([], [], True) and tracemalloc.get_traced_memory()[1] < 8_000_000
    finally:
        tracemalloc.stop()


def test_the_same_name_in_another_database_does_not_count(tmp_path):
    p = dump(tmp_path, table("w"), "--\n-- Current Database: `d2`\n--\n", table("u"))
    assert lacks(p, {("d1", "w"): True, ("d2", "w"): True, ("d2", "u"): True}, ("d1", "d2")) == ([("d2", "w")], [], True)
    assert lacks(p, {}, ("d1", "d3")) == ([("d3", None)], [], True)


# ---- the jobs --------------------------------------------------------------------------------------------------------------------

def failed(lab, *words):
    j = lab.go("backup", cluster_id=lab.cid)
    from dboc.mariadb import backup
    assert j["status"] == "failed" and all(w in j["error"] for w in words), (j["status"], j["error"])
    assert [b["status"] for b in lab.svc.db.all("SELECT status FROM backups")] == ["failed"] and not list(backup.backup_root().glob("b*"))
    assert all(lab.n[x].channel["sql"] == "Yes" for x in ("db-02", "db-03")), "the replica that was paused for the copy applies again"
    return j


def test_a_backup_without_a_table_is_not_kept_and_names_it(lab):
    lab.cluster()
    for n in lab.n.values():
        n.data["shop"]["log"] = [1, 2]
        n.leaves_out = {"log"}
    j = failed(lab, "shop.log", "빠")
    assert "shop.orders" not in j["error"]


def test_a_backup_without_the_rows_of_a_table_is_not_kept_and_names_it(lab):
    lab.cluster()
    for n in lab.n.values():
        n.without_rows = {"orders"}
    failed(lab, "shop.orders", "행")


def test_a_backup_that_did_not_end_is_not_kept(lab):
    lab.cluster()
    for n in lab.n.values():
        n.breaks_off = True
    failed(lab, "끝까지")


def test_a_table_that_was_dropped_in_the_meantime_is_not_missed(lab):
    lab.cluster(("db-01",))
    lab.n["db-01"].data["shop"]["tmp"] = []
    lab.w.during_dump = lambda n: n.data["shop"].pop("tmp", None)
    j = lab.go("backup", cluster_id=lab.cid)
    assert j["status"] == "succeeded", (j["error"], j["log"])


@pytest.mark.parametrize("engine", ["MRG_MyISAM", "FEDERATED", "CONNECT", "SPIDER", "OQGRAPH", "VP"])
def test_a_table_whose_rows_live_elsewhere_is_no_gap(lab, engine):
    """The program copies the definition only, always, and says nothing of it: the job does."""
    lab.cluster(("db-01",))
    lab.n["db-01"].data["shop"]["both"], lab.n["db-01"].engine["both"], lab.n["db-01"].without_rows = [], engine, {"both"}
    j = lab.go("backup", cluster_id=lab.cid)
    assert j["status"] == "succeeded" and "shop.both" in j["log"], (j["error"], j["log"])


def test_the_way_back_of_a_restore_is_whole_too(lab):
    """The copy taken before a restore: without it nothing is overwritten."""
    lab.cluster(("db-01",))
    b = lab.go("backup", cluster_id=lab.cid)["result"]["backup_id"]
    assert lab.go("backup-verify", backup_id=b)["status"] == "succeeded"
    lab.w.app_write(lab.n["db-01"], 4)
    lab.n["db-01"].leaves_out = {"orders"}
    j = lab.go("restore", backup_id=b)
    assert j["status"] != "succeeded" and "shop.orders" in j["error"] and lab.n["db-01"].data["shop"]["orders"] == [1, 2, 3, 4]


def test_many_names_are_all_in_the_log_and_twenty_on_the_screen(lab):
    lab.cluster()
    names = {f"t{i:03}" for i in range(700)}
    for n in lab.n.values():
        n.data["shop"].update({t: [] for t in names})
        n.leaves_out = names
    j = failed(lab, "700개", "외 680개")
    assert "shop.t699" in j["log"] and "shop.t699" not in j["error"]


@pytest.mark.parametrize("held", [("orders", "log"), ("orders",)])
def test_a_new_replica_is_not_filled_from_a_dump_that_lacks_a_table(tmp_path, monkeypatch, held):
    import asyncio
    from types import SimpleNamespace as Any
    from dboc import config
    from dboc.jobs import StepFailed
    from dboc.mariadb import replication
    sent, engines = [], {"orders": "InnoDB", "log": "InnoDB"}
    nodes = [{"id": i, "host_id": i, "host_name": f"db-0{i}", "address": f"192.0.2.{i}", "port": 3306} for i in (1, 2)]

    async def admin(ctx, m, st, **_):
        text = st[0] if isinstance(st, tuple) else st
        for start, rows in (("SELECT @@global.sql_select_limit", [(18446744073709551615,)]), ("SELECT s.SCHEMA_NAME", []), ("SELECT SCHEMA_NAME", [("d1",)]), ("SELECT User, Host", []),
                            ("SELECT TABLE_NAME, TABLE_TYPE", [(t, 1) for t in engines]), ("SELECT TABLE_NAME, ENGINE", list(engines.items()))):
            if text.startswith(start):
                return [Any(rows=rows)]
        raise AssertionError(text)

    class Conn:
        async def __aenter__(self): return self
        async def __aexit__(self, *_): pass

        async def download(self, command, path, **_):
            path.write_bytes(dump(tmp_path, *map(table, held), end="-- SET GLOBAL gtid_slave_pos='0-1-9';\n" + END).read_bytes())
            return {"size": 1, "sha256": "0" * 64, "exit": 0, "stderr": ""}

        async def upload(self, command, path, **_):
            sent.append(command)
            return Any(ok=True, stderr="")

    async def connect(*_, **__): return Conn()
    async def status(*_): return {"channels": [], "gtid_binlog_pos": ""}
    for name, value in (("admin", admin), ("node_status", status), ("members", lambda *_: nodes), ("host_row", lambda *_: {})):
        monkeypatch.setattr(replication, name, value)
    monkeypatch.setattr(config, "settings", Any(data_dir=tmp_path))
    ctx = Any(params={"cluster_id": 1, "primary_service_id": 1, "port": 3306, "series": "11.8"}, data={"service_id": 2}, result={}, db=None, job_id=1, log=lambda *_: None, ssh=connect,
              engine=Any(ssh=Any(connect=connect)), host={"name": "db-02", "id": 2})
    seed = next(s for s in replication._add_steps(ctx) if s.key == "seed")
    if len(held) == 2:
        assert "0-1-9" in asyncio.run(seed.fn(ctx)) and len(sent) == 1
    else:
        with pytest.raises(StepFailed, match="d1.log"):
            asyncio.run(seed.fn(ctx))
        assert not sent
    assert not list((tmp_path / "tmp").iterdir())


def test_a_limit_on_every_answer_is_no_backup(lab):
    """SET GLOBAL sql_select_limit cuts the rows of a dump off as well, and neither the server nor the program says so."""
    lab.cluster()
    for n in lab.n.values():
        n.select_limit = 2000
    failed(lab, "sql_select_limit", "2000")


def test_the_names_are_read_in_pages(lab, monkeypatch):
    """One answer has a limit; a primary with very many tables could be backed up before."""
    from dboc.mariadb import replication
    monkeypatch.setattr(replication, "_PAGE", 3)
    lab.cluster(("db-01",))
    lab.n["db-01"].data["shop"].update({f"t{i}": [i] for i in range(7)})
    assert lab.go("backup", cluster_id=lab.cid)["status"] == "succeeded"
    lab.n["db-01"].leaves_out = {"t6"}
    assert "shop.t6" in lab.go("backup", cluster_id=lab.cid)["error"]


@pytest.mark.parametrize("option,stops", [("--as-of=2020-06-01 00:00:00", True), ("--loose-as_of=x", True), ("--as_of=x", True), ("--quick --max_allowed_packet=16M", False), ("", False)])
def test_the_rows_of_another_day_are_not_asked_for(tmp_path, option, stops):
    """as-of= in [mysqldump] gave the rows a system-versioned table had then, with nothing in the dump to tell."""
    import subprocess
    from dboc.mariadb import dumpfile
    (tmp_path / "mariadb-dump").write_text(f"#!/bin/sh\n[ \"$1\" = --print-defaults ] && echo 'mariadb-dump would have been started with the following arguments:' && echo '{option} '\n")
    (tmp_path / "mariadb-dump").chmod(0o755)
    r = subprocess.run(["bash", "-c", f"set -o pipefail; {dumpfile.NOW}echo went on"], env={"PATH": f"{tmp_path}:/usr/bin:/bin"}, capture_output=True, text=True)
    assert (r.returncode != 0 and not r.stdout) if stops else r.stdout == "went on\n"
    assert bool(dumpfile.stopped(r.stderr)) is stops


def test_the_reason_reaches_the_screen(lab):
    lab.cluster()
    for n in lab.n.values():
        n.as_of = True
    failed(lab, "as-of", "옛날의 행")


def test_both_dumps_are_asked_to_speak():
    """compact or skip-comments in the option file takes these lines away: told on the command line, after it."""
    from test_own_socket import _in_code
    from dboc.mariadb import dumpfile
    for file in ("backup.py", "replication.py"):
        assert _in_code(file, "cmd").startswith("set -o pipefail; " + dumpfile.NOW)
        words = _in_code(file, "cmd").split("; esac; ")[-1].split()
        assert {"--comments", "--skip-compact"} <= set(words), words
