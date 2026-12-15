import pytest

from agenttalk import store as store_mod
from agenttalk.store import Store
from test_1043_cancelled_broadcast_resume import BROADCAST, CANCELLED, RID, rescind, run
from test_1069_tagged_reask import _answer, _ok, _task, _team


@pytest.mark.parametrize("tagged", [True, False])
def test_cancelled_completed_broadcast_keeps_cancellation_refusal(tmp_path, capsys, tagged):
    store = _team(tmp_path)
    for seat in ("alpha", "beta"):
        store.set_role(seat, "builder")
    tags = ["--meta", "work_item=issue-1069", "--meta", "stage=build"] if tagged else []
    args = [*BROADCAST, "--kind", "task", "-m", "work", *tags]
    assert run(store, *args) == 0
    _ok(_answer(capsys, store, "alpha", RID, "done"))
    rescind(store)
    before = [m.to_dict() for m in store.valid_messages()]
    order_before = store._message_publication_order_path.read_bytes()
    capsys.readouterr()
    assert run(store, *args) == 3
    assert capsys.readouterr() == ("", CANCELLED)
    assert [m.to_dict() for m in store.valid_messages()] == before
    assert store._message_publication_order_path.read_bytes() == order_before


def test_unrescinded_done_task_still_refuses_reask(tmp_path, capsys):
    store = _team(tmp_path)
    _ok(_task(capsys, store, RID))
    _ok(_answer(capsys, store, "alpha", RID, "done"))
    rc, _, err = _task(capsys, store, RID)
    assert rc == 2 and "fresh request id" in err


def test_live_copy_refusal_precedes_done_reask(tmp_path, capsys):
    store = _team(tmp_path)
    _ok(_task(capsys, store, RID))
    _ok(_answer(capsys, store, "alpha", RID, "done"))
    before = store.valid_messages()
    with pytest.raises(ValueError, match="already has a live copy"):
        store.send(
            sender="lead",
            recipient="alpha",
            kind="task",
            body="again",
            meta={"request_id": RID},
            _refuse_live_request=True,
        )
    assert store.valid_messages() == before


def test_missing_preparation_refusal_precedes_done_reask(tmp_path, capsys, monkeypatch):
    store = _team(tmp_path)
    _ok(_task(capsys, store, RID))
    _ok(_answer(capsys, store, "alpha", RID, "done"))
    before = store.valid_messages()
    write = store_mod._write_text_exclusive

    def lose_pending(path, payload):
        identity = write(path, payload)
        if path.parent == store.messages_dir and path.suffix == ".pending":
            path.unlink()
        return identity

    monkeypatch.setattr(store_mod, "_write_text_exclusive", lose_pending)
    with pytest.raises(store_mod.PreparedMessageRefused):
        store.send(sender="lead", recipient="alpha", kind="task", body="again", meta={"request_id": RID})
    assert store.valid_messages() == before


def test_competing_replacement_refusal_precedes_done_reask(tmp_path, capsys, monkeypatch):
    store = _team(tmp_path)
    _ok(_task(capsys, store, "old-request"))
    write = store_mod._write_text_exclusive
    fired = False

    def finish_competing_request(path, payload):
        nonlocal fired
        identity = write(path, payload)
        if not fired and path.parent == store.messages_dir and path.suffix == ".pending":
            fired = True
            _ok(_task(capsys, Store(store.root), RID))
            _ok(_answer(capsys, Store(store.root), "alpha", RID, "done"))
        return identity

    monkeypatch.setattr(store_mod, "_write_text_exclusive", finish_competing_request)
    with pytest.raises(ValueError, match="replacement requires a fresh request ID"):
        store.send(
            sender="lead",
            recipient="alpha",
            kind="task",
            body="replacement",
            meta={"request_id": RID, "work_item": "issue-1069", "stage": "build", "supersedes": "old-request"},
        )
    assert len([m for m in store.valid_messages() if m.kind == "task" and m.meta.get("request_id") == RID]) == 1


def test_external_authority_refusal_precedes_done_reask(tmp_path, capsys, monkeypatch):
    store = _team(tmp_path)
    store.set_operator_facing("lead")
    _ok(_task(capsys, store, RID))
    _ok(_answer(capsys, store, "alpha", RID, "done"))
    before = store.valid_messages()
    write = store_mod._write_text_exclusive
    fired = False

    def change_lead(path, payload):
        nonlocal fired
        identity = write(path, payload)
        if not fired and path.parent == store.messages_dir and path.suffix == ".pending":
            fired = True
            Store(store.root).set_role("beta", "lead")
        return identity

    monkeypatch.setattr(store_mod, "_write_text_exclusive", change_lead)
    meta = {
        "request_id": RID,
        "work_item": "issue-1069",
        "stage": "read",
        "external_deliverable": True,
        "work_head": "a" * 40,
        "work_repo": "repo",
        "work_branch": "branch",
        "work_target": "target",
        "required_gates": [],
        "no_gates_reason": "outside",
    }
    with pytest.raises(ValueError, match="external deliverable requires a lead-issued review dispatch"):
        store.send(sender="lead", recipient="alpha", kind="task", body="review", meta=meta)
    assert store.valid_messages() == before


def test_corrupt_publication_order_refusal_precedes_done_reask(tmp_path, capsys):
    store = _team(tmp_path)
    _ok(_task(capsys, store, RID))
    _ok(_answer(capsys, store, "alpha", RID, "done"))
    before = store.valid_messages()
    store._message_publication_order_path.write_text("{}", encoding="utf-8")
    with pytest.raises(ValueError, match="message publication order sidecar is invalid"):
        store.send(sender="lead", recipient="alpha", kind="task", body="again", meta={"request_id": RID})
    assert store.valid_messages() == before


def test_duplicate_message_id_refusal_precedes_done_reask(tmp_path, capsys, monkeypatch):
    store = _team(tmp_path)
    _ok(_task(capsys, store, RID))
    _ok(_answer(capsys, store, "alpha", RID, "done"))
    before = store.valid_messages()
    monkeypatch.setattr(store_mod, "_new_id", lambda: before[0].id)
    with pytest.raises(ValueError, match="message id already has a durable publication order"):
        store.send(sender="lead", recipient="alpha", kind="task", body="again", meta={"request_id": RID})
    assert store.valid_messages() == before


def test_legacy_store_duplicate_id_refusal_precedes_done_reask(tmp_path, capsys, monkeypatch):
    # With no publication-order file, only the history half of the early duplicate check can refuse.
    store = _team(tmp_path)
    _ok(_task(capsys, store, RID))
    _ok(_answer(capsys, store, "alpha", RID, "done"))
    before = store.valid_messages()
    store._message_publication_order_path.unlink()
    store._message_publication_order_anchor_path.unlink(missing_ok=True)
    assert store._read_message_publication_order() is None
    monkeypatch.setattr(store_mod, "_new_id", lambda: before[0].id)
    with pytest.raises(ValueError, match="message id already has a durable publication order"):
        store.send(sender="lead", recipient="alpha", kind="task", body="again", meta={"request_id": RID})
    assert [m.to_dict() for m in store.valid_messages()] == [m.to_dict() for m in before]
