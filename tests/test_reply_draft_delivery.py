"""#201 wrapper-owned reply delivery (freeform path).

A wrapped child whose harness statically rejects or approval-gates shell
commands (the dogfood claude seat: 5/5 turns undeliverable) answers by writing
the wrapper-declared draft file; the wrapper validates and publishes it with
exact thread correlation. Fixture Store + injected drive — NO real CLI here
(the real spawn path is covered by the stub canary's draft_only scenario).
"""

from __future__ import annotations

from pathlib import Path

import pytest

from agenttalk import cli, reply_transport
from agenttalk.store import Store
from agenttalk.wrapper import draft_proof, loop, prompt


def _store(tmp_path) -> Store:
    s = Store(tmp_path)
    s.init(["alpha", "beta"])
    return s


def _reply_inbox(s: Store, requester: str) -> list:
    return [m for m in s.messages_for(requester)
            if m.sender == "beta" and not (m.meta or {}).get("missing_answer_request_id")]


# ------------------------------------------------- correlation echo parity

def test_echo_reply_correlation_broadcast_copy_echoes_request_id_only() -> None:
    # The #201 design-review blocker: a broadcast copy carries BOTH ids; the
    # reply must echo just request_id or the operation digest forks between
    # producers of the same reply.
    meta: dict = {}
    reply_transport.echo_reply_correlation(
        meta, anchor_id="m-1",
        anchor_meta={"request_id": "bid-7", "broadcast_id": "bid-7"},
        kind="message",
    )
    assert meta == {"in_reply_to": "m-1", "request_id": "bid-7"}


def test_echo_reply_correlation_broadcast_id_only_when_no_request_id() -> None:
    meta: dict = {}
    reply_transport.echo_reply_correlation(
        meta, anchor_id="m-2", anchor_meta={"broadcast_id": "b-9"}, kind="message",
    )
    assert meta == {"in_reply_to": "m-2", "broadcast_id": "b-9"}


def test_echo_reply_correlation_thread_opening_kinds_inherit_nothing() -> None:
    for kind in ("review-request", "proposal"):
        meta: dict = {}
        reply_transport.echo_reply_correlation(
            meta, anchor_id="m-3",
            anchor_meta={"request_id": "q-1", "broadcast_id": "b-1"},
            kind=kind,
        )
        assert meta == {"in_reply_to": "m-3"}


def test_echo_reply_correlation_explicit_meta_wins() -> None:
    meta = {"request_id": "explicit"}
    reply_transport.echo_reply_correlation(
        meta, anchor_id="m-4", anchor_meta={"request_id": "anchor"}, kind="message",
    )
    assert meta["request_id"] == "explicit"


# ------------------------------------------------------------ loop: happy

def test_clean_turn_draft_is_published_with_exact_correlation(tmp_path) -> None:
    s = _store(tmp_path)
    q = s.send(sender="alpha", recipient="beta", kind="question",
               subject="s", body="q?", meta={"request_id": "q-abc123"})
    drafts: list[Path] = []

    def drive(rec):
        assert isinstance(rec.get("reply_draft"), dict)
        p = Path(rec["reply_draft"]["path"])
        p.write_text("the answer\nline two\n", encoding="utf-8")
        drafts.append(p)
        return True

    turns = loop.run_loop(s, "beta", drive, clock=lambda: 0.0,
                          sleep=lambda d: None, max_turns=1)
    assert turns == 1
    replies = _reply_inbox(s, "alpha")
    assert len(replies) == 1
    msg = replies[0]
    assert msg.body == "the answer\nline two\n"
    assert msg.kind == "message"
    assert (msg.meta or {}).get("in_reply_to") == q.id
    assert (msg.meta or {}).get("request_id") == "q-abc123"
    assert not drafts[0].exists()          # draft consumed
    assert s.cursor("beta") == q.id        # committed


def test_broadcast_copy_reply_via_draft_echoes_request_id_only(tmp_path) -> None:
    s = _store(tmp_path)
    q = s.send(sender="alpha", recipient="beta", kind="question", body="b?",
               meta={"request_id": "bid-55", "broadcast_id": "bid-55"})

    def drive(rec):
        Path(rec["reply_draft"]["path"]).write_text("bcast answer", encoding="utf-8")
        return True

    loop.run_loop(s, "beta", drive, clock=lambda: 0.0, sleep=lambda d: None,
                  max_turns=1)
    (msg,) = _reply_inbox(s, "alpha")
    meta = msg.meta or {}
    assert meta.get("request_id") == "bid-55"
    assert "broadcast_id" not in meta
    assert meta.get("in_reply_to") == q.id


# ---------------------------------------------------------- loop: refusals

def test_dirty_turn_never_publishes_a_truncated_draft(tmp_path) -> None:
    # Design-review blocker F2: a child killed mid-Write leaves a partial,
    # valid-UTF-8 draft. A non-ok outcome must never publish it.
    s = _store(tmp_path)
    s.send(sender="alpha", recipient="beta", kind="question", body="q?",
           meta={"request_id": "q-dirty"})

    def dying_drive(rec):
        Path(rec["reply_draft"]["path"]).write_text("partial ans", encoding="utf-8")
        return loop.DriveOutcome(ok=False, failure_class=loop.CLASS_INFRA,
                                 summary="watchdog kill")

    loop.run_loop(s, "beta", dying_drive, clock=lambda: 0.0, sleep=lambda d: None,
                  max_polls=2, k_poison=0, k_escalate=0)
    assert _reply_inbox(s, "alpha") == []
    assert s.cursor("beta") == ""          # failed turn: not committed


def test_both_channels_land_exactly_one_reply(tmp_path) -> None:
    # A capable child that ran `agenttalk reply` itself AND wrote the draft:
    # the wrapper's landed-check must not publish a duplicate.
    s = _store(tmp_path)
    q = s.send(sender="alpha", recipient="beta", kind="question", body="q?",
               meta={"request_id": "q-two"})

    def drive(rec):
        s.send(sender="beta", recipient="alpha", body="cli answer",
               meta={"in_reply_to": rec["id"], "request_id": "q-two"})
        Path(rec["reply_draft"]["path"]).write_text("draft answer", encoding="utf-8")
        return True

    loop.run_loop(s, "beta", drive, clock=lambda: 0.0, sleep=lambda d: None,
                  max_turns=1)
    replies = _reply_inbox(s, "alpha")
    assert [m.body for m in replies] == ["cli answer"]
    assert not Path(
        reply_transport.reply_draft_path(s, "beta", q.id)
    ).exists()                             # residue draft cleaned


def test_no_draft_leaves_turn_behavior_unchanged(tmp_path) -> None:
    s = _store(tmp_path)
    q = s.send(sender="alpha", recipient="beta", kind="question", body="q?")

    turns = loop.run_loop(s, "beta", lambda rec: True, clock=lambda: 0.0,
                          sleep=lambda d: None, max_turns=1)
    assert turns == 1
    assert _reply_inbox(s, "alpha") == []
    assert s.cursor("beta") == q.id


def test_empty_or_oversize_draft_is_refused(tmp_path) -> None:
    s = _store(tmp_path)
    s.send(sender="alpha", recipient="beta", kind="question", body="q?")

    def drive(rec):
        Path(rec["reply_draft"]["path"]).write_text("   \n", encoding="utf-8")
        return True

    loop.run_loop(s, "beta", drive, clock=lambda: 0.0, sleep=lambda d: None,
                  max_turns=1)
    assert _reply_inbox(s, "alpha") == []

    big = s.send(sender="alpha", recipient="beta", kind="question", body="q2?")

    def big_drive(rec):
        Path(rec["reply_draft"]["path"]).write_text(
            "x" * (reply_transport.MAX_DRAFT_BYTES + 1), encoding="utf-8")
        return True

    loop.run_loop(s, "beta", big_drive, clock=lambda: 0.0, sleep=lambda d: None,
                  max_turns=1)
    assert _reply_inbox(s, "alpha") == []
    assert s.cursor("beta") == big.id      # still a clean commit


def test_typed_response_kinds_get_no_draft_channel(tmp_path) -> None:
    # A review-request needs a typed review-result; the draft channel would
    # close it with kind=message, so those records are not decorated.
    s = _store(tmp_path)
    s.send(sender="alpha", recipient="beta", kind="review-request", body="rr",
           meta={"request_id": "rq-1"})
    seen: list[dict] = []

    def drive(rec):
        seen.append(rec)
        return True

    loop.run_loop(s, "beta", drive, clock=lambda: 0.0, sleep=lambda d: None,
                  max_turns=1)
    assert seen and "reply_draft" not in seen[0]


# ------------------------------------------------------------------ prompt

def test_prompt_renders_draft_channel_when_declared() -> None:
    rec = {"from": "lead", "to": "w", "kind": "question", "body": "q",
           "correlation_id": "q-1", "request_id": "q-1", "broadcast_id": None,
           "id": "m-1", "reply_draft": {"path": "X:/drafts/m-1.md"}}
    p = prompt.assemble_turn_prompt(rec)
    assert "PREFERRED DRAFT CHANNEL" in p
    assert "X:/drafts/m-1.md" in p
    assert "Use ONE channel for THIS inbound message, never both" in p
    assert "an older task draft is a separate obligation" in p
    assert "HOW TO REPLY TO THIS MESSAGE" in p      # CLI channel still offered


def test_prompt_no_draft_section_without_declaration() -> None:
    rec = {"from": "lead", "to": "w", "kind": "question", "body": "q",
           "correlation_id": "q-1", "request_id": "q-1", "broadcast_id": None,
           "id": "m-1"}
    assert "PREFERRED DRAFT CHANNEL" not in prompt.assemble_turn_prompt(rec)


def test_stale_draft_from_failed_attempt_is_never_published(tmp_path) -> None:
    # PR #127 connector P1: attempt 1 writes a partial draft and fails; the
    # retry completes cleanly WITHOUT writing a new draft. The stale bytes
    # must not be published — decoration deletes any pre-existing draft, so
    # each draft is bound to the attempt that created it.
    s = _store(tmp_path)
    q = s.send(sender="alpha", recipient="beta", kind="question", body="q?",
               meta={"request_id": "q-stale"})
    attempts = {"n": 0}

    def drive(rec):
        attempts["n"] += 1
        if attempts["n"] == 1:
            Path(rec["reply_draft"]["path"]).write_text(
                "partial from dead attempt", encoding="utf-8")
            return loop.DriveOutcome(ok=False, failure_class=loop.CLASS_INFRA,
                                     summary="killed mid-write")
        return True                      # clean retry, no draft written

    loop.run_loop(s, "beta", drive, clock=lambda: 0.0, sleep=lambda d: None,
                  max_turns=1, max_polls=4, k_poison=0, k_escalate=0)
    assert attempts["n"] >= 2
    assert _reply_inbox(s, "alpha") == []      # stale bytes never published
    assert s.cursor("beta") == q.id            # clean retry still committed


def test_wake_kind_gets_the_draft_channel(tmp_path) -> None:
    # PR #127 connector P2: wake is an ordinary driven kind whose wk- request
    # id exists so a plain message reply can correlate — sandbox-blocked
    # seats must be able to acknowledge it via the draft channel.
    s = _store(tmp_path)
    w = s.send(sender="alpha", recipient="beta", kind="wake", body="wake up",
               meta={"request_id": "wk-1"})

    def drive(rec):
        assert isinstance(rec.get("reply_draft"), dict)
        Path(rec["reply_draft"]["path"]).write_text("awake", encoding="utf-8")
        return True

    loop.run_loop(s, "beta", drive, clock=lambda: 0.0, sleep=lambda d: None,
                  max_turns=1)
    (msg,) = _reply_inbox(s, "alpha")
    assert msg.body == "awake"
    assert (msg.meta or {}).get("request_id") == "wk-1"
    assert (msg.meta or {}).get("in_reply_to") == w.id


def test_task_kind_gets_the_draft_channel(tmp_path) -> None:
    # #wrapper-reply-channels increment A: the field bug this fixes - a
    # task-kind draft written out of message-kind habit sat unpublished
    # because loop.py never decorated `record["reply_draft"]` for kind=task.
    # A seat that cannot run shell commands must be able to answer a task
    # the same way it answers a question/message/wake.
    s = _store(tmp_path)
    s.set_role("alpha", "lead")
    t = s.send(sender="alpha", recipient="beta", kind="task", body="do X",
               meta={"request_id": "tk-1"})

    def drive(rec):
        assert isinstance(rec.get("reply_draft"), dict)
        Path(rec["reply_draft"]["path"]).write_text("done", encoding="utf-8")
        return True

    loop.run_loop(s, "beta", drive, clock=lambda: 0.0, sleep=lambda d: None,
                  max_turns=1)
    (msg,) = _reply_inbox(s, "alpha")
    assert msg.body == "done"
    assert msg.kind == "task-response"     # not the plain "message" every
                                            # other draft-channel kind gets
    assert (msg.meta or {}).get("request_id") == "tk-1"
    assert (msg.meta or {}).get("in_reply_to") == t.id
    # #wrapper-reply-channels increment A2: a draft-published task-response
    # defaults to status=done - the draft channel carries no way to say
    # "accepted, still working", so answering through it IS declaring done.
    assert (msg.meta or {}).get("status") == "done"


def test_a2_task_thread_closes_on_both_sides_and_doctor_raises_nothing(tmp_path) -> None:
    # reviewer-3's own cold-review finding on increment A (a sharper form of
    # A's own flagged limitation): drove the FULL pipeline (task sent, a
    # wrapper turn that only writes the draft, then threads.derive_threads
    # from BOTH sides) and found the thread stayed open-outbound for the
    # sender and owed-inbound for the responder - a status-less task-response
    # is not "non-terminal", it is UNCLASSIFIED by threads._classify_event's
    # own opener_kind=="task" branch (returns None: neither "ball" nor
    # "terminal"). doctor.py's staleness check then raised a false ERROR
    # "neither accepted, declined, nor done" on a task the responder HAD
    # already answered, through the very channel A exists to make reliable.
    # A2 (status=done by default) must close this on both sides and doctor
    # must raise nothing - proven here directly, not just by inspecting the
    # published message's own meta as the extended test above already does.
    from agenttalk import doctor, threads as th

    s = _store(tmp_path)
    s.set_role("alpha", "lead")
    s.send(sender="alpha", recipient="beta", kind="task", body="do X",
           meta={"request_id": "tk-a2"})

    def drive(rec):
        Path(rec["reply_draft"]["path"]).write_text("done", encoding="utf-8")
        return True

    loop.run_loop(s, "beta", drive, clock=lambda: 0.0, sleep=lambda d: None,
                  max_turns=1)

    messages = s.valid_messages()
    alpha_threads = {
        t.request_id: t for t in
        th.derive_threads(messages, agent="alpha", cursor=s.cursor("alpha") or "")
    }
    beta_threads = {
        t.request_id: t for t in
        th.derive_threads(messages, agent="beta", cursor=s.cursor("beta") or "")
    }
    # Before A2: alpha (opener) = "open-outbound" forever, beta (responder) =
    # "owed-inbound" forever - reviewer-3's own reported shape, reproduced
    # and confirmed by this test before the fix landed. After A2:
    assert alpha_threads["tk-a2"].role == "opener"
    # "reply-waiting" (NOT "open-outbound"): the terminal task-response WAS
    # recognized - alpha simply hasn't read/acked it yet in this test (its
    # own cursor never advanced), which is the correct, ordinary state for
    # a fresh, unread-but-terminal reply, not a bug.
    assert alpha_threads["tk-a2"].state == "reply-waiting"
    assert beta_threads["tk-a2"].role == "responder"
    assert beta_threads["tk-a2"].state == "closed"

    # Once alpha reads it (cursor advances past the task-response), BOTH
    # sides show "closed" - completing what "both sides see the thread
    # closed" means end to end.
    alpha_threads_read = {
        t.request_id: t for t in
        th.derive_threads(messages, agent="alpha",
                          cursor=alpha_threads["tk-a2"].last_msg_id)
    }
    assert alpha_threads_read["tk-a2"].state == "closed"

    # doctor's own staleness check, called directly (not synthesizing its
    # internals) - must find nothing to report, matching the "absent when
    # there is nothing to report" contract _check_declined_lead_tasks
    # documents for itself.
    assert doctor._check_declined_lead_tasks(s) is None


def test_task_kind_cli_reply_wins_draft_left_in_place_with_superseded_sidecar(
    tmp_path,
) -> None:
    # A capable child that both ran `agenttalk reply --kind task-response`
    # itself AND wrote the draft (habit from a message-kind turn): the
    # wrapper's landed-check must not double-post a second task-response on
    # the same thread. Unlike question/message/wake (draft silently
    # unlinked, unchanged), a task draft is left in place with a sidecar so
    # the race is observable, not silent.
    s = _store(tmp_path)
    s.set_role("alpha", "lead")
    t = s.send(sender="alpha", recipient="beta", kind="task", body="do X",
               meta={"request_id": "tk-2"})

    def drive(rec):
        s.send(sender="beta", recipient="alpha", kind="task-response",
               body="cli answer",
               meta={"in_reply_to": rec["id"], "request_id": "tk-2", "status": "done"})
        Path(rec["reply_draft"]["path"]).write_text(
            "draft answer", encoding="utf-8")
        return True

    loop.run_loop(s, "beta", drive, clock=lambda: 0.0, sleep=lambda d: None,
                  max_turns=1)
    replies = _reply_inbox(s, "alpha")
    assert [(m.kind, m.body) for m in replies] == [("task-response", "cli answer")]
    draft_path = reply_transport.reply_draft_path(s, "beta", t.id)
    assert draft_path.is_file()            # left alone, NOT deleted
    assert draft_path.read_text(encoding="utf-8") == "draft answer"
    sidecar = reply_transport.superseded_sidecar_path(draft_path)
    assert sidecar.is_file()
    assert "superseded" in sidecar.read_text(encoding="utf-8")


def test_task_kind_refusal_sidecar_still_applies(tmp_path) -> None:
    # The generic refusal-sidecar contract (#162) is shared code, untouched
    # by the kind-specific publish/supersede logic - an oversize task draft
    # must still be refused observably, exactly like every other kind.
    s = _store(tmp_path)
    s.set_role("alpha", "lead")
    t = s.send(sender="alpha", recipient="beta", kind="task", body="do X",
               meta={"request_id": "tk-3"})

    def drive(rec):
        Path(rec["reply_draft"]["path"]).write_text(
            "x" * (reply_transport.MAX_DRAFT_BYTES + 1), encoding="utf-8")
        return True

    loop.run_loop(s, "beta", drive, clock=lambda: 0.0, sleep=lambda d: None,
                  max_turns=1)
    # No task-response landed (the oversize draft was refused, not
    # published) - deliberately not asserting the WHOLE inbox is empty:
    # alpha is the lead here (required to send the task itself), so the
    # refusal also fires a `_notify_reply_refusal` notice from beta to
    # alpha (#162) - a second, EXPECTED beta->alpha message unrelated to
    # this test's own subject. The sidecar is the definitive proof.
    assert "task-response" not in [m.kind for m in _reply_inbox(s, "alpha")]
    text = _reason_path_for(s, "beta", t.id).read_text(encoding="utf-8")
    assert "over the" in text and "byte bound" in text


def test_consult_questions_are_excluded_from_the_draft_channel(tmp_path) -> None:
    # Cold review major 1: a consult reply must echo consult=true + round meta
    # the draft channel cannot carry — offering it would give the child two
    # contradictory instructions and silently break consult round tracking.
    s = _store(tmp_path)
    s.send(sender="alpha", recipient="beta", kind="question", body="consult?",
           meta={"request_id": "q-c1", "consult": "true", "round": "1"})
    seen: list[dict] = []

    def drive(rec):
        seen.append(rec)
        return True

    loop.run_loop(s, "beta", drive, clock=lambda: 0.0, sleep=lambda d: None,
                  max_turns=1)
    assert seen and "reply_draft" not in seen[0]


def test_refused_draft_is_preserved_observably(tmp_path) -> None:
    # Cold review major 2: a refused draft on a committing turn must not
    # vanish silently — the bytes are preserved at an observable sibling
    # path an operator can recover, and can never be published later.
    s = _store(tmp_path)
    q = s.send(sender="alpha", recipient="beta", kind="question", body="q?",
               meta={"request_id": "q-refused"})

    def drive(rec):
        Path(rec["reply_draft"]["path"]).write_text(
            "y" * (reply_transport.MAX_DRAFT_BYTES + 1), encoding="utf-8")
        return True

    loop.run_loop(s, "beta", drive, clock=lambda: 0.0, sleep=lambda d: None,
                  max_turns=1)
    assert _reply_inbox(s, "alpha") == []
    live = reply_transport.reply_draft_path(s, "beta", q.id)
    refused = live.with_suffix(".refused.md")
    assert not live.exists()
    assert refused.exists() and refused.stat().st_size > reply_transport.MAX_DRAFT_BYTES


def test_reply_to_thread_nudge_suppresses_the_draft(tmp_path) -> None:
    # A child may explicitly reply to a nudge. Its same-request reply must
    # still count as landed for draft deduplication.
    s = _store(tmp_path)
    s.send(sender="alpha", recipient="beta", kind="question", body="q?",
           meta={"request_id": "q-nudge"})
    nudge = s.send(sender="alpha", recipient="beta", kind="question",
                   body="any progress?", meta={"request_id": "q-nudge"})
    handled = {"n": 0}

    def drive(rec):
        handled["n"] += 1
        if handled["n"] == 2:
            # Child answers the SECOND record via CLI anchored to the nudge,
            # and also leaves a draft (disobeying "one channel").
            s.send(sender="beta", recipient="alpha", body="cli via nudge",
                   meta={"in_reply_to": nudge.id, "request_id": "q-nudge"})
            Path(rec["reply_draft"]["path"]).write_text("dup", encoding="utf-8")
        return True

    loop.run_loop(s, "beta", drive, clock=lambda: 0.0, sleep=lambda d: None,
                  max_turns=2)
    assert [m.body for m in _reply_inbox(s, "alpha")] == ["cli via nudge"]


def test_one_shot_path_delivers_the_draft(tmp_path) -> None:
    # Cold review major 3: the scoped one-shot loop (ephemeral reviewers) has
    # its own drive site and must not strand a sandbox-blocked child's answer.
    s = _store(tmp_path)
    q = s.send(sender="alpha", recipient="beta", kind="question", body="scoped q",
               meta={"request_id": "q-oneshot"})

    def drive(rec):
        assert isinstance(rec.get("reply_draft"), dict)
        Path(rec["reply_draft"]["path"]).write_text("scoped answer", encoding="utf-8")
        return True

    turns = loop.run_loop(s, "beta", drive, clock=lambda: 0.0,
                          sleep=lambda d: None, max_turns=1, max_polls=4,
                          only_request_id="q-oneshot")
    assert turns == 1
    (msg,) = _reply_inbox(s, "alpha")
    assert msg.body == "scoped answer"
    assert (msg.meta or {}).get("in_reply_to") == q.id
    assert (msg.meta or {}).get("request_id") == "q-oneshot"


@pytest.mark.parametrize("proof_fails", [False, True])
@pytest.mark.parametrize("first_move_fails", [False, True])
def test_one_shot_interrupted_draft_is_preserved_across_the_in_memory_redrive(
    tmp_path, monkeypatch, proof_fails, first_move_fails,
) -> None:
    # cold-review FIX 5: _run_one_shot has NO attempt ledger, so _with_reply_draft's
    # preservation gate must ALSO trust the in-memory ``interrupted_redelivery``
    # decoration the one-shot loop places on the record - otherwise the ledger read
    # is always empty here and the interrupted attempt's draft is unconditionally
    # deleted even while the rejoin still says "prefer resuming over redoing".
    s = _store(tmp_path)
    q = s.send(sender="alpha", recipient="beta", kind="question", body="scoped q",
               meta={"request_id": "q-oneshot-interrupted"})
    attempts = {"n": 0}
    live = reply_transport.reply_draft_path(s, "beta", q.id)
    preserved = live.with_suffix(".interrupted.md")
    rejoin = cli._interruption_rejoin_for(s, "beta", 3)
    if proof_fails:
        def fail_write(*args, **kwargs):
            raise OSError("cannot save proof")

        monkeypatch.setattr(draft_proof, "record", fail_write)
    if first_move_fails:
        rename = Path.rename

        def fail_once(path, target):
            if path == live and target == preserved:
                monkeypatch.setattr(Path, "rename", rename)
                raise OSError("cannot move draft yet")
            return rename(path, target)

        monkeypatch.setattr(Path, "rename", fail_once)

    def drive(rec):
        attempts["n"] += 1
        if attempts["n"] == 1:
            Path(rec["reply_draft"]["path"]).write_text(
                "scoped partial progress", encoding="utf-8")
            return loop.DriveOutcome(
                ok=False, failure_class=loop.CLASS_AMBIGUOUS,
                summary="turn watchdog killed hung tool descendant",
                interrupted=True, interruption_kind="turn_watchdog")
        warning = rejoin(rec) or ""
        assert "INTERRUPTED (turn_watchdog)" in warning
        assert "Verify state before repeating" in warning
        assert (str(preserved) in warning) == (not proof_fails)
        assert "scoped partial progress" not in warning
        return True                      # clean retry, no draft written

    turns = loop.run_loop(s, "beta", drive, clock=lambda: 0.0, sleep=lambda d: None,
                          max_turns=1, max_polls=6,
                          only_request_id="q-oneshot-interrupted")
    assert turns == 1
    assert attempts["n"] == 2
    assert preserved.is_file()
    assert preserved.read_text(encoding="utf-8") == "scoped partial progress"
    assert not live.exists()             # live path clear for the retry
    assert _reply_inbox(s, "alpha") == []


def test_direct_reply_with_no_draft_this_turn_also_gcs_the_interrupted_draft(
    tmp_path,
) -> None:
    # #202 cold-review P2-6: _deliver_reply_draft used to return EARLY when there
    # is no LIVE draft this turn (the child answered directly via the CLI/bus
    # channel instead) - skipping the landed-check entirely, so a preserved
    # <id>.interrupted.md from an earlier interrupted attempt survived FOREVER
    # once the retry succeeded via the direct channel (nothing else ever revisits
    # a head once it commits clean). The landed-check-success path must GC it too.
    s = _store(tmp_path)
    q = s.send(sender="alpha", recipient="beta", kind="question", body="q?",
               meta={"request_id": "q-direct"})
    live = reply_transport.reply_draft_path(s, "beta", q.id)
    preserved = live.with_suffix(".interrupted.md")
    preserved.parent.mkdir(parents=True, exist_ok=True)
    preserved.write_text("earlier partial progress", encoding="utf-8")

    def drive(rec):
        # the child answers directly via the bus, writing NO draft this turn.
        s.send(sender="beta", recipient="alpha", body="direct answer",
               meta={"in_reply_to": q.id, "request_id": "q-direct"})
        return True

    loop.run_loop(s, "beta", drive, clock=lambda: 0.0, sleep=lambda d: None,
                  max_turns=1)
    assert [m.body for m in _reply_inbox(s, "alpha")] == ["direct answer"]
    assert not preserved.exists()          # GC'd, not left to linger forever


def test_clean_turn_with_no_draft_and_no_interruption_history_never_scans(
    tmp_path, monkeypatch,
) -> None:
    # P2-6 cost guard: a plain clean turn with NO preserved .interrupted.md sibling
    # must not pay the landed-reply store scan at all (cheap is_file() check first).
    s = _store(tmp_path)
    s.send(sender="alpha", recipient="beta", kind="question", body="q?",
           meta={"request_id": "q-plain"})
    scanned = {"n": 0}
    real_landed = reply_transport.landed_reply_exists

    def counting_landed(*args, **kwargs):
        scanned["n"] += 1
        return real_landed(*args, **kwargs)

    monkeypatch.setattr(reply_transport, "landed_reply_exists", counting_landed)
    loop.run_loop(s, "beta", lambda rec: True, clock=lambda: 0.0,
                  sleep=lambda d: None, max_turns=1)
    assert scanned["n"] == 0


def test_message_on_review_thread_gets_no_draft_channel(tmp_path) -> None:
    # PR #127 connector P2: a kind=message on a review-request thread (e.g.
    # a needs-info answer) owes a TYPED review-result next — the draft
    # channel would commit the turn with a kind=message while the typed
    # response stays owed.
    s = _store(tmp_path)
    s.send(sender="beta", recipient="alpha", kind="review-request",
           body="please review", meta={"request_id": "rq-77"})
    s.send(sender="alpha", recipient="beta", kind="message",
           body="needs-info answer: here is the context",
           meta={"request_id": "rq-77"})
    seen: list[dict] = []

    def drive(rec):
        seen.append(rec)
        return True

    loop.run_loop(s, "beta", drive, clock=lambda: 0.0, sleep=lambda d: None,
                  max_turns=1)
    assert seen and "reply_draft" not in seen[0]


def test_publish_exception_preserves_the_draft(tmp_path, monkeypatch) -> None:
    # PR #127 connector P2: a valid draft whose publication fails on an
    # operational error (lock timeout, I/O) must not vanish silently while
    # the turn commits — it is preserved as an observable .refused.md.
    s = _store(tmp_path)
    q = s.send(sender="alpha", recipient="beta", kind="question", body="q?",
               meta={"request_id": "q-lockfail"})

    def boom(**kwargs):
        raise OSError("publication lock timeout")

    monkeypatch.setattr(s, "send_operation", boom)

    def drive(rec):
        Path(rec["reply_draft"]["path"]).write_text("good answer", encoding="utf-8")
        return True

    loop.run_loop(s, "beta", drive, clock=lambda: 0.0, sleep=lambda d: None,
                  max_turns=1)
    assert _reply_inbox(s, "alpha") == []
    refused = reply_transport.reply_draft_path(s, "beta", q.id).with_suffix(".refused.md")
    assert refused.exists()
    assert refused.read_text(encoding="utf-8") == "good answer"


# ---------------------------------------- #162: the refusal REASON is no longer discarded


def _reason_path_for(s, agent, inbound_id) -> Path:
    return reply_transport.reply_draft_path(s, agent, inbound_id).with_suffix(
        ".refused.reason.txt")


def test_refusal_reason_sidecar_for_operational_exception(tmp_path, monkeypatch) -> None:
    # #162 class (a)/(b): an operational failure inside send_operation (lock
    # timeout, I/O) must leave a diagnosable reason beside the preserved draft,
    # not just the bytes - reply_transport.py's own except-Exception no longer
    # discards the exception.
    s = _store(tmp_path)
    q = s.send(sender="alpha", recipient="beta", kind="question", body="q?")

    def boom(**kwargs):
        raise TimeoutError("wrapper operation publication lock timed out after 10.0s")

    monkeypatch.setattr(s, "send_operation", boom)

    def drive(rec):
        Path(rec["reply_draft"]["path"]).write_text("good answer", encoding="utf-8")
        return True

    loop.run_loop(s, "beta", drive, clock=lambda: 0.0, sleep=lambda d: None,
                  max_turns=1)
    reason = _reason_path_for(s, "beta", q.id)
    assert reason.exists()
    text = reason.read_text(encoding="utf-8")
    assert "TimeoutError" in text
    assert "lock timed out" in text


def test_refusal_reason_sidecar_for_validation_error(tmp_path, monkeypatch) -> None:
    # #162 class (a): a ValueError raised by send_operation's own validators
    # (nonce/digest/roster conflicts) is a DIFFERENT exception class than an
    # operational failure - the sidecar preserves which one, verbatim.
    s = _store(tmp_path)
    q = s.send(sender="alpha", recipient="beta", kind="question", body="q?")

    def boom(**kwargs):
        raise ValueError("operation nonce was already used with a different payload")

    monkeypatch.setattr(s, "send_operation", boom)

    def drive(rec):
        Path(rec["reply_draft"]["path"]).write_text("good answer", encoding="utf-8")
        return True

    loop.run_loop(s, "beta", drive, clock=lambda: 0.0, sleep=lambda d: None,
                  max_turns=1)
    text = _reason_path_for(s, "beta", q.id).read_text(encoding="utf-8")
    assert text == "ValueError: operation nonce was already used with a different payload"


def test_refusal_reason_sidecar_for_oversize_draft(tmp_path) -> None:
    # #162 class (c): no exception is raised for an oversize draft (it's
    # rejected by read_reply_draft's own size check) - the sidecar must still
    # explain WHY, diagnostic-only, never changing read_reply_draft's contract.
    s = _store(tmp_path)
    q = s.send(sender="alpha", recipient="beta", kind="question", body="q?")

    def drive(rec):
        Path(rec["reply_draft"]["path"]).write_text(
            "x" * (reply_transport.MAX_DRAFT_BYTES + 1), encoding="utf-8")
        return True

    loop.run_loop(s, "beta", drive, clock=lambda: 0.0, sleep=lambda d: None,
                  max_turns=1)
    text = _reason_path_for(s, "beta", q.id).read_text(encoding="utf-8")
    assert "over the" in text and "byte bound" in text


def test_refusal_reason_sidecar_for_empty_draft(tmp_path) -> None:
    # #162 class (e): a whitespace-only draft.
    s = _store(tmp_path)
    q = s.send(sender="alpha", recipient="beta", kind="question", body="q?")

    def drive(rec):
        Path(rec["reply_draft"]["path"]).write_text("   \n\t", encoding="utf-8")
        return True

    loop.run_loop(s, "beta", drive, clock=lambda: 0.0, sleep=lambda d: None,
                  max_turns=1)
    text = _reason_path_for(s, "beta", q.id).read_text(encoding="utf-8")
    assert text == "draft is empty (whitespace-only)"


def test_refusal_reason_sidecar_for_undecodable_draft(tmp_path) -> None:
    # #162 class (d): a draft that isn't valid UTF-8.
    s = _store(tmp_path)
    q = s.send(sender="alpha", recipient="beta", kind="question", body="q?")

    def drive(rec):
        Path(rec["reply_draft"]["path"]).write_bytes(b"\xff\xfe not valid utf-8 \x80\x81")
        return True

    loop.run_loop(s, "beta", drive, clock=lambda: 0.0, sleep=lambda d: None,
                  max_turns=1)
    text = _reason_path_for(s, "beta", q.id).read_text(encoding="utf-8")
    assert text.startswith("draft unreadable:")


def test_successful_publish_leaves_no_reason_sidecar(tmp_path) -> None:
    # Negative case: a normal, successful draft delivery must not leave any
    # #162 artifact behind - the sidecar is refusal-only.
    s = _store(tmp_path)
    q = s.send(sender="alpha", recipient="beta", kind="question", body="q?")

    def drive(rec):
        Path(rec["reply_draft"]["path"]).write_text("good answer", encoding="utf-8")
        return True

    loop.run_loop(s, "beta", drive, clock=lambda: 0.0, sleep=lambda d: None,
                  max_turns=1)
    assert len(_reply_inbox(s, "alpha")) == 1
    assert not _reason_path_for(s, "beta", q.id).exists()


def test_lock_timeout_during_publish_leaves_no_partial_message(tmp_path, monkeypatch) -> None:
    # #162 review ask: a TimeoutError raised inside send_operation must not
    # produce a "total failure" notice while a PARTIAL artifact (an actually-
    # published message) exists on disk. Traced send_operation's own body
    # (store.py): the exclusive lock on operation-publication.lock is
    # acquired BEFORE anything is written - _record_operation_intent_locked
    # and self.send() both run INSIDE the `with self._exclusive_lock(...)`
    # block. A TimeoutError can therefore only originate from ACQUIRING that
    # lock, which happens before the `with` block's body ever runs - by
    # construction, no intent record and no message can exist yet when this
    # exception fires. This test documents that property directly (the
    # dispatch's own "if it does not [have a partial-write path], a test that
    # documents the all-or-nothing property is enough"), rather than
    # asserting it can never regress from inside send_operation itself.
    s = _store(tmp_path)
    q = s.send(sender="alpha", recipient="beta", kind="question", body="q?")

    real_exclusive_lock = s._exclusive_lock

    def timing_out_lock(lock, *, timeout=10.0, **kwargs):
        if lock.name == "operation-publication.lock":
            raise TimeoutError(f"timed out waiting for {lock}")
        return real_exclusive_lock(lock, timeout=timeout, **kwargs)

    monkeypatch.setattr(s, "_exclusive_lock", timing_out_lock)

    def drive(rec):
        Path(rec["reply_draft"]["path"]).write_text("good answer", encoding="utf-8")
        return True

    loop.run_loop(s, "beta", drive, clock=lambda: 0.0, sleep=lambda d: None,
                  max_turns=1)
    # No message was published at all - not a partial artifact, not a full one.
    assert _reply_inbox(s, "alpha") == []
    assert list(s.messages_dir.glob("*.json")) == [
        p for p in s.messages_dir.glob("*.json") if p.stem == q.id
    ]
    text = _reason_path_for(s, "beta", q.id).read_text(encoding="utf-8")
    assert "TimeoutError" in text


# ---------------------------------------- #202 D5: preserve the interrupted draft

def test_interrupted_draft_never_published_and_gcd_on_clean_no_reply_commit(
    tmp_path,
) -> None:
    # #202 D5: attempt 1 writes a partial draft and is INTERRUPTED (watchdog kill);
    # the retry preserves it at <id>.interrupted.md (the rejoin names it) while the
    # LIVE path stays clear - so the preserved bytes can never be published.
    #
    # #7-fix-7: this clean retry writes no live draft and sends no direct reply
    # (a freeform message may owe no reply at all) - once it COMMITS, the
    # preserved sibling is moot (nothing else will ever revisit this head) and
    # must be GC'd, not left on disk forever.
    s = _store(tmp_path)
    q = s.send(sender="alpha", recipient="beta", kind="question", body="q?",
               meta={"request_id": "q-interrupted"})
    attempts = {"n": 0}

    def drive(rec):
        attempts["n"] += 1
        if attempts["n"] == 1:
            Path(rec["reply_draft"]["path"]).write_text(
                "partial progress", encoding="utf-8")
            return loop.DriveOutcome(
                ok=False, failure_class=loop.CLASS_AMBIGUOUS,
                summary="turn watchdog killed hung tool descendant",
                interrupted=True, interruption_kind="turn_watchdog")
        return True                      # clean retry, no draft written

    loop.run_loop(s, "beta", drive, clock=lambda: 0.0, sleep=lambda d: None,
                  max_turns=1, max_polls=4, k_poison=0, k_escalate=0,
                  interruption_redrive_seconds=0.0)
    assert attempts["n"] >= 2
    live = reply_transport.reply_draft_path(s, "beta", q.id)
    preserved = live.with_suffix(".interrupted.md")
    assert not preserved.exists()                # GC'd once the clean retry committed
    assert not live.exists()                     # live path clear for the retry
    assert _reply_inbox(s, "alpha") == []        # preserved copy never publishes
    assert s.cursor("beta") == q.id              # the clean retry still committed


def test_non_interrupted_failed_attempt_draft_is_still_deleted(tmp_path) -> None:
    # #202 D5 (the other half): an ordinary NON-interrupted failure keeps today's
    # delete - no .interrupted.md sibling appears (that suffix means "interrupted").
    s = _store(tmp_path)
    q = s.send(sender="alpha", recipient="beta", kind="question", body="q?",
               meta={"request_id": "q-ordinary"})
    attempts = {"n": 0}

    def drive(rec):
        attempts["n"] += 1
        if attempts["n"] == 1:
            Path(rec["reply_draft"]["path"]).write_text("partial", encoding="utf-8")
            return loop.DriveOutcome(ok=False, failure_class=loop.CLASS_INFRA,
                                     summary="killed mid-write")
        return True

    loop.run_loop(s, "beta", drive, clock=lambda: 0.0, sleep=lambda d: None,
                  max_turns=1, max_polls=4, k_poison=0, k_escalate=0)
    assert attempts["n"] >= 2
    live = reply_transport.reply_draft_path(s, "beta", q.id)
    assert not live.exists()
    assert not live.with_suffix(".interrupted.md").exists()


def test_preserve_interrupted_draft_pre_unlinks_the_target(tmp_path) -> None:
    # Windows rename-over-existing throws: a stale preserved copy from an earlier
    # interruption must be unlinked first (mirrors preserve_refused_draft).
    d = tmp_path / "drafts"
    d.mkdir()
    live = d / "m-1.md"
    live.write_text("new partial", encoding="utf-8")
    stale = d / "m-1.interrupted.md"
    stale.write_text("old preserved copy", encoding="utf-8")
    out = reply_transport.preserve_interrupted_draft(live)
    assert out == stale
    assert stale.read_text(encoding="utf-8") == "new partial"
    assert not live.exists()


# ------------------------------------------------------- cold-review FIX 6: GC

def test_interruption_budget_exhausted_dispose_keeps_the_preserved_draft(tmp_path) -> None:
    # cold-review FIX 6 originally GC'd <id>.interrupted.md on EVERY dispose. #202
    # cold-review P2-3 narrows that: the interruption-budget-exhausted dispose is
    # the ONE case where that sibling IS the final progress evidence for the very
    # interruptions that exhausted the budget - it must be KEPT (not unlinked) so
    # the operator can inspect/requeue with context. See
    # test_ordinary_dispose_still_gcs_the_interrupted_draft (test_wrapper_loop.py)
    # for the still-GC'd ordinary-dispose case.
    #
    # #7-fix-6: the KTH (final, budget-ending) attempt's LIVE draft is NEWER than
    # the sibling preserved from attempt 1 - it must be moved over that older
    # copy before the dispose, so the remedy/operator sees the NEWEST partial
    # work, not the first attempt's stale one.
    s = _store(tmp_path)
    q = s.send(sender="alpha", recipient="beta", kind="question", body="q?",
               meta={"request_id": "q-gc-dispose"})
    attempts = {"n": 0}

    def drive(rec):
        attempts["n"] += 1
        Path(rec["reply_draft"]["path"]).write_text(
            f"partial {attempts['n']}", encoding="utf-8")
        return loop.DriveOutcome(
            ok=False, failure_class=loop.CLASS_AMBIGUOUS,
            summary="turn watchdog killed hung tool descendant",
            interrupted=True, interruption_kind="turn_watchdog")

    loop.run_loop(s, "beta", drive, clock=lambda: 0.0, sleep=lambda d: None,
                  max_polls=4, k_poison=0, k_escalate=0, k_interrupted=2,
                  interruption_redrive_seconds=0.0)
    assert attempts["n"] == 2                  # 1st preserves attempt 1's draft, 2nd hits k_interrupted
    assert s.dead_lettered_count("beta") == 1
    entry = s.list_dead_letters("beta")[0]
    assert entry["last_reason"] == "interruption_budget_exhausted"
    live = reply_transport.reply_draft_path(s, "beta", q.id)
    preserved = live.with_suffix(".interrupted.md")
    assert preserved.is_file()                 # KEPT - the operator's final progress evidence
    assert preserved.read_text(encoding="utf-8") == "partial 2"  # NEWEST attempt's content
    assert not live.exists()                   # the kth attempt's live draft is never left behind


def test_successful_draft_delivery_unlinks_the_preserved_interrupted_draft(tmp_path) -> None:
    # cold-review FIX 6 (the other half): once a real reply lands for a head, an
    # earlier preserved <id>.interrupted.md for that SAME head is moot - GC it so
    # a stale pre-success draft can never be misread as still-pending progress.
    s = _store(tmp_path)
    q = s.send(sender="alpha", recipient="beta", kind="question", body="q?",
               meta={"request_id": "q-gc-deliver"})
    attempts = {"n": 0}

    def drive(rec):
        attempts["n"] += 1
        if attempts["n"] == 1:
            Path(rec["reply_draft"]["path"]).write_text(
                "partial progress", encoding="utf-8")
            return loop.DriveOutcome(
                ok=False, failure_class=loop.CLASS_AMBIGUOUS,
                summary="turn watchdog killed hung tool descendant",
                interrupted=True, interruption_kind="turn_watchdog")
        Path(rec["reply_draft"]["path"]).write_text("the real answer", encoding="utf-8")
        return True

    loop.run_loop(s, "beta", drive, clock=lambda: 0.0, sleep=lambda d: None,
                  max_turns=1, max_polls=4, k_poison=0, k_escalate=0,
                  interruption_redrive_seconds=0.0)
    assert attempts["n"] == 2
    preserved = reply_transport.reply_draft_path(s, "beta", q.id).with_suffix(".interrupted.md")
    assert not preserved.exists()              # GC'd once the real reply landed
    (msg,) = _reply_inbox(s, "alpha")
    assert msg.body == "the real answer"


# ---------------------------------------------------------- stray-draft audit

def test_stray_reply_drafts_finds_orphans_excludes_sidecars_and_current(tmp_path) -> None:
    # #wrapper-reply-channels increment C: a bare <id>.md is a LIVE,
    # never-delivered draft; every sidecar suffix (.refused.md/.reason.txt,
    # .superseded.md, .interrupted.md) is an already-accounted-for outcome,
    # not silent loss - and the CURRENT turn's own id is never "stray"
    # relative to itself.
    s = _store(tmp_path)
    directory = reply_transport.reply_draft_dir(s, "beta")
    directory.mkdir(parents=True)
    (directory / "old-1.md").write_text("orphaned answer 1", encoding="utf-8")
    (directory / "old-2.md").write_text("orphaned answer 2", encoding="utf-8")
    (directory / "current.md").write_text("this turn's own live draft", encoding="utf-8")
    (directory / "old-3.refused.md").write_text("x", encoding="utf-8")
    (directory / "old-3.refused.reason.txt").write_text("x", encoding="utf-8")
    (directory / "old-4.superseded.md").write_text("x", encoding="utf-8")
    (directory / "old-5.interrupted.md").write_text("x", encoding="utf-8")

    strays = reply_transport.stray_reply_drafts(s, "beta", exclude_id="current")
    assert sorted(p.stem for p in strays) == ["old-1", "old-2"]

    # No exclude_id (e.g. a health-tick scan unrelated to any specific turn):
    # "current" now counts too - the caller decides what "current" means.
    all_live = reply_transport.stray_reply_drafts(s, "beta")
    assert sorted(p.stem for p in all_live) == ["current", "old-1", "old-2"]


def test_report_stray_reply_drafts_notifies_once_but_keeps_reporting(tmp_path) -> None:
    # First scan: notifies the lead once per orphan and returns a warning
    # label per orphan. Second scan (nothing changed): the SAME warnings
    # still come back (an ongoing stray is still a live problem), but no
    # second notice fires - re-notifying every tick for the same
    # never-cleaned file would be noise, not signal.
    s = _store(tmp_path)
    s.set_role("alpha", "lead")            # sole_lead() resolves alpha as the notify target
    directory = reply_transport.reply_draft_dir(s, "beta")
    directory.mkdir(parents=True)
    (directory / "orphan-1.md").write_text("lost answer", encoding="utf-8")

    warnings_1 = loop._report_stray_reply_drafts(s, "beta", {"id": "current-turn"})
    assert warnings_1 == ["stray_reply_draft:orphan-1"]
    (notice,) = [m for m in s.messages_for("alpha") if m.sender == "beta"]
    assert notice.kind == "question" and "stray" in notice.subject
    assert "orphan-1" in notice.body
    assert (notice.meta or {}).get("stray_reply_draft") == "true"

    warnings_2 = loop._report_stray_reply_drafts(s, "beta", {"id": "current-turn"})
    assert warnings_2 == ["stray_reply_draft:orphan-1"]     # still reported
    still_only_one = [m for m in s.messages_for("alpha") if m.sender == "beta"]
    assert len(still_only_one) == 1                          # NOT re-notified


def test_current_turn_delivery_unaffected_by_an_unrelated_past_orphan(tmp_path) -> None:
    # The exact sequence the real call sites use (_deliver_reply_draft then
    # _report_stray_reply_drafts, both keyed off the same record - see
    # run_loop's own commit_gate branch): an orphan left by some EARLIER,
    # already-committed turn (simulated directly on disk, exactly the shape
    # #201's "nothing else ever revisits a head once it commits clean"
    # describes) must be reported WITHOUT disturbing the current turn's own,
    # unrelated delivery.
    s = _store(tmp_path)
    s.set_role("alpha", "lead")
    directory = reply_transport.reply_draft_dir(s, "beta")
    directory.mkdir(parents=True)
    (directory / "orphaned-turn-id.md").write_text(
        "a reply that never got published", encoding="utf-8")

    q = s.send(sender="alpha", recipient="beta", kind="question", body="q?",
               meta={"request_id": "q-unrelated"})
    record = loop._with_reply_draft(
        s, "beta",
        {"id": q.id, "from": "alpha", "kind": "question", "meta": {"request_id": "q-unrelated"}},
    )
    Path(record["reply_draft"]["path"]).write_text(
        "this turn's own answer", encoding="utf-8")

    draft_reason_code = loop._deliver_reply_draft(s, "beta", record)
    warnings = loop._report_stray_reply_drafts(s, "beta", record)

    assert draft_reason_code is None            # a clean publish, no refusal
    assert warnings == ["stray_reply_draft:orphaned-turn-id"]
    # Two messages land: the current turn's own reply, AND the stray-draft
    # notice this same call triggered (alpha is also the notify target here)
    # - assert on the actual reply specifically, not inbox length.
    replies_to_q = [m for m in _reply_inbox(s, "alpha") if m.meta.get("in_reply_to") == q.id]
    (reply,) = replies_to_q
    assert reply.body == "this turn's own answer"
    # The orphan itself is untouched - still there for an operator to inspect,
    # exactly what "leave it, don't lose it" means for this increment.
    assert (directory / "orphaned-turn-id.md").read_text(encoding="utf-8") == (
        "a reply that never got published")


def test_stray_reply_drafts_skips_superseded_live_draft(tmp_path) -> None:
    # #258 unit: a live ``<id>.md`` that has a ``.superseded.md`` sibling is
    # the deliberate task-kind race trace (increment A), NOT an orphan - the
    # scan must skip it. A bare ``<id>.md`` with no sidecar in the SAME
    # directory is still a genuine stray.
    s = _store(tmp_path)
    directory = reply_transport.reply_draft_dir(s, "beta")
    directory.mkdir(parents=True)
    (directory / "old-6.md").write_text("superseded draft", encoding="utf-8")
    (directory / "old-6.superseded.md").write_text("superseded note", encoding="utf-8")
    (directory / "old-1.md").write_text("a true orphan", encoding="utf-8")

    strays = reply_transport.stray_reply_drafts(s, "beta")
    assert [p.stem for p in strays] == ["old-1"]   # old-6 skipped, old-1 is stray
    # The sidecar itself is never a stray candidate (second suffix).
    assert all(p.stem not in ("old-6", "old-6.superseded") for p in strays)


def test_stray_scan_skips_superseded_task_draft_end_to_end(tmp_path) -> None:
    # #258 end-to-end race: a task turn answered via CLI leaves the LIVE draft
    # + ``.superseded.md`` in place (increment A's deliberate trace, no
    # double-post). On the NEXT turn the stray scan must NOT flag that live
    # draft as an orphan - it is already accounted for. ``_report_...``
    # returns [] and the lead gets no stray notice.
    s = _store(tmp_path)
    s.set_role("alpha", "lead")
    t = s.send(sender="alpha", recipient="beta", kind="task", body="do X",
               meta={"request_id": "tk-258"})

    def drive(rec):
        s.send(sender="beta", recipient="alpha", kind="task-response",
               body="cli answer",
               meta={"in_reply_to": rec["id"], "request_id": "tk-258", "status": "done"})
        Path(rec["reply_draft"]["path"]).write_text(
            "draft answer", encoding="utf-8")
        return True

    loop.run_loop(s, "beta", drive, clock=lambda: 0.0, sleep=lambda d: None,
                  max_turns=1)
    draft_path = reply_transport.reply_draft_path(s, "beta", t.id)
    assert draft_path.is_file()                     # live draft left in place
    assert reply_transport.superseded_sidecar_path(draft_path).is_file()

    # The NEXT turn (a different id): the superseded live draft must NOT be
    # reported as stray, and no notice may reach the lead.
    warnings = loop._report_stray_reply_drafts(s, "beta", {"id": "some-later-turn"})
    assert warnings == []
    stray_notices = [m for m in _reply_inbox(s, "alpha")
                     if (m.meta or {}).get("stray_reply_draft") == "true"]
    assert stray_notices == []


# ------------------- #1280: only a real answer stops the final report

def _run_turn(s: Store, record, during) -> Path:
    """One wrapped turn: ``during`` talks on the bus, then the report is written as the draft."""
    def drive(rec):
        during(rec)
        Path(rec["reply_draft"]["path"]).write_text("final report", encoding="utf-8")
        return True

    loop.run_loop(s, "beta", drive, clock=lambda: 0.0, sleep=lambda d: None, max_turns=1)
    return reply_transport.reply_draft_path(s, "beta", record.id)


def _asked(tmp_path, kind):
    s = _store(tmp_path)
    s.set_role("alpha", "lead")
    return s, s.send(sender="alpha", recipient="beta", kind=kind, body="do X", meta={"request_id": "r-1280"})


@pytest.mark.parametrize("mid", ["question", "note", "message", "progress", "composing"])
@pytest.mark.parametrize("kind", ["task", "question"])
def test_news_sent_during_the_turn_does_not_stop_the_report(tmp_path, kind, mid) -> None:
    s, asked = _asked(tmp_path, kind)
    draft = _run_turn(s, asked, lambda rec: s.send(
        sender="beta", recipient="alpha", kind=mid, body="news", meta={"request_id": "r-1280"}))
    answer = "task-response" if kind == "task" else "message"
    assert [(m.kind, m.body) for m in _reply_inbox(s, "alpha")] == [(mid, "news"), (answer, "final report")]
    assert not draft.exists() and not reply_transport.superseded_sidecar_path(draft).exists()


def test_a_task_that_was_only_accepted_still_gets_its_report(tmp_path) -> None:
    s, asked = _asked(tmp_path, "task")
    draft = _run_turn(s, asked, lambda rec: s.send(
        sender="beta", recipient="alpha", kind="task-response", body="on it",
        meta={"request_id": "r-1280", "in_reply_to": rec["id"], "status": "accepted"}))
    assert [(m.body, m.meta["status"]) for m in _reply_inbox(s, "alpha")] == [
        ("on it", "accepted"), ("final report", "done")]
    assert not draft.exists()


@pytest.mark.parametrize("kind, command", [
    ("question", ["reply"]),
    ("question", ["reply", "--to-request", "r-1280"]),
    ("task", ["reply", "--to-request", "r-1280", "--kind", "task-response", "--meta", "status=done"]),
    ("task", ["send", "--to", "alpha", "--kind", "task-response", "--meta", "request_id=r-1280",
              "--meta", "status=done"]),
    ("task", ["send", "--to", "alpha", "--kind", "task-response", "--meta", "request_id=r-1280",
              "--meta", "status=declined", "--meta", "reason=no"]),
])
def test_an_answer_by_command_is_still_the_only_answer(tmp_path, kind, command) -> None:
    s, asked = _asked(tmp_path, kind)

    def answer(rec):
        assert cli.main(["--root", str(s.root), command[0], "--from", "beta", *command[1:], "-m", "by hand"]) == 0

    _run_turn(s, asked, answer)
    assert [m.body for m in _reply_inbox(s, "alpha")] == ["by hand"]


def test_an_answer_to_a_later_nudge_is_still_the_only_answer(tmp_path) -> None:
    s, asked = _asked(tmp_path, "question")

    def answer(rec):
        s.send(sender="alpha", recipient="beta", kind="message", body="well?", meta={"request_id": "r-1280"})
        assert cli.main(["--root", str(s.root), "reply", "--from", "beta", "-m", "by hand"]) == 0

    _run_turn(s, asked, answer)
    assert [m.body for m in _reply_inbox(s, "alpha")] == ["by hand"]


@pytest.mark.parametrize("opener, kind, status", [
    ("review-request", "review-result", "approved"),
    ("review-request", "review-result", "needs-info"),
    ("proposal", "proposal-response", "countered"),
])
def test_a_typed_answer_counts(tmp_path, opener, kind, status) -> None:
    s, asked = _asked(tmp_path, opener)
    s.send(sender="beta", recipient="alpha", kind=kind, body="verdict",
           meta={"request_id": "r-1280", "status": status})
    record = {"id": asked.id, "from": "alpha", "kind": opener, "meta": asked.meta}
    assert reply_transport.landed_reply_exists(s, agent="beta", record=record)


@pytest.mark.parametrize("kind", ["task", "question"])
def test_the_report_of_a_second_request_under_the_same_number_is_not_lost(tmp_path, kind) -> None:
    s, first = _asked(tmp_path, kind)
    drafts = []

    def drive(rec):
        if rec["id"] == first.id:  # a note, then the same person asks again before this turn has finished
            s.send(sender="beta", recipient="alpha", kind="note", body="news", meta={"request_id": "r-1280"})
            s.send(sender="alpha", recipient="beta", kind=kind, body="do Y", meta={"request_id": "r-1280"})
        drafts.append(Path(rec["reply_draft"]["path"]))
        drafts[-1].write_text("report %d" % len(drafts), encoding="utf-8")
        return True

    loop.run_loop(s, "beta", drive, clock=lambda: 0.0, sleep=lambda d: None, max_turns=2)
    assert [m.body for m in _reply_inbox(s, "alpha")] == ["news", "report 1", "report 2"]
    assert not any(d.exists() for d in drafts)


@pytest.mark.parametrize("meta, stops", [({}, False), ({"verdict": "GO"}, True)], ids=["bare", "verdict-only"])
def test_a_task_response_counts_only_when_it_ends_the_task(tmp_path, meta, stops) -> None:
    s, asked = _asked(tmp_path, "task")
    _run_turn(s, asked, lambda rec: s.send(
        sender="beta", recipient="alpha", kind="task-response", body="so far",
        meta={"request_id": "r-1280", "in_reply_to": rec["id"], **meta}))
    assert [m.body for m in _reply_inbox(s, "alpha")] == ["so far"] + ([] if stops else ["final report"])


@pytest.mark.parametrize("kind", ["task", "question", "message"])
def test_only_the_task_draft_says_that_it_marks_the_task_done(kind) -> None:
    record = {"id": "20260101-000000-000000-aaaa", "from": "alpha", "to": "beta", "kind": kind, "body": "do X",
              "meta": {"request_id": "r-1280"}, "reply_draft": {"path": "draft.md"}}
    text = prompt.assemble_turn_prompt(record, seat="beta")
    assert ("A task draft marks the task done. Write it only when you are finished." in text) == (kind == "task")
