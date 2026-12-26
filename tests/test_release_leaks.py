"""What the check before a release finds in a file, and what it lets pass."""
import importlib.util
from pathlib import Path

import pytest

spec = importlib.util.spec_from_file_location("make_release", Path(__file__).parent.parent / "scripts/make_release.py")
mr = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mr)


def found(monkeypatch, text, path="docs/RELEASE.md"):
    monkeypatch.setattr(mr, "content", lambda p: text.encode())
    return mr.leaks([path])


@pytest.mark.parametrize("text", [
    "node at " + "192.168." + "0.7", "10." + "20.30.40:3306", "172." + "20.1.5", "x 192.168." + "111.30 y",
    "write to someone" + "@naver.com", "someone.else" + "@example-company.co.kr", "ghp" + "_" + "a1B2" * 9, "github" + "_pat_" + "a1B2c3" * 5, "AKIA" + "ABCDEFGH12345678",
    "/home/" + "someone/x"])
def test_it_is_found(monkeypatch, text):
    assert found(monkeypatch, text), text


@pytest.mark.parametrize("text", ["10.0.0.11 is an example", "10.77.0.12", "127.0.0.1", "192.0.2.21", "MariaDB 10.11.20", "version 10.6.23", "172.15.0.1", "noreply@anthropic.com", "admin@example.com", "root@localhost",
                                  "mysql -h 1.10.20.30.40"])
def test_it_is_not_one(monkeypatch, text):
    assert not found(monkeypatch, text)


def test_no_file_is_excused_for_every_address(monkeypatch):
    for p in ("tests/test_core.py", "tests/test_sql_console.py"):
        assert found(monkeypatch, "192.168." + "111.42", p)


def test_the_tree_that_would_be_published_is_clean():
    assert mr.leaks(mr.release_files()) == []
