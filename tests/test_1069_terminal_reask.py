import pytest

from agenttalk import tagged_reask
from test_1069_tagged_reask import RID, _cli, _item, _ok, _openers, _seed_reask, _state, _tags, _task, _team


def answer(capsys, store, field):
    return _cli(
        capsys,
        store.root,
        "reply",
        "--from",
        "alpha",
        "--to-request",
        RID,
        "--kind",
        "task-response",
        "--meta",
        field,
        "-m",
        "answer",
    )


@pytest.mark.parametrize("field", ["verdict=GO", "verdict=FIX", "verdict=HOLD", "verdict=maybe", "status=declined"])
def test_terminal_answer_refuses_same_id_and_preserves_history(tmp_path, capsys, field):
    store = _team(tmp_path)
    _ok(_task(capsys, store, RID, tags=_tags(stage="read")))
    _ok(answer(capsys, store, field))
    before = [m.id for m in store.valid_messages()]
    rc, _, err = _task(capsys, store, RID, tags=_tags(stage="read"), body="again")
    if rc == 0:
        later_rc, _, later_err = answer(capsys, store, "verdict=GO")
        assert later_rc == 2 and "work reference has ambiguous openers" in later_err
        pytest.fail(f"{field} allowed a re-ask and the next reply was refused: {later_err}")
    assert rc == 2 and "fresh request id" in err
    assert [m.id for m in store.valid_messages()] == before


@pytest.mark.parametrize("field", ["verdict=GO", "verdict=FIX", "verdict=HOLD", "verdict=maybe", "status=declined"])
def test_legacy_ambiguous_history_includes_terminal_answer(tmp_path, capsys, field):
    store = _team(tmp_path)
    _ok(_task(capsys, store, RID, tags=_tags(stage="read")))
    _ok(answer(capsys, store, field))
    opener = _openers(store, RID)[0]
    terminal = next(m for m in store.valid_messages() if m.kind == "task-response")
    reask = _seed_reask(store, opener)
    assert {opener.id, terminal.id, reask.id} <= set(tagged_reask.ambiguous(store.valid_messages()))
    item = _item(store)
    assert item["workflow_column"] == "unknown"
    assert {opener.id, terminal.id, reask.id} <= set(item["evidence"])


@pytest.mark.parametrize(
    ("meta", "terminal"),
    [
        ({"status": "done"}, True),
        ({"status": "declined"}, True),
        ({"verdict": "HOLD"}, True),
        ({"verdict": "  "}, False),
        ({"verdict": 1}, False),
        ({"status": "accepted", "verdict": "GO"}, False),
        ({"status": None, "verdict": "GO"}, False),
        ({"status": None, "verdict": "done"}, False),
        ({}, False),
    ],
)
def test_thread_and_reask_agree_on_terminal_response(meta, terminal):
    from types import SimpleNamespace
    from agenttalk import threads

    response = SimpleNamespace(kind="task-response", sender="alpha", recipient="lead", meta={"request_id": RID, **meta})
    classification = threads._classify_event("task", response, "lead", "alpha", "alpha")
    assert (classification == ("terminal", None)) is terminal
    assert bool(tagged_reask.done_answers([response], RID, "lead", {"alpha"})) is terminal


@pytest.mark.parametrize("field", ["verdict=GO", "verdict=FIX", "verdict=HOLD", "status=declined"])
def test_legacy_history_warns_threads_board_and_next_reply(tmp_path, capsys, field):
    from agenttalk import threads
    from test_1069_tagged_reask import _obligations, _thread

    store = _team(tmp_path)
    _ok(_task(capsys, store, RID, tags=_tags(stage="read")))
    _ok(answer(capsys, store, field))
    _seed_reask(store, _openers(store, RID)[0])
    messages = store.valid_messages()
    for agent in ("lead", "alpha"):
        assert "ambiguous tagged re-ask" in _thread(capsys, store.root, agent, RID)["warning"]
    assert RID not in threads.terminal_responses(messages, "lead")
    assert all(o["state"] == "unknown" for o in _obligations(store, RID))
    before = [m.id for m in messages]
    rc, _, err = answer(capsys, store, "verdict=GO")
    assert rc == 2 and "ambiguous tagged re-ask" in err
    assert [m.id for m in store.valid_messages()] == before


def test_go_then_rescind_preserves_cancelled_broadcast_exit(tmp_path, capsys):
    from test_1043_cancelled_broadcast_resume import BROADCAST, CANCELLED, RID as BCAST_RID, rescind, run
    from test_1069_tagged_reask import _cli

    store = _team(tmp_path)
    store.set_role("alpha", "builder")
    args = [*BROADCAST, "--kind", "task", "-m", "work", "--meta", "work_item=issue-1069", "--meta", "stage=read"]
    assert run(store, *args) == 0
    _ok(
        _cli(
            capsys,
            store.root,
            "reply",
            "--from",
            "alpha",
            "--to-request",
            BCAST_RID,
            "--kind",
            "task-response",
            "--meta",
            "verdict=GO",
            "-m",
            "answer",
        )
    )
    rescind(store)
    before = [m.to_dict() for m in store.valid_messages()]
    capsys.readouterr()
    assert run(store, *args) == 3
    assert capsys.readouterr() == ("", CANCELLED)
    assert [m.to_dict() for m in store.valid_messages()] == before


@pytest.mark.parametrize("wrong_tag", ["stage=build", "work_item=other-item"])
def test_mismatched_reply_is_refused_and_does_not_finish_task(tmp_path, capsys, wrong_tag):
    store = _team(tmp_path)
    _ok(_task(capsys, store, RID, tags=_tags(stage="read")))
    before = [m.id for m in store.valid_messages()]
    rc, _, err = _cli(
        capsys,
        store.root,
        "reply",
        "--from",
        "alpha",
        "--to-request",
        RID,
        "--kind",
        "task-response",
        "--meta",
        "verdict=GO",
        "--meta",
        wrong_tag,
        "-m",
        "answer",
    )
    assert rc == 2 and "contradicts opener" in err
    assert [m.id for m in store.valid_messages()] == before
    assert _state(store, "alpha", RID) == "owed-inbound"
    _ok(answer(capsys, store, "verdict=GO"))


def test_legacy_mismatch_counts_for_guard(tmp_path, capsys):
    import json

    store = _team(tmp_path)
    _ok(_task(capsys, store, RID, tags=_tags(stage="read")))
    _ok(answer(capsys, store, "verdict=GO"))
    reply = next(m for m in store.valid_messages() if m.kind == "task-response")
    path = store.messages_dir / f"{reply.id}.json"
    payload = json.loads(path.read_text(encoding="utf-8"))
    payload["meta"]["stage"] = "build"
    path.write_text(json.dumps(payload), encoding="utf-8")
    assert any(m.id == reply.id for m in store.valid_messages())
    before = [m.id for m in store.valid_messages()]
    rc, _, err = _task(capsys, store, RID, tags=_tags(stage="read"), body="again")
    assert rc == 2 and "fresh request id" in err
    assert [m.id for m in store.valid_messages()] == before


@pytest.mark.parametrize("field", ["verdict=GO", "verdict=FIX", "verdict=HOLD", "status=declined"])
def test_store_reply_guard_refuses_legacy_ambiguity(tmp_path, capsys, monkeypatch, field):
    from agenttalk import work_tags

    store = _team(tmp_path)
    _ok(_task(capsys, store, RID, tags=_tags(stage="read")))
    _ok(answer(capsys, store, field))
    _seed_reask(store, _openers(store, RID)[0])
    before = [m.id for m in store.valid_messages()]
    monkeypatch.setattr(work_tags, "normalize", lambda store, sender, recipient, kind, meta, **_: meta)
    with pytest.raises(tagged_reask.TaggedReaskRefused, match="ambiguous tagged re-ask"):
        store.send(
            sender="alpha",
            recipient="lead",
            kind="task-response",
            body="again",
            meta={"request_id": RID, "verdict": "GO"},
        )
    assert [m.id for m in store.valid_messages()] == before


@pytest.mark.parametrize("field", ["verdict=GO", "verdict=FIX", "verdict=HOLD", "status=declined"])
def test_fresh_broadcast_maps_finished_reask_to_exit_two(tmp_path, capsys, field):
    store = _team(tmp_path)
    store.set_role("alpha", "builder")
    _ok(_task(capsys, store, RID, tags=_tags(stage="read")))
    _ok(answer(capsys, store, field))
    before = [m.id for m in store.valid_messages()]
    rc, _, err = _cli(
        capsys,
        store.root,
        "broadcast",
        "--from",
        "lead",
        "--to-role",
        "builder",
        "--kind",
        "task",
        "--meta",
        f"request_id={RID}",
        "--meta",
        "work_item=issue-1069",
        "--meta",
        "stage=read",
        "-m",
        "again",
    )
    assert rc == 2 and "fresh request id" in err
    assert [m.id for m in store.valid_messages()] == before


@pytest.mark.parametrize("field", ["verdict=GO", "verdict=FIX", "verdict=HOLD", "status=declined"])
def test_legacy_later_answer_is_excluded_from_terminal_results(tmp_path, capsys, field):
    import json
    from agenttalk import lead_relay, store as store_mod, threads

    store = _team(tmp_path)
    _ok(_task(capsys, store, RID, tags=_tags(stage="read")))
    store.send(sender="beta", recipient="lead", body="waiting", meta={"waiting_on": RID})
    _ok(answer(capsys, store, field))
    terminal = next(m for m in store.valid_messages() if m.kind == "task-response")
    _seed_reask(store, _openers(store, RID)[0])
    payload = terminal.to_dict()
    payload["id"] = store_mod._new_id()
    (store.messages_dir / f"{payload['id']}.json").write_text(json.dumps(payload), encoding="utf-8")
    assert RID not in threads.terminal_responses(store.valid_messages(), "lead")
    assert not any(o.result_id == payload["id"] for o in lead_relay.derive(store.valid_messages(), "lead"))
    rc, _, err = _cli(
        capsys,
        store.root,
        "relay",
        "result",
        "--from",
        "lead",
        "--to",
        "beta",
        "--result-id",
        payload["id"],
        "-m",
        "result",
    )
    assert rc == 2 and "not a finished result" in err
