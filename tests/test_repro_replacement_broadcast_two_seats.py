"""A replacement broadcast must reach every member of its frozen audience."""

import json
from dataclasses import replace
from types import SimpleNamespace

import pytest

from agenttalk import cli, threads, work_tags
from agenttalk.store import Store


def run(root, *args):
    try:
        return cli.main(["--root", str(root), *args])
    except SystemExit as exc:
        return int(exc.code or 0)


def exercise(tmp_path, capsys, recipients):
    store = Store(tmp_path)
    store.init(["lead", *recipients])
    store.set_role("lead", "lead")
    for seat in recipients:
        store.write_health(seat, {"state": "running", "agenttalk_version": "0.88.0"})
    assert run(tmp_path, "broadcast", "--from", "lead", "--all", "--kind", "task",
               "--meta", "request_id=old-task", "--meta", "work_item=example", "-m", "old") == 0
    capsys.readouterr()
    result = run(tmp_path, "broadcast", "--from", "lead", "--all", "--kind", "task",
                 "--meta", "request_id=new-task", "--meta", "supersedes=old-task",
                 "--meta", "work_item=example", "-m", "replacement")
    output = capsys.readouterr()
    if result:
        assert len([m for m in store.messages_for(recipients[0])
                    if m.meta.get("request_id") == "new-task"]) == 1
        resumed = run(tmp_path, "broadcast", "--from", "lead", "--resume", "new-task")
        resumed_output = capsys.readouterr()
        assert resumed == 0, (f"replacement exit {result}: {output.err.strip()}; "
                              f"resume exit {resumed}: {resumed_output.err.strip()}")
    assert result == 0, f"replacement broadcast exit {result}: {output.err.strip()}"
    for seat in recipients:
        assert any(m.meta.get("request_id") == "new-task" for m in store.messages_for(seat))
        assert run(tmp_path, "check", "--for", seat, "--to-request", "new-task") == 0
    row = next(t for t in threads.derive_threads(store.valid_messages(), agent="lead", cursor="")
               if t.request_id == "new-task")
    assert row.pending == recipients
    copies = [m for m in store.valid_messages() if m.meta.get("request_id") == "new-task"]
    assert len(copies) == len(recipients)
    assert all(m.meta == copies[0].meta and m.body == copies[0].body for m in copies)


def test_replacement_broadcast_reaches_two_seats(tmp_path, capsys):
    exercise(tmp_path, capsys, ["alpha", "beta"])


def test_one_recipient_replacement_control(tmp_path, capsys):
    exercise(tmp_path, capsys, ["alpha"])


@pytest.mark.parametrize("recipients", [["alpha", "beta", "gamma"], ["alpha", "beta", "gamma", "zeta"]])
def test_replacement_reaches_larger_audience(tmp_path, capsys, recipients):
    exercise(tmp_path, capsys, recipients)


def test_partial_replacement_resumes_and_waits_for_every_member(tmp_path, capsys, monkeypatch):
    store = Store(tmp_path)
    store.init(["lead", "alpha", "beta"])
    store.set_role("lead", "lead")
    for seat in ("alpha", "beta"):
        store.write_health(seat, {"state": "running", "agenttalk_version": "0.88.0"})
    assert run(tmp_path, "broadcast", "--from", "lead", "--all", "--kind", "task",
               "--meta", "request_id=old-task", "--meta", "work_item=example", "-m", "old") == 0
    capsys.readouterr()
    original_send = Store.send

    def interrupt(self, *args, **kwargs):
        if kwargs.get("recipient") == "beta" and kwargs.get("meta", {}).get("request_id") == "new-task":
            raise ValueError("test interruption")
        return original_send(self, *args, **kwargs)

    monkeypatch.setattr(Store, "send", interrupt)
    assert run(tmp_path, "broadcast", "--from", "lead", "--all", "--kind", "task", "--json",
               "--meta", "request_id=new-task", "--meta", "supersedes=old-task",
               "--meta", "work_item=example", "-m", "replacement") == 5
    partial = capsys.readouterr()
    assert "test interruption" in partial.err
    assert json.loads(partial.out) == {"batch_id": "new-task", "delivered": ["alpha"], "missed": ["beta"]}
    row = next(t for t in threads.derive_threads(store.valid_messages(), agent="lead", cursor="")
               if t.request_id == "new-task")
    assert row.pending == ["alpha"]
    assert run(tmp_path, "check", "--for", "alpha", "--to-request", "new-task") == 0
    capsys.readouterr()
    monkeypatch.setattr(Store, "send", original_send)
    assert run(tmp_path, "broadcast", "--from", "lead", "--resume", "new-task", "--json") == 0
    assert json.loads(capsys.readouterr().out) == {
        "batch_id": "new-task", "delivered": ["alpha", "beta"], "missed": []}
    copies = [m for m in store.valid_messages() if m.meta.get("request_id") == "new-task"]
    assert len(copies) == 2 and copies[0].meta == copies[1].meta
    for seat in ("alpha", "beta"):
        assert run(tmp_path, "check", "--for", seat, "--to-request", "new-task") == 0
    for seat in ("alpha", "beta"):
        store.send(sender=seat, recipient="lead", kind="task-response", body="done",
                   meta={"request_id": "new-task", "status": "done"})
        result = threads.terminal_responses(store.valid_messages(), "lead").get("new-task")
        assert (result is not None) == (seat == "beta")


@pytest.fixture
def dispatch(tmp_path):
    store = Store(tmp_path)
    store.init(["lead", "alpha", "beta", "gamma", "liaison"])
    store.set_role("lead", "lead")
    store.set_operator_facing("liaison")
    for seat in ("alpha", "beta", "gamma", "liaison"):
        store.write_health(seat, {"state": "running", "agenttalk_version": "0.88.0"})
    store.send(sender="lead", recipient="alpha", kind="task", body="old", meta={
        "request_id": "old", "work_item": "widget", "work_repo": "repo"})
    meta = {"request_id": "new", "broadcast_id": "new", "audience_resolved": "alpha,beta",
            "supersedes": "old", "work_item": "widget", "epoch_at_send": 0}
    vendors = {"alpha": "unverified", "beta": "unverified"}
    first = store.send(sender="lead", recipient="alpha", kind="task", subject="subject", body="body",
                       meta=meta, _dispatch_vendors=vendors)
    return store, meta, vendors, first


def send_copy(dispatch, *, sender="lead", recipient="beta", body="body", subject="subject", meta=None):
    store, original, vendors, _ = dispatch
    return store.send(sender=sender, recipient=recipient, kind="task", body=body, subject=subject,
                      meta=original if meta is None else meta, _dispatch_vendors=vendors)


def test_final_payload_inherits_policy_and_keeps_supplied_epoch(dispatch):
    second = send_copy(dispatch)
    first = dispatch[3]
    assert first.meta == second.meta
    assert second.meta["epoch_at_send"] == 0
    assert second.meta["work_repo"] == "repo"
    assert second.meta["assignee_model_vendors"] == dispatch[2]


@pytest.mark.parametrize("change", ["body", "subject", "metadata", "recipient", "audience", "sender"])
def test_nonmatching_copy_is_refused(dispatch, change):
    _, meta, _, _ = dispatch
    kwargs = {}
    if change == "body":
        kwargs["body"] = "different"
    elif change == "subject":
        kwargs["subject"] = "different"
    elif change == "metadata":
        kwargs["meta"] = {**meta, "work_title": "different"}
    elif change == "recipient":
        kwargs["recipient"] = "alpha"
    elif change == "audience":
        kwargs["meta"] = {**meta, "audience_resolved": "alpha,beta,gamma"}
    else:
        kwargs["sender"] = "liaison"
    with pytest.raises(ValueError):
        send_copy(dispatch, **kwargs)
    assert len([m for m in dispatch[0].valid_messages() if m.meta.get("request_id") == "new"]) == 1


def test_preparation_checks_stored_audience(dispatch):
    store, meta, _, _ = dispatch
    altered = {**meta, "audience_resolved": "alpha,beta,gamma"}
    with pytest.raises(ValueError):
        work_tags.validate_replacement(altered, "lead", store.valid_messages(), ("lead", "liaison"),
                                       kind="task", recipient="beta")


@pytest.mark.parametrize("change", ["kind", "broadcast", "target", "outside", "duplicate"])
def test_preparation_checks_every_prior_copy(dispatch, change):
    store, meta, _, _ = dispatch
    messages = store.valid_messages()
    prior = next(m for m in messages if m.meta.get("request_id") == "new")
    if change == "kind":
        prior.kind = "review-request"
    elif change == "broadcast":
        prior.meta["broadcast_id"] = "other"
    elif change == "target":
        prior.meta["supersedes"] = "other"
    elif change == "outside":
        prior.recipient = "gamma"
    else:
        messages.append(replace(prior, id="other"))
    with pytest.raises(ValueError):
        work_tags.validate_replacement(meta, "lead", messages, ("lead", "liaison"), kind="task", recipient="beta")


@pytest.mark.parametrize("kind", ["message", "rescind", "task-response"])
def test_nonopener_with_new_id_prevents_another_copy(dispatch, kind):
    store, _, _, _ = dispatch
    store.send(sender="alpha", recipient="lead", kind=kind, body="other", meta={"request_id": "new"})
    with pytest.raises(ValueError):
        send_copy(dispatch)
    assert not any(m.recipient == "beta" and m.meta.get("request_id") == "new" for m in store.valid_messages())


def test_two_prepared_copies_cannot_publish_to_same_recipient(dispatch, monkeypatch):
    store, _, _, _ = dispatch
    normalize = work_tags.normalize
    fired = False

    def race(bus, sender, recipient, kind, meta, **_):
        nonlocal fired
        prepared = normalize(bus, sender, recipient, kind, meta)
        if recipient == "beta" and not fired:
            fired = True
            send_copy(dispatch)
        return prepared

    monkeypatch.setattr(work_tags, "normalize", race)
    with pytest.raises(ValueError):
        send_copy(dispatch)
    assert len([m for m in store.messages_for("beta") if m.meta.get("request_id") == "new"]) == 1


@pytest.mark.parametrize("stage", ["preparation", "publication"])
def test_authorized_other_sender_is_refused_at_each_stage(dispatch, monkeypatch, stage):
    validate = work_tags.validate_replacement

    def validate_one(meta, sender, messages, authorities, **kwargs):
        is_publication = "body" in kwargs
        if is_publication == (stage == "preparation"):
            return work_tags.replacement_target(meta, messages)
        return validate(meta, sender, messages, authorities, **kwargs)

    monkeypatch.setattr(work_tags, "validate_replacement", validate_one)
    with pytest.raises(ValueError):
        send_copy(dispatch, sender="liaison")
    assert not dispatch[0].messages_for("beta")


def test_competing_replacement_cannot_win_after_preparation(dispatch, monkeypatch):
    store, meta, vendors, _ = dispatch
    # Remove the first replacement's target from this scenario: the competing IDs must both prepare first.
    # This dispatch already contains one replacement, so use it as the target of a new generation.
    next_meta = {**meta, "request_id": "loser", "broadcast_id": "loser", "supersedes": "new"}
    winner_meta = {**next_meta, "request_id": "winner", "broadcast_id": "winner"}
    normalize = work_tags.normalize
    fired = False

    def race(bus, sender, recipient, kind, candidate, **_):
        nonlocal fired
        prepared = normalize(bus, sender, recipient, kind, candidate)
        if candidate.get("request_id") == "loser" and not fired:
            fired = True
            store.send(sender="lead", recipient="alpha", kind="task", body="body", subject="subject",
                       meta=winner_meta, _dispatch_vendors=vendors)
        return prepared

    monkeypatch.setattr(work_tags, "normalize", race)
    with pytest.raises(ValueError, match="branching replacement"):
        store.send(sender="lead", recipient="alpha", kind="task", body="body", subject="subject",
                   meta=next_meta, _dispatch_vendors=vendors)
    assert {m.meta.get("request_id") for m in store.valid_messages()} >= {"new", "winner"}
    assert not any(m.meta.get("request_id") == "loser" for m in store.valid_messages())


def test_caller_cannot_supply_vendor_map(dispatch):
    _, meta, vendors, _ = dispatch
    with pytest.raises(ValueError, match="assignee_model_vendors"):
        send_copy(dispatch, meta={**meta, "assignee_model_vendors": vendors})


@pytest.mark.parametrize("stage", ["preparation", "publication"])
@pytest.mark.parametrize("case", ["no-broadcast", "outside-audience"])
def test_reused_id_outside_dispatch_is_refused_at_each_stage(dispatch, monkeypatch, stage, case):
    store, meta, _, _ = dispatch
    validate = work_tags.validate_replacement
    fields = work_tags.opener_fields

    def fields_without_other_guard(message):
        sender, kind, result = fields(message)
        if message.meta.get("request_id") == "new":
            result = dict(result)
            if case == "no-broadcast":
                result.pop("broadcast_id", None)
            else:
                result["assignee_model_vendors"] = {"gamma": "unverified"}
        return sender, kind, result

    # Isolate identity: the complete-payload check independently rejects these mismatches too.
    if stage == "publication":
        monkeypatch.setattr(work_tags, "opener_fields", fields_without_other_guard)

    def validate_one(meta, sender, messages, authorities, **kwargs):
        if ("body" in kwargs) == (stage == "preparation"):
            return work_tags.replacement_target(meta, messages)
        return validate(meta, sender, messages, authorities, **kwargs)

    monkeypatch.setattr(work_tags, "validate_replacement", validate_one)
    altered = dict(meta)
    if case == "no-broadcast":
        altered.pop("broadcast_id")
        with pytest.raises(ValueError):
            send_copy(dispatch, meta=altered)
    else:
        with pytest.raises(ValueError):
            store.send(sender="lead", recipient="gamma", kind="task", body="body", subject="subject", meta=altered)
    assert not any(m.recipient in {"beta", "gamma"} and m.meta.get("request_id") == "new"
                   for m in store.valid_messages())


def test_rescinding_old_request_leaves_replacement_current(dispatch, capsys):
    store, _, _, _ = dispatch
    send_copy(dispatch)
    assert run(store.root, "rescind", "--from", "lead", "--to-request", "old", "-m", "stop", "--quiet") == 0
    for seat in ("alpha", "beta"):
        assert run(store.root, "check", "--for", seat, "--to-request", "new") == 0


def test_rescind_with_new_id_blocks_resume(dispatch, capsys):
    store, _, _, _ = dispatch
    store.send(sender="lead", recipient="alpha", kind="rescind", body="stop", meta={"request_id": "new"})
    assert run(store.root, "broadcast", "--from", "lead", "--resume", "new") == 5
    assert "missed=[beta]" in capsys.readouterr().out
    assert not any(m.recipient == "beta" and m.meta.get("request_id") == "new" for m in store.valid_messages())


@pytest.mark.parametrize("sender,allowed", [("lead", True), ("liaison", True), ("alpha", False)])
def test_replacement_authority(dispatch, sender, allowed):
    store, _, vendors, _ = dispatch
    meta = {"request_id": "other", "broadcast_id": "other", "audience_resolved": "alpha,beta",
            "supersedes": "new", "work_item": "widget", "epoch_at_send": 0}
    kwargs = {"sender": sender, "recipient": "beta", "kind": "task", "subject": "subject", "body": "body",
              "meta": meta, "_dispatch_vendors": vendors}
    if allowed:
        assert store.send(**kwargs).sender == sender
    else:
        with pytest.raises(ValueError, match="authority"):
            store.send(**kwargs)


@pytest.mark.parametrize("sender", ["lead", "liaison", "alpha"])
def test_original_requester_lead_and_liaison_each_may_replace(tmp_path, sender):
    store = Store(tmp_path)
    store.init(["lead", "liaison", "alpha", "beta"])
    store.set_role("lead", "lead")
    store.set_operator_facing("liaison")
    store.send(sender="alpha", recipient="beta", kind="task", body="old",
               meta={"request_id": "old", "work_item": "widget"})
    sent = store.send(sender=sender, recipient="beta", kind="task", body="new",
                      meta={"request_id": "new", "supersedes": "old", "work_item": "widget"})
    assert sent.sender == sender


@pytest.mark.parametrize("field,value", [("work_item", "wrong"), ("work_cycle", "2"), ("supersedes", "new")])
def test_item_cycle_and_self_link_are_refused(dispatch, field, value):
    _, meta, _, _ = dispatch
    with pytest.raises(ValueError):
        send_copy(dispatch, meta={**meta, field: value})


@pytest.mark.parametrize("stage", ["preparation", "publication"])
def test_self_link_guard_even_when_other_checks_allow_it(monkeypatch, stage):
    monkeypatch.setattr(work_tags, "replacement_target", lambda meta, messages: SimpleNamespace(sender="lead"))
    extra = {"body": "body", "subject": "subject"} if stage == "publication" else {}
    with pytest.raises(ValueError, match="self-links"):
        work_tags.validate_replacement({"request_id": "same", "supersedes": "same"}, "lead", [], ("lead",),
                                       kind="task", recipient="beta", **extra)


@pytest.mark.parametrize("field,value", [("work_item", "wrong"), ("work_cycle", "2")])
def test_item_and_cycle_guards_at_preparation(dispatch, field, value):
    store, meta, _, _ = dispatch
    with pytest.raises(ValueError):
        work_tags.validate_replacement({**meta, field: value}, "lead", store.valid_messages(), ("lead",),
                                       kind="task", recipient="beta")


@pytest.mark.parametrize("stage", ["preparation", "publication"])
def test_reusing_old_id_to_make_cycle_is_refused_at_each_stage(dispatch, monkeypatch, stage):
    store, _, _, _ = dispatch
    validate = work_tags.validate_replacement

    def validate_one(meta, sender, messages, authorities, **kwargs):
        if ("body" in kwargs) == (stage == "preparation"):
            return work_tags.replacement_target(meta, messages)
        return validate(meta, sender, messages, authorities, **kwargs)

    monkeypatch.setattr(work_tags, "validate_replacement", validate_one)
    with pytest.raises(ValueError, match="fresh request ID"):
        store.send(sender="lead", recipient="beta", kind="task", body="cycle",
                   meta={"request_id": "old", "supersedes": "new", "work_item": "widget"})


@pytest.mark.parametrize("selector", ["--to-group", "--to-role"])
def test_group_and_role_audiences_keep_frozen_payload(tmp_path, capsys, selector):
    store = Store(tmp_path)
    store.init(["lead"])
    store.set_role("lead", "lead")
    for seat in ("alpha", "beta", "gamma"):
        store.add_agent(seat, role="builder", groups=["builders"])
        store.write_health(seat, {"state": "running", "agenttalk_version": "0.88.0"})
    chosen = "builders" if selector == "--to-group" else "builder"
    assert run(tmp_path, "broadcast", "--from", "lead", selector, chosen, "--kind", "task",
               "--meta", "request_id=old", "--meta", "work_item=widget", "-m", "old") == 0
    capsys.readouterr()
    assert run(tmp_path, "broadcast", "--from", "lead", selector, chosen, "--kind", "task", "--json",
               "--meta", "request_id=new", "--meta", "supersedes=old", "--meta", "work_item=widget",
               "-m", "new") == 0
    out = capsys.readouterr().out
    assert out.startswith("(broadcast ") and not out.lstrip().startswith("{")
    copies = [m for m in store.valid_messages() if m.meta.get("request_id") == "new"]
    assert len(copies) == 3 and len({m.meta["audience_resolved"] for m in copies}) == 1
    for seat in ("alpha", "beta", "gamma"):
        assert run(tmp_path, "check", "--for", seat, "--to-request", "new") == 0
    capsys.readouterr()
    assert run(tmp_path, "broadcast", "--from", "lead", "--resume", "new", "--json") == 0
    assert json.loads(capsys.readouterr().out)["missed"] == []
