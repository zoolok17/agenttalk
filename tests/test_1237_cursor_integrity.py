"""A damaged cursor or message must not silently lose or replay inbox work."""

from pathlib import Path

import pytest

from agenttalk import cli
from agenttalk.store import Store


@pytest.fixture
def team(tmp_path):
    store = Store(tmp_path)
    store.init(["alpha", "beta"])
    return store


def ack(store, message_id):
    return cli.main(["--root", str(store.root), "ack", "--for", "beta", "--id", message_id])


def test_ack_of_read_message_does_not_write_or_read_twice(team, monkeypatch):
    first = team.send(sender="alpha", recipient="beta", body="first")
    second = team.send(sender="alpha", recipient="beta", body="second")
    team.advance_cursor("beta", second.id)
    read_text = Path.read_text
    path = team.state_dir / "beta.cursor"
    reads = []

    def once(p, *args, **kwargs):
        if p == path:
            reads.append(True)
            if len(reads) > 1:
                raise AssertionError("cursor was read again")
        return read_text(p, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(Path, "read_text", once)
        patch.setattr(team.__class__, "set_cursor", lambda *_: pytest.fail("cursor was written"))
        assert ack(team, first.id) == 0
    assert len(reads) == 1


def test_ack_of_uppercase_extension_does_not_hide_older_unread(team):
    first = team.send(sender="alpha", recipient="beta", body="older unread")
    second = team.send(sender="alpha", recipient="beta", body="renamed file")
    canonical = team.messages_dir / f"{second.id}.json"
    intermediate = team.messages_dir / f"{second.id}.renaming"
    uppercase = team.messages_dir / f"{second.id}.JSON"
    canonical.replace(intermediate)
    intermediate.replace(uppercase)
    if not canonical.exists():  # only a disk that ignores capitals (Windows, the macOS default) finds it
        pytest.skip("this disk tells capitals apart, so the lowercase name does not resolve")
    visible = [m.id for m in team.unread_for("beta")]
    assert first.id in visible
    assert second.id not in visible

    result = ack(team, second.id)
    remaining = [m.id for m in team.unread_for("beta")]
    assert result != 0
    assert first.id in remaining, "ack silently skipped the older unread message"
