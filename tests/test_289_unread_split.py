"""Notices stay unread without prompting anyone to read the inbox (#289)."""

import json

from agenttalk import checkpoint, cli, web
from agenttalk.store import Store


def _run(store, capsys, *args):
    assert cli.main(["--root", str(store.root), *args]) == 0
    return capsys.readouterr().out


def _alpha(rows):
    return next(row for row in rows if row["name"] == "alpha")


def _counts(row):
    return row["unread"], row["unread_messages"], row["unread_control"]


def test_notices_then_message_then_question(store, capsys):
    store.send(sender="beta", recipient="alpha", kind="composing", body="writing")
    store.send(sender="beta", recipient="alpha", kind="progress", body="still working")

    for messages in range(3):
        if messages == 1:
            store.send(sender="beta", recipient="alpha", body="hello")
        if messages == 2:
            store.send(sender="beta", recipient="alpha", kind="question", body="ready?",
                       meta={"request_id": "q-ready"})

        status = json.loads(_run(store, capsys, "status", "--json"))
        expected = (messages + 2, messages, 2)
        assert _counts(_alpha(status["agents"])) == expected
        text = _run(store, capsys, "status")
        line = next(line for line in text.splitlines() if line.strip().startswith("alpha "))
        assert f"unread={messages} " in line and "notices=2" in line
        warnings = [w for w in status["warnings"] if w.startswith("alpha:")]
        if messages:
            assert any(f"{messages} unread" in w and "drain" in w for w in warnings)
        else:
            assert not any("drain" in w for w in warnings)
            assert "drain" not in text

        who = json.loads(_run(store, capsys, "whoami", "--for", "alpha", "--json"))
        assert _counts(who) == expected
        assert who["owed"] == (1 if messages == 2 else 0)
        bus = checkpoint.collect_bus_state(store, "alpha")
        assert _counts(bus) == expected
        assert f"bus=unread:{messages}, notices:2" in checkpoint.render_resume_context({"bus": bus})
        root = web.build_state([web.RootDescriptor(store, "test")])["roots"][0]
        assert _counts(_alpha(root["agents"])) == expected
        assert store.cursor("alpha") == ""


def test_counts_start_after_saved_position(store, capsys):
    store.send(sender="beta", recipient="alpha", kind="progress", body="earlier")
    read = store.send(sender="beta", recipient="alpha", body="read")
    store.set_cursor("alpha", read.id)
    store.send(sender="alpha", recipient="beta", body="other inbox")
    store.send(sender="beta", recipient="alpha", kind="progress", body="later")
    status = json.loads(_run(store, capsys, "status", "--json"))
    assert _counts(_alpha(status["agents"])) == (1, 0, 1)
    assert store.cursor("alpha") == read.id


def test_whoami_uses_one_scan_for_unread_and_owed(store, capsys, monkeypatch):
    store.send(sender="beta", recipient="alpha", kind="progress", body="working")
    store.send(sender="alpha", recipient="beta", body="other inbox")
    scan = Store._validated_message_snapshot
    calls = 0

    def count_scans(self, *args, **kwargs):
        nonlocal calls
        calls += 1
        return scan(self, *args, **kwargs)

    monkeypatch.setattr(Store, "_validated_message_snapshot", count_scans)
    text = _run(store, capsys, "whoami", "--for", "alpha")
    assert "unread: 0" in text and "notices: 1" in text
    assert calls == 1


def test_unknown_counts_stay_unknown(store, capsys):
    who = json.loads(_run(store, capsys, "whoami", "--for", "outsider", "--json"))
    assert _counts(who) == (None, None, None)
    assert _counts(checkpoint._empty_bus(truncated=True)) == (None, None, None)
    assert _counts(checkpoint._empty_bus(truncated=False)) == (0, 0, 0)
