import json
import re
import shlex
from pathlib import Path

import pytest

from agenttalk import cli
from agenttalk.store import Store
from agenttalk.wrapper import recv_api
from agenttalk.wrapper.prompt import assemble_turn_prompt, operator_question_state


def escalation(tmp_path, capsys):
    store = Store(tmp_path)
    store.init(["lead", "worker"])
    store.set_operator_facing("lead")
    assert cli.main(["--root", str(tmp_path), "escalate", "--from", "worker", "-m", "Choose", "--quiet"]) == 0
    capsys.readouterr()
    return store, recv_api.records(store, "lead")[0]


def test_sync_operator_hint_text_and_json(tmp_path, capsys):
    store, record = escalation(tmp_path, capsys)
    expected = "relay operator-answer --to-request " + record["request_id"]
    assert cli.main(["--root", str(store.root), "sync", "--for", "lead", "--json"]) == 0
    result = json.loads(capsys.readouterr().out)
    assert expected in result["threads"][0]["hint"]
    assert expected in result["escalations"][0]["hint"]
    assert "ask your human" in result["threads"][0]["hint"]
    assert "replace <answer-file>" in result["threads"][0]["hint"]
    hint = result["threads"][0]["hint"].split("   #")[0]
    args = shlex.split(hint.removeprefix("agenttalk "))
    args[2:2] = ["--from", "lead"]
    assert args[-2:] == ["--file", "<answer-file>"]
    assert cli.main(["--root", str(store.root), *args]) == 2
    capsys.readouterr()
    assert cli.main(["--root", str(store.root), "sync", "--for", "lead"]) == 0
    assert expected in capsys.readouterr().out


def test_ungated_operator_prompt_recommends_relay(tmp_path, capsys):
    store, record = escalation(tmp_path, capsys)
    record["reply_draft"] = {"path": str(tmp_path / "draft.md")}
    prompt = assemble_turn_prompt(
        record, rules="", seat="lead", operator_question=operator_question_state(store, "lead", record)
    )
    assert "relay operator-answer --from lead --to-request " + record["request_id"] in prompt
    assert "You are the operator's contact." in prompt
    assert "operator channel" not in prompt and "use escalate to reach the liaison" not in prompt
    assert "PREFERRED DRAFT CHANNEL" not in prompt
    assert "agenttalk reply --from lead" not in prompt


def test_gated_operator_prompt_keeps_fixed_reply(tmp_path, capsys):
    _, record = escalation(tmp_path, capsys)
    record["owed_action"] = {"argv": ["agenttalk", "reply", "--to-id", record["id"], "--operation-nonce", "nonce"]}
    prompt = assemble_turn_prompt(record, rules="", seat="lead")
    assert "OWED ACTION TRANSPORT" in prompt
    assert '"--operation-nonce"' in prompt
    assert "relay operator-answer" not in prompt


def test_ordinary_question_keeps_reply_hint(tmp_path, capsys):
    store = Store(tmp_path)
    store.init(["lead", "worker"])
    store.send(sender="worker", recipient="lead", kind="question", body="ordinary", meta={"request_id": "q-1193"})
    record = recv_api.records(store, "lead")[0]
    prompt = assemble_turn_prompt(record, rules="", seat="lead")
    assert f"agenttalk reply --from lead --to-id {record['id']}" in prompt
    assert "relay operator-answer" not in prompt


@pytest.mark.parametrize("notice", ["dead-letter", "parked"])
@pytest.mark.parametrize("surface", ["sync", "prompt"])
def test_wrapper_notice_printed_answer_command_works(tmp_path, capsys, notice, surface):
    store = Store(tmp_path)
    store.init(["lead", "worker"])
    store.set_role("lead", "lead")
    store.set_operator_facing("lead")
    original = store.send(
        sender="lead", recipient="worker", kind="question", body="work", meta={"request_id": "original"}
    )
    record = recv_api.records(store, "worker")[0]
    disposed = notice == "dead-letter"
    if disposed:
        store.dead_letter("worker", record, reason="bad", failure_class="poison", at="2026-12-21T10:00:00Z")
    else:
        store.write_config_blocked_hold("worker", summary="blocked")
    info = {
        "agent": "worker",
        "msg_id": original.id,
        "from": "lead",
        "kind": "question",
        "attempts": 3,
        "failure_class": "poison" if disposed else "config_blocked",
        "summary": "bad",
        "first_at": "t",
    }
    assert cli._dead_letter_notifier(store, "worker")(info, disposed=disposed)
    incoming = next(r for r in recv_api.records(store, "lead") if r["request_id"].startswith("esc-"))
    if surface == "sync":
        assert cli.main(["--root", str(tmp_path), "sync", "--for", "lead", "--json"]) == 0
        result = json.loads(capsys.readouterr().out)
        hint = next(t["hint"] for t in result["threads"] if t["request_id"] == incoming["request_id"])
        command = hint.split("   #")[0].removeprefix("agenttalk ")
    else:
        incoming["reply_draft"] = {"path": str(tmp_path / "draft.md")}
        prompt = assemble_turn_prompt(incoming, rules="", seat="lead")
        command = next(
            line.split("-m agenttalk ", 1)[1]
            for line in prompt.splitlines()
            if "-m agenttalk " in line and "-m 'your answer here'" in line
        )
    args = shlex.split(command)
    if "--from" not in args:
        index = 2 if args[0] == "relay" else 1
        args[index:index] = ["--from", "lead"]
    if "-m" not in args and "--file" not in args:
        args += ["-m", "seen"]
    assert cli.main(["--root", str(tmp_path), *args]) == 0
    if surface == "prompt":
        assert "PREFERRED DRAFT CHANNEL" in prompt
    assert any(
        m.sender == "lead" and (m.meta or {}).get("request_id") == incoming["request_id"]
        for m in store.messages_for("worker")
    )


def two_operator_questions(tmp_path):
    store = Store(tmp_path)
    store.init(["worker", "liaison"])
    store.set_operator_facing("liaison")
    meta = {"request_id": "esc-two", "needs_operator": "true"}
    one = store.send(sender="worker", recipient="liaison", kind="question", body="Which colour?", meta=dict(meta))
    two = store.send(sender="worker", recipient="liaison", kind="question", body="Delete file?", meta=dict(meta))
    return store, one, two


def open_question_ids(store):
    from agenttalk import threads as th

    messages = th.group_messages_by_request_id(store.valid_messages()).get("esc-two", [])
    return {q.id for q in th._open_operator_questions(messages, "liaison")}


def printed_relay_args(prompt, answer_file):
    line = next(line for line in prompt.splitlines() if "-m agenttalk relay operator-answer" in line)
    args = shlex.split(line.split("-m agenttalk ", 1)[1])
    index = args.index("-m")
    args[index : index + 2] = ["--file", str(answer_file)]
    return args


@pytest.mark.parametrize("first_answered", [False, True])
def test_wrapped_prompt_answer_links_to_its_own_question(tmp_path, capsys, first_answered):
    store, one, two = two_operator_questions(tmp_path)
    answer_file = tmp_path / "answer.txt"
    if first_answered:
        answer_file.write_text("blue", encoding="utf-8")
        relay = ["relay", "operator-answer", "--from", "liaison", "--to-request", "esc-two", "--to-id", one.id]
        assert cli.main(["--root", str(tmp_path), *relay, "--file", str(answer_file), "--quiet"]) == 0
    assert open_question_ids(store) == ({two.id} if first_answered else {one.id, two.id})
    record = next(r for r in recv_api.records(store, "liaison") if r["id"] == two.id)
    state = operator_question_state(store, "liaison", record)
    args = printed_relay_args(
        assemble_turn_prompt(record, rules="", seat="liaison", operator_question=state), answer_file
    )
    answer_file.write_text("yes", encoding="utf-8")
    assert cli.main(["--root", str(tmp_path), *args, "--quiet"]) == 0
    capsys.readouterr()
    answer = store.valid_messages()[-1]
    assert answer.meta["operator_answer"] == "true"
    assert answer.meta["in_reply_to"] == two.id
    assert open_question_ids(store) == (set() if first_answered else {one.id})
    assert "--to-id" in args and args[args.index("--to-id") + 1] == two.id


def test_wrapped_prompt_gives_no_relay_command_for_an_unsafe_question_id(tmp_path):
    store, _, two = two_operator_questions(tmp_path)
    record = next(r for r in recv_api.records(store, "liaison") if r["id"] == two.id)
    state = operator_question_state(store, "liaison", record)
    assert state == "relay"
    record["id"] = "20261223-000000-000000-x; rm -rf ."
    prompt = assemble_turn_prompt(record, rules="", seat="liaison", operator_question=state)
    assert "== HOW TO ANSWER THIS OPERATOR QUESTION ==" in prompt
    assert "-m agenttalk relay operator-answer" not in prompt
    assert "No ready command is shown because the request id, question id or seat is not a plain token." in prompt


def _sync_hint_args(tmp_path, capsys, pick):
    assert cli.main(["--root", str(tmp_path), "sync", "--for", "liaison", "--json"]) == 0
    hint = next(row["hint"] for row in pick(json.loads(capsys.readouterr().out)) if row["request_id"] == "esc-two")
    return shlex.split(hint.split("   #")[0].removeprefix("agenttalk "))


def _sync_text_args(tmp_path, capsys):
    assert cli.main(["--root", str(tmp_path), "sync", "--for", "liaison"]) == 0
    line = next(line for line in capsys.readouterr().out.splitlines() if "agenttalk relay operator-answer" in line)
    return shlex.split(line.split("agenttalk ", 1)[1].split("   #")[0])


def _prompt_args(store, question):
    record = next(r for r in recv_api.records(store, "liaison") if r["id"] == question.id)
    line = next(
        line
        for line in assemble_turn_prompt(
            record, rules="", seat="liaison", operator_question=operator_question_state(store, "liaison", record)
        ).splitlines()
        if "-m agenttalk relay operator-answer" in line
    )
    return shlex.split(line.split("-m agenttalk ", 1)[1])


# Every place that prints a relay operator-answer command for a seat, and the question that place is about.
# The sync hint (JSON thread row, JSON escalation row and text) is about the request's earliest open question;
# a wrapped turn is about its own question. The dead-letter and parked notices reach the lead as a question and
# are printed by these same places (test_wrapper_notice_printed_answer_command_works).
RELAY_COMMAND_PLACES = {
    "sync-json-thread": lambda store, capsys, one, two: (
        _sync_hint_args(store.root, capsys, lambda result: result["threads"]),
        one,
    ),
    "sync-json-escalation": lambda store, capsys, one, two: (
        _sync_hint_args(store.root, capsys, lambda result: result["escalations"]),
        one,
    ),
    "sync-text": lambda store, capsys, one, two: (_sync_text_args(store.root, capsys), one),
    "prompt-first-question": lambda store, capsys, one, two: (_prompt_args(store, one), one),
    "prompt-second-question": lambda store, capsys, one, two: (_prompt_args(store, two), two),
}


def test_relay_command_places_are_all_listed():
    source = Path(cli.__file__).parent
    printed = re.compile(r"relay operator-answer( --|\{\w+\} \")")
    printers = sorted(
        path.relative_to(source).as_posix()
        for path in source.rglob("*.py")
        for line in path.read_text(encoding="utf-8").splitlines()
        if printed.search(line)
    )
    # One sync hint with a question, one without (no open question: nothing to name), one wrapped-turn command.
    # A new printer must be added to RELAY_COMMAND_PLACES above.
    assert printers == ["cli.py", "cli.py", "wrapper/prompt.py"]


@pytest.mark.parametrize("place", sorted(RELAY_COMMAND_PLACES))
def test_every_printed_relay_command_answers_the_question_it_is_about(tmp_path, capsys, place):
    store, one, two = two_operator_questions(tmp_path)
    args, question = RELAY_COMMAND_PLACES[place](store, capsys, one, two)
    assert "--to-id" in args and args[args.index("--to-id") + 1] == question.id
    if "--from" not in args:
        args[2:2] = ["--from", "liaison"]
    answer_file = tmp_path / "answer.txt"
    answer_file.write_text("yes", encoding="utf-8")
    body = "--file" if "--file" in args else "-m"
    index = args.index(body)
    args[index : index + 2] = ["--file", str(answer_file)]
    assert cli.main(["--root", str(tmp_path), *args, "--quiet"]) == 0
    capsys.readouterr()
    answer = store.valid_messages()[-1]
    assert answer.meta["operator_answer"] == "true"
    assert answer.meta["in_reply_to"] == question.id
    assert open_question_ids(store) == {one.id, two.id} - {question.id}
