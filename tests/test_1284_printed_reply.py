"""A printed reply identifies the question actually being answered."""

from pathlib import Path
import shlex

import pytest

from test_1256_reply_anchor_turns import CHECKED, RID, Model, _answers, _cli, _run, _shown, _store
from agenttalk import reply_transport, threads
from agenttalk.wrapper import loop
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


def test_unsafe_ordinary_message_needing_message_anchor_offers_no_reply():
    record = {"kind": "message", "id": "bad id", "meta": {"request_id": RID}}
    text = assemble_turn_prompt(record, rules="", seat="liaison", reply_by_id=True)
    assert "No ready reply command is shown" in text
    assert "agenttalk reply --from liaison --to-request" not in text


def test_message_in_thread_uses_message_id_reply():
    text = assemble_turn_prompt(
        {"kind": "message", "id": "note-1", "meta": {"request_id": RID}}, rules="", seat="liaison"
    )
    assert "agenttalk reply --from liaison --to-id note-1" in text


def _printed(record: dict, shell: str, form: str) -> list[str]:
    """The task command exactly as this turn's text shows it, as the arguments it would run with."""
    text = assemble_turn_prompt(record, rules="", seat="liaison", reply_shell=shell)
    mark = "your answer here" if form == "message" else "--file <path-you-just-wrote>"
    lines = [ln for ln in text.splitlines() if "-m agenttalk reply" in ln and mark in ln]
    assert len(lines) == 1 and lines[0].startswith("  "), lines
    return shlex.split(lines[0].split("-m agenttalk ", 1)[1])


@pytest.mark.parametrize("restart", [False, True], ids=["one_turn", "stopped_between"])
@pytest.mark.parametrize("draft", ["same", "other", "none"])
@pytest.mark.parametrize("status", ["as_printed", "left_out"])
@pytest.mark.parametrize("form", ["message", "file"])
@pytest.mark.parametrize("shell", ["bash", "powershell"], ids=["claude", "codex"])
def test_the_printed_task_reply_and_a_draft_deliver_each_report_once(
    tmp_path: Path, shell: str, form: str, status: str, draft: str, restart: bool
):
    store = _store(tmp_path)
    task = store.send(sender="worker", recipient="liaison", kind="task", body="Do work", meta={"request_id": RID})
    report, other = "finished: the report", "a different report"
    commanded: list[bool] = []

    def drive(record: dict) -> loop.DriveOutcome:
        if not commanded:
            args = _printed(record, shell, form)
            assert f"--to-id {task.id}" in " ".join(args)
            if form == "message":
                args[args.index("-m") + 1] = report
            else:
                (tmp_path / "report.md").write_text(report + "\n", encoding="utf-8")
                args[args.index("--file") + 1] = str(tmp_path / "report.md")
            if status == "left_out" and "status=done" in args:
                del args[args.index("status=done") - 1 : args.index("status=done") + 1]
            code, output = _cli(tmp_path, args)
            assert code == 0, output
            commanded.append(True)
            if restart:
                raise KeyboardInterrupt  # the wrapper is stopped before the turn ends
        if draft != "none":
            Path(record["reply_draft"]["path"]).write_text(
                (report if draft == "same" else other) + "\n", encoding="utf-8"
            )
        return loop.DriveOutcome(ok=True)

    def wrap() -> None:
        loop.run_loop(
            store, "liaison", drive, clock=lambda: 0.0, sleep=lambda _: None, max_polls=4,
            interruption_redrive_seconds=0.0,
        )

    if restart:
        with pytest.raises(KeyboardInterrupt):
            wrap()
    wrap()

    arrived = [m.body.strip() for m in store.valid_messages() if m.sender == "liaison" and m.kind == "task-response"]
    task_thread = next(t for t in threads.derive_threads(store.valid_messages(), agent="liaison", cursor="")
                       if t.request_id == RID)
    assert task_thread.state == ("owed-inbound" if status == "left_out" and draft == "none" else "closed")
    expected = [report]
    if status == "left_out" and draft != "none":
        expected.append(report if draft == "same" else other)
    assert arrived == expected
    draft_path = reply_transport.reply_draft_path(store, "liaison", task.id)
    if status == "as_printed" and draft == "other":
        assert draft_path.read_text(encoding="utf-8").strip() == other
        assert reply_transport.superseded_sidecar_path(draft_path).exists()
    assert store.cursor("liaison") >= task.id
