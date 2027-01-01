"""A few fixed stories in every ordinary test run. The long run is `python tests/stories/run.py`."""

import collections
import os
import signal

import pytest
from story_common import Team, build_parser, main, play, story
from area_answers import Answers, Skipped
from area_reset import Reset

from agenttalk import cli, threads

AREAS = {"answers": Answers, "reset": Reset, "skipped": Skipped}
# One fault each, planted in memory: what it breaks, and how the story test has to notice.
PLANTED = {
    "answers": ("_classify_event", lambda *args: None, "threads, only in"),  # no answer closes a request
    "reset": ("derive_threads", lambda *args, **kwargs: [], "not warned about: request"),
}


@pytest.fixture(autouse=True)
def quiet_team(monkeypatch):
    for name in [n for n in os.environ if n.startswith("AGENTTALK")]:
        monkeypatch.delenv(name)
    monkeypatch.setattr(cli, "build_parser", build_parser)


@pytest.mark.parametrize("name", sorted(AREAS))
def test_fixed_stories_match_their_record(tmp_path, name):
    offered, taken = collections.Counter(), collections.Counter()
    for seed in range(1, 5):
        steps, wrong = story(AREAS[name], seed, tmp_path, offered, taken)
        assert not wrong, f"story {seed}: {'; '.join(steps)}"
    assert taken and set(taken) <= set(offered)


@pytest.mark.parametrize("name", sorted(PLANTED))
def test_a_planted_fault_is_seen(tmp_path, monkeypatch, capsys, name):
    attribute, fault, noticed = PLANTED[name]
    monkeypatch.setattr(threads, attribute, fault)
    assert play(AREAS[name], 1, 4, tmp_path) == 1

    assert noticed in capsys.readouterr().out


def test_a_step_never_taken_is_reported(tmp_path, capsys):
    assert play(Reset, 1, 1, tmp_path) == 3
    assert "never taken: " in capsys.readouterr().out


def test_story_814_of_reset_ends_with_nothing_open(tmp_path):
    offered, taken = collections.Counter(), collections.Counter()
    assert not story(Reset, 814, tmp_path, offered, taken)[1]
    assert taken["end", "nothing open"] == 1


def test_a_story_that_no_longer_reaches_its_step_is_reported(tmp_path, capsys):
    one = type("One", (Team,), {"always": {1: ("gone",)}, "moves": lambda team: [(("wait",), "wait")],
                                "wait": lambda team: None})  # every step offered is taken, the named one never
    assert play(one, 1, 1, tmp_path) == 3
    assert "story 1 no longer reaches: gone" in capsys.readouterr().out


def test_ctrl_c_inside_a_command_ends_the_run(monkeypatch, capsys):
    monkeypatch.setattr(threads, "derive_threads", lambda *args, **kwargs: signal.raise_signal(signal.SIGINT))

    assert main(AREAS, ["--area", "answers", "--stories", "1-2"]) == 130

    assert "stopped by Ctrl+C" in capsys.readouterr().out
