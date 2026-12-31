"""#527: the record of work that every send rewrites is formatted once, on one line, for both of its copies."""

import json

from agenttalk.store import Store
from agenttalk.wrapper import obligations
from agenttalk.wrapper.obligations import DetectionCommitGate, PolicySnapshot


def _files(store):
    folder = store.state_dir / "owed-action"
    return folder / "ledger.json", folder / "ledger.checkpoint.json"


def _send(store, n):
    return store.send(sender="lead", recipient="worker", kind="task", body=f"work \u00e9 {n}",
                      meta={"request_id": f"rq-{n}"})


def _with_record(root):
    store = Store(root)
    store.init(["lead", "worker"])
    first = _send(store, 1)
    DetectionCommitGate(store, "worker", PolicySnapshot.inactive("test"), fence="g1")._index_messages(
        store.valid_messages(), invalid_records=[])
    return store, first


def test_one_send_formats_the_record_once_for_both_copies(tmp_path, monkeypatch):
    store, _ = _with_record(tmp_path)
    whole, real = [], json.dumps

    def dumps(value, **options):
        if isinstance(value, dict) and "obligations" in value and "transitions" in value:
            whole.append(options)
        return real(value, **options)

    monkeypatch.setattr(obligations.json, "dumps", dumps)
    second = _send(store, 2)
    monkeypatch.undo()
    main, copy = (f.read_text(encoding="utf-8") for f in _files(store))
    assert main == copy and "\n" not in main
    assert second.id in json.loads(main)["messages"]
    assert len(whole) == 1 and "indent" not in whole[0], whole


def test_a_record_that_an_older_version_wrote_with_line_breaks_is_read_and_kept(tmp_path):
    store, first = _with_record(tmp_path)
    before = json.loads(_files(store)[0].read_text(encoding="utf-8"))
    for f in _files(store):
        f.write_text(json.dumps(before, indent=2, ensure_ascii=False), encoding="utf-8")
    second = _send(store, 2)
    after = json.loads(_files(store)[0].read_text(encoding="utf-8"))
    assert {first.id, second.id} <= set(after["messages"])
    assert after["revision"] > before["revision"]
