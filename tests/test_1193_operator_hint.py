import json
import shlex

import pytest

from agenttalk import cli
from agenttalk.store import Store
from agenttalk.wrapper import recv_api
from agenttalk.wrapper.prompt import assemble_turn_prompt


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
    _, record = escalation(tmp_path, capsys)
    record["reply_draft"] = {"path": str(tmp_path / "draft.md")}
    prompt = assemble_turn_prompt(record, rules="", seat="lead")
    assert "relay operator-answer --from lead --to-request " + record["request_id"] in prompt
    assert "If you are the liaison, contact the operator through your operator channel" in prompt
    assert "otherwise use escalate to reach the liaison" in prompt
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
    assert "agenttalk reply --from lead --to-request q-1193" in prompt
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
    args = printed_relay_args(assemble_turn_prompt(record, rules="", seat="liaison"), answer_file)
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
    record["id"] = "20261223-000000-000000-x; rm -rf ."
    prompt = assemble_turn_prompt(record, rules="", seat="liaison")
    assert "== HOW TO ANSWER THIS OPERATOR QUESTION ==" in prompt
    assert "-m agenttalk relay operator-answer" not in prompt
    assert "No ready command is shown because the request id, question id or seat is not a plain token." in prompt
