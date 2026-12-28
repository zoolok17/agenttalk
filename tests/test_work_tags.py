"""B2a publication contracts; synthetic local bus, no worker processes."""

import json

import pytest

from agenttalk import cli, reply_transport
from agenttalk.install_skills import SKILLS_ROOT
from agenttalk.store import Store


@pytest.fixture
def bus(tmp_path):
    store = Store(tmp_path)
    store.init(["lead", "worker", "reviewer"])
    store.set_role("lead", "lead")
    return store


def task(bus, **extra):
    meta = {"work_item": "widget", "stage": "build", "request_id": "tk-original", **extra}
    return bus.send(sender="lead", recipient="worker", kind="task", body="work", meta=meta)


def command(bus, *args):
    try:
        return cli.main(["--root", str(bus.root), *args])
    except SystemExit as exc:
        return exc.code


@pytest.mark.parametrize("meta", ["work_item=Bad", "work_item=a/b", "work_item=" + "a" * 65,
    "stage=ship", "work_cycle=0", "work_cycle=-1", "work_round=1.5", "work_cycle=+2",
    "work_head=abc", "work_title=" + "x" * 161])
def test_invalid_metadata_refused_before_send(bus, meta, capsys):
    assert command(bus, "task", "--from", "lead", "--to", "worker", "--force", "-m", "work",
                   "--meta", meta) == 2
    assert not bus.valid_messages()
    # #297: a refusal here must never print anything that reads as proof of a send -
    # in particular no auto-minted request id, for every shape of invalid metadata
    # this table covers, not only the two (work_item, stage) issue #297 names.
    out, err = capsys.readouterr()
    assert out == "" and "tk-" not in err


def test_work_item_refusal_names_the_value_and_a_corrected_example(bus, capsys):
    """#297: the refusal must name the refused value and suggest an accepted one, not
    just repeat the rule - a dotted release tag is the exact case that cost real time."""
    assert command(bus, "task", "--from", "lead", "--to", "worker", "--force", "-m", "work",
                   "--meta", "work_item=release-0.96.0") == 2
    err = capsys.readouterr().err
    assert 'work_item "release-0.96.0" is not allowed' in err
    assert '"release-0-96-0"' in err


def test_stage_refusal_names_the_value_and_every_accepted_one(bus, capsys):
    assert command(bus, "task", "--from", "lead", "--to", "worker", "--force", "-m", "work",
                   "--meta", "stage=review") == 2
    err = capsys.readouterr().err
    assert 'stage "review" is not allowed' in err
    assert "design, build, read, fix, delta, sweep" in err


def test_flags_and_equivalent_metadata(bus):
    assert command(bus, "task", "--from", "lead", "--to", "worker", "--force", "-m", "work",
                   "--work-item", "widget", "--stage", "build", "--work-cycle", "02",
                   "--work-round", "1", "--work-head", "a" * 40, "--meta", "work_cycle=2") == 0
    meta = bus.valid_messages()[0].meta
    assert {key: meta[key] for key in ("work_item", "stage", "work_cycle", "work_round", "work_head")} == {
        "work_item": "widget", "stage": "build", "work_cycle": "2", "work_round": "1", "work_head": "a" * 40}


@pytest.mark.parametrize("flags", [["--work-item", "widget", "--meta", "work_item=other"],
    ["--meta", "work_item=widget", "--meta", "work_item=other"]])
def test_conflicting_metadata_refused(bus, flags):
    assert command(bus, "task", "--from", "lead", "--to", "worker", "--force", "-m", "work", *flags) == 2
    assert not bus.valid_messages()


@pytest.mark.parametrize("stage,word,expected", [("build", "DoNe", "done"), ("design", "DONE", "done"),
    ("fix", "done", "done"), ("read", "go", "GO"), ("delta", "Fix", "FIX"), ("sweep", "hold", "HOLD")])
def test_reply_inherits_and_normalizes(bus, stage, word, expected):
    opener = task(bus, stage=stage, work_cycle="2", work_head="a" * 40)
    assert command(bus, "reply", "--from", "worker", "--to-id", opener.id, "--kind", "task-response",
                   "--meta", "status=done", "--meta", "verdict=" + word, "-m", "result") == 0
    meta = bus.messages_for("lead")[-1].meta
    assert (meta["work_item"], meta["work_cycle"], meta["stage"], meta["work_head"], meta["verdict"]) == (
        "widget", "2", stage, "a" * 40, expected)


@pytest.mark.parametrize("verdict,issue", [(None, "verdict missing"), ("READY", "unrecognized verdict"),
    ("not ready", "unrecognized verdict"), ("approved", "unrecognized verdict")])
def test_no_verdict_guessed_from_body(bus, verdict, issue):
    task(bus, stage="read")
    meta = {"request_id": "tk-original", "status": "done"}
    if verdict is not None:
        meta["verdict"] = verdict
    reply = bus.send(sender="worker", recipient="lead", kind="task-response", body="GO", meta=meta)
    assert reply.meta["verdict_issue"] == issue
    if verdict is None:
        assert "verdict" not in reply.meta


def test_draft_and_cli_missing_verdict_parity(bus, tmp_path):
    opener = task(bus, stage="read")
    draft = tmp_path / "reply.md"
    draft.write_text("GO", encoding="utf-8")
    result = reply_transport.deliver_draft_reply(bus, agent="worker", record=opener.to_dict(), draft_path=draft)
    assert result is not None
    assert command(bus, "reply", "--from", "worker", "--to-id", opener.id, "--kind", "task-response",
                   "--meta", "status=done", "-m", "GO") == 0
    actual = bus.messages_for("lead")[-1]
    keys = ("work_item", "stage", "status", "verdict_issue")
    assert {k: result.meta[k] for k in keys} == {k: actual.meta[k] for k in keys}
    assert result.meta["verdict_issue"] == "verdict missing"
    assert "verdict" not in result.meta and "verdict" not in actual.meta


@pytest.mark.parametrize("field,value", [("work_item", "other"), ("work_cycle", "2"), ("stage", "read"),
                                       ("work_head", "b" * 40)])
def test_reply_cannot_contradict_opener(bus, field, value):
    task(bus, stage="read", work_head="a" * 40)
    if field == "stage":
        value = "build"
    with pytest.raises(ValueError):
        bus.send(sender="worker", recipient="lead", kind="task-response", body="GO",
                 meta={"request_id": "tk-original", field: value})


@pytest.mark.parametrize("status,verdict,valid", [("approved", "GO", True), ("rejected", "FIX", True),
    ("rejected", "HOLD", True), ("needs-info", "HOLD", True), ("approved", "FIX", False),
    ("needs-info", "GO", False)])
def test_native_review_status_consistency(bus, status, verdict, valid):
    bus.send(sender="lead", recipient="reviewer", kind="review-request", body="review",
             meta={"request_id": "rq-original", "work_item": "widget", "stage": "read"})
    def reply():
        return bus.send(sender="reviewer", recipient="lead", kind="review-result", body="result",
                        meta={"request_id": "rq-original", "status": status, "verdict": verdict})
    if valid:
        assert reply().meta["verdict"] == verdict
    else:
        with pytest.raises(ValueError):
            reply()


@pytest.mark.parametrize("stage", ["build", "read"])
def test_declined_replacement_preserves_history(bus, stage):
    task(bus, stage=stage)
    declined = bus.send(sender="worker", recipient="lead", kind="task-response", body="cannot",
                        meta={"request_id": "tk-original", "status": "declined"})
    assert command(bus, "task", "--from", "lead", "--to", "reviewer", "--force", "-m", "replace",
                   "--work-item", "widget", "--stage", stage, "--supersedes", "tk-original") == 0
    replacement = bus.messages_for("reviewer")[-1]
    assert replacement.meta["supersedes"] == "tk-original"
    assert declined in bus.valid_messages()
    assert declined.meta["status"] == "declined" and "verdict" not in declined.meta


@pytest.mark.parametrize("fault", ["item", "cycle", "missing", "self", "branch", "authority", "cycle-link"])
def test_invalid_supersession_refused(bus, fault):
    task(bus)
    meta = {"request_id": "tk-next", "supersedes": "tk-original", "work_item": "widget", "stage": "build"}
    sender = "lead"
    if fault == "item":
        meta["work_item"] = "other"
    elif fault == "cycle":
        meta["work_cycle"] = "2"
    elif fault == "missing":
        meta["supersedes"] = "another-root-request"
    elif fault == "self":
        meta["supersedes"] = "tk-next"
    elif fault == "authority":
        sender = "reviewer"
    else:
        bus.send(sender=sender, recipient="worker", kind="task", body="replace", meta=meta)
        meta = dict(meta, request_id="tk-third")
        if fault == "cycle-link":
            meta.update(request_id="tk-original", supersedes="tk-next")
    with pytest.raises(ValueError):
        bus.send(sender=sender, recipient="worker", kind="task", body="replace", meta=meta)


def test_lead_skill_twins_work_contract():
    bodies = [(SKILLS_ROOT / name).read_text(encoding="utf-8") for name in
              ("claude/agenttalk.lead.md", "codex/agenttalk-lead/SKILL.md")]
    sections = [body.split("## Work-item protocol", 1)[1].split("\n## ", 1)[0] for body in bodies]
    # The policy is shared; one shell uses the pinned interpreter invocation.
    sections = [section.replace('"$AGENTTALK_PY" -I -m agenttalk', 'agenttalk')
                for section in sections]
    assert sections[0] == sections[1]
    for text in ("supersedes", "verdict missing", "READY/NOT READY", "different-seat", "no_gates_reason",
                 "assignee_model_vendors", "requester-only", "B6a isolation", "later B6b", "provenance is Unknown"):
        assert text in sections[0]


@pytest.mark.parametrize("stage", ["build", "read"])
def test_missing_status_is_not_invented(bus, stage):
    task(bus, stage=stage)
    reply = bus.send(sender="worker", recipient="lead", kind="task-response", body="done",
                     meta={"request_id": "tk-original", "verdict": "GO" if stage == "read" else "done"})
    assert "status" not in reply.meta


def test_builder_can_report_output_head(bus):
    task(bus, work_head="a" * 40)
    reply = bus.send(sender="worker", recipient="lead", kind="task-response", body="built",
                     meta={"request_id": "tk-original", "work_head": "B" * 64, "verdict": "done"})
    assert reply.meta["work_head"] == "b" * 64
    assert "work_cycle" not in reply.meta  # Legacy cycle remains visibly absent.


@pytest.mark.parametrize("fault", ["participant", "kind", "anchor", "missing-anchor", "ambiguous"])
def test_reply_requires_unique_correlated_opener(bus, fault):
    task(bus)
    meta = {"request_id": "tk-original"}
    if fault == "anchor":
        other = task(bus, request_id="tk-other")
        meta["in_reply_to"] = other.id
    if fault == "missing-anchor":
        meta["in_reply_to"] = "unavailable-message"
    if fault == "ambiguous":  # only an old store can hold this: such a send is refused now (#1102)
        second = task(bus, work_item="other", request_id="tk-second")
        path = bus.messages_dir / f"{second.id}.json"
        path.write_text(path.read_text(encoding="utf-8").replace("tk-second", "tk-original"), encoding="utf-8")
    with pytest.raises(ValueError, match="ambiguous openers" if fault == "ambiguous" else None):
        bus.send(sender="reviewer" if fault == "participant" else "worker", recipient="lead",
                 kind="review-result" if fault == "kind" else "task-response", body="GO", meta=meta)


def test_native_review_replacement_by_current_lead(bus):
    bus.send(sender="worker", recipient="reviewer", kind="review-request", body="read",
             meta={"request_id": "rq-old", "work_item": "widget", "stage": "read", "work_cycle": 2})
    new = bus.send(sender="lead", recipient="reviewer", kind="review-request", body="read again",
                   meta={"request_id": "rq-new", "work_item": "widget", "stage": "delta",
                         "work_cycle": "02", "supersedes": "rq-old"})
    assert new.meta["work_cycle"] == "2"
    assert len(bus.valid_messages()) == 2  # Outstanding old review is not cancelled.


def test_competing_replacement_rechecked_at_publication(bus, monkeypatch):
    from agenttalk import work_tags
    task(bus)
    normalize = work_tags.normalize
    def race(store, sender, recipient, kind, meta, **_):
        result = normalize(store, sender, recipient, kind, meta)
        if meta.get("request_id") == "tk-loser":
            task(bus, request_id="tk-winner", supersedes="tk-original")
        return result
    monkeypatch.setattr(work_tags, "normalize", race)
    with pytest.raises(ValueError, match="branching replacement"):
        task(bus, request_id="tk-loser", supersedes="tk-original")
    assert {m.meta["request_id"] for m in bus.valid_messages()} == {"tk-original", "tk-winner"}


def test_rescind_supersedes_keeps_existing_generation_namespace(bus):
    scoped_generation = {"inbound_id": "generation"}
    message = bus.send(sender="lead", recipient="worker", kind="rescind", body="cancel",
                       meta={"request_id": "old-question", "supersedes": scoped_generation})
    assert message.meta["supersedes"] == scoped_generation


def test_replacement_inherits_dispatch_policy(bus):
    task(bus, work_repo="repo", work_branch="feature", work_target="master",
         required_gates="[]", no_gates_reason="external CI")
    replacement = task(bus, request_id="tk-next", supersedes="tk-original")
    for key in ("work_repo", "work_branch", "work_target", "required_gates", "no_gates_reason"):
        assert replacement.meta[key] == bus.valid_messages()[0].meta[key]
    with pytest.raises(ValueError, match="dispatch policy"):
        task(bus, request_id="tk-third", supersedes="tk-next", work_repo="other")


def test_declined_replacement_can_itself_be_replaced(bus):
    task(bus)
    task(bus, request_id="tk-next", supersedes="tk-original")
    declined = bus.send(sender="worker", recipient="lead", kind="task-response", body="done? no",
                        meta={"request_id": "tk-next", "status": "declined"})
    task(bus, request_id="tk-final", supersedes="tk-next")
    assert declined.meta["status"] == "declined" and declined.meta["verdict_issue"] == "verdict missing"
    assert len(bus.valid_messages()) == 4


def external():
    return {"external_deliverable": "true", "stage": "read", "work_head": "a" * 40,
            "work_repo": "repo", "work_branch": "feature", "work_target": "master",
            "required_gates": "[]", "no_gates_reason": "external CI"}


@pytest.mark.parametrize("field,bad", [("external_deliverable", "yes"), ("external_deliverable", 1),
    ("work_head", None), ("work_repo", None), ("work_branch", None), ("work_target", None),
    ("required_gates", None), ("required_gates", "{}"), ("required_gates", '["bad/key"]'),
    ("no_gates_reason", None), ("stage", "build"), ("external_deliverable", "TRUE"),
    ("work_repo", ""), ("required_gates", '["unit"]'), ("no_gates_reason", "x" * 1025)])
def test_external_declaration_refuses_incomplete_or_invalid(bus, field, bad):
    meta = external()
    meta[field] = bad
    if bad is None:
        del meta[field]
    with pytest.raises(ValueError):
        task(bus, **meta)
    assert not bus.valid_messages()


@pytest.mark.parametrize("raw,expected", [(True, True), ("true", True), (False, False), ("false", False)])
def test_external_normalization_and_inheritance(bus, tmp_path, raw, expected):
    opener = task(bus, **dict(external(), external_deliverable=raw))
    replacement = task(bus, request_id="tk-next", supersedes="tk-original", stage="delta", work_head="a" * 40)
    assert opener.meta["external_deliverable"] is expected
    assert replacement.meta["external_deliverable"] is expected
    draft = tmp_path / "reply.md"
    draft.write_text("GO", encoding="utf-8")
    reply = reply_transport.deliver_draft_reply(bus, agent="worker", record=opener.to_dict(), draft_path=draft)
    assert reply.meta["external_deliverable"] is expected
    with pytest.raises(ValueError):
        bus.send(sender="worker", recipient="lead", kind="task-response", body="GO",
                 meta={"request_id": "tk-original", "external_deliverable": not expected})
    with pytest.raises(ValueError):
        task(bus, request_id="tk-third", supersedes="tk-next", **dict(external(), external_deliverable=not expected))


def test_external_requires_lead_and_allows_explicit_checks(bus):
    meta = dict(external(), request_id="rq-ext", work_item="widget", required_gates='["unit"]')
    del meta["no_gates_reason"]
    with pytest.raises(ValueError):
        bus.send(sender="worker", recipient="reviewer", kind="review-request", body="review", meta=meta)
    assert bus.send(sender="lead", recipient="reviewer", kind="review-request", body="review", meta=meta)


@pytest.mark.parametrize("raw,expected", [("true", True), ("false", False)])
def test_external_cli_metadata(bus, raw, expected):
    flags = [arg for k, v in dict(external(), external_deliverable=raw).items() for arg in ("--meta", k + "=" + v)]
    assert command(bus, "task", "--from", "lead", "--to", "worker", "--force", "-m", "review", *flags) == (
        2 if expected else 0)
    assert command(bus, "task", "--from", "lead", "--to", "worker", "--force", "-m", "review",
                   "--work-item", "widget", *flags) == 0
    assert bus.messages_for("worker")[-1].meta["external_deliverable"] is expected


# --- #1027 part 2: a check-key refusal says what is wrong, and never shows a value that may be a path or a secret ---
RULE = "use lowercase letters, digits and hyphens, 1 to 24 characters"
UPPER = f"has an uppercase letter: {RULE}"
LONG = f"is longer than 24 characters: {RULE}"
ARRAY = "external deliverable check keys must be an array"
COUNT = "external deliverable check keys must contain at most 64 entries"
BAD_JSON = 'check keys are not valid JSON; write them like ["unit", "lint"]'
TOO_LONG = "check keys are longer than 4096 characters"
EMPTY = "empty checks require a nonblank no_gates_reason of at most 1024 characters"
NONEMPTY = "nonempty checks forbid no_gates_reason"
SECRET, PATH = "synthetic-secret-1027", "synthetic-path-1027"
TOKENS = ("ghp_" + "A" * 36, "AKIA" + "IOSFODNN7EXAMPLE")  # synthetic and documentation examples
KEYS = [f"key-{n}" for n in range(65)]


def _at(position, what=f"contains another character: {RULE}"):
    return f"check key at position {position} {what}"


def _gates(*keys):
    return json.dumps(["unit", "lint", *keys])  # the bad entry comes third: positions count from one


def _declaration(**changes):
    meta = dict(external(), **changes)
    return {k: v for k, v in meta.items() if v is not None}


CHECK_KEY_REFUSALS = [
    ("missing", {"required_gates": None}, ARRAY),
    ("json-object", {"required_gates": "{}"}, ARRAY),
    ("json-string", {"required_gates": '"unit"'}, ARRAY),
    ("malformed-json", {"required_gates": '["unit", "lint"'}, BAD_JSON),
    ("single-quotes", {"required_gates": "['unit']"}, BAD_JSON),
    ("unquoted-list", {"required_gates": "[unit, lint]"}, BAD_JSON),
    ("comma-text", {"required_gates": "unit,lint"}, BAD_JSON),
    ("over-4096-characters", {"required_gates": '["unit"' + " " * 4096 + "]"}, TOO_LONG),
    ("65-entries", {"required_gates": json.dumps(KEYS), "no_gates_reason": None}, COUNT),
    ("65-entries-one-bad", {"required_gates": json.dumps(["Bad", *KEYS[1:]]), "no_gates_reason": None}, COUNT),
    ("number", {"required_gates": _gates(7), "no_gates_reason": None}, _at(3, "must be a string")),
    ("null", {"required_gates": "[null]", "no_gates_reason": None}, _at(1, "must be a string")),
    ("nested-object", {"required_gates": _gates({"token": SECRET}), "no_gates_reason": None},
     _at(3, "must be a string")),
    ("uppercase", {"required_gates": json.dumps(["apply-D5"]), "no_gates_reason": None}, _at(1, UPPER)),
    ("uppercase-third", {"required_gates": _gates("apply-D5"), "no_gates_reason": None}, _at(3, UPPER)),
    ("first-bad-wins", {"required_gates": json.dumps(["Bad", 7]), "no_gates_reason": None}, _at(1, UPPER)),
    ("underscore-and-dot", {"required_gates": _gates("apply_d5.x"), "no_gates_reason": None}, _at(3)),
    ("25-characters", {"required_gates": _gates("a" * 25), "no_gates_reason": None}, _at(3, LONG)),
    ("40-characters", {"required_gates": _gates("A" * 40), "no_gates_reason": None}, _at(3, LONG)),
    ("github-token-shape", {"required_gates": _gates(TOKENS[0]), "no_gates_reason": None}, _at(3, LONG)),
    ("aws-example-id", {"required_gates": _gates(TOKENS[1]), "no_gates_reason": None}, _at(3, UPPER)),
    ("41-characters", {"required_gates": _gates(SECRET + "x" * 22), "no_gates_reason": None}, _at(3, LONG)),
    ("windows-path", {"required_gates": _gates(f"C:\\{PATH}\\{SECRET}"), "no_gates_reason": None}, _at(3, LONG)),
    ("posix-path", {"required_gates": _gates(f"/home/{PATH}/{SECRET}"), "no_gates_reason": None}, _at(3, LONG)),
    ("short-posix-path", {"required_gates": _gates("/etc/passwd"), "no_gates_reason": None}, _at(3)),
    ("short-drive-path", {"required_gates": _gates(r"C:\x"), "no_gates_reason": None}, _at(3, UPPER)),
    ("short-relative-path", {"required_gates": _gates(r"..\x"), "no_gates_reason": None}, _at(3)),
    ("short-network-path", {"required_gates": _gates(r"\h\s"), "no_gates_reason": None}, _at(3)),
    ("space", {"required_gates": _gates(f"Bearer {SECRET}"), "no_gates_reason": None}, _at(3, LONG)),
    ("other-character", {"required_gates": _gates(f"token={SECRET}"), "no_gates_reason": None}, _at(3, LONG)),
    ("control-character", {"required_gates": _gates(f"{SECRET}\x07"), "no_gates_reason": None}, _at(3)),
    ("trailing-newline", {"required_gates": _gates(f"{SECRET}\n"), "no_gates_reason": None}, _at(3)),
    ("empty-string", {"required_gates": _gates(""), "no_gates_reason": None}, _at(3, f"is empty: {RULE}")),
    ("empty-without-reason", {"no_gates_reason": None}, EMPTY),
    ("empty-blank-reason", {"no_gates_reason": "   "}, EMPTY),
    ("empty-oversized-reason", {"no_gates_reason": "x" * 1025}, EMPTY),
    ("nonempty-with-reason", {"required_gates": '["unit"]'}, NONEMPTY),
]


@pytest.mark.parametrize(("changes", "expected"), [c[1:] for c in CHECK_KEY_REFUSALS],
                         ids=[c[0] for c in CHECK_KEY_REFUSALS])
def test_a_check_key_refusal_names_its_cause_and_never_a_path_or_secret(bus, changes, expected):
    with pytest.raises(ValueError) as refused:
        task(bus, **_declaration(**changes))
    assert str(refused.value) == expected
    assert all(token not in str(refused.value) for token in (*TOKENS, SECRET, PATH))
    assert not bus.valid_messages()


@pytest.mark.parametrize("changes", [
    {},  # an empty list with a reason
    {"no_gates_reason": "x" * 1024},
    {"required_gates": '["a"]', "no_gates_reason": None},
    {"required_gates": json.dumps(["a" * 24]), "no_gates_reason": None},
    {"required_gates": json.dumps(KEYS[:64]), "no_gates_reason": None},
    {"required_gates": '["unit", "lint"]', "no_gates_reason": None},
    {"required_gates": '["unit", "unit"]', "no_gates_reason": None},  # duplicates stay accepted
], ids=["empty-with-reason", "1024-character-reason", "1-character", "24-characters", "64-entries", "json-array",
        "duplicates"])
def test_a_valid_check_key_declaration_is_still_published(bus, changes):
    assert task(bus, **_declaration(**changes))
    assert len(bus.valid_messages()) == 1


@pytest.mark.parametrize(("gates", "expected"), [('["apply-D5"]', _at(1, UPPER)),
                                                 (f'["unit", "Bearer {SECRET}"]', _at(2, LONG)),
                                                 (json.dumps([TOKENS[0]]), _at(1, LONG)),
                                                 (json.dumps([TOKENS[1]]), _at(1, UPPER))],
                         ids=["uppercase", "by-position", "github-token-shape", "aws-example-id"])
def test_a_cli_dispatch_with_a_bad_check_key_is_refused_with_its_cause_and_publishes_nothing(bus, capsys, gates,
                                                                                               expected):
    meta = _declaration(required_gates=gates, no_gates_reason=None)
    flags = [arg for k, v in meta.items() for arg in ("--meta", f"{k}={v}")]
    assert command(bus, "task", "--from", "lead", "--to", "worker", "--force", "-m", "review",
                   "--work-item", "widget", *flags) == 2
    assert not bus.valid_messages()
    out, err = capsys.readouterr()
    assert out == "" and "tk-" not in err
    assert expected in err, err
    assert all(token not in out + err for token in (*TOKENS, SECRET))


@pytest.mark.parametrize("key", ["assignee_model_vendors", "assignee_model_vendor"])
def test_vendor_metadata_reserved_on_cli_and_draft_publication(bus, tmp_path, monkeypatch, key):
    assert command(bus, "task", "--from", "lead", "--to", "worker", "--force", "-m", "work",
                   "--meta", key + "=openai") == 2
    opener = task(bus)
    original = reply_transport.echo_reply_correlation
    def injected(meta, **kwargs):
        original(meta, **kwargs)
        meta[key] = {"worker": "openai"} if key.endswith("vendors") else "openai"
    monkeypatch.setattr(reply_transport, "echo_reply_correlation", injected)
    draft = tmp_path / "reply.md"
    draft.write_text("done", encoding="utf-8")
    assert reply_transport.deliver_draft_reply(bus, agent="worker", record=opener.to_dict(), draft_path=draft) is None
    assert not bus.messages_for("lead")


# --- #299: a review reply may name the commit it read when the task pinned none --------------------------------


@pytest.mark.parametrize("stage", ["read", "delta", "sweep"])
def test_review_reply_may_name_the_commit_it_read_when_the_task_named_none(bus, stage):
    task(bus, stage=stage)                                   # no work_head on the task
    reply = bus.send(sender="worker", recipient="lead", kind="task-response", body="GO",
                     meta={"request_id": "tk-original", "work_head": "a" * 40, "status": "done", "verdict": "GO"})
    assert reply.meta["work_head"] == "a" * 40, "the commit the reviewer read is recorded"
    assert reply.meta["verdict"] == "GO" and "verdict_issue" not in reply.meta


def test_cli_review_reply_naming_the_commit_over_an_unpinned_task_publishes_the_typed_verdict(bus):
    task(bus, stage="read")
    assert command(bus, "reply", "--from", "worker", "--to-request", "tk-original", "--kind", "task-response",
                   "--meta", "status=done", "--meta", "verdict=GO", "--meta", "work_head=" + "c" * 40,
                   "-m", "GO") == 0
    sent = bus.messages_for("lead")[-1]
    assert sent.meta["work_head"] == "c" * 40 and sent.meta["verdict"] == "GO"


def test_reply_without_a_commit_over_an_unpinned_task_is_unchanged(bus):
    task(bus, stage="read")
    reply = bus.send(sender="worker", recipient="lead", kind="task-response", body="GO",
                     meta={"request_id": "tk-original", "status": "done", "verdict": "GO"})
    assert "work_head" not in reply.meta


def test_reply_naming_a_different_commit_than_the_pinned_one_is_refused_and_says_what_to_do(bus):
    task(bus, stage="read", work_head="a" * 40)
    with pytest.raises(ValueError) as refused:
        bus.send(sender="worker", recipient="lead", kind="task-response", body="GO",
                 meta={"request_id": "tk-original", "work_head": "b" * 40, "status": "done", "verdict": "GO"})
    text = str(refused.value)
    assert "reply work_head contradicts opener" in text
    pinned = "a" * 40
    assert f"the task names commit {pinned}. If that is the commit you read, " in text
    assert f"answer with --meta work_head={pinned}." in text
    # #369: leaving the commit out records an approval for a commit nobody read, so it must not be advised.
    assert f"do not leave work_head out, because the answer would count for {pinned}" in text
    assert "ask the lead to send the task again for the commit you read" in text
    assert "or leave work_head out" not in text


def test_an_unpinned_task_does_not_loosen_the_other_tags(bus):
    task(bus, stage="read")
    with pytest.raises(ValueError, match="reply work_item contradicts opener"):
        bus.send(sender="worker", recipient="lead", kind="task-response", body="GO",
                 meta={"request_id": "tk-original", "work_item": "other", "work_head": "a" * 40})
