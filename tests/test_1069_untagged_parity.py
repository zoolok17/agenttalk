import itertools

import pytest

from test_1069_tagged_reask import RID, _ok, _openers, _task, _team


HOPS = {
    "note": ("note", {}),
    "message": ("message", {}),
    "message_id": ("message", {"request_id": RID}),
    "question": ("question", {}),
    "question_id": ("question", {"request_id": "other-question"}),
    "message_other": ("message", {"request_id": "other-question"}),
    "accepted": ("task-response", {"status": "accepted"}),
}


@pytest.mark.parametrize("names", [()] + [x for n in range(1, 4) for x in itertools.product(HOPS, repeat=n)])
def test_untagged_chains_reopen_like_master(tmp_path, capsys, names):
    store = _team(tmp_path)
    _ok(_task(capsys, store, RID, tags=[]))
    anchor = _openers(store, RID)[0]
    for index, name in enumerate(names):
        kind, meta = HOPS[name]
        sender = "alpha" if kind == "task-response" or index % 2 == 0 else "lead"
        anchor = store.send(
            sender=sender,
            recipient="lead" if sender == "alpha" else "alpha",
            kind=kind,
            body="clarification",
            meta={**meta, "in_reply_to": anchor.id},
        )
    store.send(
        sender="alpha",
        recipient="lead",
        kind="task-response",
        body="done",
        meta={"request_id": RID, "in_reply_to": anchor.id, "status": "done"},
    )
    before = len(_openers(store, RID))
    _ok(_task(capsys, store, RID, tags=[], body="again"))
    assert len(_openers(store, RID)) == before + 1


def test_untagged_idless_chain_into_compacted_history_reopens(tmp_path, capsys):
    store = _team(tmp_path)
    _ok(_task(capsys, store, RID, tags=[]))
    opener = _openers(store, RID)[0]
    note = store.send(sender="alpha", recipient="lead", kind="note", body="x", meta={"in_reply_to": opener.id})
    store.send(
        sender="alpha",
        recipient="lead",
        kind="task-response",
        body="done",
        meta={"request_id": RID, "in_reply_to": note.id, "status": "done"},
    )
    store.compacted_dir.mkdir(parents=True, exist_ok=True)
    (store.messages_dir / f"{opener.id}.json").replace(store.compacted_dir / f"{opener.id}.json")
    before = len(_openers(store, RID))
    _ok(_task(capsys, store, RID, tags=[], body="again"))
    assert len(_openers(store, RID)) == before + 1
