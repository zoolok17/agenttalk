"""A printed reply identifies the question actually being answered."""

from pathlib import Path
import shlex

import pytest

from test_1256_reply_anchor_turns import CHECKED, RID, Model, _answers, _cli, _run, _shown, _store
from agenttalk.wrapper.prompt import assemble_turn_prompt


@pytest.mark.parametrize("checked", CHECKED)
def test_operator_questions_from_two_people_share_a_number_but_not_answers(tmp_path: Path, checked):
    store = _store(tmp_path)
    meta = {"request_id": RID, "needs_operator": "true"}
    first = store.send(sender="worker", recipient="liaison", kind="question", body="Which colour?", meta=meta)
    second = store.send(sender="lead", recipient="liaison", kind="question", body="Delete the folder?", meta=meta)

    model = Model(store)
    _run(store, model, checked=checked)

    assert [code for _, code, _ in model.commands] == [0, 0]
    answers = [m for m in store.valid_messages() if m.sender == "liaison" and (m.meta or {}).get("in_reply_to")]
    assert [(m.recipient, m.meta["request_id"], m.meta["in_reply_to"], m.body) for m in answers] == [
        ("worker", RID, first.id, "blue"),
        ("lead", RID, second.id, "yes"),
    ]
    assert f"--to-id {first.id}" in _shown(model.prompts[0])
    assert f"--to-id {second.id}" in _shown(model.prompts[1])


@pytest.mark.parametrize("checked", CHECKED)
@pytest.mark.parametrize("second_sender", ["worker", "lead"])
def test_each_question_gets_its_own_printed_reply(tmp_path: Path, checked, second_sender):
    store = _store(tmp_path)
    first = store.send(
        sender="worker", recipient="liaison", kind="question", body="Which colour?", meta={"request_id": RID}
    )
    second = store.send(
        sender=second_sender, recipient="liaison", kind="question", body="Delete the folder?", meta={"request_id": RID}
    )
    model = Model(store)
    _run(store, model, checked=checked)
    assert len(model.prompts) == 2
    assert [code for _, code, _ in model.commands] == [0, 0]
    assert f"--to-id {first.id}" in _shown(model.prompts[0])
    assert f"--to-id {second.id}" in _shown(model.prompts[1])
    assert _answers(store) == {first.id: ["blue"], second.id: ["yes"]}
    answers = [m for m in store.valid_messages() if m.sender == "liaison" and (m.meta or {}).get("in_reply_to")]
    assert [(m.recipient, m.meta["in_reply_to"]) for m in answers] == [("worker", first.id), (second_sender, second.id)]


@pytest.mark.parametrize("checked", CHECKED)
def test_later_question_after_first_was_answered_uses_its_id(tmp_path: Path, checked):
    store = _store(tmp_path)
    first = store.send(
        sender="worker", recipient="liaison", kind="question", body="Which colour?", meta={"request_id": RID}
    )
    code, output = _cli(tmp_path, ["reply", "--from", "liaison", "--to-id", first.id, "-m", "blue"])
    assert code == 0, output
    second = store.send(
        sender="worker", recipient="liaison", kind="question", body="Delete the folder?", meta={"request_id": RID}
    )
    store.set_cursor("liaison", first.id)
    model = Model(store)
    _run(store, model, checked=checked)
    assert len(model.prompts) == 1
    assert f"--to-id {second.id}" in _shown(model.prompts[0])
    assert [code for _, code, _ in model.commands] == [0]
    assert _answers(store) == {first.id: ["blue"], second.id: ["yes"]}


@pytest.mark.parametrize("kind", ["question", "task"])
def test_question_and_task_with_unsafe_id_do_not_offer_number_reply(kind):
    text = assemble_turn_prompt({"kind": kind, "id": "bad id", "meta": {"request_id": RID}}, rules="", seat="liaison")
    assert "No ready reply command is shown" in text
    assert "agenttalk reply --from liaison --to-request" not in text


def test_message_in_thread_keeps_number_reply():
    text = assemble_turn_prompt(
        {"kind": "message", "id": "note-1", "meta": {"request_id": RID}}, rules="", seat="liaison"
    )
    assert f"agenttalk reply --from liaison --to-request {RID}" in text


def test_printed_task_reply_reaches_its_requester(tmp_path: Path):
    store = _store(tmp_path)
    task = store.send(sender="worker", recipient="liaison", kind="task", body="Do work", meta={"request_id": RID})
    text = assemble_turn_prompt({"kind": "task", "id": task.id, "meta": task.meta}, rules="", seat="liaison")
    line = next(line for line in text.splitlines() if line.startswith("  & ") and "your answer here" in line)
    args = shlex.split(line.split("-m agenttalk ", 1)[1])
    assert f"--to-id {task.id}" in line
    args[args.index("-m") + 1] = "finished"
    args.extend(["--meta", "status=done"])
    code, output = _cli(tmp_path, args)
    assert code == 0, output
    answer = next(m for m in store.valid_messages() if m.sender == "liaison" and m.body == "finished")
    assert (answer.recipient, answer.meta["request_id"], answer.meta["in_reply_to"]) == ("worker", RID, task.id)
