"""Reader and writer regression cases adapted from the earlier #1237 test file."""

import threading
import time
from pathlib import Path

import pytest

from agenttalk import store as store_mod
from agenttalk.store import Store

CANNOT = "Cannot read this agent's position"


@pytest.fixture
def team(tmp_path):
    store = Store(tmp_path)
    store.init(["alpha", "beta"])
    return store


def _position(store: Store) -> Path:
    return store.state_dir / "beta.cursor"


def _pauses(monkeypatch, then=None) -> list[float]:
    """Record the reader's pauses instead of sleeping; ``then(n)`` runs at the n-th pause."""
    pauses: list[float] = []

    def sleep(seconds):
        pauses.append(seconds)
        if then is not None:
            then(len(pauses))

    monkeypatch.setattr(store_mod, "_pause", sleep, raising=False)
    return pauses


def _unreadable(monkeypatch, store: Store, when=lambda: True) -> None:
    """The position file cannot be opened (another program holds it, or access is denied) while ``when()``."""
    real, path = Path.read_text, _position(store)

    def read_text(p, *args, **kwargs):
        if p == path and when():
            raise PermissionError(13, "Access is denied", str(p))
        return real(p, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", read_text)


def test_an_empty_position_gets_one_short_second_look_and_stays_nothing_read(team, monkeypatch):
    _position(team).write_bytes(b"")
    pauses = _pauses(monkeypatch)
    assert team.cursor("beta") == "" and len(pauses) == 1


def test_the_second_look_is_not_one_of_the_callers_own_sleeps(team, monkeypatch):
    """A caller that counts its own sleeps (wait's backoff) sees the same ones as before #1237 (combined run)."""
    _position(team).write_bytes(b"")
    pauses = _pauses(monkeypatch)
    monkeypatch.setattr(time, "sleep", lambda _s: pytest.fail("the reader's look went through time.sleep"))
    assert team.cursor("beta") == "" and pauses == [0.005]


def test_an_empty_position_written_during_the_second_look_is_read(team, monkeypatch):
    first = team.send(sender="alpha", recipient="beta", body="one")
    _position(team).write_bytes(b"")
    _pauses(monkeypatch, then=lambda n: _position(team).write_text(first.id, encoding="utf-8"))
    assert team.cursor("beta") == first.id


def test_a_half_written_id_completed_during_the_looks_is_read(team, monkeypatch):
    first = team.send(sender="alpha", recipient="beta", body="one")
    _position(team).write_text(first.id[:12], encoding="utf-8")
    _pauses(monkeypatch, then=lambda n: n == 2 and _position(team).write_text(first.id, encoding="utf-8"))
    assert team.cursor("beta") == first.id


def test_a_half_written_id_that_stays_is_a_write_in_progress_not_nothing_read(team, monkeypatch):
    first = team.send(sender="alpha", recipient="beta", body="one")
    _position(team).write_text(first.id[:12], encoding="utf-8")
    pauses = _pauses(monkeypatch)
    with pytest.raises(ValueError, match=CANNOT) as refused:
        team.cursor("beta")
    assert refused.value.busy and "write may still be under way" in str(refused.value)
    assert 0 < sum(pauses) <= 0.2


@pytest.mark.parametrize("content", [b"not an id", b"\xff\xfe\x00junk"], ids=["text", "not-utf8"])
def test_damaged_content_stops_with_a_reason(team, monkeypatch, content):
    _position(team).write_bytes(content)
    _pauses(monkeypatch)
    with pytest.raises(ValueError, match=CANNOT) as refused:
        team.cursor("beta")
    assert not refused.value.busy and str(_position(team)) in str(refused.value)


def test_a_position_that_cannot_be_opened_is_not_nothing_read(team, monkeypatch):
    _pauses(monkeypatch)
    _unreadable(monkeypatch, team)
    with pytest.raises(ValueError, match="Access is denied"):
        team.cursor("beta")


@pytest.mark.parametrize("start", [0, 12], ids=["empty-first", "half-first"])
def test_a_real_direct_write_running_beside_the_reader_is_read_whole(team, monkeypatch, start):
    """No stand-in reads: another thread writes the real file as the sandbox does (open, part, then the rest),
    and finishes while the reader pauses before its second look."""
    first = team.send(sender="alpha", recipient="beta", body="one")
    begun, go = threading.Event(), threading.Event()

    def direct_write():
        with open(_position(team), "w", encoding="utf-8") as f:
            f.write(first.id[:start])
            f.flush()
            begun.set()
            go.wait(5)
            f.write(first.id[start:])

    writer = threading.Thread(target=direct_write)
    _pauses(monkeypatch, then=lambda n: n == 1 and (go.set(), writer.join(5)))
    writer.start()
    begun.wait(5)
    try:
        assert team.cursor("beta") == first.id
    finally:
        go.set()
        writer.join(5)


def test_the_display_reader_says_unknown_with_the_reason(team, monkeypatch):
    _position(team).write_bytes(b"not an id")
    _pauses(monkeypatch)
    known, why = team.cursor_unknown("beta")
    assert known is None and CANNOT in why
    _position(team).write_bytes(b"")
    assert team.cursor_unknown("beta") == ("", "")


def test_issue_case_1_ack_of_an_older_id_does_not_move_the_position_back(team, monkeypatch):
    first = team.send(sender="alpha", recipient="beta", body="one")
    second = team.send(sender="alpha", recipient="beta", body="two")
    team.advance_cursor("beta", second.id)
    _pauses(monkeypatch)
    _unreadable(monkeypatch, team)
    with pytest.raises(ValueError):
        team.advance_cursor("beta", first.id)
    monkeypatch.undo()
    assert team.cursor("beta") == second.id


def test_a_set_aside_with_an_unreadable_position_moves_nothing(team):
    """Before: the message left the inbox first, and only then did the position fail to read."""
    msg = team.send(sender="alpha", recipient="beta", body="poison")
    _position(team).write_bytes(b"\xff\xfe")
    with pytest.raises(ValueError, match="not UTF-8"):
        team.dead_letter("beta", {"id": msg.id}, reason="test", failure_class="poison", at="t")
    assert (team.messages_dir / f"{msg.id}.json").exists()
    assert not (team.dead_letter_dir / "beta").exists() or not any((team.dead_letter_dir / "beta").iterdir())


def test_a_usage_notice_still_shows_when_that_agents_position_is_unknown(tmp_path):
    """Before: an unreadable position hid the agent's notices that nobody was told about."""
    from test_provider_wait_readers import cool, make_store

    store, mid = make_store(tmp_path)
    cool(store, mid, "overloaded")
    _position(store).write_bytes(b"\xff\xfe")
    assert [n["message_id"] for n in store.list_unrouted_usage_notices()] == [mid]


def test_set_cursor_never_overwrites_a_position_that_cannot_be_read(team):
    """Review P2: the setter itself refuses, not only the callers that read first."""
    msg = team.send(sender="alpha", recipient="beta", body="one")
    _position(team).write_text("damaged", encoding="utf-8")
    with pytest.raises(ValueError):
        team.set_cursor("beta", msg.id)
    assert _position(team).read_text(encoding="utf-8") == "damaged"
