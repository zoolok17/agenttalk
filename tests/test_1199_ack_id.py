"""#1199: ack moves the read position only to a real message of this agent, and changes nothing when it refuses."""

import json
import os
import time
from pathlib import Path

import pytest

from agenttalk import cli, signing
from agenttalk.store import Store

FUTURE = "99991231-235959-999999-abcd"
PAST = "20000101-000000-000000-abcd"


@pytest.fixture
def team(tmp_path, monkeypatch):
    monkeypatch.setenv("AGENTTALK_HMAC_KEY_FILE", str(tmp_path / "signing.key"))  # a signing key stays in the test
    store = Store(tmp_path)
    store.init(["alpha", "beta", "gamma"])
    return store


def _send(store, recipient="beta", sender="alpha", kind="note", **meta):
    return store.send(sender=sender, recipient=recipient, kind=kind, body="hello", meta=meta).id


def _file(store, message_id):
    return store.messages_dir / f"{message_id}.json"


def _ack(store, *options):
    return cli.main(["--root", str(store.root), "ack", "--for", "beta", *options])


def _state(store):
    position = store.state_dir / "beta.cursor"
    return position.read_bytes() if position.exists() else None, store.read_threadstate("beta")


def _refused(store, capsys, *options):
    """Run a refused ack; return its error text."""
    before = _state(store)
    capsys.readouterr()
    assert _ack(store, *options) == 2
    output = capsys.readouterr()
    assert _state(store) == before
    assert output.out == ""
    assert output.err.startswith("agenttalk ack: refusing - ") and "Nothing was changed." in output.err
    return output.err


def _accepted(store, *options, moves):
    before = _state(store)
    assert _ack(store, *options) == 0
    if moves is None:
        assert _state(store) == before
    else:
        assert store.cursor("beta") == moves


@pytest.fixture
def halfway(team):
    """Beta has read its first message; a second one is unread."""
    first = _send(team, request_id="rq-1")
    team.advance_cursor("beta", first)
    return team, first, _send(team)


# ------------------------------------------------------------------ refused


@pytest.mark.parametrize("which", ["empty", "cut off", "valid"])
def test_id_and_to_request_together_are_refused(halfway, capsys, which):
    store, _, unread = halfway
    value = {"empty": "", "cut off": unread[:-1], "valid": unread}[which]
    assert "not both" in _refused(store, capsys, "--to-request", "rq-1", "--id", value)


def test_empty_to_request_is_refused(halfway, capsys):
    assert "--to-request is empty" in _refused(halfway[0], capsys, "--to-request", "")


def test_empty_to_request_with_an_id_is_refused(halfway, capsys):
    store, _, unread = halfway
    assert "not both" in _refused(store, capsys, "--to-request", "", "--id", unread)


def test_empty_id_is_refused(halfway, capsys):
    assert "--id is empty" in _refused(halfway[0], capsys, "--id", "")


@pytest.mark.parametrize(
    "change",
    [
        lambda i: "rq-1",
        lambda i: "latest",
        lambda i: i[:-1],
        lambda i: " ",
        lambda i: i + " ",
        lambda i: " " + i,
        lambda i: i + "\n",
        lambda i: i + "\r\n",
        lambda i: "../messages/" + i,
        lambda i: i + ".json",
    ],
    ids=[
        "request id",
        "word",
        "cut off",
        "space",
        "space after",
        "space before",
        "line break",
        "windows line break",
        "path",
        "file name",
    ],
)
def test_text_that_is_no_message_id_is_refused(halfway, capsys, change):
    store, _, unread = halfway
    error = _refused(store, capsys, "--id", change(unread))
    assert "is not a message id" in error
    assert error.count("\n") == 2  # the refusal and the hint: a line break in the value adds no line


def _other_copy(store):
    copies = [_send(store, recipient=who, broadcast_id="b1") for who in ("beta", "gamma")]
    return copies[1]


def _other_case(store):
    message_id = _send(store)
    while message_id.swapcase() == message_id:  # four digits have no other case
        message_id = _send(store)
    return message_id.swapcase()


@pytest.mark.parametrize(
    "make",
    [
        lambda s: FUTURE,
        lambda s: _send(s, recipient="gamma"),
        lambda s: _send(s, recipient="gamma", sender="beta"),
        _other_copy,
        _other_case,
    ],
    ids=["unknown", "to another agent", "sent by beta", "another member's broadcast copy", "other letter case"],
)
def test_an_id_ahead_that_is_not_betas_is_refused(halfway, capsys, make):
    store = halfway[0]
    message_id = make(store)
    assert f"{message_id} is not an unread message to beta" in _refused(store, capsys, "--id", message_id)


def _rewrite(path, **fields):
    path.write_text(json.dumps({**json.loads(path.read_text(encoding="utf-8")), **fields}), encoding="utf-8")


def _quarantine(path):
    path.parent.with_name("quarantine").mkdir(exist_ok=True)
    path.rename(path.parent.with_name("quarantine") / path.name)


@pytest.mark.parametrize(
    "damage",
    [
        lambda p: p.write_text("{", encoding="utf-8"),
        lambda p: p.write_bytes(b"\xff\xfe\x80"),
        lambda p: _rewrite(p, id=FUTURE),
        lambda p: _rewrite(p, **{"from": "stranger"}),
        _quarantine,
        lambda p: p.unlink(),
        lambda p: (p.unlink(), p.mkdir()),
    ],
    ids=[
        "broken JSON",
        "broken UTF-8",
        "other id inside",
        "sender off the roster",
        "quarantined",
        "deleted",
        "cannot be opened",
    ],
)
def test_a_message_that_would_not_be_delivered_is_refused(halfway, capsys, damage):
    store, _, unread = halfway
    damage(_file(store, unread))
    assert "is not an unread message" in _refused(store, capsys, "--id", unread)


@pytest.mark.parametrize("fault", ["changed text", "no signature", "unreadable key"])
def test_a_signed_store_refuses_what_it_would_not_deliver(team, capsys, fault):
    unsigned = _send(team)
    key = signing.init_key(team.project_id())
    signed = _send(team)
    if fault == "changed text":
        _rewrite(_file(team, signed), body="changed")
    elif fault == "unreadable key":
        key.write_text("no key", encoding="utf-8")
    _refused(team, capsys, "--id", unsigned if fault == "no signature" else signed)


@pytest.mark.parametrize("value", ["", "rq-1", "latest", FUTURE + "\n"])
def test_the_store_never_saves_a_position_that_is_no_message_id(halfway, value):
    store = halfway[0]
    before = _state(store)
    with pytest.raises(ValueError, match="not a message id"):
        store.advance_cursor("beta", value)
    assert _state(store) == before
    assert store.can_ack("beta", value) is False


# ----------------------------------------------------------------- accepted


@pytest.mark.parametrize("kind", ["note", "composing", "progress"])
def test_an_own_unread_message_moves_the_position(halfway, kind):
    store = halfway[0]
    message_id = _send(store, kind=kind)
    _send(store)
    _accepted(store, "--id", message_id, moves=message_id)


def test_own_broadcast_copy_moves_the_position(halfway):
    store = halfway[0]
    copies = [_send(store, recipient=who, broadcast_id="b1") for who in ("gamma", "beta")]
    _accepted(store, "--id", copies[1], moves=copies[1])


def test_broken_files_around_a_good_message_do_not_matter(halfway):
    store, _, unread = halfway
    for name in (PAST, FUTURE, "damaged"):
        _file(store, name).write_bytes(b"\xff{")
    _accepted(store, "--id", unread, moves=unread)


def test_a_signed_message_moves_the_position(team):
    signing.init_key(team.project_id())
    message_id = _send(team)
    _accepted(team, "--id", message_id, moves=message_id)


def test_the_id_at_the_position_changes_nothing_and_the_next_one_moves(halfway):
    store, first, unread = halfway
    _accepted(store, "--id", first, moves=None)
    _accepted(store, "--id", unread, moves=unread)


@pytest.mark.parametrize("which", ["own", "unknown", "another agent's"])
def test_an_id_behind_the_position_changes_nothing(team, which):
    ids = {"own": _send(team), "unknown": PAST, "another agent's": _send(team, recipient="gamma")}
    team.advance_cursor("beta", _send(team))
    _accepted(team, "--id", ids[which], moves=None)


def test_an_archived_message_changes_nothing(halfway):
    store, first, unread = halfway
    store.advance_cursor("beta", unread)
    assert [row["id"] for row in store.archive_messages_below(unread)] == [first]
    _accepted(store, "--id", first, moves=None)


def test_a_dead_lettered_message_changes_nothing(halfway):
    store, _, unread = halfway
    record = json.loads(_file(store, unread).read_text(encoding="utf-8"))
    store.dead_letter("beta", record, reason="x", failure_class="poison", at="t")
    assert not _file(store, unread).exists()
    _accepted(store, "--id", unread, moves=None)


def test_a_good_id_repairs_a_position_the_old_fault_broke(halfway):
    store, _, unread = halfway
    (store.state_dir / "beta.cursor").write_text("rq-1", encoding="utf-8")
    _accepted(store, "--id", unread, moves=unread)


def test_ack_without_an_id_moves_to_the_newest_message(halfway):
    store = halfway[0]
    _accepted(store, moves=_send(store))


def test_to_request_alone_closes_the_request_and_keeps_the_position(halfway):
    store, first, _ = halfway
    assert _ack(store, "--to-request", "rq-1") == 0
    assert store.read_threadstate("beta")["rq-1"]["closed"] is True
    assert store.cursor("beta") == first


# ---------------------------------------------------------- order and effort


@pytest.mark.parametrize(
    "options",
    [
        ["--id", ""],
        ["--id", "rq-1"],
        ["--to-request", ""],
        ["--to-request", "rq-1", "--id", ""],
    ],
    ids=["empty id", "no message id", "empty request", "both"],
)
def test_a_running_managed_lead_loop_is_reported_first(halfway, monkeypatch, options):
    store = halfway[0]
    monkeypatch.delenv("AGENTTALK_LEAD_LOOP_LEASE", raising=False)
    store.set_managed_lead_loop("beta")
    assert store.acquire_lead_loop_lease("beta", owner_pid=os.getpid(), now=time.time())
    before = _state(store)
    assert _ack(store, *options) == 7
    assert _state(store) == before


def test_only_the_named_message_file_is_read_and_only_when_it_is_ahead(halfway, monkeypatch):
    store, first, unread = halfway
    last = _send(store)
    read = []
    original = type(store.messages_dir).read_text

    def counted(path, *args, **kwargs):
        if path.parent.name == "messages":
            read.append(path.stem)
        return original(path, *args, **kwargs)

    monkeypatch.setattr(type(store.messages_dir), "read_text", counted)
    for message_id in (PAST, first):
        _accepted(store, "--id", message_id, moves=None)
    assert read == []
    assert _ack(store, "--id", "../messages/" + last) == 2
    assert read == []
    _accepted(store, "--id", unread, moves=unread)
    assert read == [unread] and last > unread


@pytest.mark.parametrize("content", [b"rq-1", b"\xff\xfe"], ids=["no-message-id", "not-utf-8"])
def test_a_named_message_replaces_a_damaged_position(halfway, capsys, content):
    store, _, unread = halfway
    (store.state_dir / "beta.cursor").write_bytes(content)
    capsys.readouterr()
    _accepted(store, "--id", unread, moves=unread)
    assert capsys.readouterr().out.count("the damaged read position of beta was replaced") == 1


@pytest.mark.parametrize("fault", ["busy", "no-id-given"])
def test_a_damaged_position_still_stops_the_other_cases(halfway, capsys, monkeypatch, fault):
    store, _, unread = halfway
    position = store.state_dir / "beta.cursor"
    position.write_bytes(b"rq-1")
    real = Path.read_text

    def read(path, *args, **kwargs):
        if fault == "busy" and path == position:
            raise PermissionError(13, "held by another program", str(path))
        return real(path, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", read)
    assert _ack(store, *(["--id", unread] if fault == "busy" else [])) == 2
    assert position.read_bytes() == b"rq-1"
    assert "Cannot read this agent's position" in capsys.readouterr().err
