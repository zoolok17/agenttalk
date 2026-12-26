"""#1360, the small step: `rescind` of a request that failed and was set aside says how to close it.

The request is among the dead letters, so there is no thread to withdraw. `rescind` still refuses and stores nothing,
and adds the `dead-letter resolve` command, and says that this closes the failed copy only. It adds nothing when it
finds a copy that is still open, or when the command would be refused.
"""

import shlex
from pathlib import Path

import pytest

from agenttalk import cli
from agenttalk.wrapper import recv_api
from test_1069_tagged_reask import RID
from test_dead_letter import _requeue, _requeue_store

HINT = "lies among the failed messages"
STAYS = "If another copy of the request is still open, it stays open: "
AT = "2026-12-26T00:00:00Z"


@pytest.fixture
def store(tmp_path, monkeypatch):
    monkeypatch.delenv("AGENTTALK_SELF", raising=False)
    return _requeue_store(tmp_path, monkeypatch, False)


def _set_aside(store, msg):
    record = next(r for r in recv_api.records(store, msg.recipient) if r["id"] == msg.id)
    store.dead_letter(msg.recipient, record, reason="failed", failure_class="poison", at=AT)


def _failed(store, kind="task", sender="lead", to="beta"):
    msg = store.send(sender=sender, recipient=to, kind=kind, body="work", meta={"request_id": RID})
    _set_aside(store, msg)
    return msg


def _rescind(store, capsys, sender="lead", *extra):
    before = sorted(p.name for p in store.messages_dir.iterdir())
    capsys.readouterr()
    rc = cli.main(["--root", str(store.root), "rescind", "--from", sender, "--to-request", RID, *extra])
    out, err = capsys.readouterr()
    assert rc == 2 and not out and "no thread with request_id" in err and "Traceback" not in err, (rc, out, err)
    assert sorted(p.name for p in store.messages_dir.iterdir()) == before
    return err


def _commands(err):
    return [line.strip() for line in err.splitlines() if line.startswith("  agenttalk ")]


@pytest.mark.parametrize("kind", ["task", "question", "proposal", "review-request"])
def test_the_printed_command_runs_as_printed_and_closes_the_request(store, capsys, kind):
    msg = _failed(store, kind)
    err = _rescind(store, capsys)
    assert HINT in err and "Close it with:" in err, err
    (command,) = _commands(err)
    assert f"--id {msg.id} " in command and command.endswith("--from lead"), command
    assert cli.main(shlex.split(command)[1:]) == 0, capsys.readouterr()
    assert HINT not in _rescind(store, capsys)  # closed: nothing more than today
    assert _requeue(store, msg) == 2 and "RESOLVED" in capsys.readouterr().err


def test_to_id_names_one_of_two_dead_letters_under_one_number(store, capsys):
    first, second = _failed(store), _failed(store, to="gamma")
    commands = _commands(_rescind(store, capsys))
    assert len(commands) == 2 and first.id in commands[0] and second.id in commands[1], commands
    (only,) = _commands(_rescind(store, capsys, "lead", "--to-id", second.id))
    assert f"--agent gamma --id {second.id} " in only
    assert HINT not in _rescind(store, capsys, "lead", "--to-id", "20260101-000000-000000-none")


def test_a_requester_who_may_not_resolve_is_told_who_may(store, capsys):
    _failed(store, "question", sender="gamma")
    err = _rescind(store, capsys, "gamma")
    assert "Only lead can close it; ask lead to run:" in err, err
    assert cli.main(shlex.split(_commands(err)[0])[1:]) == 0


def test_nobody_may_resolve_so_nothing_is_added(store, capsys):
    store.set_role("lead", "reviewer")  # no lead and no liaison
    _failed(store)
    assert HINT not in _rescind(store, capsys)


def test_the_dead_letter_of_another_sender_adds_nothing(store, capsys):
    _failed(store, "question", sender="gamma")
    assert HINT not in _rescind(store, capsys, "lead")


def test_a_dead_letter_that_was_sent_again_adds_nothing(store, capsys):
    msg = _failed(store)
    assert _requeue(store, msg) == 0
    for copy in [m for m in store.valid_messages() if m.meta.get("requeued_from") == msg.id]:
        (store.messages_dir / f"{copy.id}.json").unlink()  # the copy was since cleared away
    assert HINT not in _rescind(store, capsys)


def test_a_live_copy_adds_nothing(store, capsys):
    msg = _failed(store)
    store.send(sender="lead", recipient="gamma", kind="task", body="work", meta={"request_id": RID})
    capsys.readouterr()
    rc = cli.main(["--root", str(store.root), "rescind", "--from", "lead", "--to-request", RID, "--to-id", msg.id])
    err = capsys.readouterr().err
    assert rc == 2 and HINT not in err, err


@pytest.mark.parametrize("payload", [b"{cut", b"[1]", b"\xff"])
def test_an_unreadable_dead_letter_keeps_todays_refusal(store, capsys, payload):
    msg = _failed(store)
    (store.dead_letter_dir / "beta" / f"{msg.id}.json").write_bytes(payload)
    assert HINT not in _rescind(store, capsys)


@pytest.mark.parametrize("name", ["_read_requeue_state", "list_dead_letters", "operator_facing"])
def test_a_failed_check_keeps_todays_refusal(store, capsys, monkeypatch, name):
    _failed(store)

    def broken(*args, **kwargs):
        raise PermissionError("injected failed read")

    monkeypatch.setattr(type(store), name, broken)
    assert HINT not in _rescind(store, capsys)


@pytest.mark.parametrize("why", ["cannot-be-opened", "damaged"])
def test_a_message_file_that_cannot_be_read_hides_a_copy_and_the_hint_stays_true(store, capsys, monkeypatch, why):
    _failed(store, "question")
    live = store.send(sender="lead", recipient="gamma", kind="question", body="again", meta={"request_id": RID})
    path = store.messages_dir / f"{live.id}.json"
    if why == "damaged":
        path.write_bytes(b"{cut")
    else:
        real = Path.read_text

        def refused(self, *args, **kwargs):
            if self.name == path.name:
                raise PermissionError("injected: access is denied")
            return real(self, *args, **kwargs)

        monkeypatch.setattr(Path, "read_text", refused)
    _says_only_what_is_certain(store, _rescind(store, capsys))


def _says_only_what_is_certain(store, err):
    assert HINT in err and "no other copy" not in err, err
    assert STAYS in err and f"{store.root} threads --for lead" in err.replace("'", "").replace('"', ""), err


def test_settings_that_cannot_be_read_while_the_hint_looks(store, capsys, monkeypatch):
    msg = _failed(store, "question")
    store.send(sender="lead", recipient="gamma", kind="question", body="again", meta={"request_id": RID})
    kind, hint, found = type(store), cli._failed_request_hint, []
    real = kind.valid_messages

    def refused(self):
        raise PermissionError("injected: access is denied")

    def unread_settings(self, *args, **kwargs):
        with monkeypatch.context() as patch:
            patch.setattr(kind, "load_config", refused)
            found.append(real(self, *args, **kwargs))
        return found[-1]

    def looking(*args):
        with monkeypatch.context() as patch:
            patch.setattr(kind, "valid_messages", unread_settings)
            return hint(*args)

    monkeypatch.setattr(cli, "_failed_request_hint", looking)
    capsys.readouterr()
    given = ["rescind", "--from", "lead", "--to-request", RID, "--to-id", msg.id]  # the failed one, by its number
    assert cli.main(["--root", str(store.root), *given]) == 2
    _says_only_what_is_certain(store, capsys.readouterr().err)
    assert found == [[]]  # the reported case: the search saw nothing, though a copy is open


@pytest.mark.parametrize("sender", ["lead", "gamma"])
def test_an_odd_project_path_gives_a_pattern_and_says_so(tmp_path, monkeypatch, capsys, sender):
    monkeypatch.delenv("AGENTTALK_SELF", raising=False)
    odd = tmp_path / "it's here"
    odd.mkdir()
    store = _requeue_store(odd, monkeypatch, False)
    _failed(store, "question", sender=sender)
    err = _rescind(store, capsys, sender)
    assert "use this pattern; replace the placeholders safely:" in err and "Close it with" not in err, err
    assert "not a ready command: <root> is" in err and "agenttalk --root <root> dead-letter resolve" in err, err
    assert ("ask lead to use this pattern" in err) == (sender == "gamma"), err
