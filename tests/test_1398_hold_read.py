"""A hold that cannot be opened is different from no hold (#1398)."""

from pathlib import Path

import pytest

from agenttalk import attention, cli, doctor, threads, web
from agenttalk.store import Store
from agenttalk.wrapper.obligations import DetectionCommitGate


@pytest.fixture
def team(tmp_path):
    store = Store(tmp_path)
    store.init(["alpha", "beta", "gamma"])
    store.set_operator_facing("alpha")
    store.write_config_blocked_hold("beta", summary="owed_action_compliance_breaker")
    store.write_config_blocked_hold("gamma", summary="repair this")
    return store


@pytest.fixture
def state(request, team, monkeypatch):
    if request.param == "locked":
        original = Path.read_text
        target = team.config_blocked_hold_path("beta")

        def read(path, *args, **kwargs):
            if path == target:
                raise PermissionError("held by another program")
            return original(path, *args, **kwargs)

        monkeypatch.setattr(Path, "read_text", read)
    return request.param


@pytest.mark.parametrize("state", ["locked", "readable"], indirect=True)
def test_hold_read_distinguishes_unopenable(team, state):
    rec = team.read_config_blocked_hold("beta")
    assert rec["state"] == ("unreadable" if state == "locked" else "config_blocked")
    assert team.read_config_blocked_hold("alpha") is None


@pytest.mark.parametrize("state", ["locked", "readable"], indirect=True)
@pytest.mark.parametrize("surface", ["cli", "web"])
def test_attention_shows_unopenable_hold_without_hiding_other_cards(team, state, surface):
    if surface == "cli":
        items = cli._collect_attention_items(team, for_agent=None, roster=["beta", "gamma"])
    else:
        items = web._collect_web_attention_items(team, ["beta", "gamma"], None, [])
    titles = [str(item.get("title")) for item in items]
    assert any("gamma" in title and "hold" in title for title in titles)
    assert any(
        "beta" in title and ("could not be read" if state == "locked" else "config-blocked hold") in title
        for title in titles
    )
    if state == "locked":
        warning = next(item for item in items if item.get("title") == "beta: hold could not be read")
        assert str(team.config_blocked_hold_path("beta")) in warning["recommendation"]


@pytest.mark.parametrize("state", ["locked", "readable"], indirect=True)
def test_page_payload_keeps_other_cards_and_names_hold(team, state):
    payload = web.build_attention(web.RootDescriptor(team, "team"), agents=[])
    titles = [item["title"] for item in payload["items"]]
    assert "errors" not in payload
    assert any("gamma" in title and "hold" in title for title in titles)
    assert any(
        "beta" in title and ("could not be read" if state == "locked" else "config-blocked hold") in title
        for title in titles
    )
    if state == "locked":
        warning = next(item for item in payload["items"] if "beta: hold could not be read" in item["title"])
        assert warning["severity"] == "med"
        assert str(team.config_blocked_hold_path("beta")) in warning["detail"]
    assert not payload.get("summary_line", "").lower().startswith("nothing")


def test_unopenable_hold_alone_cannot_look_like_nothing_needs_attention(tmp_path, monkeypatch, capsys):
    team = Store(tmp_path)
    team.init(["alpha", "beta", "gamma"])
    team.set_operator_facing("alpha")
    team.write_config_blocked_hold("beta", summary="repair this")
    original = Path.read_text

    def read(path, *args, **kwargs):
        if path == team.config_blocked_hold_path("beta"):
            raise PermissionError("held by another program")
        return original(path, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", read)
    items = cli._collect_attention_items(team, for_agent=None, roster=["beta", "gamma"])
    queue = attention.build_queue(items, [], now_iso="2026-12-29T12:00:00Z")
    cli._print_attention(queue["items"], queue["summary"], None)
    text = capsys.readouterr().out
    assert "beta: hold could not be read" in text and "nothing needs the operator" not in text.lower()
    assert str(team.config_blocked_hold_path("beta")) in text
    payload = web.build_attention(web.RootDescriptor(team, "team"), agents=[])
    [warning] = [item for item in payload["items"] if "beta: hold could not be read" in item["title"]]
    assert warning["severity"] == "med"


@pytest.mark.parametrize("state", ["locked", "readable"], indirect=True)
def test_doctor_reports_unopenable_hold(team, state):
    check = doctor._check_config_blocked_holds(team)
    assert check is not None
    assert "beta" in check.details
    assert ("could not" in check.details) == (state == "locked")
    assert "gamma" in check.details
    if state == "locked":
        path = team.config_blocked_hold_path("beta")
        assert (
            f"The hold of beta could not be read. Close the program that has {path} open, or remove a folder "
            "or a permission that is in the way. Then run `agenttalk doctor` again. "
            "Do not ask for a restart before that."
        ) in check.fix
        assert "For readable holds" in check.fix


def test_doctor_only_unreadable_never_recommends_restart(tmp_path, monkeypatch):
    team = Store(tmp_path)
    team.init(["beta"])
    target, original = team.config_blocked_hold_path("beta"), Path.read_text

    def read(path, *args, **kwargs):
        if path == target:
            raise PermissionError("locked")
        return original(path, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", read)
    check = doctor._check_config_blocked_holds(team)
    assert check is not None and "Do not ask for a restart before that." in check.fix
    assert "request-restart" not in check.fix


def test_page_payload_keeps_a_long_hold_path(team, monkeypatch):
    original = team.read_config_blocked_hold
    path = "C:/" + "long-directory/" * 28 + "beta.json"
    monkeypatch.setattr(
        team,
        "read_config_blocked_hold",
        lambda agent: {"agent": agent, "state": "unreadable", "path": path} if agent == "beta" else original(agent),
    )
    payload = web.build_attention(web.RootDescriptor(team, "team"), agents=[])
    warning = next(item for item in payload["items"] if item["title"] == "beta: hold could not be read")
    assert path in warning["detail"]


@pytest.mark.parametrize("state", ["locked", "readable"], indirect=True)
def test_unopenable_hold_does_not_hide_the_notice(team, state):
    meta = {"dead_letter": "true", "config_blocked": "true"}
    assert threads.wrapper_notice_has_canonical_row(team, meta, "beta") == (state == "readable")


@pytest.mark.parametrize("state", ["locked", "readable"], indirect=True)
def test_unopenable_hold_is_never_cleared_as_a_compliance_hold(team, state, monkeypatch):
    gate = object.__new__(DetectionCommitGate)
    gate.store, gate.agent = team, "beta"
    calls = []
    monkeypatch.setattr(team, "clear_config_blocked_hold", calls.append)
    gate._clear_compliance_breaker_hold()
    assert calls == (["beta"] if state == "readable" else [])


def test_malformed_hold_that_can_be_opened_is_still_ignored(team):
    team.config_blocked_hold_path("beta").write_text("{broken", encoding="utf-8")
    assert team.read_config_blocked_hold("beta") is None
