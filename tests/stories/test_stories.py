"""A few fixed stories in every ordinary test run. The long run is `python tests/stories/run.py`."""

import collections
import os

import pytest
from story_common import build_parser, play, story
from area_answers import Answers
from area_reset import Reset

from agenttalk import cli, threads

AREAS = {"answers": Answers, "reset": Reset}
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


@pytest.mark.parametrize("name", sorted(AREAS))
def test_a_planted_fault_is_seen(tmp_path, monkeypatch, capsys, name):
    attribute, fault, noticed = PLANTED[name]
    monkeypatch.setattr(threads, attribute, fault)

    assert play(AREAS[name], 1, 4, tmp_path) == 1

    assert noticed in capsys.readouterr().out


def test_a_step_never_taken_is_reported(tmp_path, capsys):
    assert play(Reset, 1, 1, tmp_path) == 3

    assert "never taken: " in capsys.readouterr().out
