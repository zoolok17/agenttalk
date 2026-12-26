"""Reply diagnostics should show the accepted form for the work being answered."""

import re

import pytest

from agenttalk import cli, gates, work_board, work_tags
from agenttalk.install_skills import SKILLS_ROOT
from agenttalk.store import Store


@pytest.fixture
def task(tmp_path):
    store = Store(tmp_path)
    store.init(["lead", "worker"])
    store.set_role("lead", "lead")
    return store


def _opener(store, stage):
    return store.send(
        sender="lead",
        recipient="worker",
        kind="task",
        body="review",
        meta={"request_id": "tk-test", "work_item": "sample", "stage": stage},
    )


def _reply(store, opener, *metadata):
    args = [
        "--root",
        str(store.root),
        "reply",
        "--from",
        "worker",
        "--to-id",
        opener.id,
        "--kind",
        "task-response",
        "-m",
        "review complete",
    ]
    for item in metadata:
        args.extend(["--meta", item])
    return cli.main(args)


def test_design_task_unrecognized_verdict_names_accepted_verdict(task, capsys):
    opener = _opener(task, "design")
    result = _reply(task, opener, "status=done", "verdict=FIX")
    output = capsys.readouterr()
    assert result == 0
    reply = task.messages_for("lead")[-1]
    assert reply.meta["stage"] == "design"
    guidance = output.err
    assert "done" in guidance.lower()


def test_task_reply_with_review_status_shows_accepted_review_form(task, capsys):
    opener = _opener(task, "read")
    result = _reply(task, opener, "status=rejected")
    error = capsys.readouterr().err
    assert result == 2
    assert "status=done" in error and "verdict=FIX" in error


@pytest.mark.parametrize("anchor_type", ["request", "followup"])
def test_bad_task_status_on_review_request_suggests_review_result(task, capsys, anchor_type):
    opener = task.send(
        sender="lead", recipient="worker", kind="review-request", body="review", meta={"request_id": "rq-test"}
    )
    anchor = opener
    if anchor_type == "followup":
        anchor = task.send(
            sender="lead", recipient="worker", kind="message", body="more", meta={"request_id": "rq-test"}
        )
    selector = ["--to-request", "rq-test"] if anchor_type == "request" else ["--to-id", anchor.id]
    result = cli.main(
        [
            "--root",
            str(task.root),
            "reply",
            "--from",
            "worker",
            *selector,
            "--kind",
            "task-response",
            "-m",
            "review",
            "--meta",
            "status=rejected",
        ]
    )
    error = capsys.readouterr().err
    assert result == 2
    assert "--kind review-result" in error and "status=rejected" in error and "verdict=FIX" in error
    assert "status=approved" in error and "A task reply takes" not in error and "status=done" not in error
    assert not task.messages_for("lead")
    result = cli.main(
        [
            "--root",
            str(task.root),
            "reply",
            "--from",
            "worker",
            *selector,
            "--kind",
            "review-result",
            "-m",
            "review",
            "--meta",
            "status=rejected",
            "--meta",
            "verdict=FIX",
        ]
    )
    assert result == 0


def test_bad_task_status_without_opener_keeps_task_hint(task, capsys):
    anchor = task.send(
        sender="lead", recipient="worker", kind="message", body="more", meta={"request_id": "rq-missing"}
    )
    assert _reply(task, anchor, "status=rejected") == 2
    error = capsys.readouterr().err
    assert "A task reply takes" in error and "status=done" in error
    assert "--kind review-result" not in error


@pytest.mark.parametrize("stage", work_tags.STAGES)
def test_hint_uses_inherited_stage_and_preserves_stored_issue(task, capsys, stage):
    opener = _opener(task, stage)
    raw = "done" if stage in work_tags.REVIEWS else "FIX"
    assert _reply(task, opener, "status=done", "verdict=" + raw) == 0
    output = capsys.readouterr()
    saved = task.messages_for("lead")[-1]
    assert saved.meta["verdict_issue"] == "unrecognized verdict"
    assert work_tags.reply_verdict("task-response", stage, "done", raw)[1] == "unrecognized verdict"
    assert stage in output.err
    accepted = "GO, FIX and HOLD" if stage in work_tags.REVIEWS else "done"
    assert f"which takes {accepted}." in output.err


def test_unknown_stage_hint_does_not_claim_done_is_accepted():
    hint = work_tags.verdict_hint("unknown", "FIX")
    assert "unknown" in hint
    assert "takes done" not in hint


@pytest.mark.parametrize("verdict", ["done", None])
def test_valid_or_missing_verdict_has_no_note(task, capsys, verdict):
    opener = _opener(task, "design")
    meta = ["status=done"] + (["verdict=" + verdict] if verdict else [])
    assert _reply(task, opener, *meta) == 0
    assert "does not fit" not in capsys.readouterr().err


def test_note_escapes_controls_on_one_line(task, capsys):
    opener = _opener(task, "design")
    assert _reply(task, opener, "status=done", "verdict=FIX\n\x1b[31m") == 0
    error = capsys.readouterr().err
    assert "\\n" in error and "\\u001b" in error
    assert len(error.splitlines()) == 1


def test_dry_run_has_no_success_note(task, capsys):
    opener = _opener(task, "design")
    assert (
        cli.main(
            [
                "--root",
                str(task.root),
                "reply",
                "--from",
                "worker",
                "--to-id",
                opener.id,
                "--kind",
                "task-response",
                "--dry-run",
                "--meta",
                "status=done",
                "--meta",
                "verdict=FIX",
            ]
        )
        == 0
    )
    assert "does not fit" not in capsys.readouterr().err
    assert not task.messages_for("lead")


def test_send_note_and_quiet_print_id(task, capsys):
    opener = _opener(task, "design")
    result = cli.main(
        [
            "--root",
            str(task.root),
            "send",
            "--from",
            "worker",
            "--to",
            "lead",
            "--kind",
            "task-response",
            "-m",
            "done",
            "--meta",
            "request_id=tk-test",
            "--meta",
            "status=done",
            "--meta",
            "verdict=FIX",
            "--quiet",
            "--print-id",
        ]
    )
    output = capsys.readouterr()
    assert result == 0
    saved = task.messages_for("lead")[-1]
    assert output.out == saved.id + "\n"
    assert "design" in output.err and "done" in output.err
    assert saved.meta["verdict_issue"] == "unrecognized verdict"
    assert opener.meta["stage"] == saved.meta["stage"]


def test_send_bad_status_has_guidance_and_writes_nothing(task, capsys):
    _opener(task, "read")
    result = cli.main(
        [
            "--root",
            str(task.root),
            "send",
            "--from",
            "worker",
            "--to",
            "lead",
            "--kind",
            "task-response",
            "-m",
            "done",
            "--meta",
            "request_id=tk-test",
            "--meta",
            "status=rejected",
        ]
    )
    error = capsys.readouterr().err
    assert result == 2
    assert "status=done" in error and "verdict=FIX" in error
    assert not task.messages_for("lead")


def test_shared_status_error_is_unchanged():
    with pytest.raises(ValueError, match="task-response status must be one of") as error:
        gates.validate_response_status("task-response", {"status": "rejected"})
    assert "status=done" not in str(error.value)


@pytest.mark.parametrize("kind", ["review-result", "proposal-response"])
def test_other_response_status_refusals_do_not_include_task_guidance(task, capsys, kind):
    opener = _opener(task, "read")
    result = cli.main(
        [
            "--root",
            str(task.root),
            "reply",
            "--from",
            "worker",
            "--to-id",
            opener.id,
            "--kind",
            kind,
            "-m",
            "result",
            "--meta",
            "status=done",
        ]
    )
    error = capsys.readouterr().err
    assert result == 2 and f"{kind} status must be one of" in error
    assert "A task reply takes" not in error
    assert not task.messages_for("lead")


def test_quiet_reply_keeps_stdout_empty_and_board_rejects_verdict(task, capsys):
    opener = _opener(task, "design")
    result = cli.main(
        [
            "--root",
            str(task.root),
            "reply",
            "--from",
            "worker",
            "--to-id",
            opener.id,
            "--kind",
            "task-response",
            "-m",
            "done",
            "--meta",
            "status=done",
            "--meta",
            "verdict=FIX",
            "--quiet",
        ]
    )
    output = capsys.readouterr()
    assert result == 0 and output.out == ""
    assert "does not fit" in output.err
    board = work_board.reduce(task.valid_messages(), lead="lead")
    item = next(item for item in board["items"] if item["work_item"] == "sample")
    assert item["reason"] == "unrecognized verdict"


def test_refused_reply_does_not_claim_publication(task, capsys):
    opener = _opener(task, "design")
    assert _reply(task, opener, "status=rejected", "verdict=FIX") == 2
    assert "The reply was sent" not in capsys.readouterr().err
    assert not task.messages_for("lead")


def test_legacy_untagged_reply_has_no_verdict_note(task, capsys):
    opener = task.send(sender="lead", recipient="worker", kind="task", body="legacy", meta={"request_id": "tk-old"})
    assert _reply(task, opener, "status=done", "verdict=FIX") == 0
    assert "does not fit" not in capsys.readouterr().err


def test_normal_reply_stdout_is_the_original_render(task, capsys):
    opener = _opener(task, "design")
    assert _reply(task, opener, "status=done", "verdict=FIX") == 0
    output = capsys.readouterr()
    saved = task.messages_for("lead")[-1]
    assert output.out == cli.render(saved, header="AGENTTALK :: REPLY  worker -> lead") + "\n"
    assert "does not fit" in output.err


def test_idempotent_reply_has_no_success_note(task, capsys):
    opener = _opener(task, "design")
    command = [
        "--root",
        str(task.root),
        "reply",
        "--from",
        "worker",
        "--to-id",
        opener.id,
        "--kind",
        "task-response",
        "-m",
        "done",
        "--meta",
        "status=done",
        "--meta",
        "verdict=FIX",
        "--operation-nonce",
        "a" * 32,
        "--quiet",
    ]
    assert cli.main(command) == 0
    capsys.readouterr()
    assert cli.main(command) == 0
    assert "The reply was sent" not in capsys.readouterr().err
    assert len(task.messages_for("lead")) == 1


def test_lead_skill_twins_name_read_stage():
    lines = []
    for name in ("claude/agenttalk.lead.md", "codex/agenttalk-lead/SKILL.md"):
        body = (SKILLS_ROOT / name).read_text(encoding="utf-8")
        lines.append(next(line for line in body.splitlines() if line.startswith("Reviews (stages")))
    assert lines[0] == lines[1]
    assert "stage=read" in lines[0]


# #1039: the last round on the hint. The send path finds the review request too, and the hint names only the
# status/verdict pairs a review-result accepts (work_tags.REVIEW_PAIRS); following any of them is accepted.
EVIDENCE = [
    "risk_class=none",
    "release_blocker=no",
    "tests_referenced=t",
    "tests_executed=t",
    "evidence=e",
    "residual_risk=none",
    "na_reason=a test review",
]
HINT_PAIR = r"--meta status=([\w-]+) --meta verdict=(\w+)"


def _review_request(store, rid):
    return store.send(
        sender="lead",
        recipient="worker",
        kind="review-request",
        body="review",
        meta={"request_id": rid, "work_item": "sample", "stage": "read"},
    )


def _answer(store, command, rid, kind, *metadata):
    target = (
        ["send", "--from", "worker", "--to", "lead", "--meta", f"request_id={rid}"]
        if command == "send"
        else ["reply", "--from", "worker", "--to-request", rid]
    )
    return cli.main(
        [
            "--root",
            str(store.root),
            *target,
            "--kind",
            kind,
            "-m",
            "review",
            "--quiet",
            *[part for item in metadata for part in ("--meta", item)],
        ]
    )


def test_send_answering_a_review_request_by_request_id_suggests_review_result(task, capsys):
    _review_request(task, "rq-send")
    assert _answer(task, "send", "rq-send", "task-response", "status=rejected") == 2
    error = capsys.readouterr().err
    assert "--kind review-result" in error and "A task reply takes" not in error
    assert not task.messages_for("lead")
    assert _answer(task, "send", "rq-send", "review-result", "status=rejected", "verdict=FIX") == 0


@pytest.mark.parametrize("command", ["reply", "send"])
def test_review_hint_names_only_accepted_pairs_and_each_one_is_accepted(task, capsys, command):
    _review_request(task, "rq-hint")
    assert _answer(task, command, "rq-hint", "task-response", "status=rejected") == 2
    error = capsys.readouterr().err
    pairs = set(re.findall(HINT_PAIR, error))
    assert pairs == work_tags.REVIEW_PAIRS and ("rejected", "GO") not in pairs
    assert "status=approved also needs the typed evidence fields" in error
    for number, (status, verdict) in enumerate(sorted(pairs)):
        rid = f"rq-pair-{number}"
        _review_request(task, rid)
        assert (
            _answer(
                task,
                command,
                rid,
                "review-result",
                f"status={status}",
                f"verdict={verdict}",
                *(EVIDENCE if status == "approved" else []),
            )
            == 0
        ), (status, verdict, capsys.readouterr().err)


# #1040: two more cases where the hint led to a refused retry, and the rule that the hint follows the seat answered.
def _main(store, *args):
    return cli.main(["--root", str(store.root), *args, "-m", "review", "--quiet"])


def test_send_correlated_only_by_in_reply_to_suggests_review_result(task, capsys):
    opener = _review_request(task, "rq-irt")
    to_lead = ["send", "--from", "worker", "--to", "lead", "--meta", f"in_reply_to={opener.id}"]
    assert _main(task, *to_lead, "--kind", "task-response", "--meta", "status=rejected") == 2
    error = capsys.readouterr().err
    assert "--kind review-result" in error and "A task reply takes" not in error
    assert not task.messages_for("lead")
    assert _main(task, *to_lead, "--kind", "review-result", "--meta", "status=rejected", "--meta", "verdict=FIX") == 0


@pytest.mark.parametrize("command", ["reply", "send"])
def test_a_rescinded_review_request_gets_no_form_to_follow(task, capsys, command):
    opener = _review_request(task, "rq-gone")
    assert cli.main(["--root", str(task.root), "rescind", "--from", "lead", "--to-request", "rq-gone", "--quiet"]) == 0
    target = (
        ["reply", "--from", "worker", "--to-id", opener.id]
        if command == "reply"
        else ["send", "--from", "worker", "--to", "lead", "--meta", "request_id=rq-gone"]
    )
    assert _main(task, *target, "--kind", "task-response", "--meta", "status=rejected") == 2
    error = capsys.readouterr().err
    assert "was rescinded" in error and "no work to answer" in error
    assert "--kind review-result" not in error and "A task reply takes" not in error
    assert not task.messages_for("lead")
    # the hint is right: a review-result to it is refused too (exit 3), checked here rather than assumed
    assert _main(task, *target, "--kind", "review-result", "--meta", "status=rejected", "--meta", "verdict=FIX") == 3
    assert not task.messages_for("lead")


def test_review_hint_only_for_a_request_addressed_to_the_answering_seat(tmp_path, capsys):
    store = Store(tmp_path)
    store.init(["lead", "worker", "observer"])
    store.set_role("lead", "lead")
    store.send(
        sender="lead",
        recipient="observer",
        kind="review-request",
        body="review",
        meta={"request_id": "rq-other", "work_item": "sample", "stage": "read"},
    )
    to_lead = ["send", "--from", "worker", "--to", "lead", "--meta", "request_id=rq-other"]
    assert _main(store, *to_lead, "--kind", "task-response", "--meta", "status=rejected") == 2
    error = capsys.readouterr().err
    assert "A task reply takes" in error and "--kind review-result" not in error


def test_send_by_in_reply_to_to_another_seat_keeps_the_task_line(tmp_path, capsys):
    # the in_reply_to anchor gives only the request id: the hint checks the seat the send really goes to (#1040)
    store = Store(tmp_path)
    store.init(["lead", "worker", "observer"])
    store.set_role("lead", "lead")
    opener = _review_request(store, "rq-wrong-seat")
    to_observer = ["send", "--from", "worker", "--to", "observer", "--meta", f"in_reply_to={opener.id}"]
    assert _main(store, *to_observer, "--kind", "task-response", "--meta", "status=rejected") == 2
    error = capsys.readouterr().err
    assert "A task reply takes" in error and "--kind review-result" not in error
    assert not store.messages_for("observer")


@pytest.mark.parametrize(
    ("opener_kind", "wrong", "named"),
    [
        (
            "review-request",
            ["--kind", "task-response", "--meta", "status=done"],
            ["--kind", "review-result", "--meta", "status=rejected", "--meta", "verdict=FIX"],
        ),
        (
            "task",
            ["--kind", "review-result", "--meta", "status=rejected", "--meta", "verdict=FIX"],
            ["--kind", "task-response", "--meta", "status=done"],
        ),
        (
            "proposal",
            ["--kind", "review-result", "--meta", "status=rejected", "--meta", "verdict=FIX"],
            ["--kind", "proposal-response", "--meta", "status=accepted"],
        ),
    ],
)
def test_wrong_kind_to_a_rescinded_request_offers_no_kind_to_follow(task, capsys, opener_kind, wrong, named):
    # #1040 at the #1145 caller: `reply --to-request` with the wrong --kind names the kind that fits; for a rescinded
    # request that kind is refused too (exit 3), so the hint says there is no work to answer instead
    meta = {"request_id": "rq-wrong-kind", "work_item": "sample", "stage": "read"}
    task.send(sender="lead", recipient="worker", kind=opener_kind, body="work", meta=meta)
    assert (
        cli.main(["--root", str(task.root), "rescind", "--from", "lead", "--to-request", "rq-wrong-kind", "--quiet"])
        == 0
    )
    stored = len(task.valid_messages())
    target = ["reply", "--from", "worker", "--to-request", "rq-wrong-kind"]
    capsys.readouterr()
    assert _main(task, *target, *wrong) == 2
    error = capsys.readouterr().err
    assert "was rescinded by lead" in error and "no work to answer" in error
    assert "--kind review-result" not in error and "needs --kind" not in error
    # #1040: the hint names the one kind of answer refused for this kind of request, and no other
    assert f"rescinded by lead: a {named[1].replace('-', ' ')} to it is refused" in error
    # the hint is right: the kind that would fit is refused as well, and nothing is stored either time
    assert _main(task, *target, *named) == 3
    assert len(task.valid_messages()) == stored


@pytest.mark.parametrize("askers", [(), ("alice",), ("alice", "bob")], ids=["alone", "one-asker", "two-askers"])
@pytest.mark.parametrize("refused_by", ["reply-to-id", "send", "reply-wrong-kind"])
def test_a_rescinded_request_refusal_offers_a_plain_reply_that_goes_through(tmp_path, capsys, refused_by, askers):
    # #1040 review: only a typed answer to a rescinded request is refused; the refusal says so and prints a plain
    # reply to the withdrawn request itself, so it reaches the one who withdrew it even when others ask under the
    # same number, and following that printed command is not refused
    task = Store(tmp_path / "store")
    task.init(["lead", "worker", "alice", "bob"])
    task.set_role("lead", "lead")
    opener = _review_request(task, "rq-plain")
    assert cli.main(["--root", str(task.root), "rescind", "--from", "lead", "--to-request", "rq-plain", "--quiet"]) == 0
    for asker in askers:
        task.send(
            sender=asker, recipient="worker", kind="question", body=f"{asker} asks", meta={"request_id": "rq-plain"}
        )
    target = {
        "reply-to-id": ["reply", "--from", "worker", "--to-id", opener.id],
        "send": ["send", "--from", "worker", "--to", "lead", "--meta", "request_id=rq-plain"],
        "reply-wrong-kind": ["reply", "--from", "worker", "--to-request", "rq-plain"],
    }[refused_by]
    status = "status=done" if refused_by == "reply-wrong-kind" else "status=rejected"
    typed = ["--kind", "task-response", "--meta", status]
    stored = len(task.valid_messages())
    capsys.readouterr()
    assert _main(task, *target, *typed) == 2
    error = capsys.readouterr().err
    assert "any answer to it is refused" not in error
    assert "a review result to it is refused" in error
    printed = re.findall(r"`(agenttalk reply [^`]*)`", error)
    assert printed == [f"agenttalk reply --to-id {opener.id} --file <message-file>"], error
    assert len(task.valid_messages()) == stored
    body = tmp_path / "message.md"
    body.write_text("I saw that this review was withdrawn.\n", encoding="utf-8")
    command = printed[0].replace("<message-file>", str(body)).split()[1:]
    assert cli.main(["--root", str(task.root), *command, "--from", "worker", "--quiet"]) == 0, capsys.readouterr().err
    assert len(task.valid_messages()) == stored + 1
    (sent,) = task.messages_for("lead")
    assert sent.sender == "worker" and sent.meta.get("request_id") == "rq-plain"
    assert sent.meta.get("in_reply_to") == opener.id
    assert not task.messages_for("alice") and not task.messages_for("bob")
