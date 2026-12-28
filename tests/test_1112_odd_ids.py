import json
import multiprocessing
import queue
import shutil

from agenttalk import cli

import pytest

from agenttalk import store as storage
from agenttalk.store import Store


def _sender(root, start, results, number):
    try:
        store = Store(root)
        if not start.wait(60):
            raise RuntimeError("start timed out")
        for index in range(4):
            store.send(sender="lead", recipient="alpha", body=f"{number}-{index}")
        results.put((number, None))
    except Exception as exc:
        results.put((number, f"{type(exc).__name__}: {exc}"))


@pytest.mark.parametrize("odd", ["99999999-999999-999999-zzzz", "99999999-999999-999990-aaaa"])
def test_odd_id_does_not_block_concurrent_senders_or_reader(tmp_path, monkeypatch, odd):
    store = Store(tmp_path)
    store.init(["lead", "alpha", "beta"])
    store.set_role("lead", "lead")
    seed = store.send(sender="lead", recipient="alpha", body="seed")
    original = storage._new_id
    monkeypatch.setattr(storage, "_new_id", lambda: odd)
    store.send(sender="lead", recipient="beta", body="odd")
    monkeypatch.setattr(storage, "_new_id", original)
    ctx = multiprocessing.get_context("spawn")
    start, results = ctx.Event(), ctx.Queue()
    processes = [ctx.Process(target=_sender, args=(tmp_path, start, results, n)) for n in range(3)]
    for process in processes:
        process.start()
    start.set()
    try:
        found = [results.get(timeout=180) for _ in processes]
    except queue.Empty:
        pytest.fail("a sender did not finish")
    finally:
        for process in processes:
            process.join(30)
    assert all(process.exitcode == 0 for process in processes)
    assert all(error is None for _, error in found), found
    messages = store.messages_for("alpha", since_id=seed.id)
    assert len(messages) == 12
    assert {m.body for m in messages} == {f"{n}-{i}" for n in range(3) for i in range(4)}


@pytest.mark.parametrize("odd_kind", ["message", "question"], ids=["ordinary", "request"])
def test_odd_warning_identifies_real_file_and_sends_after_moving_it(tmp_path, monkeypatch, caplog, capsys, odd_kind):
    store = Store(tmp_path)
    store.init(["lead", "alpha", "beta"])
    store.set_role("lead", "lead")
    original = storage._new_id
    odd = "99999999-999999-999999-zzzz"
    monkeypatch.setattr(storage, "_new_id", lambda: odd)
    meta = {"request_id": "rq-odd"} if odd_kind == "question" else None
    store.send(sender="lead", recipient="beta", kind=odd_kind, body="odd", meta=meta)
    monkeypatch.setattr(storage, "_new_id", original)
    store.send(sender="lead", recipient="alpha", body="after odd")
    assert odd in caplog.text and "move" in caplog.text.lower()
    assert "only if you are sure it is not a real message" in caplog.text
    assert "backup outside the messages folder" in caplog.text
    # #1238: the file may be any message, so the advice does not speak of a cancelled request.
    assert "if unsure, ask the sender about the message." in caplog.text and "cancelled" not in caplog.text
    assert not store.list_invalid_messages()
    assert cli.main(["--root", str(tmp_path), "prune", "--invalid", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["moved"] == []
    source = store.messages_dir / f"{odd}.json"
    backup = tmp_path / "backup"
    backup.mkdir()
    destination = backup / source.name
    shutil.move(source, destination)
    assert not source.exists() and destination.exists()
    caplog.clear()
    store.send(sender="lead", recipient="alpha", body="after moving")
    assert odd not in caplog.text


def test_broadcast_partial_json_does_not_include_warning(tmp_path, monkeypatch, capsys, caplog):
    store = Store(tmp_path)
    store.init(["lead", "alpha", "beta"])
    store.set_role("lead", "lead")
    for name in ("alpha", "beta"):
        store.write_health(name, {"state": "running", "agenttalk_version": "0.88.0"})
    original_id = storage._new_id
    odd = "99999999-999999-999999-zzzz"
    monkeypatch.setattr(storage, "_new_id", lambda: odd)
    store.send(sender="lead", recipient="beta", body="odd")
    monkeypatch.setattr(storage, "_new_id", original_id)
    original_send = Store.send

    def partial(self, *args, **kwargs):
        if kwargs.get("recipient") == "beta":
            raise OSError("injected second-copy failure")
        return original_send(self, *args, **kwargs)

    monkeypatch.setattr(Store, "send", partial)
    rc = cli.main(
        ["--root", str(tmp_path), "broadcast", "--from", "lead", "--all", "--kind", "message", "--json", "-m", "probe"]
    )
    output = capsys.readouterr()
    assert rc == 5
    assert isinstance(json.loads(output.out), dict)
    assert odd in caplog.text


def test_final_real_microsecond_can_reuse_time_and_sort_before_previous(tmp_path, monkeypatch):
    store = Store(tmp_path)
    store.init(["lead", "alpha", "beta"])
    store.set_role("lead", "lead")
    monkeypatch.setattr(storage, "_new_id", lambda: "99991231-235959-999998-aaaa")
    store.send(sender="lead", recipient="beta", body="almost last")
    monkeypatch.setattr(storage, "_new_id", lambda: "20200101-000000-000000-zzzz")
    monkeypatch.setattr(storage, "_raw_new_id", lambda: "20200101-000000-000000-zzzz")
    first = store.send(sender="lead", recipient="alpha", body="first")
    monkeypatch.setattr(storage, "_new_id", lambda: "20200102-000000-000000-aaaa")
    monkeypatch.setattr(storage, "_raw_new_id", lambda: "20200102-000000-000000-aaaa")
    second = store.send(sender="lead", recipient="alpha", body="second")
    assert first.id.startswith("99991231-235959-999999-")
    assert second.id.startswith("99991231-235959-999999-")
    assert second.id < first.id
    assert not store.messages_for("alpha", since_id=first.id)
    assert {m.body for m in store.messages_for("alpha")} == {"first", "second"}
