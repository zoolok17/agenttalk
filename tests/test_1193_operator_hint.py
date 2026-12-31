import json
import re
import shlex
from pathlib import Path

import pytest

from agenttalk import cli
from agenttalk.store import Store
from agenttalk.wrapper import obligations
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
    assert args[:2] == ["--root", str(store.root.resolve())]
    assert args[-2:] == ["--file", "<answer-file>"]
    assert cli.main(["--root", str(store.root), *args]) == 2
    capsys.readouterr()
    assert cli.main(["--root", str(store.root), "sync", "--for", "lead"]) == 0
    assert expected in capsys.readouterr().out


@pytest.mark.parametrize("contact", ["lead", None])
def test_sync_hints_relay_to_asked_agent_without_contact(tmp_path, capsys, contact):
    store = Store(tmp_path)
    store.init(["lead", "worker", "asked"])
    if contact:
        store.set_operator_facing(contact)
    question = store.send(sender="worker", recipient="asked", kind="question", body="Choose",
                          meta={"request_id": "esc-other", "needs_operator": "true"})
    assert cli.main(["--root", str(tmp_path), "sync", "--for", "asked", "--json"]) == 0
    result = json.loads(capsys.readouterr().out)
    hint = next(row["hint"] for row in result["threads"] if row["request_id"] == "esc-other")
    args = shlex.split(hint.split("   #")[0].removeprefix("agenttalk "))[2:]  # after --root <folder>
    assert args[:2] == ["relay", "operator-answer"]
    assert args[args.index("--to-id") + 1] == question.id
    assert args[args.index("--from") + 1] == "asked"
    answer = tmp_path / "answer.txt"
    answer.write_text("yes", encoding="utf-8")
    args[-1] = str(answer)
    assert cli.main(["--root", str(tmp_path), *args, "--quiet"]) == 0
    assert store.valid_messages()[-1].meta["in_reply_to"] == question.id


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
    answer = tmp_path / "answer.md"  # a person fills in one thing in a sync hint: the answer's file (#1363)
    answer.write_text("seen", encoding="utf-8")
    args = [str(answer) if arg == "<answer-file>" else arg for arg in shlex.split(command)]
    if "--from" not in args:
        index = 2 if args[0] == "relay" else 1  # a sync hint already names its sender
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
    store.init(["worker", "worker2", "liaison"])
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
    line = next(line for line in capsys.readouterr().out.splitlines() if "relay operator-answer --to-request" in line)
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


def _changed_question_args(store, capsys, one, two):
    root = str(store.root)
    for question in (one, two):  # both answered: the asker then asks once more, and only that question is open
        assert cli.main(["--root", root, "relay", "operator-answer", "--from", "liaison",
                         "--to-request", "esc-two", "--to-id", question.id, "-m", "blue", "--quiet"]) == 0
    third = store.send(sender="worker", recipient="liaison", kind="question", body="Third?",
                       meta={"request_id": "esc-two", "needs_operator": "true"})
    capsys.readouterr()
    assert cli.main(["--root", root, "relay", "operator-answer", "--from", "liaison",
                     "--to-request", "esc-two", "-m", "yes", "--quiet"]) == 2
    error = capsys.readouterr().err
    command = error.rsplit(": ", 1)[1].removesuffix("\n")  # copied as it stands (#1319)
    return shlex.split(command.removeprefix("agenttalk ")) + ["-m", "yes"], third


def _two_open_args(store, capsys, one, two, question):
    """The refusal of the bare number while both questions are open: the command it prints for ``question``."""
    capsys.readouterr()
    assert cli.main(["--root", str(store.root), "relay", "operator-answer", "--from", "liaison",
                     "--to-request", "esc-two", "-m", "yes", "--quiet"]) == 2
    error = capsys.readouterr().err
    line = next(line for line in error.splitlines() if line.endswith(f"--to-id {question.id}"))
    return shlex.split(line.strip().removeprefix("agenttalk ")) + ["-m", "yes"], question


def _several_askers_args(store, capsys, one, two):
    store.send(sender="worker2", recipient="liaison", kind="question", body="Other?",
               meta={"request_id": "esc-two", "needs_operator": "true"})
    capsys.readouterr()
    assert cli.main(["--root", str(store.root), "relay", "operator-answer", "--from", "liaison",
                     "--to-request", "esc-two", "-m", "yes", "--quiet"]) == 2
    error = capsys.readouterr().err
    line = next(line for line in error.splitlines() if f"--to-id {one.id}" in line)  # as printed (#1319)
    return shlex.split(line.split("   #")[0].strip().removeprefix("agenttalk ")) + ["-m", "yes"], one


def _refused_write_hint_args(kind, question):
    hint = obligations.REFUSED_WRITE_REASONS[kind]
    recipe = re.search(
        r"use (relay operator-answer --to-request) with the same number and (--to-id) with the question id", hint
    )
    assert recipe, hint
    return [*shlex.split(recipe.group(1)), "esc-two", recipe.group(2), question.id, "-m", "yes"], question


# Every place that prints a relay operator-answer command for a seat, and the question that place is about.
# The sync hint (JSON thread row, JSON escalation row and text) is about the request's earliest open question;
# a wrapped turn is about its own question. The dead-letter and parked notices reach the lead as a question and
# are printed by these same places (test_wrapper_notice_printed_answer_command_works).
RELAY_COMMAND_PLACES = {
    "wrapper-relay-several-askers": lambda store, capsys, one, two: _refused_write_hint_args(
        "relay_several_askers", one
    ),
    "wrapper-relay-operator-question-unnamed": lambda store, capsys, one, two: _refused_write_hint_args(
        "relay_operator_question_unnamed", two
    ),
    "changed-question-refusal": _changed_question_args,
    "several-askers-refusal": _several_askers_args,
    "two-open-refusal-first": lambda store, capsys, one, two: _two_open_args(store, capsys, one, two, one),
    "two-open-refusal-second": lambda store, capsys, one, two: _two_open_args(store, capsys, one, two, two),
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
    # One sync hint (with or without a question to name), the bare-number refusal (#1319),
    # one wrapped-turn command.
    # A new printer must be added to RELAY_COMMAND_PLACES above.
    assert printers == [
        "cli.py", "cli.py", "store.py", "threads.py", "wrapper/obligations.py", "wrapper/obligations.py",
        "wrapper/prompt.py",
    ]


@pytest.mark.parametrize("place", sorted(RELAY_COMMAND_PLACES))
def test_every_printed_relay_command_answers_the_question_it_is_about(tmp_path, capsys, place):
    store, one, two = two_operator_questions(tmp_path)
    args, question = RELAY_COMMAND_PLACES[place](store, capsys, one, two)
    open_before = open_question_ids(store)
    assert "--to-id" in args and args[args.index("--to-id") + 1] == question.id
    if "--from" not in args:
        args[args.index("operator-answer") + 1:args.index("operator-answer") + 1] = ["--from", "liaison"]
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
    assert open_question_ids(store) == open_before - {question.id}


@pytest.mark.parametrize("history", ["second-answered", "last-relayed", "contact-asked", "closed"])
def test_bare_reply_refuses_multiple_operator_questions_without_plain_waiter(tmp_path, capsys, history):
    store = Store(tmp_path)
    store.init(["worker", "liaison"])
    store.set_operator_facing("liaison")
    meta = {"request_id": "esc-many", "needs_operator": "true"}
    questions = [store.send(sender="worker", recipient="liaison", kind="question", body=str(i), meta=dict(meta))
                 for i in range(3)]
    if history == "second-answered":
        args = ["reply", "--from", "liaison", "--to-id", questions[1].id, "-m", "answer"]
        assert cli.main(["--root", str(tmp_path), *args, "--quiet"]) == 0
    elif history == "last-relayed":
        args = ["relay", "operator-answer", "--from", "liaison", "--to-request", "esc-many",
                "--to-id", questions[2].id, "-m", "answer"]
        assert cli.main(["--root", str(tmp_path), *args, "--quiet"]) == 0
    elif history == "contact-asked":
        store.send(sender="liaison", recipient="worker", kind="question", body="clarify?",
                   meta={"request_id": "esc-many"})
    else:
        store._write_threadstate("liaison", {"esc-many": {"closed": True, "seen_msg_id": questions[-1].id}})
    from agenttalk import threads as th
    history_messages = store.valid_messages()
    # #1165: after "contact-asked" the move is the worker's, so the liaison has no waiting answer to hand over; the
    # bare reply is refused all the same, because several operator questions are open
    waiting = th.waiting_answers(history_messages, "liaison", "esc-many", cli._closed_rids(store, "liaison"))
    assert not waiting
    group = th.group_messages_by_request_id(history_messages)["esc-many"]
    owed = [q.id for q in th._open_operator_questions(group, "liaison")]
    assert len(owed) >= 2
    before = len(history_messages)
    capsys.readouterr()
    code = cli.main(["--root", str(tmp_path), "reply", "--from", "liaison", "--to-request", "esc-many",
                     "-m", "answer", "--quiet"])
    error = capsys.readouterr().err
    assert code == 2 and len(store.valid_messages()) == before
    assert "operator questions are open" in error
    assert all(f"--to-id {q}" in error for q in owed)


@pytest.mark.parametrize("order", [("worker", "other"), ("other", "worker")])
@pytest.mark.parametrize("selected", ["worker", "other"])
@pytest.mark.parametrize("state", ["open", "answered", "withdrawn", "asked-again"])
def test_bare_reply_refuses_two_operator_askers_even_if_one_settled(tmp_path, capsys, order, selected, state):
    store = Store(tmp_path)
    store.init(["worker", "other", "liaison"])
    store.set_operator_facing("liaison")
    meta = {"request_id": "esc-shared", "needs_operator": "true"}
    questions = {who: store.send(sender=who, recipient="liaison", kind="question", body=who, meta=dict(meta))
                 for who in order}
    q = questions[selected]
    if state in ("answered", "asked-again"):
        assert cli.main(["--root", str(tmp_path), "relay", "operator-answer", "--from", "liaison",
                         "--to-request", "esc-shared", "--to-id", q.id, "-m", "yes", "--quiet"]) == 0
    elif state == "withdrawn":
        assert cli.main(["--root", str(tmp_path), "rescind", "--from", selected, "--to-request", "esc-shared",
                         "-m", "cancel", "--quiet"]) == 0
    if state == "asked-again":
        questions[selected] = store.send(sender=selected, recipient="liaison", kind="question", body="again",
                                          meta=dict(meta))
    from agenttalk import threads as th
    group = th.group_messages_by_request_id(store.valid_messages())["esc-shared"]
    open_askers = [who for who in order if list(th._open_operator_questions(th.asker_part(group, who), "liaison"))]
    assert len(open_askers) == (1 if state in ("answered", "withdrawn") else 2)
    before = len(store.valid_messages())
    capsys.readouterr()
    code = cli.main(["--root", str(tmp_path), "reply", "--from", "liaison", "--to-request", "esc-shared",
                     "-m", "answer", "--quiet"])
    error = capsys.readouterr().err
    assert code == 2 and len(store.valid_messages()) == before
    expected = {questions[who].id for who in open_askers}
    offered = set(re.findall(r"--to-id ([\w-]+)", error))
    assert offered == expected


@pytest.mark.parametrize("scenario", ["ordinary-after-settled", "earlier-open"])
def test_bare_reply_choices_name_waiting_questions(tmp_path, capsys, scenario):
    store = Store(tmp_path)
    store.init(["alice", "bob", "liaison"])
    store.set_operator_facing("liaison")
    meta = {"request_id": "esc-choice", "needs_operator": "true"}
    a1 = store.send(sender="alice", recipient="liaison", kind="question", body="a1", meta=dict(meta))
    b1 = store.send(sender="bob", recipient="liaison", kind="question", body="b1", meta=dict(meta))
    if scenario == "ordinary-after-settled":
        settled = [a1, b1]
    else:
        a2 = store.send(sender="alice", recipient="liaison", kind="question", body="a2", meta=dict(meta))
        settled = [a2]
    for question in settled:
        assert cli.main(["--root", str(tmp_path), "relay", "operator-answer", "--from", "liaison",
                         "--to-request", "esc-choice", "--to-id", question.id, "-m", "yes", "--quiet"]) == 0
    if scenario == "ordinary-after-settled":
        ordinary = store.send(sender="alice", recipient="liaison", kind="question", body="ordinary",
                              meta={"request_id": "esc-choice"})
        expected = {ordinary.id}
    else:
        expected = {a1.id, b1.id}
    capsys.readouterr()
    before = len(store.valid_messages())
    code = cli.main(["--root", str(tmp_path), "reply", "--from", "liaison", "--to-request", "esc-choice",
                     "-m", "answer", "--quiet"])
    error = capsys.readouterr().err
    assert code == 2 and len(store.valid_messages()) == before
    assert set(re.findall(r"--to-id ([\w-]+)", error)) == expected


def test_bare_reply_lists_marked_followup_after_ordinary_question(tmp_path, capsys):
    store = Store(tmp_path)
    store.init(["alice", "bob", "liaison"])
    store.set_operator_facing("liaison")
    ordinary = store.send(sender="alice", recipient="liaison", kind="question", body="ordinary",
                          meta={"request_id": "esc-choice"})
    assert cli.main(["--root", str(tmp_path), "reply", "--from", "liaison", "--to-id", ordinary.id,
                     "-m", "answered", "--quiet"]) == 0
    meta = {"request_id": "esc-choice", "needs_operator": "true"}
    alice = store.send(sender="alice", recipient="liaison", kind="question", body="marked", meta=dict(meta))
    bob = store.send(sender="bob", recipient="liaison", kind="question", body="marked", meta=dict(meta))
    capsys.readouterr()
    before = len(store.valid_messages())
    code = cli.main(["--root", str(tmp_path), "reply", "--from", "liaison", "--to-request", "esc-choice",
                     "-m", "answer", "--quiet"])
    error = capsys.readouterr().err
    assert code == 2 and len(store.valid_messages()) == before
    offered = re.findall(r"--to-id ([\w-]+)", error)
    assert sorted(offered) == sorted([alice.id, bob.id])
