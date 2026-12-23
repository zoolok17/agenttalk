"""Doctor identifies permanently damaged publication-order files."""

import json
import sys

import pytest

from agenttalk import cli, doctor, knowledge
from agenttalk.store import Store


CASES = [
    pytest.param("order", b"\xff", "invalid UTF-8", UnicodeDecodeError, id="order-bytes"),
    pytest.param("anchor", b"\xff", "invalid UTF-8", UnicodeDecodeError, id="anchor-bytes"),
    pytest.param("order", b"deep", "nested too deeply", RecursionError, id="order-deep"),
    pytest.param("anchor", b"deep", "nested too deeply", RecursionError, id="anchor-deep"),
]


def make_store(root):
    store = Store(root)
    store.init(["alpha", "beta"])
    message = store.send(sender="alpha", recipient="beta", body="example")
    return store, message


def damaged_path(store, which):
    name = "message-publication-order" + (".anchor" if which == "anchor" else "") + ".json"
    return store.state_dir / name


def content(payload, monkeypatch):
    if payload == b"deep":
        depth = max(100_000, sys.getrecursionlimit() * 2)
        deep = b"[" * depth + b"]" * depth
        # Whether this depth exhausts the parser depends on the platform: Python
        # 3.14 on Linux has room for it. Make the parser fail on it everywhere.
        real_loads = json.loads

        def loads(text, *args, **kwargs):
            if isinstance(text, str) and text.startswith("[" * depth):
                raise RecursionError("maximum recursion depth exceeded")
            return real_loads(text, *args, **kwargs)

        monkeypatch.setattr(json, "loads", loads)
        return deep
    return payload


@pytest.mark.parametrize("which,payload,reason,cause", CASES)
@pytest.mark.parametrize("as_json", [False, True], ids=["text", "json"])
def test_doctor_names_damage_and_continues(tmp_path, capsys, monkeypatch, which, payload, reason, cause, as_json):
    store, _ = make_store(tmp_path)
    payload = content(payload, monkeypatch)
    path = damaged_path(store, which)
    path.write_bytes(payload)
    notes = knowledge.notes_path(store)
    notes.parent.mkdir(parents=True, exist_ok=True)
    notes.write_text("", encoding="utf-8")
    before = {p: p.read_bytes() for p in (path, notes)}
    args = ["--root", str(tmp_path), "doctor"] + (["--json"] if as_json else [])
    assert cli.main(args) == 2
    output = capsys.readouterr().out
    if as_json:
        checks = json.loads(output)["checks"]
        index = next(i for i, check in enumerate(checks) if check["name"] == "publication order")
        check = checks[index]
        assert check["status"] == "error" and str(path) in check["details"] and reason in check["details"]
        assert any(check["name"] == "knowledge_notes" for check in checks[index + 1 :])
    else:
        assert str(path) in output and reason in output
        assert output.index("knowledge_notes") > output.index("publication order")
    assert {p: p.read_bytes() for p in before} == before


@pytest.mark.parametrize("which,payload,reason,cause", CASES)
def test_store_chains_damage_and_doctor_does_not_retry(tmp_path, monkeypatch, which, payload, reason, cause):
    store, _ = make_store(tmp_path)
    payload = content(payload, monkeypatch)
    path = damaged_path(store, which)
    path.write_bytes(payload)
    read = store._read_message_publication_order
    with pytest.raises(ValueError) as failure:
        read()
    assert isinstance(failure.value.__cause__, cause)
    assert str(path) in str(failure.value) and reason in str(failure.value)
    calls = []

    def counted():
        calls.append(1)
        return read()

    monkeypatch.setattr(store, "_read_message_publication_order", counted)
    check = doctor._check_publication_order(store)
    assert check.status == "error" and str(path) in check.details
    assert calls == [1] and path.read_bytes() == payload


@pytest.mark.parametrize("which,payload,reason,cause", CASES)
@pytest.mark.parametrize("read_number", [2, 3], ids=["second", "third"])
def test_damage_on_later_read_is_error(tmp_path, monkeypatch, which, payload, reason, cause, read_number):
    store, message = make_store(tmp_path)
    payload = content(payload, monkeypatch)
    lost = store.messages_dir / f"{message.id}.json"
    saved = lost.read_bytes()
    lost.unlink()
    path = damaged_path(store, which)
    read = store._read_message_publication_order
    locate = doctor._unlocated_order_ids
    calls = []
    looks = []

    def damage_on_read():
        calls.append(1)
        if len(calls) == read_number:
            path.write_bytes(payload)
        return read()

    def restore_on_second_look(*args):
        looks.append(1)
        if read_number == 3 and len(looks) == 2:
            lost.write_bytes(saved)
        return locate(*args)

    monkeypatch.setattr(store, "_read_message_publication_order", damage_on_read)
    monkeypatch.setattr(doctor, "_unlocated_order_ids", restore_on_second_look)
    check = doctor._check_publication_order(store)
    assert check.status == "error" and str(path) in check.details and reason in check.details
    assert len(calls) == read_number and path.read_bytes() == payload
