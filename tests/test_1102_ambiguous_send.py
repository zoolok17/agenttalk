"""#1102: a task or review request that would make its request ambiguous for the reply check is refused when sent.

The reply check (``work_tags._opener``) reads every live task and review request with one request id as one dispatch:
same sender, kind and metadata (not subject or text), each recipient once. A second send that breaks this left every
member unable to answer, and neither a rescind nor a replacement freed them. Such a send is now refused under the
publication lock (exit 2, nothing published) when the new copy or a live one is work-tagged. Two untagged copies keep
working as before.
"""

from __future__ import annotations

import itertools
import json
from types import SimpleNamespace

import pytest

from agenttalk import store as store_mod
from agenttalk import work_tags
from agenttalk.store import Store
from test_1069_tagged_reask import ITEM, RID, _answer, _cli, _item, _ok, _seed_reask, _tags, _task, _team, _thread
from test_dead_letter import _DL_KINDS, _DL_SIGNED, _dead_payload, _dispatch_copies, _requeue, _requeue_store

REFUSED = (
    f"request {RID} would have ambiguous work openers; nothing was published; send new work with a fresh request id"
)
TAG = {"work_item": ITEM, "stage": "read"}


def _bus(tmp_path, monkeypatch=None, signed=False) -> Store:
    if signed:
        monkeypatch.setenv("AGENTTALK_HMAC_KEY_FILE", str(tmp_path / "scratch.key"))
    store = _team(tmp_path / "store" if signed else tmp_path)
    if signed:
        from agenttalk import cli

        assert cli.main(["--root", str(store.root), "hmac-init"]) == 0
    return store


def _send(store, recipient="alpha", kind="task", sender="lead", body="work", rid=RID, **meta):
    return store.send(sender=sender, recipient=recipient, kind=kind, body=body, meta={"request_id": rid, **meta})


def _ids(store):
    return [m.id for m in store.valid_messages()]


def _openers(store, rid=RID):
    return [m for m in store.valid_messages() if m.kind in work_tags.OPENERS and m.meta.get("request_id") == rid]


def _review(to="alpha", sender="lead", tags=("--meta", f"work_item={ITEM}", "--meta", "stage=read"), rid=RID):
    return ["send", "--from", sender, "--to", to, "--kind", "review-request", "--meta", f"request_id={rid}", *tags,
            "-m", "read it"]  # fmt: skip


def _job(to="alpha", tags=None, rid=RID):
    tags = _tags() if tags is None else tags
    return ["task", "--from", "lead", "--to", to, "--meta", f"request_id={rid}", *tags, "-m", "work"]


def _fan(kind="task", tags=("--meta", f"work_item={ITEM}", "--meta", "stage=read"), rid=RID):
    return ["broadcast", "--from", "lead", "--all", "--kind", kind, "--meta", f"request_id={rid}", *tags, "-m", "work"]


def _reply(member, kind="task-response", status="accepted", verdict=None):
    given = ["--meta", f"verdict={verdict}"] if verdict else []
    return ["reply", "--from", member, "--to-request", RID, "--kind", kind, "--meta", f"status={status}", *given,
            "-m", status]  # fmt: skip


RESCIND = ["rescind", "--from", "lead", "--to-request", RID, "-m", "stop"]
REVIEWED = _reply("alpha", "review-result", "rejected", "FIX")
DONE = _reply("alpha", status="done", verdict="done")
READ = _reply("alpha", status="done", verdict="GO")
OTHER_READ = _reply("beta", status="done", verdict="GO")
# case: the steps before, the send to refuse, and the waiting member's answer that must still be accepted
CONFLICTS = {
    "task-task-same-member": ([_job()], _job(), DONE),
    "task-accepted-task": ([_job(), _reply("alpha")], _job(), DONE),
    "task-task-other-member": ([_job()], _job("beta"), DONE),
    "task-task-other-details": ([_job()], _job(tags=_tags(work_round="2")), DONE),
    "task-rescind-task": ([_job(), RESCIND], _job(), None),
    "tagged-untagged": ([_job()], _job(tags=[]), DONE),
    "untagged-tagged": ([_job(tags=[])], _job(), _reply("alpha", status="done")),
    "task-review": ([_job()], _review(), DONE),
    "review-task": ([_review()], _job(), REVIEWED),
    "review-review": ([_review()], _review(), REVIEWED),
    "review-review-other-member": ([_review()], _review("beta"), REVIEWED),
    "review-review-other-sender": ([_review()], _review(sender="beta"), REVIEWED),
    "untagged-review-tagged-review": ([_review(tags=())], _review(), _reply("alpha", "review-result", "rejected")),
    "broadcast-task": ([_fan()], _job(tags=_tags("read")), OTHER_READ),
    "task-broadcast": ([_job(tags=_tags("read"))], _fan(), READ),
}


@pytest.mark.parametrize("signed", [False, True], ids=["unsigned", "signed"])
@pytest.mark.parametrize("case", CONFLICTS)
def test_a_send_that_would_strand_the_members_is_refused(tmp_path, monkeypatch, capsys, case, signed):
    before, conflict, answer = CONFLICTS[case]
    store = _bus(tmp_path, monkeypatch, signed)
    for step in before:
        _ok(_cli(capsys, store.root, *step))
    history = _ids(store)
    rc, out, err = _cli(capsys, store.root, *conflict)
    assert (rc, _ids(store)) == (2, history), err
    assert REFUSED in err and "Traceback" not in err and not out
    assert "rescind" not in err and "supersede" not in err
    if answer is None:
        rc, _, err = _cli(capsys, store.root, *DONE)
        assert rc == 3 and "was rescinded" in err
    else:
        _ok(_cli(capsys, store.root, *answer))
    fresh = [arg.replace(RID, "tk-1102-fresh") for arg in conflict]
    _ok(_cli(capsys, store.root, *fresh))


@pytest.mark.parametrize("vendors", [("anthropic", "openai"), ("openai", "openai")], ids=["different", "same"])
def test_separate_sends_to_two_seats_are_refused_for_their_vendor_stamp(tmp_path, capsys, vendors):
    """Each send stamps the vendor of its own recipient, so two separate sends never match, whatever the sender typed.
    A broadcast stamps one map for the whole audience on every copy."""
    store = _team(tmp_path)
    for seat, vendor in zip(("alpha", "beta"), vendors, strict=True):
        store.set_model_vendor(seat, vendor)
    first = _send(store, **TAG)
    with pytest.raises(ValueError) as refused:
        _send(store, "beta", **TAG)
    assert str(refused.value) == REFUSED
    assert first.meta["assignee_model_vendors"] == {"alpha": vendors[0]}
    _ok(_cli(capsys, store.root, *_fan(rid="tk-fan")))
    fan = _openers(store, "tk-fan")
    assert [m.meta["assignee_model_vendors"] for m in fan] == [dict(zip(("alpha", "beta"), vendors, strict=True))] * 2
    assert len(work_tags._opener(store.valid_messages(), "tk-fan")) == 2


@pytest.mark.parametrize("to", ["alpha", "beta"])
def test_an_already_ambiguous_old_request_gets_no_further_copy(tmp_path, capsys, to):
    store = _team(tmp_path)
    _seed_reask(store, _send(store, **TAG))
    before = _ids(store)
    rc, _, err = _task(capsys, store, RID, to=to)
    assert rc == 2 and REFUSED in err and _ids(store) == before


def test_a_replacement_of_an_ambiguous_request_keeps_its_refusal(tmp_path, capsys):
    store = _team(tmp_path)
    _seed_reask(store, _send(store, **TAG))
    before = _ids(store)
    rc, _, err = _task(capsys, store, "tk-new", tags=[*_tags(), "--meta", f"supersedes={RID}"])
    assert rc == 2 and "work reference has ambiguous openers" in err and _ids(store) == before


def test_the_refusal_prints_a_strange_request_id_safely(tmp_path):
    store, rid = _team(tmp_path), "tk-\x1b[31m\nred"
    _send(store, rid=rid, **TAG)
    with pytest.raises(ValueError, match="would have ambiguous work openers") as refused:
        _send(store, rid=rid, **TAG)
    assert "\x1b" not in str(refused.value) and "\n" not in str(refused.value)


# ------------------------------------------------------------------------------------------------ one rule, two sides
def _generated_histories():
    """Up to three openers of one request: every mix of recipient, kind, sender, tag, round and copy-only fields."""
    base = {"request_id": RID, "assignee_model_vendors": {"alpha": "other", "beta": "other"}}
    forms = [
        SimpleNamespace(id="x", sender=sender, recipient=to, kind=kind, meta={**base, **tag, **extra})
        for to, (sender, kind, extra), tag in itertools.product(
            ("alpha", "beta"),
            (("lead", "task", {}), ("lead", "review-request", {}), ("beta", "task", {}),
             ("lead", "task", {"work_round": "2"}), ("lead", "task", {"requeued_from": "old"})),
            ({}, {"work_item": ITEM}),
        )
    ]  # fmt: skip
    unrelated = [
        SimpleNamespace(id="x", sender="lead", recipient="alpha", kind=kind, meta={"request_id": rid, **TAG})
        for kind, rid in (("task", "tk-other"), ("note", RID))
    ]
    for size in (1, 2, 3):
        for openers in itertools.product(forms, repeat=size):
            yield [*unrelated, *openers[:-1]], openers[-1]


def test_the_send_check_and_the_reply_check_agree():
    seen = {"allowed": 0, "refused": 0, "untagged": 0}
    for history, candidate in _generated_histories():
        everything = [*history, candidate]
        try:
            work_tags._opener(everything, RID)
            answerable = True
        except ValueError as exc:
            assert "ambiguous" in str(exc)
            answerable = False
        tagged = any("work_item" in m.meta for m in everything[2:])
        try:
            work_tags.refuse_ambiguous(history, [candidate])
            allowed = True
        except work_tags.AmbiguousOpenersRefused:
            allowed = False
        assert allowed == (answerable or not tagged), everything
        seen["untagged" if not tagged else "allowed" if allowed else "refused"] += 1
    assert min(seen.values()) > 20, seen


def test_real_sends_agree_with_the_reply_check(tmp_path):
    """The same agreement through Store.send: a published tagged copy leaves one opener set, a refused one would not."""
    steps = [("alpha", "task", TAG), ("beta", "task", TAG), ("alpha", "task", {}), ("alpha", "review-request", TAG),
             ("alpha", "review-request", {})]  # fmt: skip
    for number, pair in enumerate(itertools.product(steps, repeat=2)):
        store = _team(tmp_path / str(number))
        (first, (to, kind, meta)) = pair
        _send(store, first[0], first[1], **first[2])
        try:
            _send(store, to, kind, **meta)
        except ValueError as exc:
            assert str(exc) == REFUSED and (first[2] or meta), pair
            assert len(work_tags._opener(store.valid_messages(), RID)) == 1
        else:
            assert not first[2] and not meta, pair


# ------------------------------------------------------------------------------------ refusals that keep their place
def _intercept_pending(monkeypatch, store, action):
    """Run ``action(path)`` once, after the next message is prepared and before it takes the publication lock."""
    write, fired = store_mod._write_text_exclusive, []

    def prepared(path, payload):
        identity = write(path, payload)
        if not fired and path.parent == store.messages_dir and path.suffix == ".pending":
            fired.append(path)
            action(path)
        return identity

    monkeypatch.setattr(store_mod, "_write_text_exclusive", prepared)


@_DL_KINDS
@pytest.mark.parametrize("case", ["live-copy", "lost-preparation", "duplicate-id", "damaged-order"])
def test_existing_refusals_come_first(tmp_path, monkeypatch, kind, case):
    store = _team(tmp_path)
    first = _send(store, kind=kind, **TAG)
    kwargs, expected = {}, "already has a live copy"
    if case == "live-copy":
        kwargs["_refuse_live_request"] = True
    elif case == "lost-preparation":
        _intercept_pending(monkeypatch, store, lambda path: path.unlink())
        expected = "prepared message is missing"
    elif case == "duplicate-id":
        monkeypatch.setattr(store_mod, "_new_id", lambda: first.id)
        expected = "message id already has a durable publication order"
    else:
        store._message_publication_order_path.write_text("{}", encoding="utf-8")
        expected = "message publication order sidecar is invalid"
    with pytest.raises(ValueError, match=expected):
        store.send(sender="lead", recipient="alpha", kind=kind, body="again", meta={"request_id": RID, **TAG}, **kwargs)
    assert _ids(store) == [first.id]


@_DL_KINDS
@pytest.mark.parametrize("file", ["order", "order-anchor"])
@pytest.mark.parametrize("way", ["broadcast", "direct"])
def test_a_failed_publication_order_write_still_fails_as_itself(tmp_path, monkeypatch, capsys, kind, file, way):
    """Before #1102 such a send reached this write and failed there (a broadcast: exit 5); no copy was published."""
    store = _team(tmp_path)
    live = _send(store, "beta", kind, **TAG)
    broken = {
        "order": store._message_publication_order_path,
        "order-anchor": store._message_publication_order_anchor_path,
    }
    write = store_mod._atomic_write_text

    def failing(path, *args, **kwargs):
        if path == broken[file]:
            raise OSError("no space left (injected)")
        return write(path, *args, **kwargs)

    monkeypatch.setattr(store_mod, "_atomic_write_text", failing)
    if way == "direct":
        with pytest.raises(OSError, match="no space left"):
            _send(store, "alpha", kind, **TAG)
    else:
        rc, out, err = _cli(capsys, store.root, *_fan(kind))
        assert rc == 5 and "fan-out failed before ANY copy was written (no space left (injected))" in err
        assert "delivered=[]" in out and "ambiguous" not in err
    assert _ids(store) == [live.id]


@_DL_KINDS
def test_a_refused_send_adds_nothing_to_the_publication_order(tmp_path, kind):
    store = _team(tmp_path)
    live = _send(store, kind=kind, **TAG)
    files = (store._message_publication_order_path, store._message_publication_order_anchor_path)
    before = [path.read_bytes() for path in files]
    with pytest.raises(work_tags.AmbiguousOpenersRefused):
        _send(store, kind=kind, **TAG)
    assert [path.read_bytes() for path in files] == before
    for path in files:  # an old store has no order yet
        path.unlink()
    with pytest.raises(work_tags.AmbiguousOpenersRefused):
        _send(store, kind=kind, **TAG)
    assert list(store._read_message_publication_order()["messages"]) == [live.id]
    later = _send(store, kind=kind, rid="tk-later", **TAG)
    assert [m.id for m in store.publication_ordered_messages()] == [live.id, later.id]


def test_the_finished_task_refusal_comes_first(tmp_path, capsys):
    store = _team(tmp_path)
    _ok(_task(capsys, store, RID))
    _ok(_answer(capsys, store, "alpha", RID, "done"))
    rc, _, err = _task(capsys, store, RID)
    assert rc == 2 and "was completed" in err and "ambiguous" not in err


@_DL_KINDS
def test_the_cancelled_broadcast_refusal_comes_first(tmp_path, capsys, kind):
    store = _team(tmp_path)
    _ok(_cli(capsys, store.root, *_fan(kind)))
    _ok(_cli(capsys, store.root, *RESCIND))
    before = _ids(store)
    rc, _, err = _cli(capsys, store.root, *_fan(kind))
    assert rc == 3 and "this batch was cancelled" in err and _ids(store) == before


@_DL_KINDS
def test_the_repeat_requeue_refusal_comes_first(tmp_path, monkeypatch, capsys, kind):
    """#706: a second requeue is refused as a repeat, even if a live copy would now also make it ambiguous."""
    store = _requeue_store(tmp_path, monkeypatch, False)
    original = _send(store, "beta", kind, **TAG)
    _dead_payload(store, original)
    assert _requeue(store, original) == 0
    copy = store.messages_for("beta")[-1]
    _dead_payload(store, copy)
    _send(store, "gamma", kind, **TAG)
    capsys.readouterr()
    assert _requeue(store, original) == 2
    err = capsys.readouterr().err
    assert "already requeued" in err and copy.id in err and "ambiguous" not in err


@_DL_KINDS
def test_a_requeue_that_would_strand_another_member_is_refused_without_a_claim(tmp_path, monkeypatch, capsys, kind):
    store = _requeue_store(tmp_path, monkeypatch, False)
    original = _send(store, "beta", kind, **TAG)
    _dead_payload(store, original)
    _send(store, "gamma", kind, **TAG)
    before = _ids(store)
    capsys.readouterr()
    assert _requeue(store, original) == 2
    assert REFUSED in capsys.readouterr().err
    assert _ids(store) == before and store._read_requeue_state("beta", original.id) is None


# -------------------------------------------------------------------------------------------------------- broadcast
@_DL_KINDS
@pytest.mark.parametrize("flags", [[], ["--json"]], ids=["plain", "json"])
def test_a_broadcast_checks_its_whole_audience_before_the_first_copy(tmp_path, capsys, kind, flags):
    """The live copy belongs to beta, the last of the audience: alpha must not get a copy first."""
    store = _team(tmp_path)
    live = _send(store, "beta", kind, **TAG)
    rc, out, err = _cli(capsys, store.root, *_fan(kind), *flags)
    assert (rc, out, err) == (2, "", f"agenttalk broadcast: {REFUSED}\n")
    assert _ids(store) == [live.id]


def test_the_audience_check_counts_a_matching_copy_of_a_later_member(tmp_path, capsys):
    """Only the repeated recipient conflicts here, and only for beta: nothing about alpha's own copy does."""
    store = _team(tmp_path)
    _ok(_cli(capsys, store.root, *_fan()))
    alpha = next(m for m in _openers(store) if m.recipient == "alpha")
    (store.messages_dir / f"{alpha.id}.json").unlink()
    before = _ids(store)
    rc, _, err = _cli(capsys, store.root, *_fan())
    assert rc == 2 and REFUSED in err and _ids(store) == before


@_DL_KINDS
def test_a_conflict_that_lands_during_a_broadcast_is_a_partial_fan_out(tmp_path, monkeypatch, capsys, kind):
    store = _team(tmp_path)
    real, fired = Store.send, []

    def send(self, **kwargs):
        message = real(self, **kwargs)
        if not fired:
            fired.append(message)  # an old build, which does not check, publishes between the two copies
            _seed_reask(store, message)
        return message

    monkeypatch.setattr(Store, "send", send)
    rc, out, err = _cli(capsys, store.root, *_fan(kind))
    assert rc == 5 and "PARTIAL fan-out" in err and REFUSED in err
    assert "delivered=[alpha]" in out and "missed=[beta]" in out
    assert [m.recipient for m in _openers(store)] == ["alpha", "alpha"]


@_DL_KINDS
def test_only_one_of_two_prepared_conflicting_sends_is_published(tmp_path, monkeypatch, kind):
    store = _team(tmp_path)
    winner = []
    _intercept_pending(monkeypatch, store, lambda path: winner.append(_send(Store(store.root), "beta", kind, **TAG)))
    with pytest.raises(ValueError) as refused:
        _send(store, "alpha", kind, **TAG)
    assert str(refused.value) == REFUSED and _ids(store) == [winner[0].id]
    assert not list(store.messages_dir.glob(".*.pending"))


@_DL_KINDS
def test_opener_of_other_kind_published_after_snapshot_is_refused(tmp_path, monkeypatch, kind):
    store = _team(tmp_path)
    other = "review-request" if kind == "task" else "task"
    winner = []
    _intercept_pending(monkeypatch, store, lambda path: winner.append(_send(Store(store.root), "beta", other, **TAG)))
    with pytest.raises(work_tags.AmbiguousOpenersRefused):
        _send(store, "alpha", kind, **TAG)
    assert _ids(store) == [winner[0].id]


@_DL_KINDS
@pytest.mark.parametrize("related", [True, False], ids=["same-request", "unrelated-request"])
def test_rescind_in_snapshot_gap_matches_early_rescind(tmp_path, monkeypatch, kind, related):
    def outcome(timing):
        store = _team(tmp_path / timing)
        old_rid = RID if related else "tk-unrelated"
        _send(store, kind=kind, rid=old_rid, **TAG)
        rescinded = []
        observed = []

        def rescind():
            rescinded.append(
                Store(store.root).send(
                    sender="lead", recipient="alpha", kind="rescind", body="stop", meta={"request_id": old_rid}
                )
            )

        with monkeypatch.context() as patch:
            original = work_tags.refuse_ambiguous

            def capture(history, candidates):
                observed.extend(m.id for m in history)
                return original(history, candidates)

            patch.setattr(work_tags, "refuse_ambiguous", capture)
            if timing == "early":
                rescind()
            else:
                _intercept_pending(patch, store, lambda path: rescind())
            try:
                _send(store, kind=kind, **TAG)
            except work_tags.AmbiguousOpenersRefused as exc:
                result = (type(exc).__name__, str(exc))
            else:
                result = ("published", "")
        assert len(rescinded) == 1 and rescinded[0].id in observed
        return result

    early, gap = outcome("early"), outcome("gap")
    assert early == gap
    assert early == (("AmbiguousOpenersRefused", REFUSED) if related else ("published", ""))


def test_review_uses_empty_valid_history_when_roster_is_empty(tmp_path, monkeypatch):
    store = _team(tmp_path)
    _send(store, kind="review-request", **TAG)
    monkeypatch.setattr(Store, "_known_roster", staticmethod(lambda cfg: []))
    result = _send(store, kind="review-request", **TAG)
    assert (store.messages_dir / f"{result.id}.json").is_file()


# ------------------------------------------------------------------------------------------- paths that keep working
@_DL_KINDS
def test_untagged_copies_may_share_one_request_id(tmp_path, capsys, kind):
    """A plain re-ask, and one id reused over several review rounds, stay allowed and answerable."""
    store = _team(tmp_path)
    reply = "task-response" if kind == "task" else "review-result"
    for number in range(3):
        _send(store, kind=kind, body=f"round {number}", review_round=str(number))
        _ok(_cli(capsys, store.root, *_reply("alpha", reply, "accepted" if kind == "task" else "needs-info")))
    _send(store, "beta", kind)
    assert len(_openers(store)) == 4
    assert "warning" not in _thread(capsys, store.root, "alpha", RID)


@_DL_KINDS
@_DL_SIGNED
@pytest.mark.parametrize("answered", [False, True], ids=["unanswered", "answered"])
def test_a_tagged_broadcast_resumes_and_both_members_answer(tmp_path, monkeypatch, capsys, kind, signed, answered):
    store = _bus(tmp_path, monkeypatch, signed)
    real = Store.send

    def send(self, **kwargs):
        if kwargs["recipient"] == "beta":
            raise OSError("disk full (injected)")
        return real(self, **kwargs)

    with monkeypatch.context() as partial:
        partial.setattr(Store, "send", send)
        assert _cli(capsys, store.root, *_fan(kind))[0] == 5

    def answer(member):
        args = ("task-response", "done", "GO") if kind == "task" else ("review-result", "rejected", "FIX")
        _ok(_cli(capsys, store.root, *_reply(member, *args)))

    if answered:
        answer("alpha")
    _ok(_cli(capsys, store.root, "broadcast", "--from", "lead", "--resume", RID))
    assert [m.recipient for m in _openers(store)] == ["alpha", "beta"]
    answer("beta")
    if not answered:
        answer("alpha")
    assert not _item(store)["issues"]


@_DL_KINDS
@_DL_SIGNED
def test_a_requeued_fan_out_copy_and_its_deliberate_repeat_are_published(tmp_path, monkeypatch, kind, signed):
    store = _requeue_store(tmp_path, monkeypatch, signed)
    original, _ = _dispatch_copies(store, kind)
    _dead_payload(store, original)
    assert _requeue(store, original) == 0
    _dead_payload(store, store.messages_for("beta")[-1])
    assert _requeue(store, original, "--again", "--reason", "retry") == 0
    assert len(work_tags._opener(store.valid_messages(), "tk-fan")) == 2


@_DL_KINDS
def test_a_retried_wrapper_publication_returns_the_first_copy(tmp_path, kind):
    store = _team(tmp_path)
    meta = {"request_id": RID, **TAG}
    intent = store._operation_intent_identity(operation="terminal", kind=kind, recipient="alpha", meta=meta)
    publish = {
        "sender": "lead",
        "recipient": "alpha",
        "kind": kind,
        "body": "work",
        "meta": meta,
        "operation_nonce": "a" * 32,
        "operation_digest": store._operation_digest_for_intent(intent, "work"),
    }
    first, published = store.send_operation(**publish)
    again, republished = store.send_operation(**publish)
    assert (published, republished, again.id) == (True, False, first.id)
    assert _ids(store) == [first.id]


def test_a_replacement_broadcast_still_reaches_everyone(tmp_path, capsys):
    store = _team(tmp_path)
    _ok(_cli(capsys, store.root, *_fan()))
    _ok(_cli(capsys, store.root, *_fan(rid="tk-new"), "--meta", f"supersedes={RID}"))
    assert len(work_tags._opener(store.valid_messages(), "tk-new")) == 2


def test_a_compacted_copy_is_not_counted(tmp_path, capsys):
    """The check reads what the reply check reads: live messages only."""
    store = _team(tmp_path)
    old = _send(store, **TAG)
    store.compacted_dir.mkdir(parents=True)
    (store.messages_dir / f"{old.id}.json").replace(store.compacted_dir / f"{old.id}.json")
    _ok(_task(capsys, store, RID))
    _ok(_answer(capsys, store, "alpha", RID, "done"))


# ------------------------------------------------------------------------------------------------ old histories warn
@_DL_KINDS
def test_an_old_ambiguous_request_warns_in_threads_and_on_the_board(tmp_path, capsys, kind):
    store = _team(tmp_path)
    first = _send(store, kind=kind, **TAG)
    second = _seed_reask(store, first)
    for agent in ("lead", "alpha"):
        row = _thread(capsys, store.root, agent, RID)
        assert row["warning"] == work_tags.AMBIGUOUS_WARNING and "fresh request id" in row["warning"]
        assert row["state"] != "closed"
    item = _item(store)
    assert item["workflow_column"] == "unknown" and {first.id, second.id} <= set(item["evidence"])


def test_the_finished_history_warning_keeps_its_own_words(tmp_path, capsys):
    store = _team(tmp_path)
    _ok(_task(capsys, store, RID))
    _ok(_answer(capsys, store, "alpha", RID, "done"))
    _seed_reask(store, _openers(store)[0])
    assert "ambiguous tagged re-ask" in _thread(capsys, store.root, "alpha", RID)["warning"]


def test_a_valid_fan_out_and_json_output_carry_no_warning(tmp_path, capsys):
    store = _team(tmp_path)
    _ok(_cli(capsys, store.root, *_fan()))
    rc, out, _ = _cli(capsys, store.root, "threads", "--for", "lead", "--all", "--json")
    assert rc == 0 and all("warning" not in row for row in json.loads(out)["threads"])
