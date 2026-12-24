"""Unreadable cancellation files use the same ID shape as stored messages."""

import json
from pathlib import Path

import pytest

from agenttalk.store import Store
from test_1043_cancelled_broadcast_resume import RID, copies, fan_out, rescind, resume
from test_1069_tagged_reask import _cli


@pytest.mark.parametrize(
    "ident",
    [
        "99991301-000000-000000-Abcd",  # impossible month
        "99991231-990000-000000-Abcd",  # impossible hour
        "99991231-235959-000000-Abcd",  # ordinary, valid date
    ],
    ids=["month-13", "hour-99", "ordinary"],
)
@pytest.mark.parametrize("mode", ["direct", "broadcast"])
def test_unreadable_cancellation_with_message_shaped_id_blocks_send(tmp_path, monkeypatch, capsys, ident, mode):
    team = Store(tmp_path)
    team.init(["lead", "alpha", "beta", "gamma"])
    team.set_role("lead", "lead")
    for seat in ("alpha", "beta", "gamma"):
        team.set_role(seat, "builder")
        team.write_health(seat, {"state": "running", "agenttalk_version": "0.88.0"})

    if mode == "broadcast":
        batch = fan_out(team, monkeypatch)
        rescind(team)
    else:
        first = _cli(
            capsys, team.root, "task", "--from", "lead", "--to", "alpha", "--meta", f"request_id={RID}", "-m", "work"
        )
        assert first[0] == 0
        assert _cli(capsys, team.root, "rescind", "--from", "lead", "--to-request", RID, "-m", "cancelled")[0] == 0

    [cancellation] = [m for m in team.valid_messages() if m.kind == "rescind"]
    original = team.messages_dir / f"{cancellation.id}.json"
    payload = json.loads(original.read_text(encoding="utf-8"))
    payload["id"] = ident
    hidden = team.messages_dir / f"{ident}.json"
    hidden.write_text(json.dumps(payload), encoding="utf-8")
    original.unlink()
    before = {p.name for p in team.messages_dir.glob("*.json")}
    actual_read = Path.read_text
    failures = []

    def unreadable(path, *args, **kwargs):
        if path == hidden:
            failures.append(path)
            raise OSError("injected unreadable message")
        return actual_read(path, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(Path, "read_text", unreadable)
        if mode == "broadcast":
            # Isolate the broadcast guard from the later, overlapping unread check.
            patch.setattr(Store, "_refuse_unread", staticmethod(lambda *args, **kwargs: None))
            rc = resume(team, batch, "--quiet")
            captured = capsys.readouterr()
            err = captured.err
        else:
            rc, _, err = _cli(
                capsys,
                team.root,
                "task",
                "--from",
                "lead",
                "--to",
                "alpha",
                "--meta",
                f"request_id={RID}",
                "-m",
                "work",
            )
    assert failures and rc != 0 and ident in err
    assert "not a real message" in err and "move" in err and "out of" in err
    assert "readable" in err and "try again" in err.lower()
    assert {p.name for p in team.messages_dir.glob("*.json")} == before


@pytest.mark.parametrize("name", ["notes.json", "9999O101-000000-000000-Abcd.json"])
@pytest.mark.parametrize("mode", ["direct", "broadcast"])
def test_unreadable_non_message_name_does_not_block_send(tmp_path, monkeypatch, capsys, name, mode):
    team = Store(tmp_path)
    team.init(["lead", "alpha", "beta", "gamma"])
    team.set_role("lead", "lead")
    for seat in ("alpha", "beta", "gamma"):
        team.set_role(seat, "builder")
        team.write_health(seat, {"state": "running", "agenttalk_version": "0.88.0"})
    if mode == "broadcast":
        batch = fan_out(team, monkeypatch)
    else:
        assert (
            _cli(
                capsys,
                team.root,
                "task",
                "--from",
                "lead",
                "--to",
                "alpha",
                "--meta",
                f"request_id={RID}",
                "-m",
                "first",
            )[0]
            == 0
        )
    stray = team.messages_dir / name
    stray.write_text("not a message", encoding="utf-8")
    actual_read = Path.read_text
    failures = []

    def unreadable(path, *args, **kwargs):
        if path == stray:
            failures.append(path)
            raise OSError("injected unreadable file")
        return actual_read(path, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(Path, "read_text", unreadable)
        if mode == "broadcast":
            patch.setattr(Store, "_refuse_unread", staticmethod(lambda *args, **kwargs: None))
            rc = resume(team, batch, "--quiet")
        else:
            rc, _, _ = _cli(
                capsys,
                team.root,
                "task",
                "--from",
                "lead",
                "--to",
                "alpha",
                "--meta",
                f"request_id={RID}",
                "-m",
                "again",
            )
    assert failures and rc == 0
    assert len(copies(team)) == (3 if mode == "broadcast" else 2)
    assert stray.exists()
