"""Compaction must not split a withdrawn request, even after every acknowledgement."""

import json
import threading
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from agenttalk import cli
from agenttalk.store import RescindedResponseRefused, Store

RID = "legacy-1107"


def rewrite(store, message, **fields):
    path = store.messages_dir / f"{message.id}.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    data.update(fields)
    path.write_text(json.dumps(data), encoding="utf-8")


def seed(store, *, broadcast=False, anchor_reply=False, prefix=1):
    old = [store.send(sender="alice", recipient="bob", body="old") for _ in range(prefix)]
    reply = store.send(sender="bob", recipient="alice", body="reply") if anchor_reply else None
    first = store.send(sender="alice", recipient="bob", body="first")
    second = store.send(sender="alice", recipient="carol", body="copy") if broadcast else None
    rescind = store.send(sender="alice", recipient="bob", body="withdrawal")
    newer = store.send(sender="alice", recipient="bob", body="later")
    tail = store.send(sender="alice", recipient="bob", body="tail")
    meta = {"request_id": RID}
    if broadcast:
        meta["broadcast_id"] = "broadcast-1107"
    for opener in [first, newer, *([second] if second else [])]:
        rewrite(store, opener, kind="task", meta=meta)
    rewrite(store, rescind, kind="rescind", meta={"request_id": RID})
    if reply:
        rewrite(store, reply, kind=anchor_reply, meta={"in_reply_to": first.id})
    for agent in store.load_config()["agents"]:
        store.set_cursor(agent, tail.id)
        store.close_thread(agent, RID, seen_msg_id=tail.id, reason="done")
    return old, first, second, rescind, newer, tail, reply


@pytest.fixture
def bus(tmp_path):
    store = Store(tmp_path)
    store.init(["alice", "bob", "carol"])
    return store


def compact(store, *, dry):
    return cli._run_compaction(
        store,
        store.load_config(),
        keep_count=2,
        keep_age_days=0,
        now=datetime.now(timezone.utc) + timedelta(hours=1),
        dry_run=dry,
    )


@pytest.mark.parametrize("broadcast", [False, True], ids=["direct", "broadcast"])
def test_acknowledged_reused_id_keeps_withdrawal(bus, broadcast):
    old, first, copy, rescind, newer, tail, _ = seed(bus, broadcast=broadcast)
    expected = {first.id, rescind.id, newer.id}
    if copy:
        expected.add(copy.id)
    assert cli.main(["--root", str(bus.root), "check", "--for", "bob", "--to-request", RID]) == 3
    if broadcast:
        assert cli.main(["--root", str(bus.root), "check", "--for", "carol", "--to-request", RID]) == 3
    planned = {entry["id"] for entry in compact(bus, dry=True)["archived"]}
    assert old[0].id in planned
    assert not (planned & expected)
    moved = {entry["id"] for entry in compact(bus, dry=False)["archived"]}
    assert moved == planned
    assert expected <= {p.stem for p in bus.messages_dir.glob("*.json")}
    assert cli.main(["--root", str(bus.root), "check", "--for", "bob", "--to-request", RID]) == 3
    if broadcast:
        assert cli.main(["--root", str(bus.root), "check", "--for", "carol", "--to-request", RID]) == 3
    with pytest.raises(RescindedResponseRefused):
        bus.send(sender="alice", recipient="bob", kind="task", body="retry", meta={"request_id": RID})


@pytest.mark.parametrize("kind", ["task-response", "message", "note"])
def test_anchor_only_reply_in_withdrawn_group_is_kept(bus, kind):
    old, first, _, rescind, _, _, reply = seed(bus, anchor_reply=kind)
    planned = {entry["id"] for entry in compact(bus, dry=True)["archived"]}
    assert old[0].id in planned
    assert reply.id not in planned and first.id not in planned and rescind.id not in planned


def test_chain_of_anchor_only_replies_is_kept(bus):
    old, first, _, rescind, _, _, reply = seed(bus, anchor_reply="message")
    rewrite(bus, old[0], meta={"in_reply_to": reply.id})
    planned = {entry["id"] for entry in compact(bus, dry=True)["archived"]}
    assert not (planned & {old[0].id, reply.id, first.id, rescind.id})


def test_anchor_of_a_correlated_reply_is_kept(bus):
    old, first, _, rescind, _, _, reply = seed(bus, anchor_reply="task-response")
    rewrite(bus, reply, meta={"request_id": RID, "in_reply_to": old[0].id})
    planned = {entry["id"] for entry in compact(bus, dry=True)["archived"]}
    assert not (planned & {old[0].id, reply.id, first.id, rescind.id})


def test_anchor_cycle_keeps_the_group_without_looping(bus):
    old, first, _, rescind, _, _, reply = seed(bus, anchor_reply="message")
    rewrite(bus, first, kind="task", meta={"request_id": RID, "in_reply_to": reply.id})
    planned = {entry["id"] for entry in compact(bus, dry=True)["archived"]}
    assert old[0].id in planned
    assert not (planned & {reply.id, first.id, rescind.id})


def test_anchor_only_message_does_not_change_open_thread_floor(bus):
    earlier = bus.send(sender="bob", recipient="alice", body="earlier")
    opener = bus.send(sender="alice", recipient="bob", kind="task", body="open", meta={"request_id": RID})
    bus.send(sender="alice", recipient="bob", body="middle")
    tail = bus.send(sender="alice", recipient="bob", body="tail")
    rewrite(bus, earlier, meta={"in_reply_to": opener.id})
    for agent in bus.load_config()["agents"]:
        bus.set_cursor(agent, tail.id)
    planned = {entry["id"] for entry in compact(bus, dry=True)["archived"]}
    assert earlier.id in planned
    assert opener.id not in planned


@pytest.mark.parametrize("damage", ["malformed", "unreadable", "off-roster"])
def test_damaged_history_stops_compaction(bus, monkeypatch, damage):
    first = bus.send(sender="alice", recipient="bob", body="first")
    damaged = bus.send(sender="alice", recipient="bob", body="damaged")
    bus.send(sender="alice", recipient="bob", body="middle")
    tail = bus.send(sender="alice", recipient="bob", body="tail")
    for agent in bus.load_config()["agents"]:
        bus.set_cursor(agent, tail.id)
    path = bus.messages_dir / f"{damaged.id}.json"
    if damage == "malformed":
        path.write_text("{", encoding="utf-8")
    elif damage == "off-roster":
        rewrite(bus, damaged, **{"from": "ghost"})
    else:
        real = Path.read_text

        def read(self, *args, **kwargs):
            if self == path:
                raise OSError("simulated unreadable message")
            return real(self, *args, **kwargs)

        monkeypatch.setattr(Path, "read_text", read)
    assert compact(bus, dry=True)["archived"] == []
    assert compact(bus, dry=False)["archived"] == []
    assert (bus.messages_dir / f"{first.id}.json").exists()


def test_withdrawal_without_request_id_stops_compaction(bus):
    first = bus.send(sender="alice", recipient="bob", body="first")
    damaged = bus.send(sender="alice", recipient="bob", body="withdrawal")
    bus.send(sender="alice", recipient="bob", body="middle")
    tail = bus.send(sender="alice", recipient="bob", body="tail")
    rewrite(bus, damaged, kind="rescind", meta={})
    for agent in bus.load_config()["agents"]:
        bus.set_cursor(agent, tail.id)
    assert compact(bus, dry=True)["archived"] == []
    assert compact(bus, dry=False)["archived"] == []
    assert (bus.messages_dir / f"{first.id}.json").exists()


def test_missing_roster_during_history_scan_stops_compaction(bus, monkeypatch):
    first = bus.send(sender="alice", recipient="bob", body="first")
    tail = bus.send(sender="alice", recipient="bob", body="tail")
    cfg = bus.load_config()
    for agent in cfg["agents"]:
        bus.set_cursor(agent, tail.id)
    original = bus.load_config
    attempts = []

    def temporary_failure():
        attempts.append(1)
        if len(attempts) == 1:
            raise OSError("simulated unavailable settings")
        return original()

    monkeypatch.setattr(bus, "load_config", temporary_failure)
    result = cli._run_compaction(
        bus, cfg, keep_count=0, keep_age_days=0, dry_run=False, now=datetime.now(timezone.utc) + timedelta(hours=1)
    )
    assert attempts
    assert result["archived"] == []
    assert (bus.messages_dir / f"{first.id}.json").exists()


def test_interrupted_batch_then_retry_keeps_withdrawn_group(bus, monkeypatch):
    from agenttalk import store as store_module

    old, first, _, rescind, newer, _, _ = seed(bus, prefix=3)
    real_move = store_module.shutil.move
    moved = []

    def interrupt(src, dst):
        if moved:
            raise OSError("simulated interruption")
        result = real_move(src, dst)
        moved.append(src)
        return result

    with monkeypatch.context() as fault:
        fault.setattr(store_module.shutil, "move", interrupt)
        with pytest.raises(OSError, match="simulated interruption"):
            compact(bus, dry=False)
    assert moved and not (bus.messages_dir / f"{old[0].id}.json").exists()
    compact(bus, dry=False)
    for item in (first, rescind, newer):
        assert (bus.messages_dir / f"{item.id}.json").exists()
    assert cli.main(["--root", str(bus.root), "check", "--for", "bob", "--to-request", RID]) == 3


def test_new_withdrawal_between_batches_keeps_its_group(bus, monkeypatch):
    for _ in range(2):
        bus.send(sender="alice", recipient="bob", body="old")
    opener = bus.send(sender="alice", recipient="bob", kind="task", body="open", meta={"request_id": RID})
    tail = bus.send(sender="alice", recipient="bob", body="tail")
    for agent in bus.load_config()["agents"]:
        bus.set_cursor(agent, tail.id)
    released, sent = threading.Event(), threading.Event()
    errors = []
    original_turn = bus._operation_turn
    original_batches = bus.archive_messages_batched

    @contextmanager
    def pause_after_first(label, *args, **kwargs):
        with original_turn(label, *args, **kwargs):
            yield
        if label == "compaction batch" and not released.is_set():
            released.set()
            assert sent.wait(20), "concurrent sender did not finish"

    def sender():
        try:
            assert released.wait(20), "first batch did not finish"
            bus.send(sender="alice", recipient="bob", kind="rescind", body="stop", meta={"request_id": RID})
            for agent in bus.load_config()["agents"]:
                bus.close_thread(agent, RID, seen_msg_id=tail.id, reason="done")
        except Exception as exc:
            errors.append(exc)
        finally:
            sent.set()

    monkeypatch.setattr(bus, "_operation_turn", pause_after_first)
    monkeypatch.setattr(
        bus,
        "archive_messages_batched",
        lambda floor_fn, dry_run: original_batches(floor_fn, dry_run=dry_run, batch_size=1),
    )
    worker = threading.Thread(target=sender)
    worker.start()
    try:
        compact(bus, dry=False)
    finally:
        released.set()
        worker.join(timeout=25)
    assert not worker.is_alive() and not errors
    assert (bus.messages_dir / f"{opener.id}.json").exists()
    assert cli.main(["--root", str(bus.root), "check", "--for", "bob", "--to-request", RID]) == 3
