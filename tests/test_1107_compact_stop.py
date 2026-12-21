"""Cleanup must explain unreadable files without blocking on rejected messages."""

import json
import time

import pytest

from agenttalk import cli
from agenttalk.store import Store


@pytest.fixture
def history(tmp_path):
    store = Store(tmp_path)
    store.init(["alice", "bob", "carol"])
    messages = [store.send(sender="alice", recipient="bob", body=str(i)) for i in range(6)]
    for agent in ("alice", "bob", "carol"):
        store.set_cursor(agent, messages[-1].id)
    return store, messages


def run(store, *args):
    return cli.main(["--root", str(store.root), *args])


def compact(store, *extra):
    return run(store, "compact", "--keep-count", "2", "--keep-age-days", "0", *extra)


@pytest.mark.parametrize("kind", ["foreign", "copy", "signing"])
def test_parseable_rejected_messages_do_not_block_cleanup(history, capsys, kind):
    store, messages = history
    path = store.messages_dir / f"{messages[4].id}.json"
    if kind == "foreign":
        data = json.loads(path.read_text(encoding="utf-8"))
        data["from"] = "outsider"
        path.write_text(json.dumps(data), encoding="utf-8")
    elif kind == "copy":
        (store.messages_dir / f"{messages[4].id} - Copy.json").write_bytes(path.read_bytes())
    else:
        assert run(store, "hmac-init") == 0
        for _ in range(4):
            last = store.send(sender="alice", recipient="bob", body="new")
        for agent in ("alice", "bob", "carol"):
            store.set_cursor(agent, last.id)
    capsys.readouterr()
    assert compact(store, "--dry-run", "--json") == 0
    assert json.loads(capsys.readouterr().out)["archived_count"] > 0


@pytest.mark.parametrize("as_json", [False, True], ids=["text", "json"])
def test_damaged_file_stops_and_explains_recovery(history, capsys, as_json):
    store, messages = history
    path = store.messages_dir / f"{messages[4].id}.json"
    path.write_text("{", encoding="utf-8")
    assert compact(store, *(["--json"] if as_json else [])) == 0
    out = capsys.readouterr().out
    if as_json:
        result = json.loads(out)
        assert result["archived_count"] == 0
        assert path.name in result["files"]
        out = result["reason"]
    else:
        assert path.name in out
    assert "1" in out and "doctor" in out and "prune --invalid --dry-run" in out
    assert "prune --invalid" in out


def test_automatic_stop_warns_and_does_not_stamp(history, capsys):
    store, messages = history
    path = store.messages_dir / f"{messages[4].id}.json"
    path.write_text("{", encoding="utf-8")
    cfg = json.loads(store.config_path.read_text(encoding="utf-8"))
    cfg["compact"] = {
        "enabled": True,
        "trigger_threshold": 1,
        "keep_count": 2,
        "keep_age_days": 0,
        "min_interval_seconds": 60,
    }
    store.config_path.write_text(json.dumps(cfg), encoding="utf-8")
    cli._maybe_auto_compact(store, now_epoch=time.time())
    error = capsys.readouterr().err
    assert path.name in error and "doctor" in error and "prune --invalid --dry-run" in error
    assert len(error.splitlines()) == 1
    assert store.read_compact_stamp() is None


def test_partial_run_reports_actual_archived_count(history, capsys, monkeypatch):
    store, messages = history
    original = store.archive_messages_batched
    move = store.archive_messages_below
    calls = []

    def corrupt_after_first(*args, **kwargs):
        records = move(*args, **kwargs)
        calls.append(1)
        if len(calls) == 1:
            (store.messages_dir / f"{messages[4].id}.json").write_text("{", encoding="utf-8")
        return records

    monkeypatch.setattr(store, "archive_messages_below", corrupt_after_first)
    monkeypatch.setattr(
        store, "archive_messages_batched", lambda f, dry_run: original(f, dry_run=dry_run, batch_size=2)
    )
    monkeypatch.setattr(cli, "_get_store", lambda args: store)
    assert compact(store) == 0
    out = capsys.readouterr().out
    assert len(list(store.compacted_dir.glob("*.json"))) == 2
    assert "archived 2" in out and "nothing archived" not in out
    assert store.read_compact_stamp() is None


def test_invalid_utf8_file_stops_and_names_file(history, capsys):
    store, messages = history
    path = store.messages_dir / f"{messages[4].id}.json"
    other = store.messages_dir / f"{messages[3].id}.json"
    path.write_bytes(b"\xff")
    other.write_bytes(b"{")
    assert compact(store, "--json") == 0
    result = json.loads(capsys.readouterr().out)
    assert set(result["files"]) == {path.name, other.name} and result["archived_count"] == 0
    assert "2 unreadable or invalid" in result["reason"]


def test_reason_counts_all_bad_files_and_limits_display(history, capsys):
    store, _ = history
    for number in range(7):
        (store.messages_dir / f"bad-{number}.json").write_text("{", encoding="utf-8")
    assert compact(store, "--json") == 0
    result = json.loads(capsys.readouterr().out)
    assert len(result["files"]) == 7 and "7 unreadable or invalid" in result["reason"]
    assert all(f"bad-{number}.json" in result["reason"] for number in range(5))
    assert "bad-5.json" not in result["reason"]


def test_untrusted_withdrawal_keeps_its_group(history, capsys):
    store, messages = history
    opener, cancellation = messages[1:3]
    for message, kind, sender in ((opener, "task", "alice"), (cancellation, "rescind", "outsider")):
        path = store.messages_dir / f"{message.id}.json"
        data = json.loads(path.read_text(encoding="utf-8"))
        data.update(kind=kind, meta={"request_id": "q"}, **{"from": sender})
        path.write_text(json.dumps(data), encoding="utf-8")
    for agent in ("alice", "bob", "carol"):
        store.close_thread(agent, "q", seen_msg_id=messages[-1].id, reason="done")
    assert compact(store, "--dry-run", "--json") == 0
    result = json.loads(capsys.readouterr().out)
    assert messages[0].id in result["archived_ids"]
    assert opener.id not in result["archived_ids"]


def test_untrusted_reply_does_not_close_a_valid_open_request(tmp_path, capsys):
    store = Store(tmp_path)
    store.init(["alice", "bob"])
    assert run(store, "hmac-init") == 0
    earlier = store.send(sender="alice", recipient="bob", body="older")
    opener = store.send(sender="alice", recipient="bob", kind="question", body="work", meta={"request_id": "q"})
    opener_id = opener.id
    answer = store.send(sender="bob", recipient="alice", body="answer")
    path = store.messages_dir / f"{answer.id}.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    data.update(kind="message", meta={"request_id": "q"})
    path.write_text(json.dumps(data), encoding="utf-8")
    for _ in range(3):
        tail = store.send(sender="alice", recipient="bob", body="tail")
    for agent in ("alice", "bob"):
        store.set_cursor(agent, tail.id)
    capsys.readouterr()
    assert compact(store, "--dry-run", "--json") == 0
    result = json.loads(capsys.readouterr().out)
    assert earlier.id in result["archived_ids"]
    assert opener_id not in result["archived_ids"]
