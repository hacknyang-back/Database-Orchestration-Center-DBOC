"""The role model (role_model.py) in its short form, for every run of the suite: stories that once broke a rule, and a fixed number of made-up ones.

The long form, before a release, goes on until its time is over:  python -m tests.role_model --minutes 50 --workers 4 --out broken/"""
import json
import os
from pathlib import Path

import pytest
from hypothesis import seed
from hypothesis.stateful import run_state_machine_as_test

import role_model
from role_model import Broken, Play, machine, replay, settings_for, shorten

STORIES = sorted((Path(__file__).parent / "stories").glob("*.json"))


@pytest.mark.parametrize("file", STORIES, ids=lambda f: f.stem)
def test_a_story_that_broke_a_rule_once_does_not_any_more(file):
    assert replay(json.loads(file.read_text())["story"]) == ""


def test_made_up_stories():
    """The same ones on every run. DBOC_MODEL_EXAMPLES: how many of each seed."""
    for n in range(3):
        run_state_machine_as_test(seed(n)(machine()), settings=settings_for(int(os.environ.get("DBOC_MODEL_EXAMPLES", 60)), print_blob=False))
    went = role_model.COUNTS                # they get somewhere: role changes that end in every way, and more than one server open
    assert all(went.get(k) for k in ("switchover succeeded", "failover succeeded", "switchover failed", "failover failed", "failover interrupted", "쓰기 가능 2대", "쓰기 가능 0대")), went


# ---- the model has teeth: with a safeguard taken out it finds the story again ----

def test_without_the_alerts_a_second_writer_is_noticed_by_the_model(monkeypatch):
    from dboc import collector
    monkeypatch.setattr(collector, "_writers", lambda *a: [])
    assert "경보가 없음" in replay([["by-hand", "db-03", "off"]])


def test_without_closing_isolated_servers(monkeypatch):
    from dboc.collector import Collector

    async def nothing(self):
        pass
    monkeypatch.setattr(Collector, "keep_isolated_closed", nothing)
    assert "수집이 돈 뒤에도 열려 있음" in replay([["island", "db-01"], ["job", "failover", "db-02", []], ["heal", "db-01"]])


def test_without_looking_at_the_other_servers(monkeypatch):
    from dboc.mariadb import replication

    async def nobody(ctx, ms):
        return {}
    monkeypatch.setattr(replication, "_open_servers", nobody)
    assert "엶" in replay([["by-hand", "db-03", "off"], ["job", "switchover", "db-02", []]])


def test_a_long_story_is_shortened_to_what_breaks_the_rule(monkeypatch):
    from dboc import collector
    monkeypatch.setattr(collector, "_writers", lambda *a: [])
    story, broke = shorten([["job", "switchover", "db-02", [[3, "late"]]], ["controller-restarts"], ["by-hand", "db-03", "off"], ["again", 0]])
    assert "경보가 없음" in broke and len(story) == 1


def test_a_second_approval_would_be_noticed(tmp_path, monkeypatch):
    play = Play(tmp_path)
    play.step("job", "switchover", "db-02", [])
    monkeypatch.setattr(play.lab.svc.jobs, "approve", lambda *a: None)
    with pytest.raises(Broken, match="두 번 승인"):
        play.step("again", 0)
    play.close()
