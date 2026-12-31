"""The wrapper-owned listen loop (design C, Phase B): the long-running supervised
process. IDLE on the bus (write_waiting + write_heartbeat + adaptive backoff) until
an inbound message; drive the CLI for ONE turn; COMMIT (advance the cursor) AFTER
the turn (at-least-once - a crash mid-turn re-delivers on restart); return to idle.

The supervisor stays dumb (heartbeat/backoff/kill). The heartbeat stays fresh both
IDLE (here) and DURING a turn (the per-turn engine stamps on progress events), so a
healthy blocked-or-working wrapped agent never looks stale to the supervisor
(Codex flagged this as required).

Pure orchestration: the per-turn ``drive`` callback, the clock, and sleep are
injected, so the loop is unit-testable with a fixture Store and NO real CLI.
"""

from __future__ import annotations

import contextlib
import math
import os
import secrets
import sys
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from pathlib import Path

from agenttalk import attention
from agenttalk import printed_commands as pc
from agenttalk import reply_transport
from agenttalk.store import CursorUnreadable, LockContention, fresh_request_id

from . import draft_proof, missing_answer, recv_api, usage_park

# Failure taxonomy (dead-letter, design q-bfdb1bbc3638). A FAILED drive is
# classified so the loop can tell a POISON message (auto dead-letter at K_poison) from
# a transient INFRA outage (never auto-dead-letter - retry under backoff; escalate at
# K_escalate) from an AMBIGUOUS failure (escalate AND dead-letter at K_escalate, the
# misclassified-poison escape hatch) from CONFIG_BLOCKED (deterministic local exec/config
# denial: escalate once, park the head, never commit/dead-letter/retry-storm).
CLASS_POISON = "poison_eligible"
# #857: Codex's own session file ended this turn with exactly cyber_policy: set aside at the first failure.
SAFETY_REFUSAL = "the provider refused this request for safety reasons (cyber_policy)"
CLASS_INFRA = "known_global_infra"
CLASS_AMBIGUOUS = "ambiguous_or_unknown"
CLASS_CONFIG_BLOCKED = "config_blocked"
CLASS_INFRA_RETRY_EXHAUSTED = "infra_retry_exhausted"
# A TRANSIENT, operator-resolvable gateway HOLD surfaced at mint time (a held/unresolved
# OVH ledger, a clock rollback awaiting reconcile - any LedgerHold): no child spawned, no
# spend. Distinct from CONFIG_BLOCKED (a DURABLE local denial that sticky-parks and never
# re-drives) and from INFRA (which dead-letters at the infra-exhaustion backstop and withholds
# the heartbeat). A held head is parked WITHOUT persisting an attempt (no counter climbs -> no
# ceiling trips -> NEVER dead-lettered) yet re-drives every poll, so the worker self-heals the
# instant the operator clears the hold. See _hold_park + the failed-turn branch below (#62).
CLASS_GATEWAY_HELD = "gateway_held"
# A message PARKED on a provider usage limit (usage_park): kept at the head, never retried
# on a timer, never disposed. Its own word - never "config_blocked".
CLASS_USAGE_LIMIT = usage_park.CLASS_USAGE_LIMIT
CONNECTION_OUTAGE_LIMIT_SECONDS = 2 * 60 * 60

# #205: the classifier summary prefix for a child that produced NO turn-start and NO
# model output before exiting (run._classify_drive_failure's last-resort branch, e.g. a
# codex child refusing a non-git/untrusted workspace before it emits a single stream
# event). ONE such result stays AMBIGUOUS (a transient host hiccup must not park a
# healthy seat). A SECOND CONSECUTIVE one on the same head, at least
# NEVER_STARTED_PROMOTION_MIN_ELAPSED_SECONDS after the first (cold-review FIX 2: two
# 0.3-2.0s-apart fail_sleep samples are NOT evidence of determinism - a transient auth
# refresh / CLI update banner / AV lock must not permanently park a healthy seat), is
# deterministic: the loop promotes it to CLASS_CONFIG_BLOCKED and escalates once via
# _park_config_blocked. Unlike CLASS_GATEWAY_HELD/_hold_park's #62 self-healing
# re-probe (which clears its attempt and re-drives every poll), a config_blocked park
# lasts until restart so a setup failure cannot use up all 20 tries in one run.
NEVER_STARTED_SUMMARY_PREFIX = "turn never started"
NEVER_STARTED_REMEDY = (
    "child CLI never started; check: workspace is a git repo / trusted directory, "
    "CLI auth, executable path")
# #205 (cold-review FIX 2): the minimum time that must have elapsed since the FIRST
# never-started failure before a second consecutive one is trusted as deterministic
# rather than a transient hiccup landing ~seconds apart under fail_sleep (0.3-2.0s).
NEVER_STARTED_PROMOTION_MIN_ELAPSED_SECONDS = 60.0


def _is_never_started_failure(failure_class: object, summary: object) -> bool:
    """True iff a failure result carries the never-started AMBIGUOUS signature.

    connector P2 (final head): the canonical signature is only ever produced at
    the START of the summary (run.py's _classify_drive_failure). An ambiguous
    diagnostic that merely EMBEDS the words (e.g. child stderr echoed into
    "terminal failure, unrecognized cause: ...") must not count - repeated, it
    would promote to a sticky config_blocked park with the WRONG remedy for a
    child that did start and failed for an unrelated reason.
    """
    return (failure_class == CLASS_AMBIGUOUS and isinstance(summary, str)
            and summary.startswith(NEVER_STARTED_SUMMARY_PREFIX))


# The continuous loop's idle-heartbeat cadence AND the #202 D2 backoff chunk size.
# Named so the launch validation (cli) can enforce the load-bearing invariant
# heartbeat_interval < stuck_after: the chunked backoff stamps once per chunk, so
# a wrapper deliberately backing off can never look stale to the supervisor.
HEARTBEAT_INTERVAL_SECONDS = 10.0

# #202 D3: dead-letter reason for a head whose turns were repeatedly killed by the
# turn watchdog (k_interrupted consecutive turn_watchdog interruptions).
INTERRUPTION_BUDGET_EXHAUSTED = "interruption_budget_exhausted"

# #202 D2 (cold-review FIX 1): hard cap on the ANY-KIND interruption backoff
# (base x 2^(n-1)). n = interrupted_consecutive is bounded by k_interrupted ONLY
# for turn_watchdog kills; crash_mid_turn's cause is unobserved, so its disposal
# ceiling stays k_escalate (default 20) - and an infra-dominant crash history
# evades even THAT ceiling (_infra_dominant keeps retrying through a sustained
# outage instead of disposing). Left uncapped, n=10 demands an 8.5h sleep and
# n=19 demands ~182 DAYS, all while the chunked stamp reads the wrapper as
# healthy - a single interrupted head would head-of-line block the whole seat's
# queue for that long. Capped, a runaway counter degrades to "very slow"
# instead of "effectively never".
INTERRUPTION_BACKOFF_CAP_SECONDS = 900.0

# #154: store lock contention (store.LockContention - another live holder kept a
# lock past its acquisition deadline) is retried IN PLACE, one idempotent store
# step at a time, and only at the named phases below: never by re-running the
# loop iteration, so a completed turn is never re-driven. Every other lock
# failure (access denial, unsafe generation change, lock-order inversion, a
# lost lease) keeps propagating exactly as before.
LOCK_CONTENTION_PHASE_ADMISSION = "admission"        # before any drive() this poll
LOCK_CONTENTION_PHASE_PUBLICATION = "publication"    # the completed turn's draft
LOCK_CONTENTION_PHASE_FINALIZATION = "finalization"  # retention + cursor commit
# Health reason (existing STATE_RATE_LIMITED_OR_OUTAGE state) while contended.
LOCK_CONTENTION_REASON = "store_lock_contention"
# Backoff between attempts: base x 2^(n-1) with equal jitter, capped at the
# heartbeat cadence. Each attempt has already waited out the lock's own timeout
# (10 s by default), and the loop stamps before every backoff sleep and after
# every lost part of a longer wait, so a
# contended wrapper never reads as stale to the supervisor.
LOCK_CONTENTION_BACKOFF_BASE_SECONDS = 0.5
LOCK_CONTENTION_BACKOFF_CAP_SECONDS = HEARTBEAT_INTERVAL_SECONDS
# The bound: after this many consecutive contended attempts on one step the loop
# emits ONE durable diagnostic for the episode (and keeps retrying, visibly).
LOCK_CONTENTION_DIAGNOSTIC_AFTER_ATTEMPTS = 6
_CONTENTION_JITTER = secrets.SystemRandom()


def _contention_backoff(attempt: int) -> float:
    """Equal-jitter backoff for the ``attempt``-th consecutive contended try."""
    ceiling = min(
        LOCK_CONTENTION_BACKOFF_CAP_SECONDS,
        LOCK_CONTENTION_BACKOFF_BASE_SECONDS * (2.0 ** min(max(attempt, 1) - 1, 16)),
    )
    return ceiling / 2.0 + _CONTENTION_JITTER.uniform(0.0, ceiling / 2.0)


def _read_position_patiently(step, beat, sleep, clock=time.monotonic):
    start, waited = None, 0
    while True:
        try:
            return step()
        except CursorUnreadable as exc:
            start = clock() if start is None else start
            if not exc.busy or max(waited, clock() - start) >= 30:
                raise
        with contextlib.suppress(LockContention):
            beat()
        sleep(1)
        waited += 1


def _gc_attempts(store, agent):
    with contextlib.suppress(CursorUnreadable):
        store.gc_attempts_below(agent, store.cursor(agent))


class _InPlaceGate:
    """#154 F2: a commit-gate view whose every call is ONE gate operation retried
    in place on identifiable contention (``retry`` is the loop's _await_lock,
    ``adapt`` its _gate_step). Non-callable attributes pass straight through."""

    def __init__(self, gate, retry, adapt, phase: str) -> None:
        self._gate = gate
        self._retry = retry
        self._adapt = adapt
        self._phase = phase

    def __getattr__(self, name: str):
        member = getattr(self._gate, name)
        if not callable(member):
            return member

        def call(*args, **kwargs):
            return self._retry(self._phase, self._adapt(member), *args, **kwargs)
        return call


def _interruption_remedy(agent: str, head_id: object, *, k: int, kind: str,
                         budget_seconds: float | None,
                         preserved_draft: Path | None = None) -> str:
    """The operator remedy carried by the k_interrupted escalation (#202 D3).

    #202 cold-review P2-3: when a preserved ``<id>.interrupted.md`` sibling exists
    for this head (the last thing the child managed to write before the FINAL kill
    that exhausted the budget), name its path here - the dead-letter dispose that
    follows now KEEPS that file (see ``_dispose``) specifically so the operator has
    something to inspect/requeue with context, and the remedy must say where."""
    budget = (f" after {budget_seconds:.0f}s each"
              if isinstance(budget_seconds, (int, float)) else "")
    remedy = (f"this message's turns were killed {k} times by {kind}{budget}; "
              f"raise turn_watchdog.turn_elapsed_seconds for {agent}, split the task, "
              "or inspect it first and decide whether to send it again (the requeue command refuses, and says "
              "why, when the message cannot be retried). Requeue it once: "
              "`" + pc.cmd("agenttalk dead-letter show --agent {a} --id {i}", a=agent, i=head_id) + "`, then `"
              + pc.cmd("agenttalk dead-letter requeue --agent {a} --id {i}", a=agent, i=head_id)
              + "`; to resend it deliberately when allowed, add --again --reason TEXT")
    if preserved_draft is not None:
        remedy += f"; the last preserved partial progress is at: {pc.line(str(preserved_draft))}"
    return remedy


@dataclass(frozen=True)
class DriveOutcome:
    """The normalized result of one ``drive(record)`` turn. ``ok`` True = the turn
    completed cleanly; otherwise ``failure_class`` is one of the CLASS_* constants and
    ``summary`` is a short diagnostic. A bare ``bool`` returned by a drive is normalized
    (:func:`_as_outcome`): True = ok, False = a poison-eligible failure (the default, so a
    deterministic always-False drive dead-letters at K_poison - the v0.30.0 regression)."""
    ok: bool
    failure_class: str | None = None
    summary: str = ""
    child_output_tail: dict | None = None
    bus_action_attempted: bool = False
    bus_action_infra: bool = False
    bus_action_rejected: bool = False
    context_delivered: bool = False
    # #202 D1: a SELF-INFLICTED interruption (the per-turn watchdog killed the
    # child's tree) is a first-class fact - set structurally at every make_drive
    # failure-return site under sig["watchdog"], never sniffed from the summary
    # (the resume branches rewrite summaries). Kind: "turn_watchdog".
    interrupted: bool = False
    interruption_kind: str | None = None
    # A failure the drive can PROVE is a provider usage limit (usage_park.FACT_USAGE_LIMIT),
    # carried BESIDE the unchanged class: only the legacy continuous failure branch reads
    # it, and only when stopping retries at a limit is on. ``limit_window`` is the proven
    # window name; ``limit_reset_epoch`` the stated reset (whole seconds since 1970), which
    # the loop checks against its own clock before it trusts it.
    limit_fact: str | None = None
    limit_window: str | None = None
    limit_reset_epoch: int | None = None
    limit_provider: str | None = None
    # The two cool-down facts (usage_park.FACT_OVERLOADED / FACT_THROTTLED) ride in ``limit_fact``
    # too, with no window and no reset; ``limit_detail`` is the closed detail word health already
    # records for that cause, or None when the closed vocabulary has no fitting one.
    limit_detail: str | None = None
    # #1257: a reply, send or escalate the CLI refused for a known mistake before writing anything, as wrap's drive
    # read it from the command's real exit status and output ({"command": verb, "kind": kind}); None for any other
    # failure. Never parsed back out of ``summary``, whose text the output can imitate.
    bus_refusal: dict | None = None


def _as_outcome(ret: object) -> DriveOutcome:
    if isinstance(ret, DriveOutcome):
        return ret
    if ret:
        return DriveOutcome(ok=True)
    return DriveOutcome(ok=False, failure_class=CLASS_POISON, summary="drive returned False")


# #201 wrapper-owned reply delivery (freeform path). Kinds whose natural
# reply is a plain message get a wrapper-declared draft file the child can
# answer through with nothing but its structured Write tool — the fix for
# seats whose harness statically rejects or approval-gates shell commands.
# `wake` is included: it is an ordinary driven kind whose wk- request id is
# minted precisely so a plain message reply can correlate.
#
# `task` is included (#wrapper-reply-channels increment A, fixing the field
# bug where a task-kind draft written out of message-kind habit sat
# unpublished — loop.py never decorated `record["reply_draft"]` for this
# kind, so a child that wrote to the deterministic draft path anyway had no
# indication its reply never landed). Publication uses
# `reply_transport.draft_reply_kind_for` to pick `task-response` rather than
# the plain `message` every other kind here gets.
#
# `review-request`/`proposal` remain excluded: their typed responses need
# evidence/status meta (see `gates.validate_review_result_evidence`) the
# draft channel still cannot carry, so decorating them would let a draft
# close the thread with the wrong kind. `task-response`'s own optional
# `status` meta has the same gap (a draft-published task-response can never
# carry it — see reply_transport.DRAFT_REPLY_KIND's own docstring) but,
# unlike review-result, a status-less task-response is an ALREADY-VALID
# reply shape (`gates.validate_response_status` treats a missing status as
# merely non-terminal, not invalid) — the same limitation a bare CLI
# `agenttalk reply --kind task-response` (no `--meta status=...`) already
# has today. See STEP-WRAPPER-REPLY-CHANNELS-A.md for the full enumeration
# of what threads.py's ball-tracking does with a status-less task-response.
_REPLY_DRAFT_KINDS = frozenset({"question", "message", "wake", "task"})


def _interrupted_draft_path(store, agent: str, msg_id: object) -> Path | None:
    """The preserved-progress sibling #202 D5 writes for an interrupted attempt's
    draft, or None when ``msg_id`` cannot name one. Shared by the write side
    (_with_reply_draft), the GC-on-deliver side (_deliver_reply_draft), and the
    GC-on-dispose side (_run_continuous._dispose) so a stale preserved copy never
    outlives the head it was recovered for (cold-review FIX 6)."""
    if not isinstance(msg_id, str) or not msg_id:
        return None
    return reply_transport.reply_draft_path(store, agent, msg_id).with_suffix(".interrupted.md")


def _with_reply_draft(store, agent: str, record: dict) -> dict:
    """Decorate a freeform (no-admission) record with its declared draft path."""
    if record.get("kind") not in _REPLY_DRAFT_KINDS:
        return record
    inbound_id = record.get("id")
    if not isinstance(inbound_id, str) or not inbound_id:
        return record
    if record.get("from") == agent:
        return record
    # A consult reply must echo consult=true + round meta the draft channel
    # cannot carry yet — offering the channel would give the child two
    # contradictory instructions and silently break consult round tracking.
    record_meta = record.get("meta") if isinstance(record.get("meta"), dict) else {}
    if record_meta.get("consult"):
        return record
    # A challenge verdict must carry typed meta (challenge, verdict, confidence,
    # basis, exposed, minutes) the body-only draft channel cannot carry either;
    # a draft-published verdict would reach the requester without it and count
    # as unassessed. Match the question marker exactly: dispatches reuse the
    # `challenge` key for a request-id reference, and those keep the channel.
    if reply_transport.is_challenge_question(record):
        return record
    # A kind=message arriving on a review-request/proposal thread (e.g. the
    # author's answer to a needs-info review-result) owes a TYPED response
    # next — publishing a draft as kind=message would commit the turn while
    # the typed response stays owed (PR #127 connector P2).
    thread_rid = record_meta.get("request_id")
    if record.get("kind") == "message" and isinstance(thread_rid, str) and thread_rid:
        opener = reply_transport.thread_opener_kind(
            store, agent=agent, request_id=thread_rid,
        )
        if opener in ("review-request", "proposal"):
            return record
    path = reply_transport.reply_draft_path(store, agent, inbound_id)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        # Bind the draft to THIS attempt: a failed prior attempt may have left
        # a partial draft at the same deterministic path, and a later clean
        # turn that never overwrites it must not publish those stale bytes as
        # the authoritative answer (PR #127 connector P1).
        # #202 D5: when the PREVIOUS attempt was interrupted, that leftover is the
        # child's recoverable progress - preserve it as <id>.interrupted.md (the
        # rejoin names it; a failed rename falls through to today's delete). The
        # live path is cleared either way, so the preserved copy never publishes.
        # cold-review FIX 5: _run_continuous has a persisted ledger (last_interrupted
        # on the attempt record), but _run_one_shot is LEDGER-LESS - its previous
        # interruption rides ONLY the in-memory ``interrupted_redelivery`` decoration
        # the one-shot loop places on the record before calling here. Without this
        # second gate the ledger read is always empty for one-shot and the draft is
        # unconditionally deleted, even while the rejoin still says "prefer resuming".
        prev = store.attempt_record(agent, inbound_id) or {}
        # #1302: only a watchdog stop uses .interrupted.md, which is removed once the message is done. A stopped
        # wrapper may have left a finished report, so that one is kept under the .earlier name.
        watchdog = "turn_watchdog" in (prev.get("last_interrupted") and prev.get("last_interruption_kind"),
                                       (record.get("interrupted_redelivery") or {}).get("kind"))
        # The interruption warning stays on the record: the rejoin checks proof before it names a saved draft.
        if path.is_file() and not (watchdog and reply_transport.preserve_interrupted_draft(path)):
            if not reply_transport.keep_earlier_draft(path):  # #1302: never at the cost of the new answer
                print(f"agenttalk wrap: could not keep the earlier draft {pc.line(str(path))}", file=sys.stderr)
                if prev.get("park_detail") == "connection":
                    raise RuntimeError("could not keep the connection retry's earlier draft")
        path.unlink(missing_ok=True)
    except OSError:
        return record
    decorated = dict(record)
    decorated["reply_draft"] = {"path": str(path)}
    for kept in sorted(path.parent.glob(f"{inbound_id}.earlier*.md")):  # the file carries the notice until done
        digest = reply_transport._draft_hash(kept)
        if digest and draft_proof.offerable(store, agent, path, digest):  # #1076: only bytes a good turn wrote
            decorated["earlier_draft"] = str(kept)
    return decorated


def _record_unsent_reply(store, agent, record, saved, reason):
    from agenttalk import reply_refusals

    meta = record.get("meta") if isinstance(record.get("meta"), dict) else {}
    correlation = {k: meta[k] for k in ("request_id", "broadcast_id") if isinstance(meta.get(k), str)}
    path, kind = "", reply_transport.draft_reply_kind_for(record.get("kind"))
    try:
        path = reply_refusals.record_reply_refusal(
            store, agent=agent, original_message_id=record["id"], original_from=str(record.get("from") or ""),
            intended_kind=kind, reason=reason, draft_path=str(saved), correlation=correlation, at=_iso_now())
    except Exception as exc:  # noqa: BLE001 - the lead is still told
        missing_answer.log_line(f"Could not record the answer. {pc.line(str(exc))}")
    return path, correlation


def _notify_reply_refusal(store, *, agent: str, record: dict, draft: Path,
                          saved=None, unsent=False, reason="(no reason known)") -> None:
    """#162: record + escalate one refused reply draft. Best-effort, never raises
    (the caller's own refusal-preservation contract must not depend on this).

    Sender is the AFFECTED SEAT itself (the wrapper already publishes on the
    seat's behalf in the normal draft-delivery case - a synthetic wrapper
    identity would be a new category outside the roster trust model).
    Recipient is always the lead (``operator_facing`` liaison, else the sole
    lead) - the ORIGINAL intended recipient has no context that a reply was
    coming and cannot act on this notice, mirroring
    :func:`agenttalk.cli._dead_letter_notifier`'s own target resolution.
    """
    try:
        inbound_id = record.get("id")
        if not isinstance(inbound_id, str) or not inbound_id:
            return
        original_from = record.get("from")
        refused_draft_path = saved or draft.with_suffix(".refused.md")
        recorded_path, correlation = _record_unsent_reply(store, agent, record, refused_draft_path, reason)
        what, why = (("confirm delivery of its finished answer",
                      " within five minutes. It may already be there: look at the request before you send it again")
                     if unsent else
                     ("publish its reply", " - the draft was written but the wrapper's publish step refused it"))
        body = (
            f"[reply-refusal] agent {agent} could not {what} to message "
            f"{pc.meta_text(inbound_id)} from {original_from}{why}. Reason: {pc.line(reason)}  "
            f"Draft: {pc.line(str(refused_draft_path))}  "
        )
        if Path(recorded_path).name == f"{inbound_id}.json":  # `show` opens the first record of a message
            body += "Inspect: " + pc.cmd("agenttalk reply-refusal show --agent {a} --id {i}", a=agent, i=inbound_id)
        missing_answer.log_line(pc.line(body))
        if not (target := store.stopped_agent_notice_recipient(agent)):
            return  # nobody else to tell - doctor's _check_reply_refused surfaces this LOUD
        meta = {
            "needs_operator": "true",
            "reply_refusal": "true",
            "rr_original_message_id": inbound_id,
            "rr_draft_path": str(refused_draft_path),
            "rr_record_path": str(recorded_path),
            "request_id": fresh_request_id("esc-"),
        }
        if "request_id" in correlation:
            meta["rr_correlation_request_id"] = correlation["request_id"]
        if "broadcast_id" in correlation:
            meta["rr_correlation_broadcast_id"] = correlation["broadcast_id"]
        store.send(sender=agent, recipient=target, kind="question",
                   subject="reply-refusal notice", body=body, meta=meta, _single_wait=True)
        record["warned"] = target  # only once it is delivered
    except Exception as exc:  # noqa: BLE001 - a notification must never crash the loop
        missing_answer.log_line(f"Could not notify the lead: {pc.line(str(exc))}")


def _notify_stray_reply_draft(store, *, agent: str, draft: Path,
                              digest: str | None = None, reason: str = "unresolved") -> bool:
    """#wrapper-reply-channels increment C: tell the lead about ONE orphaned
    draft. Best-effort, never raises - mirrors :func:`_notify_reply_refusal`'s
    own never-raise contract and target resolution exactly (same reasoning:
    the ORIGINAL intended recipient has no context a reply was ever coming).

    Fires ONCE per file (the caller checks/writes the dedup sidecar before
    calling this) - an ongoing stray still counts toward the health-warnings
    list on every subsequent tick (the caller's own job), but re-notifying
    the lead every single tick for the same never-cleaned file would be
    noise, not signal.
    """
    try:
        inbound_id = draft.stem
        target = store.operator_facing() or store.sole_lead()
        if not target or target == agent:
            return False
        body = (
            f"[stray-draft] agent {pc.meta_text(agent)} has an {reason} reply draft for message "
            f"{pc.meta_text(inbound_id)}. Inspect the draft: " + pc.line(str(draft))
        )
        meta = {
            "needs_operator": "true",
            "stray_reply_draft": "true",
            "srd_message_id": inbound_id,
            "srd_draft_path": str(draft),
            "request_id": fresh_request_id("esc-"),
        }
        if digest is not None:
            meta["srd_sha256"] = digest
            meta["srd_reason"] = reason
        store.send(sender=agent, recipient=target, kind="question",
                   subject="stray reply draft notice", body=body, meta=meta, _single_wait=True)
        return True
    except Exception:  # noqa: BLE001 - a notification must never crash the loop
        return False


def _report_stray_reply_drafts(store, agent: str, record: dict) -> list[str]:
    """Scan + (best-effort, once-per-file) notify for orphaned drafts other
    than the CURRENT turn's own (#wrapper-reply-channels increment C).

    Disk-based on EVERY call, like :meth:`health.WrapperHealthWriter.
    _has_unresolved_reply_refusal` - robust to which internal commit path
    produced the orphan and to a wrapper restart between the orphaning turn
    and this scan. Returns one short label per CURRENTLY stray file (for the
    caller to thread into the health-warnings list), regardless of whether
    THIS call is the one that notified it or a prior call already did.
    """
    current_id = record.get("id")
    current_id = current_id if isinstance(current_id, str) else None
    try:
        strays = reply_transport.stray_reply_drafts(
            store, agent, exclude_id=current_id)
    except Exception:  # noqa: BLE001 - advisory, never fails the turn
        return []
    warnings: list[str] = []
    for draft in strays:
        warnings.append(f"stray_reply_draft:{draft.stem}")
        notified_path = reply_transport.stray_draft_notified_path(draft)
        from . import unsent_drafts
        if not unsent_drafts.notify_unknown(store, agent, draft):
            continue
        try:
            if not notified_path.exists():
                notified_path.write_text(_iso_now(), encoding="utf-8")
        except OSError:
            pass  # best-effort dedupe only - a missed write just re-notifies next tick
    return warnings


# #154: the publish step's own never-raise result (vs. None = nothing deliverable).
_PUBLISH_FAILED = object()


def _deliver_reply_draft(store, agent: str, record: dict, *,
                         clock=time.monotonic, sleep=time.sleep, stamp=lambda: None,
                         retry: Callable[..., object] | None = None) -> str | None:
    """Publish a child-written freeform draft after a CLEAN turn.

    #154: with ``retry`` (the continuous loop's in-place contention retry), the
    publication gets ONE operation nonce minted here, reused by every retry, and
    store lock contention is retried through ``retry`` instead of refusing the
    draft. Other file errors and one-shot waits have a five-minute limit. The publish
    step keeps the never-raise contract itself, so the only exception that can
    leave ``retry`` is the retry machinery's own fatal signal (e.g. a lease lost
    while backing off) - that one escapes the boundary below instead of being
    swallowed as a refusal.

    Refusals are silent by contract WITH RESPECT TO THE TURN'S OWN OUTCOME:
    freeform replies are not obligatory, so a missing/invalid draft must leave
    the turn disposition byte-identical to today (see the module-level
    ``except Exception: return`` below - unchanged). #162: a refusal is no
    longer silent with respect to HEALTH - this now returns a reason_code
    (``"reply_refused"``) the caller threads into the next ``on_health_idle``
    call, instead of always ``None``. The landed-check first makes the two
    channels race-free — a capable child that ran `agenttalk reply` itself
    published strictly before this end-of-turn call, and then the draft is
    only residue.
    """
    declared = record.get("reply_draft")
    if not isinstance(declared, dict) or not declared.get("path"):
        return None
    draft = Path(str(declared["path"]))
    retry_abort: BaseException | None = None
    try:
        if not draft.is_file():
            # P2-6: no LIVE draft this turn - the child may have answered directly
            # via the CLI/bus channel instead. Most turns have no preserved
            # <id>.interrupted.md sibling either, so check that CHEAP is_file()
            # first (no store scan paid on a plain clean turn with no interruption
            # history); only when one exists is the landed-reply scan worth its
            # cost, to GC it - otherwise a successful direct reply left it on disk
            # FOREVER (nothing else ever revisits a head once it commits clean).
            preserved = _interrupted_draft_path(store, agent, record.get("id"))
            if (preserved is not None and preserved.is_file()
                    and reply_transport.landed_reply_exists(
                        store, agent=agent, record=record)):
                try:
                    preserved.unlink(missing_ok=True)
                except OSError:
                    pass
            return

        def settled():
            if not (landed := reply_transport.landed_reply_exists(store, agent=agent, record=record)):  # ONE read
                return False
            if record.get("kind") == "task" and landed.meta.get("operation_nonce") != nonce:  # not this draft's
                # #wrapper-reply-channels increment A: a task with an answer
                # gets no second one, but silently deleting the draft (like the
                # unlink below for question/message/wake) would lose its text.
                # Keep the LIVE draft and write a sidecar beside it.
                reply_transport.write_superseded_note(draft, at=_iso_now())
            else:
                try:
                    draft.unlink(missing_ok=True)
                except OSError:
                    pass
            # P2-6: the reply already landed via the direct channel - GC the
            # <id>.interrupted.md sibling here too (previously only done on the
            # deliver_draft_reply success path below), or it survives forever.
            preserved = _interrupted_draft_path(store, agent, record.get("id"))
            if preserved is not None:
                try:
                    preserved.unlink(missing_ok=True)
                except OSError:
                    pass
            return True

        nonce, deadline, attempts = secrets.token_hex(16), clock() + 300, 0
        while True:
            def publish():
                try:
                    if settled():
                        return True
                    return reply_transport.deliver_draft_reply(
                        store, agent=agent, record=record, draft_path=draft,
                        operation_nonce=nonce,
                    )
                except OSError as exc:
                    if not retry or not isinstance(exc, LockContention):
                        return exc
                    raise                   # the retry's to handle, same nonce
                except Exception:  # noqa: BLE001 - the never-raise contract, as below
                    return _PUBLISH_FAILED

            try:
                published = retry(LOCK_CONTENTION_PHASE_PUBLICATION, publish) if retry else publish()
                if isinstance(published, OSError):
                    attempts += 1
                    if attempts == 1:
                        missing_answer.log_line(f"{pc.line(str(published))}. Retrying for up to five minutes.")
                    stamp()
                    sleep(min(_contention_backoff(attempts), max(0, deadline - clock())))
            except Exception as exc:
                retry_abort = exc
                raise
            published = True if isinstance(published, OSError) and settled() else published  # the one look
            # A withdrawn task gets no more waiting: it is refused now, as the send itself would refuse it (#1227).
            if (isinstance(published, OSError) and reply_transport.draft_reply_kind_for(record.get("kind")) != "message"
                    and missing_answer.withdrawn(store, agent, record)):
                reply_transport.write_refused_reason(draft, record.setdefault("refused", "request rescinded"))
                published = None
            if published is _PUBLISH_FAILED:
                return None
            if not isinstance(published, OSError):
                break
            if clock() >= deadline:
                reason = f"{type(published).__name__}: {published}"
                reply_transport.write_refused_reason(draft, reason)
                _notify_reply_refusal(store, agent=agent, record=record, draft=draft, reason=reason, unsent=True,
                                      saved=reply_transport.keep_earlier_draft(draft) or draft)
                return "reply_unsent"
        if published is None and draft.exists():
            # The child wrote an answer the wrapper refused (oversize, bad
            # encoding, publish failure). The turn still commits, so without
            # a trace the answer would vanish exactly like the dead-letter
            # dotfiles #201 exists to fix. Preserve the bytes observably.
            saved = reply_transport.preserve_refused_draft(draft) or draft
            # #162: beyond preserving the bytes, make the refusal ACTIONABLE -
            # a queryable sink record plus a real notice to the lead, since a
            # silent-but-preserved file still requires the lead to "detect it
            # by hand" (the issue's own framing). Never lets a notification
            # failure change this function's own never-raise contract - the
            # whole block is already inside this function's outer try/except.
            _notify_reply_refusal(store, agent=agent, record=record, draft=draft,
                                  reason=record.get("refused", "(no reason known)"), saved=saved)
            return "reply_refused"
        if published is not None:
            # cold-review FIX 6: a real reply just landed for this head, so any
            # earlier <id>.interrupted.md leftover (recovered progress from a
            # PRIOR interrupted attempt on the same id) is now moot - GC it so it
            # cannot linger on disk / be misread as still-pending by a later probe.
            preserved = _interrupted_draft_path(store, agent, record.get("id"))
            if preserved is not None:
                try:
                    preserved.unlink(missing_ok=True)
                except OSError:
                    pass
    except Exception as exc:  # noqa: BLE001 - must never change disposition
        if exc is retry_abort:
            raise
        return


@dataclass(frozen=True)
class CadenceResult:
    """The result of consulting the proactive CADENCE hook on one IDLE poll (WP3).

    ``ran`` False  = the hook was a no-op this poll (no lead-loop, or a sweep was not
                     yet due) - the loop proceeds with its normal idle heartbeat.
    ``ran`` True   = a sweep ran (the interval elapsed). ``ok`` False = the sweep FAILED
                     (a controller-HEALTH failure, NOT message poison): the hook OWNS its
                     own backoff / escalation and the loop WITHHOLDS the idle heartbeat
                     this poll (so the controller goes stale and the supervisor notices).
                     ``ok`` True = the sweep completed (no-op or a driven turn).
    ``drove_turn`` = a synthetic model turn was actually driven (snapshot had actionable
                     items). Informational; the loop never advances a cursor for it."""
    ran: bool = False
    ok: bool = True
    drove_turn: bool = False


def _iso_now() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _safe_int(value: object) -> int:
    """Coerce a ledger counter to int, degrading to 0 on null/non-numeric (a hand-edited
    or forward-incompatible ledger VALUE must err LOW, never crash the loop - mirrors the
    degrade-to-empty file read)."""
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0


def _infra_dominant(rec: dict) -> bool:
    """True if this message's failure history is DOMINANTLY infra (codex ruling, v1 predicate):
    infra_failures > poison_eligible_failures + ambiguous_failures. At the K_escalate ceiling a
    dominantly-infra record must escalate + keep retrying, NOT take the ambiguous last-resort
    disposal - else a healthy message stale-killed during a sustained OUTAGE (whose crash flips
    last_failure_class to ambiguous) would be silently dead-lettered, breaking infra-never-DL."""
    rec = rec or {}
    return (_safe_int(rec.get("infra_failures"))
            > _safe_int(rec.get("poison_eligible_failures"))
            + _safe_int(rec.get("ambiguous_failures")))


def _iso_epoch(value: object) -> float | None:
    # #311 recast fix round 5 (tk-b56a790c9134): this used to duplicate its own, uncorrected
    # fromisoformat call - stored_at times of variable fractional precision (anything not
    # exactly 3 or 6 digits) parsed on 3.11+ but refused on 3.10, silently changing a retry-
    # exhaustion decision by Python version. usage_park.iso_epoch is the one place this PR
    # keeps that normalisation; every stored-time parse in this module now goes through it.
    return usage_park.iso_epoch(value)


def _infra_retry_exhausted(rec: dict, *, now_text: str,
                           after_seconds: float, min_attempts: int) -> bool:
    # Attempts and time spent under a usage-limit park never count (usage_park); for a
    # history that never parked these are exactly attempts_started and now - first.
    if usage_park.disposal_attempts(rec) < max(1, int(min_attempts)):
        return False
    first = _iso_epoch((rec or {}).get("first_started_at"))
    now = _iso_epoch(now_text)
    if first is None or now is None:
        return False
    return (now - first - usage_park.parked_seconds(rec)) >= max(0.0, float(after_seconds))


def _noninfra_failure_count(rec: dict) -> int:
    return (_safe_int((rec or {}).get("poison_eligible_failures"))
            + _safe_int((rec or {}).get("ambiguous_failures")))


def _noninfra_failure_class(rec: dict) -> str:
    if _safe_int((rec or {}).get("ambiguous_failures")) >= _safe_int(
            (rec or {}).get("poison_eligible_failures")):
        return CLASS_AMBIGUOUS
    return CLASS_POISON


def is_terminal_control(record: dict) -> bool:
    """A scoped record on a rescinded/closed thread is TERMINAL control state
    (Codex carry-forward): consume it, NEVER drive a turn on it as ordinary work."""
    sc = record.get("scoped")
    return bool(sc and (sc.get("closed") or sc.get("superseded")))


LOOP_CONTROL_KINDS = ("release", "end")


def _meta_true(meta: dict, key: str) -> bool:
    v = meta.get(key)
    return v is True or (isinstance(v, str) and v.strip().lower() in ("true", "1", "yes"))


def classify_loop_control(store, record: dict) -> str:
    """The shared loop-exit classifier (stand-down authority, 0.39.0). REPLACES the
    old is_stop_signal so a casual/unmarked release/end can no longer stand a
    listener down. Returns one of:

      * ``"stop"``            - a VALID loop-exit: kind in {release, end}, sender is
        the authorized relay (operator_facing / sole lead), exactly one authority
        mode (``human``|``emergency``), and a non-empty ``authority_reason``.
        Commit + exit.
      * ``"invalid_control"`` - a release/end whose sender/marker/reason is missing
        or invalid (incl. an UNMARKED end, the old bypass). The caller COMMITS it
        (so it never redelivers and is never fed to the model) + reports it +
        KEEPS LISTENING.
      * ``"ordinary"``        - everything else (prose, notes, sign-offs, work).
        Handle normally; it NEVER exits the loop.

    Authority is an auditable trusted-team assertion (the lead relays a human's
    decision), NOT cryptographic proof a human spoke - see SECURITY.md."""
    kind = record.get("kind")
    if kind not in LOOP_CONTROL_KINDS:
        return "ordinary"
    if not store.loop_exit_relay_authorized(record.get("from")):
        return "invalid_control"
    meta = record.get("meta") or {}
    reason = meta.get("authority_reason")
    if not (isinstance(reason, str) and reason.strip()):
        return "invalid_control"
    # EXACTLY ONE authority mode, with the full marker set for that mode and NO
    # marker from the other mode - so a raw bus message with mixed/ambiguous markers
    # (which bypasses the CLI) is invalid_control, preserving the human-vs-emergency
    # audit distinction (reviewer findings).
    authority = meta.get("release_authority")
    human_ok = (authority == "human"
                and _meta_true(meta, "operator_decision")
                and not _meta_true(meta, "emergency"))
    emergency_ok = (authority == "emergency"
                    and _meta_true(meta, "emergency")
                    and _meta_true(meta, "operator_report_required")
                    and not _meta_true(meta, "operator_decision"))
    if human_ok != emergency_ok:   # XOR: exactly one valid mode
        return "stop"
    return "invalid_control"


def _disposal_report(
    *,
    resolution=None,
    finalized=None,
    counted_turn: bool | None = None,
    landed: bool | None = None,
    dead_lettered: bool = False,
    attempts: int | None = None,
    site: str | None = None, outcome: DriveOutcome | None = None,
) -> tuple[str, dict]:
    """The disposition and the raw facts of one DURABLE consumption (observer only).

    Everything comes from what the loop actually committed: the gate's
    resolution (``resolution``, and ``finalized`` once it was finalized) or the
    dead-letter record, never from which helper happened to run. A fact the path
    does not have is None.

    ``completed`` follows the wrapper's own definition of a completed turn: the
    path counts one, and on the commit-gate path that means the reply landed.
    ``counted_turn`` is None on a gate path (counted only when landed) and True
    on a plain commit path (always counted). ``site`` only names the call site (for
    tests and diagnostics); it never changes the result.
    """
    from .obligations import ResolverState

    if landed is None and finalized is not None:
        landed = bool(
            finalized.terminal
            and finalized.landed_evidence_id is not None
            and finalized.landed_evidence_id == finalized.evidence_id
        )
    failure = None if resolution is None else resolution.state == ResolverState.DELIVERY_EXHAUSTED
    facts: dict = {
        "consumed": True,
        "landed": landed,
        "compliance_success": None if resolution is None else bool(resolution.compliance_success),
        "dead_lettered": bool(dead_lettered),
        "terminal_failure": failure,
    }
    facts.update({"failure_class": outcome.failure_class, "failure_summary": outcome.summary} if outcome else {})
    if attempts is not None:
        facts["attempts_recorded"] = attempts
    if dead_lettered:
        return "dead_lettered", facts
    if failure:
        return "delivery_failed", facts
    counted = bool(landed) if counted_turn is None else counted_turn
    return ("completed" if counted else "outcome_unknown"), facts


def _refused_write(outcome: DriveOutcome) -> dict | None:
    """A bus write this turn really attempted and that the CLI refused for a known mistake before writing anything
    (#1257), for the next turn's prompt: its verb and that mistake's kind, as wrap's drive found them. Any other
    failure, also an unknown one of a bus write, gives None."""
    if not (outcome.bus_action_attempted and outcome.bus_action_infra):
        return None
    return outcome.bus_refusal if isinstance(outcome.bus_refusal, dict) else None


def run_loop(store, agent: str, drive: Callable[[dict], object], *,
             idle_interval: float = 0.3, max_idle_interval: float = 2.0,
             heartbeat_interval: float = HEARTBEAT_INTERVAL_SECONDS,
             clock: Callable[[], float] = time.monotonic,
             sleep: Callable[[float], None] = time.sleep,
             max_turns: int | None = None, max_polls: int | None = None,
             only_request_id: str | None = None,
             max_wall: float | None = None,
             k_poison: int = 3, k_escalate: int = 20,
             k_interrupted: int = 3,
             interruption_redrive_seconds: float = 60.0,
             interruption_budget_seconds: float | None = None,
             infra_exhaust_after_seconds: float = 14400.0,
             infra_exhaust_min_attempts: int = 100,
             noninfra_sub_ceiling: int | None = None,
             on_dead_letter: Callable[[dict], None] | None = None,
             on_escalate: Callable[[dict], None] | None = None,
             heartbeat: Callable[[], None] | None = None,
             pre_commit: Callable[[], None] | None = None,
             manage_waiting: bool = True,
             cadence: Callable[[], CadenceResult] | None = None,
             guard_cadence: Callable | None = None,
             on_health_idle: Callable[..., None] | None = None,
             on_proof_warning: Callable[[bool], None] | None = None,
             on_health_parked: Callable[[dict, str], None] | None = None,
             on_health_contention: Callable[[str], None] | None = None,
             on_one_shot_contention: Callable[[LockContention | None], None] | None = None,
             on_one_shot_unsent: Callable[[str], None] = lambda reason: None,
             on_contention_persisting: Callable[[dict], None] | None = None,
             on_runtime_idle: Callable[[], None] | None = None,
             on_idle_poll: Callable[[], None] | None = None,
             prepare_head: Callable[[dict], bool] | None = None,
             on_runtime_dead_letter: Callable[[dict], None] | None = None,
             capacity_refresh: Callable[[], None] | None = None,
             capacity_interval_seconds: float = 60.0,
             wrapper_generation: str | None = None,
             commit_gate=None,
             now_iso: Callable[[], str] = _iso_now,
             on_message_disposed: Callable[[dict, str, dict], None] | None = None,
             usage_limit_park: bool | None = None) -> int:
    """Run the wrapper listen loop. ``drive(record)`` handles ONE turn (injected).
    Returns the number of completed inbound turns, including a redelivered turn whose
    exact terminal work was already durable and therefore was not re-driven.
    ``max_turns`` / ``max_polls`` / ``max_wall`` bound the loop (all None = run
    forever; tests inject clock/sleep).

    Two modes:
      * CONTINUOUS (``only_request_id is None``): the long-running supervised loop.
        Reads the GLOBAL inbox, honors loop-control (release/end via
        classify_loop_control), drives one turn per inbound message.
      * ONE-SHOT (``only_request_id`` set): an ephemeral reviewer scoped to ONE
        launch request. Uses SCOPED receive so an unrelated head-of-inbox message
        cannot starve it (it stays unread for a later global sync); keeps the
        heartbeat fresh while waiting; exits on the scoped thread going
        closed/superseded; and is bounded by ``max_wall``/``max_polls`` so it exits
        (turns==0 -> the caller maps a nonzero process exit) instead of spinning
        forever if its request never arrives. If the turn finished but sending
        timed out, ``on_one_shot_unsent`` tells the caller why the request stays open.

    The ``.waiting`` marker is generation-bound and cleared on exit (try/finally)
    only while it still carries this loop's token, so an older wrapper cannot erase
    a replacement marker. ``manage_waiting=False`` leaves the marker untouched (the
    managed lead-loop controller's LEASE owns that mirror, WP2).

    ``heartbeat`` overrides the per-idle stamp (default ``store.write_heartbeat``);
    the managed lead-loop passes a combined ``write_heartbeat`` + ``renew lease`` so
    the lease stays fresh on every idle stamp (WP2 condition 4).

    ``cadence`` (WP3, CONTINUOUS only): the proactive-sweep hook, consulted on each IDLE
    poll (no inbound message) BEFORE the heartbeat. It is a SYNTHETIC, wrapper-owned turn
    - it NEVER advances the cursor, records an attempt, or enters the dead-letter path
    (the loop's commit / attempt / dead-letter machinery is untouched on the idle path).
    The hook gates due-ness itself (returns ``ran=False`` when not due, so calling it every
    poll is cheap-by-contract). A FAILED sweep (``ran and not ok``) makes the loop withhold
    the idle heartbeat this poll (controller-health staleness).

    ``capacity_refresh`` (CONTINUOUS only): an advisory observability hook
    called only after an idle heartbeat stamp or successful turn boundary. It is
    interval-gated and failure-isolated; exceptions are swallowed so capacity
    cannot undo the just-completed liveness/cursor boundary.

    ``on_message_disposed`` (CONTINUOUS only, optional): called as
    ``(record, disposition, facts)`` exactly once for each message the loop durably
    consumes as work (never for a control record), after the consumption is durable.
    ``disposition`` is one of completed / dead_lettered / delivery_failed /
    outcome_unknown, taken from what the loop committed; ``facts`` are the raw
    terminal facts (consumed, landed, compliance_success, dead_lettered,
    terminal_failure; each True, False or None). It only observes: an exception in
    it is swallowed and it never changes what the loop does.

    ``on_health_contention`` / ``on_contention_persisting`` (#154, CONTINUOUS only):
    failure-isolated hooks for store lock contention the loop is retrying in place.
    The first gets the phase on every contended attempt (visible health); the second
    gets ``{"phase", "lock", "lock_file", "attempts"}`` ONCE per episode that reaches
    LOCK_CONTENTION_DIAGNOSTIC_AFTER_ATTEMPTS (the durable diagnostic).

    ``usage_limit_park`` (CONTINUOUS; the legacy path and, since #1258, a checked question's turn):
    stop retrying at a provider usage limit. A turn the drive PROVES ended on a Claude usage limit
    (``DriveOutcome.limit_fact``) parks its message instead of retrying: no retry, the message kept
    at the head, the seat alive and saying so. It tries once each time the wrapper is started again
    and once at the reset time Claude states (plus a margin). A checked question's turn that met the
    limit unused is first set back to its reservation, so the wait spends no paid turn. None reads
    ``AGENTTALK_STOP_RETRIES_AT_LIMIT`` once (on unless ``0``); False restores the retry behaviour
    exactly."""
    stamp = heartbeat if heartbeat is not None else (lambda: store.write_heartbeat(agent))
    if commit_gate is not None and hasattr(commit_gate, "_cursor_projection_is_complete"):
        commit_gate._wait_for_cursor = lambda step: _read_position_patiently(step, stamp, sleep, clock)
    gate_generation = getattr(commit_gate, "fence", None)
    wait_token = (
        wrapper_generation or gate_generation or uuid.uuid4().hex
    ) if manage_waiting else None
    from . import unsent_drafts
    reminder_owner = uuid.uuid4().hex
    if only_request_id is None:
        unsent_drafts.register_owner(reminder_owner)
    try:
        if wait_token is not None:
            store.write_waiting(agent, {
                "agent": agent,
                "pid": os.getpid(),
                "since": now_iso(),
                "mode": "wrapper-loop",
                "wait_token": wait_token,
                "wrapper_generation": wait_token,
            })
        if on_health_idle is not None:
            on_health_idle()
        if on_runtime_idle is not None:
            on_runtime_idle()
        draft_proof.notify_pending(store, agent)
        health_callback = on_health_idle
        marker_failed = False

        def report_marker_failure():
            nonlocal marker_failed
            marker_failed = True
            if on_proof_warning is not None:
                on_proof_warning(True)  # saves it on the current record; an idle record would hide a failed turn
            elif health_callback is not None:
                health_callback(warnings=["draft_proof_marker_unavailable"])

        def report_proof_success():
            nonlocal marker_failed
            marker_failed = False
            if on_proof_warning is not None:
                on_proof_warning(False)

        def health_with_proof_warning(**kwargs):
            if marker_failed:
                combined = {**kwargs, "warnings": [*kwargs.get("warnings", []), "draft_proof_marker_unavailable"]}
                try:
                    health_callback(**combined)
                    return
                except TypeError:
                    pass  # Existing zero-argument callbacks cannot accept health warnings.
            health_callback(**kwargs)

        if health_callback is not None and on_proof_warning is None:
            on_health_idle = health_with_proof_warning
        drive = draft_proof.proving(store, agent, drive, report_marker_failure, report_proof_success)
        if guard_cadence is not None:
            guard_cadence(report_marker_failure, report_proof_success)
        if only_request_id is not None:
            return _run_one_shot(
                store, agent, drive, rid=only_request_id,
                idle_interval=idle_interval, max_idle_interval=max_idle_interval,
                heartbeat_interval=heartbeat_interval, clock=clock, sleep=sleep,
                max_turns=max_turns, max_polls=max_polls, max_wall=max_wall,
                stamp=stamp, on_health_idle=on_health_idle,
                on_runtime_idle=on_runtime_idle,
                commit_gate=commit_gate, on_contention=on_one_shot_contention, on_reply_unsent=on_one_shot_unsent,
                prepare_head=prepare_head)
        return _run_continuous(
            store, agent, drive, idle_interval=idle_interval,
            max_idle_interval=max_idle_interval, heartbeat_interval=heartbeat_interval,
            clock=clock, sleep=sleep, max_turns=max_turns, max_polls=max_polls,
            max_wall=max_wall, k_poison=k_poison, k_escalate=k_escalate,
            k_interrupted=k_interrupted,
            # #205 cold-review P1-A: the SAME token this run wrote to .waiting (the
            # explicit param, else the commit-gate fence, else a fresh uuid) - the
            # entry-check park's "did the operator restart the wrapper" signal.
            wrapper_generation=wait_token,
            interruption_redrive_seconds=interruption_redrive_seconds,
            interruption_budget_seconds=interruption_budget_seconds,
            infra_exhaust_after_seconds=infra_exhaust_after_seconds,
            infra_exhaust_min_attempts=infra_exhaust_min_attempts,
            noninfra_sub_ceiling=noninfra_sub_ceiling,
            on_dead_letter=on_dead_letter, on_escalate=on_escalate, stamp=stamp,
            pre_commit=pre_commit, cadence=cadence, on_health_idle=on_health_idle,
            on_health_parked=on_health_parked,
            on_health_contention=on_health_contention,
            on_contention_persisting=on_contention_persisting,
            on_runtime_idle=on_runtime_idle,
            on_idle_poll=on_idle_poll,
            prepare_head=prepare_head,
            on_runtime_dead_letter=on_runtime_dead_letter,
            capacity_refresh=capacity_refresh,
            capacity_interval_seconds=capacity_interval_seconds,
            commit_gate=commit_gate,
            reminder_owner=reminder_owner,
            now_iso=now_iso,
            on_message_disposed=on_message_disposed,
            usage_limit_park=(usage_park.enabled() if usage_limit_park is None
                              else bool(usage_limit_park)))
    finally:
        if only_request_id is None:
            unsent_drafts.unregister_owner(reminder_owner)
        if wait_token is not None:
            store.clear_waiting_if_token(agent, wait_token)


def _run_continuous(store, agent: str, drive: Callable[[dict], object], *,
                    idle_interval: float, max_idle_interval: float,
                    heartbeat_interval: float, clock: Callable[[], float],
                    sleep: Callable[[float], None], max_turns: int | None,
                    max_polls: int | None, max_wall: float | None,
                    k_poison: int, k_escalate: int,
                    k_interrupted: int,
                    interruption_redrive_seconds: float,
                    interruption_budget_seconds: float | None,
                    infra_exhaust_after_seconds: float,
                    infra_exhaust_min_attempts: int,
                    noninfra_sub_ceiling: int | None,
                    on_dead_letter: Callable[[dict], None] | None,
                    on_escalate: Callable[[dict], None] | None,
                    stamp: Callable[[], None],
                    pre_commit: Callable[[], None] | None,
                    cadence: Callable[[], CadenceResult] | None,
                    on_health_idle: Callable[..., None] | None,
                    on_health_parked: Callable[[dict, str], None] | None,
                    on_health_contention: Callable[[str], None] | None,
                    on_contention_persisting: Callable[[dict], None] | None,
                    on_runtime_idle: Callable[[], None] | None,
                    on_runtime_dead_letter: Callable[[dict], None] | None,
                    capacity_refresh: Callable[[], None] | None,
                    capacity_interval_seconds: float,
                    commit_gate,
                    reminder_owner: str,
                    on_idle_poll: Callable[[], None] | None = None,
                    prepare_head: Callable[[dict], bool] | None,
                    now_iso: Callable[[], str],
                    wrapper_generation: str | None = None,
                    on_message_disposed: Callable[[dict, str, dict], None] | None = None,
                    usage_limit_park: bool = False) -> int:
    turns = 0
    # Bounded per-run guard: a message id reaches the observer at most once.
    disposed_ids: dict[str, None] = {}

    def _disposed(record: dict, **report) -> None:
        """Tell the observer (if any) that ``record`` was durably consumed.

        Called right after a consumption is confirmed, with the resolution the
        loop committed. Never raises and never changes what the loop does."""
        if record.get("kind") in ("question", "task", "review-request"):
            outage = _outage_state()
            if outage:
                attempt = store.attempt_record(agent, record.get("id")) or {}
                if outage.get("connection_seen") or attempt.get("park_detail") == "connection":
                    _outage_state("clear")
        if on_message_disposed is None:
            return
        try:
            message_id = record.get("id")
            if not isinstance(message_id, str) or not message_id or message_id in disposed_ids:
                return
            disposed_ids[message_id] = None
            while len(disposed_ids) > 256:
                disposed_ids.pop(next(iter(disposed_ids)))
            disposition, facts = _disposal_report(**report)
            on_message_disposed(record, disposition, facts)
        except Exception:  # noqa: BLE001, S110 - an observer never disturbs the loop  # nosec B110
            pass

    def _guard_advance() -> None:
        # Called at EVERY cursor-advancing boundary (commit on success/control/invalid,
        # AND dead-letter dispose) BEFORE the advance. The managed lead-loop passes a
        # renew-or-raise ownership check here: a controller that has LOST the lease must
        # NOT advance the cursor / consume a record while unguarded (codex WP2 consume-
        # boundary blocker). A raise propagates out of run_loop and the controller exits
        # lease-lost (no marker -> relaunch). Default (no lead-loop): a no-op.
        if pre_commit is not None:
            pre_commit()

    def _runtime_idle() -> None:
        if on_runtime_idle is not None:
            on_runtime_idle()

    def _runtime_idle_if_consumed(record: dict) -> bool:
        consumed = recv_api.consume_boundary_complete(store, agent, record)
        if consumed:
            _runtime_idle()
        return consumed

    def _settle_retry_exhaustion(record: dict, *args, **kwargs):
        settled = settled_gate.settle_retry_exhaustion(record, *args, **kwargs)
        if _runtime_idle_if_consumed(record):
            _disposed(record, site="settle_helper", resolution=settled, finalized=settled)
        return settled

    def _await_lock(phase: str, step: Callable[..., object], *args, **kwargs):
        """#154: run ONE idempotent store step, retrying it IN PLACE while the store
        reports identifiable lock contention (store.LockContention).

        Never re-runs the loop iteration, so a completed turn is never re-driven, and
        a publication keeps the operation nonce its caller bound into ``kwargs`` for
        every attempt. Anything else - access denial, an unsafe generation change, a
        lock-order inversion, a lost lease, corruption - propagates on its FIRST
        occurrence, exactly as before. Degradation is visible on every contended
        attempt, one durable diagnostic marks an episode that reaches the bound, and
        the heartbeat stays fresh so the supervisor never reaps a contended wrapper.
        """
        nonlocal last_hb
        attempts = 0
        while True:
            try:
                store.on_lock_wait = stamp  # one wait can take 60 s (#171): the heartbeat must not grow old meanwhile
                result = step(*args, **kwargs)
            except LockContention as exc:
                attempts += 1
                if on_health_contention is not None:
                    try:
                        on_health_contention(phase)
                    except Exception:  # noqa: BLE001, S110 - advisory health  # nosec B110
                        pass
                if (attempts == LOCK_CONTENTION_DIAGNOSTIC_AFTER_ATTEMPTS
                        and on_contention_persisting is not None):
                    try:
                        on_contention_persisting({
                            "phase": phase,
                            "lock": exc.what,
                            "lock_file": exc.lock_file,
                            "attempts": attempts,
                        })
                    except Exception:  # noqa: BLE001, S110 - a diagnostic never crashes the loop  # nosec B110
                        pass
                try:
                    stamp()                  # contended != dead: keep the heartbeat fresh
                except LockContention:
                    pass                     # the lease lock itself is contended: next beat
                last_hb = clock()
                sleep(_contention_backoff(attempts))
                _finish_stranded_releases()  # F1: never wait on our own marker
                continue
            finally:
                store.on_lock_wait = None
            if attempts and on_health_idle is not None:
                try:
                    on_health_idle()         # the episode is over: clear the contention state
                except Exception:  # noqa: BLE001, S110 - advisory health  # nosec B110
                    pass
            return result

    def _gate_step(method: Callable[..., object]) -> Callable[..., object]:
        """#154: the commit gate folds some store lock contention into a fail-closed
        result (one of obligations.CONTENDED_REASONS) instead of raising. Re-raise
        exactly those as LockContention so _await_lock retries the ONE call in place;
        every other result - including every other BLOCKED/INDETERMINATE - passes
        through unchanged to the loop's existing handling."""
        from .obligations import CONTENDED_REASONS, LedgerContended

        def call(*args, **kwargs):
            try:
                result = method(*args, **kwargs)
            except LedgerContended as exc:   # raised, not folded (e.g. reserve_dispatch)
                raise LockContention(str(exc), what=str(exc)) from exc
            reason = (getattr(result, "unavailable_reason", None)
                      or getattr(result, "reason", None))
            if reason in CONTENDED_REASONS:
                raise LockContention(str(reason), what=str(reason))
            return result
        return call

    def _finish_stranded_releases() -> None:
        # #154 F1: this process's own ownership markers that a contended release
        # could not remove (see Store.complete_stranded_lock_releases); advisory.
        sweep = getattr(store, "complete_stranded_lock_releases", None)
        if callable(sweep):
            try:
                sweep()
            except Exception:  # noqa: BLE001, S110 - cleanup never breaks the loop  # nosec B110
                pass

    # #154 F2: the admitted (owed) path's views of the commit gate. Every call is
    # ONE gate operation retried in place on identifiable contention; none re-runs
    # the iteration, so the paid dispatch between them is never re-entered. Each
    # operation on that path is safe to repeat after an acquisition-time failure:
    # a single ledger critical section (mark_*, complete_retry_barrier,
    # next_dispatch_purpose, retry_bound_exhausted), a deterministic or reused
    # nonce (reserve_dispatch, retry_captured_operation), or a revision-guarded
    # replay (resolve, finalize, settle_retry_exhaustion, fail_delivery_or_block,
    # record_retry_barrier). Contention inside a release never reaches here (F1).
    admitted_gate = (None if commit_gate is None else
                     _InPlaceGate(commit_gate, _await_lock, _gate_step,
                                  LOCK_CONTENTION_PHASE_ADMISSION))
    settled_gate = (None if commit_gate is None else
                    _InPlaceGate(commit_gate, _await_lock, _gate_step,
                                 LOCK_CONTENTION_PHASE_FINALIZATION))
    published_gate = (None if commit_gate is None else
                      _InPlaceGate(commit_gate, _await_lock, _gate_step,
                                   LOCK_CONTENTION_PHASE_PUBLICATION))

    def _commit(rec: dict, gate_resolution=None) -> bool:
        return _await_lock(
            LOCK_CONTENTION_PHASE_FINALIZATION, _commit_once, rec, gate_resolution)

    def _commit_once(rec: dict, gate_resolution=None) -> bool:
        # Idempotent end to end, so _commit may retry it whole: the ownership check
        # re-runs, finalize is revision-guarded and a repeat cursor advance is a no-op.
        _guard_advance()
        if (
            commit_gate is not None
            and gate_resolution is not None
            and gate_resolution.ledger_revision is not None
        ):
            with contextlib.suppress(CursorUnreadable):
                _read_position_patiently(lambda: store.cursor(agent), stamp, sleep, clock)
            _gate_step(commit_gate.finalize)(
                rec,
                gate_resolution,
                expected_revision=gate_resolution.ledger_revision,
            )
            committed = _read_position_patiently(lambda: recv_api.consume_boundary_complete(store, agent, rec),
                                                 stamp, sleep, clock)
            if committed:
                _runtime_idle()
            return committed
        recv_api.commit(store, agent, rec)
        _runtime_idle()
        return True

    def _commit_landed(
        rec: dict,
        gate_resolution,
        landed,
        *,
        outcome: DriveOutcome | None = None,
    ) -> bool:
        proof = landed.proof
        if proof is None:
            return False
        finalization_resolution = gate_resolution
        if gate_resolution.ledger_revision is not None:
            finalization_resolution = _await_lock(
                LOCK_CONTENTION_PHASE_FINALIZATION,
                _gate_step(commit_gate.retain_landed_response),
                rec,
                gate_resolution,
                proof,
            )
            if not (
                finalization_resolution.allows_legacy_commit
                or finalization_resolution.terminal
            ):
                return False
        with contextlib.suppress(OSError):
            store.mark_attempt_finished(agent, rec.get("id"), at=now_iso())
        if not _commit(rec, finalization_resolution):
            return False
        _disposed(rec, site="landed_commit", resolution=finalization_resolution, counted_turn=True, landed=True)
        store.clear_attempt(agent, rec.get("id"))
        store.gc_attempts_below(agent, rec.get("id"))
        if outcome is not None and not outcome.ok:
            try:
                commit_gate.record_landed_work_override(
                    rec,
                    proof,
                    failure_class=outcome.failure_class,
                    summary=outcome.summary,
                )
            except Exception:  # noqa: BLE001, S110 - advisory telemetry  # nosec B110
                # Progress is already durable; telemetry cannot revoke it.
                pass
        return True

    polls = 0
    last_hb: float | None = None
    cur_sleep = idle_interval
    fail_sleep = idle_interval
    start = clock()
    last_capacity_refresh = start

    def _maybe_refresh_capacity(now: float, *, force: bool = False) -> None:
        nonlocal last_capacity_refresh
        if capacity_refresh is None:
            return
        interval = max(0.0, float(capacity_interval_seconds))
        if not force and (now - last_capacity_refresh) < interval:
            return
        last_capacity_refresh = now
        try:
            capacity_refresh()
        except Exception:  # noqa: BLE001 - advisory capacity must never break loop progress
            return

    def _info(record: dict, rec: dict, failure_class: str, *,
              infra_exhausted: bool = False, quarantined: bool = False,
              summary: str | None = None) -> dict:
        attempts = _safe_int((rec or {}).get("attempts_started"))
        bucket = "below_backstop"
        if quarantined:
            bucket = "quarantined"
        elif infra_exhausted:
            bucket = "infra_exhausted"
        elif k_escalate > 0 and usage_park.disposal_attempts(rec) >= k_escalate:
            bucket = "escalate_backstop"
        return {"agent": agent, "msg_id": record.get("id"), "from": record.get("from"),
                "subject": record.get("subject"), "kind": record.get("kind"),
                "request_id": record.get("request_id"),
                "attempts": attempts,  # degrade-low
                "attempts_bucket": bucket,
                "first_started_at": (rec or {}).get("first_started_at"),
                "requeue_generation": (rec or {}).get("requeue_generation"),
                "infra_exhausted": infra_exhausted,
                "quarantined": quarantined,
                "failure_class": failure_class,
                # #202 D3 (review finding 9): an explicit summary carries the REAL
                # reason/remedy to the operator instead of only the ledger's last line.
                "summary": (summary if summary is not None
                            else (rec or {}).get("last_failure_summary") or "")}

    def _dispose(record: dict, *, failure_class: str, reason: str | None,
                 infra_exhausted: bool = False,
                 child_output_tail: dict | None = None,
                 summary: str | None = None,
                 preserve_interrupted_draft: bool = False,
                 moved: bool = False,
                 recovery: bool = False) -> None:
        """Dead-letter the head record (store advances the cursor past it), then stamp
        progress: DL is PROGRESS, not a failed turn, so the heartbeat goes FRESH and
        the failure backoff resets - the supervisor sees progress + never restarts.

        ``summary`` (cold-review FIX 3) overrides the operator-facing notice text
        (default: the ledger's ``last_failure_summary``, via ``_info``). Needed
        because ``_escalate_once``'s remedy no-ops when escalation is already
        latched (a prior, unrelated escalation on this head routed already) - the
        dead-letter notification must still carry the REAL remedy (e.g. the #202 D3
        interruption-budget-exhausted remedy) regardless of that dedupe.

        ``preserve_interrupted_draft`` (cold-review P2-3): the interruption-budget-
        exhausted dispose is the ONE case where the ``<id>.interrupted.md`` sibling
        IS the final progress evidence for the very interruptions that exhausted the
        budget - GC'ing it here (as every other dispose does) destroys it exactly
        when the operator most needs it to inspect/requeue with context. The remedy
        (built by the caller) already names its path."""
        nonlocal last_hb, fail_sleep, unfinished
        rec = store.attempt_record(agent, record.get("id")) or {}
        resolve_note = attention.is_recorded_resolve_note(store, agent, record)
        kept = []                             # the file it was set aside as: a second copy gets a dated name (#1342)

        def _put_aside() -> None:
            if resolve_note:                  # its decision is saved: move past it, never a new dead letter
                recv_api.commit(store, agent, record)
                store.clear_attempt(agent, record.get("id"))
            else:
                kept.append(store.dead_letter(agent, record, reason=reason, failure_class=failure_class,
                                              at=now_iso(), child_output_tail=child_output_tail))

        inbox = store.messages_dir / f"{record.get('id')}.json"
        tried = [recovery]

        def _step() -> bool:
            later, tried[0] = tried[0], True

            def _put_aside_if_owned() -> None:     # under the publication lock, on either path
                if later and wrapper_generation and store.wrapper_wait_generation(agent) != wrapper_generation:
                    raise RuntimeError(f"this program could not confirm that it still owns the seat {agent}; it stops")
                _put_aside()

            _guard_advance()                  # dead-letter ADVANCES the cursor - verify
            #                                   lease ownership first (lead-loop), also on every retry
            if commit_gate is None or moved or legacy_gate_resolution is None:   # moved: no inbound to check
                with store._message_publication_lock():
                    _put_aside_if_owned()
                return True
            return _gate_step(commit_gate.validate_no_admission_authority)(
                record, legacy_gate_resolution, side_effect=_put_aside_if_owned).allows_legacy_commit

        unfinished = True                     # until it is through, a restart or the next poll finishes it
        try:
            allowed = _await_lock(LOCK_CONTENTION_PHASE_FINALIZATION, _step)
        except OSError as exc:                # file in use, disk full: it stays put and is tried again (#1294)
            if not inbox.is_file():
                if not moved:
                    raise                     # moved just now: end here, the next start finishes it
                unfinished = None             # it failed again: go on, never end at every start; the mark stays
                try:
                    left = store.marked_dead_letter(agent, inbox.stem)
                except OSError:
                    left = store.dead_letter_dir / agent / f"{inbox.stem}.unfinished"
                _cannot_read(left, exc)
                return
            allowed = False
            unfinished = (record, {"failure_class": failure_class, "reason": reason, "summary": summary,
                                   "infra_exhausted": infra_exhausted, "child_output_tail": child_output_tail,
                                   "preserve_interrupted_draft": preserve_interrupted_draft})
            if on_health_parked is not None:
                try:
                    on_health_parked(record, "dead_letter_write_failed")
                except Exception:  # noqa: BLE001, S110 - advisory health  # nosec B110
                    pass
            if record.get("id") not in set_aside_reported:
                set_aside_reported.add(record.get("id"))
                try:
                    sys.stderr.write(f"agenttalk wrap: {agent} could not set aside message file {pc.line(str(inbox))}: "
                                     f"another program holds it, or the disk refuses ({pc.line(str(exc.strerror))}). "
                                     "Close that program or free space; agenttalk tries again by itself.\n")
                except (OSError, ValueError, AttributeError):
                    pass
        if not allowed:
            try:
                stamp()
                if on_health_idle is not None and record.get("id") not in set_aside_reported:
                    on_health_idle()
            except OSError:                   # a full disk can refuse the heartbeat too
                pass
            last_hb = clock()
            sleep(fail_sleep)
            fail_sleep = min(max_idle_interval, fail_sleep * 2.0)
            return
        if not recv_api.consume_boundary_complete(store, agent, record):
            stamp()
            sleep(fail_sleep)
            fail_sleep = min(max_idle_interval, fail_sleep * 2.0)
            return
        unfinished = True                     # look again: it may not have been the only one
        if resolve_note:
            try:
                sys.stderr.write(f"agenttalk wrap: {agent} could not read the note that dead letter "
                                 f"{pc.meta_text(record['meta']['dead_letter_msg_id'])} is resolved; skipped it\n")
            except (OSError, ValueError, AttributeError):
                pass
        _disposed(record, site="dead_letter", dead_lettered=not resolve_note,
                  attempts=_safe_int(rec.get("attempts_started")))
        # cold-review FIX 6: the head is durably disposed - GC any <id>.interrupted.md
        # preserved-progress sibling now, so it cannot outlive the head it was
        # recovered for (nothing else ever removes it once a head is dead-lettered).
        # P2-3: EXCEPT the interruption-budget-exhausted dispose, which keeps it
        # (see the docstring above) - ordinary disposes still unlink as today.
        if not preserve_interrupted_draft:
            preserved = _interrupted_draft_path(store, agent, record.get("id"))
            if preserved is not None:
                try:
                    preserved.unlink(missing_ok=True)
                except OSError:
                    pass
        if on_runtime_dead_letter is not None and not resolve_note:
            on_runtime_dead_letter(record)
        _runtime_idle()
        stamp()                               # DL is progress (bypasses drive's stamp)
        if on_health_idle is not None:
            on_health_idle()
        last_hb = clock()
        fail_sleep = idle_interval
        if on_dead_letter is not None and not resolve_note:
            # The disposal already SUCCEEDED (bytes in the sink, cursor advanced) and progress
            # is stamped above; a raising notice callback must not crash the loop and leave it
            # stuck - doctor surfaces the sink regardless (no-silent-disposal). Swallow + return.
            try:
                on_dead_letter({**_info(record, rec, failure_class, infra_exhausted=infra_exhausted,
                                        quarantined=True, summary=summary),
                                **({"dl_id": Path(kept[-1]).stem} if kept and kept[-1] else {})})
            except Exception:  # noqa: BLE001 - a notification must never crash the loop
                return

    def _escalate_once(record: dict, failure_class: str, *, retry_unrouted: bool = True,
                       summary: str | None = None) -> None:
        """Class-agnostic K_escalate backstop: emit an operator escalation, DEDUPED on
        successful ROUTING - not merely on having attempted. An UNROUTED notice (no
        liaison/lead resolved) is retried on subsequent polls so it fires once the operator
        configures a target (codex P2); meanwhile doctor surfaces it LOUD. A routed notice
        latches escalation_routed and never re-sends."""
        if (failure_class not in (CLASS_CONFIG_BLOCKED, CLASS_INFRA)      # these keep the seat stuck: say so
                and attention.is_recorded_resolve_note(store, agent, record)):
            return                                    # about to be skipped; it only repeats a saved decision
        rec = store.attempt_record(agent, record.get("id")) or {}
        if rec.get("escalation_routed") or (rec.get("escalated") and not retry_unrouted):
            return                                    # already routed -> done (deduped)
        try:
            routed = bool(on_escalate(_info(record, rec, failure_class, summary=summary))) \
                if on_escalate is not None else False
        except Exception:  # noqa: BLE001 - a notification must never crash the loop
            routed = False                            # unrouted -> retried + doctor LOUD
        try:
            store.mark_attempt_escalated(agent, record.get("id"), routed=routed)
        except OSError:                  # full disk: not noted; the set-aside step comes next and waits (#1294)
            pass

    config_blocked_ids: set[str] = set()
    set_aside_reported: set[str] = set()
    unfinished: tuple | bool | None = True    # True: look for a set-aside cut short; a tuple: one to retry
    gateway_held_escalated: set[str] = set()

    # ---- the usage-limit park (usage_park). The attempt record is the truth; the small
    # marker file is a published VIEW of it for the readers of seat health.
    park_generation = wrapper_generation or uuid.uuid4().hex
    marker_head: str | None = None          # the head the published marker names
    marker_written_at = 0.0
    outage_memory: dict | None = None

    def _outage_state(change: str = "", *, continued: bool = False, reachable: bool = False) -> dict:
        nonlocal outage_memory
        data = store.dead_letter_attempts(agent)
        if outage_memory is None:
            saved = data.get("provider_outage")
            outage_memory = dict(saved) if isinstance(saved, dict) else {}
        if change in ("failed", "connection"):
            now_e = _now_epoch()
            last = outage_memory.get("last_failure_at", outage_memory.get("connection_at"))
            if not continued and isinstance(last, (int, float)) and now_e - last > CONNECTION_OUTAGE_LIMIT_SECONDS:
                outage_memory = {}
            if reachable:
                outage_memory.pop("connection_at", None)
            else:
                outage_memory.setdefault("connection_at", now_e)
            outage_memory["last_failure_at"] = now_e
            if change == "connection":
                outage_memory["connection_seen"] = True
            if change == "failed":
                outage_memory["tries"] = _safe_int(outage_memory.get("tries")) + 1
        elif change in ("routed", "unrouted"):
            outage_memory["notice_tries"] = _safe_int(outage_memory.get("notice_tries")) + 1
            outage_memory["notice_routed"] = change == "routed"
            outage_memory["notice_next_at"] = _now_epoch() + usage_park.NOTICE_RETRY_SECONDS
        elif change == "reachable":
            outage_memory.pop("connection_at", None)
        elif change == "clear":
            outage_memory = {}
        if change and (data["messages"] or change == "clear"):
            data["provider_outage"] = outage_memory
            try:
                store._write_attempts(agent, data)
            except OSError:  # the wait still works in this process if its bookkeeping cannot be saved
                pass
        return outage_memory

    def _now_epoch() -> float:
        value = _iso_epoch(now_iso())
        return value if value is not None else time.time()

    def _drop_marker() -> None:
        nonlocal marker_head
        try:
            store.clear_usage_limit_park(agent)
        except Exception:  # noqa: BLE001, S110 - a view must never break loop progress  # nosec B110
            pass
        marker_head = None

    def _publish_marker(record: dict, rec: dict) -> None:
        """Write the marker, refresh it at most once a minute, and rewrite it if it is gone.

        The path lookup, the existence check and the write are ONE failure-isolated step: a
        transient PermissionError/OSError from the existence check alone (seen on some Python
        versions, not only from the write) must never escape and stop the loop."""
        nonlocal marker_head, marker_written_at
        head_id = record.get("id")
        now_m = clock()
        try:
            if (marker_head == head_id and (now_m - marker_written_at) < usage_park.MARKER_REFRESH_SECONDS
                    and store.usage_limit_park_path(agent).exists()):
                return
            window = rec.get("limit_window")
            store.write_usage_limit_park(
                agent, window=window if window in usage_park.KNOWN_WINDOWS else None,
                reset_epoch=usage_park.whole_seconds(rec.get("reset_epoch")),
                wake_epoch=usage_park.unused_wake(rec), message_id=head_id,
                parked_at=rec.get("parked_at"), wrapper_generation=park_generation,
                provider=rec.get("limit_provider"), now_epoch=_now_epoch())
            marker_head = head_id
            marker_written_at = now_m
        except Exception:  # noqa: BLE001, S110 - a view must never break loop progress  # nosec B110
            pass

    def _notify_usage_park(record: dict, rec: dict) -> None:
        """One notice per park transition, with its own bookkeeping (an earlier high-attempt
        escalation on the same message never silences it). An unrouted one is retried a
        bounded number of times. Never exactly-once: a crash between the send and its
        record can repeat one notice."""
        key = rec.get("notice_key")
        kind = usage_park.park_kind(rec)
        outage = kind in (usage_park.KIND_OUTAGE, usage_park.KIND_THROTTLED, usage_park.KIND_OVERLOADED)
        outage_state = _outage_state() if outage else {}
        if outage_state.get("notice_routed") and not rec.get("notice_routed"):
            try:
                store.mark_usage_notice(agent, record.get("id"), routed=True, next_at_epoch=None)
            except OSError:
                pass
        if outage and (kind == usage_park.KIND_OUTAGE and _safe_int(outage_state.get("tries")) < 3
                       or outage_state.get("notice_routed")):
            return
        if outage and _safe_int(outage_state.get("notice_tries")) >= usage_park.NOTICE_MAX_TRIES:
            return
        outage_next = outage_state.get("notice_next_at")
        if outage and isinstance(outage_next, (int, float)) and _now_epoch() < outage_next:
            return
        if not key or rec.get("notice_routed") or on_escalate is None:
            return
        if _safe_int(rec.get("notice_tries")) >= usage_park.NOTICE_MAX_TRIES:
            return
        now_e = _now_epoch()
        next_at = rec.get("notice_next_at")
        if isinstance(next_at, (int, float)) and not isinstance(next_at, bool) and now_e < next_at:
            return
        info = _info(record, rec, CLASS_USAGE_LIMIT)
        info["usage_limit"] = {
            "notice_key": key, "window": rec.get("limit_window"),
            "reset_epoch": usage_park.whole_seconds(rec.get("reset_epoch")),
            "wake_epoch": usage_park.unused_wake(rec),
            "again": str(key).startswith("probe:"),
        }
        if usage_park.is_cooldown(rec):
            # A cool-down names its kind and its next try (the saved wake); it has no window or reset.
            info["usage_limit"].update(kind=usage_park.park_kind(rec), next_try_epoch=usage_park.unused_wake(rec))
        try:
            routed = bool(on_escalate(info))
        except Exception:  # noqa: BLE001 - a notification must never crash the loop
            routed = False
        if outage:
            _outage_state("routed" if routed else "unrouted")
        try:
            store.mark_usage_notice(agent, record.get("id"), routed=routed,
                                    next_at_epoch=None if routed else now_e + usage_park.NOTICE_RETRY_SECONDS)
        except OSError:
            if not outage:
                raise
        rec.update(notice_routed=routed, notice_next_at=None if routed else now_e + usage_park.NOTICE_RETRY_SECONDS)
        rec["notice_tries"] = _safe_int(rec.get("notice_tries")) + 1

    def _park_usage_limit(record: dict, rec: dict, *, idle: bool) -> None:
        """Hold a head parked on a usage limit, or cooling down because the provider is overloaded
        or throttling, WITHOUT driving or consuming it. In order: mark the runtime idle (only
        right after a failed turn: the child is reaped and the failed attempt is already
        recorded), say so in health, publish the marker (a usage limit only: a cool-down writes
        none), send the notice if one is due, and only THEN stamp the heartbeat - so a wedged
        poll never reads as alive. Then the capacity reading: at once right after the failed
        turn, which recorded the provider's verdict, else on its interval. The attempt is never
        counted and nothing is disposed."""
        nonlocal last_hb, fail_sleep
        if idle:
            _runtime_idle()
        cooling = usage_park.is_cooldown(rec)
        if on_health_parked is not None:
            try:
                if not cooling:
                    on_health_parked(record, usage_park.REASON_PARKED)
                elif rec.get("park_detail"):
                    on_health_parked(record, usage_park.REASON_PROVIDER_WAIT,
                                     reason_detail=rec.get("park_detail"))
                else:
                    on_health_parked(record, usage_park.REASON_PROVIDER_WAIT)
            except Exception:  # noqa: BLE001, S110 - advisory health  # nosec B110
                pass
        if not cooling:
            _publish_marker(record, rec)
        elif marker_head is not None:
            _drop_marker()                  # a marker of an earlier usage-limit park must not outlive its kind
        _notify_usage_park(record, rec)
        stamp()
        last_hb = clock()
        _maybe_refresh_capacity(last_hb, force=idle)
        sleep(fail_sleep)
        fail_sleep = min(max_idle_interval, fail_sleep * 2.0)

    # #1258: a wait that could not be saved (the helper file was held, or holds no record of the turn), kept for
    # this run only. The helper file serves the waiting; it never decides whether a question gets its turn.
    unsaved_waits: dict[str, dict] = {}

    def _save_limit_wait(record: dict, outcome: DriveOutcome) -> None:
        """Save the wait a turn's provider limit starts (no failure counter moves), then hold the head."""
        head_id = record.get("id")
        at, now_e = now_iso(), _now_epoch()
        usage = {"generation": park_generation, "window": str(outcome.limit_window or ""),
                 "provider": outcome.limit_provider, "now_epoch": now_e,
                 "reset_epoch": usage_park.usable_reset(outcome.limit_reset_epoch, now_e)}
        cool = {"generation": park_generation, "kind": outcome.limit_fact, "detail": outcome.limit_detail,
                "now_epoch": now_e}
        is_usage = outcome.limit_fact == usage_park.FACT_USAGE_LIMIT
        try:
            rec = store.record_attempt_result(
                agent, head_id, failure_class=CLASS_USAGE_LIMIT if is_usage else outcome.failure_class,
                summary=outcome.summary, at=at, **({"usage_limit": usage} if is_usage else {"cooldown": cool}))
        except OSError:
            rec = None
        if rec is None:   # the same wait, in memory: a restart then costs one early try at most
            rec = {}
            if is_usage:
                usage_park.apply_limit_result(rec, at=at, **usage)
            else:
                usage_park.apply_cooldown_result(rec, at=at, **cool)
            unsaved_waits[head_id] = rec
        else:
            unsaved_waits.pop(head_id, None)
        if outcome.limit_fact in (usage_park.FACT_OUTAGE, usage_park.FACT_THROTTLED, usage_park.FACT_OVERLOADED):
            _outage_state("failed", continued=usage_probe is not None,
                          reachable=outcome.limit_fact != usage_park.FACT_OUTAGE)
        elif is_usage and _outage_state():
            _outage_state("reachable")
        _park_usage_limit(record, rec, idle=True)

    def _usage_wait(record: dict) -> tuple[bool, dict | None]:
        """The saved wait of this head: (True, None) when it held the head for this poll, else (False, the probe
        this attempt is, or None). Used before every turn, also a checked question's (#1258)."""
        # A stale in_progress on this head means the process crashed mid-turn last run ->
        # reconcile it as an AMBIGUOUS crash_mid_turn failure (unobserved cause, NOT poison),
        # which also RESETS the consecutive poison run (codex ruling). The write-ahead
        # attempts_started already counted the crashed attempt toward the K_escalate ceiling.
        head_id = record.get("id")
        rec = unsaved_waits.get(head_id)
        if rec is None:
            store.reconcile_crash_in_progress(agent, head_id, at=now_iso())
            rec = store.attempt_record(agent, head_id) or {}
        if not usage_limit_park:
            # Stopping retries is switched off: drive the head as before. A park it carries closes
            # (its time is kept out of every disposal decision) and no retry stays set aside for later.
            store.close_usage_park(agent, head_id, at=now_iso())
        elif usage_park.is_parked(rec):
            now_e = _now_epoch()
            cooling = usage_park.is_cooldown(rec)
            if cooling:
                # ONE validated clock for every decision about a cool-down head in this poll: the reading
                # itself when a wake built from it is displayable, else the real time (the fallback the
                # arming function uses). A wake armed from the real time is then never compared with
                # the rejected reading, which would call it overdue at once.
                now_e = usage_park.cooldown_clock(now_e)
                # The saved time wins over a restart for a cool-down. A wake that cannot be trusted
                # (absent, invalid, already used, or beyond any wake the schedule arms) is armed
                # again here, at its current step, and the head is NOT probed at once.
                rec = unsaved_waits.get(head_id) or store.rearm_cooldown_wake(agent, head_id, now_epoch=now_e) or rec
            wake_is_due = usage_park.wake_due(rec, now_e)
            if rec.get("park_detail") == "connection":
                started = _outage_state().get("connection_at", _iso_epoch(rec.get("parked_at")) or now_e)
                wake_is_due = wake_is_due or now_e >= started + CONNECTION_OUTAGE_LIMIT_SECONDS
            if (cooling or rec.get("parked_generation") == park_generation) and not wake_is_due:
                _park_usage_limit(record, rec, idle=False)
                return True, None
            # One probe: the wrapper was started again, or the stated wake time came. One
            # attempt consumes both triggers; it is written ahead with the attempt start.
            unsaved_waits.pop(head_id, None)
            return False, {"generation": park_generation,
                           "consumed_wake": usage_park.whole_seconds(rec.get("wake_epoch"))
                           if wake_is_due else None}
        return False, None

    _drop_marker()                          # a marker from an earlier run is rewritten if still true

    def _park_config_blocked(record: dict, *, reason_code: str = "config_blocked") -> None:
        """Hold a deterministic local config denial (e.g. a held gateway, an exec-denied bus
        write) at the head WITHOUT consuming it. Emits a distinct advisory HEALTH state (via
        ``on_health_parked``) so status/doctor show the worker as blocked-on-a-message rather
        than a frozen 'idle' - the health-freeze that hid this wedge (#58). The heartbeat still
        stamps (a blocked worker is not dead), so the supervisor does NOT restart it."""
        nonlocal last_hb, fail_sleep
        if on_health_parked is not None:
            # advisory health must never break loop progress
            try:
                on_health_parked(record, reason_code)
            except Exception:  # noqa: BLE001, S110  # nosec
                pass
        _escalate_once(record, CLASS_CONFIG_BLOCKED, retry_unrouted=False)
        stamp()                          # keeps wrapper heartbeat and lead-loop lease fresh
        last_hb = clock()
        sleep(fail_sleep)
        fail_sleep = min(max_idle_interval, fail_sleep * 2.0)

    def _hold_park(record: dict, *, notify: bool = True) -> None:
        """Blocked-but-alive RE-DRIVING park for a TRANSIENT gateway HOLD (CLASS_GATEWAY_HELD,
        #62): the mint refused because the gateway is held/unresolved - NO child spawned, NO
        spend. CLEAR the write-ahead attempt (drive() already stamped it via record_attempt_start)
        so NO failure counter climbs and attempts_started never reaches a ceiling -> the held head
        is NEVER dead-lettered (operator ruling: park a held message indefinitely). The head is
        left UNCOMMITTED, so the next poll re-drives it and it self-heals the instant the hold
        clears. Distinct from _park_config_blocked, which persists last_failure_class=config_blocked
        and thereby sticky-latches at the entry re-park (never re-driving). The heartbeat is
        re-stamped (drive() cleared it on the failed turn) so a held worker reads as blocked, not
        dead -> the supervisor does NOT restart it (no restart-storm under a long hold). Health is
        surfaced by drive()'s health_writer.failure (STATE_RATE_LIMITED_OR_OUTAGE + 'gateway_held'),
        so this park does not also write health (avoiding a state flip-flop).

        Escalate ONCE per head on first entering the held state: an operator-placed hold is
        expected (park indefinitely, ruling), but a LedgerHold can also be AUTONOMOUS (an
        unresolved provider attempt, a clock anomaly) that the operator never heard about - a
        silent indefinite fleet stall. The one-shot routed notice restores the signal master
        emitted via config_blocked, without a per-poll storm. The dedup lives in the loop
        (gateway_held_escalated), NOT the attempt record, which clear_attempt wipes every poll.

        TRADE-OFF (bounded, fail-safe): clearing the attempt also forgets any PRIOR genuine
        failures on this head, so a message that is BOTH intermittently-held AND poison has its
        poison run reset each hold. On ovh-qwen this is bounded by the ledger's per-message caps
        (300s wall / 8 calls / EUR 0.50) -> ChildTurnCapExceeded -> config_blocked park, so it
        cannot retry a poison message forever. It errs toward retrying (never toward a wrongful
        dead-letter). It is unavoidable: preserving history via record_attempt_result would let the
        write-ahead attempts_started climb into the K_escalate dispose, dead-lettering the held
        head - exactly what park-indefinitely forbids."""
        nonlocal last_hb, fail_sleep, held_head_id, held_head_persisted
        head_id = record.get("id")
        held_head_id = head_id if isinstance(head_id, str) else None
        if held_head_id is not None and held_head_id != held_head_persisted:
            store.write_gateway_held(agent, held_head_id)     # a replacement wrapper must still know the head is held
            held_head_persisted = held_head_id
        if notify and isinstance(head_id, str) and head_id not in gateway_held_escalated:
            gateway_held_escalated.add(head_id)
            try:                              # a notification must never crash the loop
                if on_escalate is not None:
                    on_escalate(_info(record, {}, CLASS_GATEWAY_HELD))
            except Exception:  # noqa: BLE001, S110  # nosec
                pass
        store.clear_attempt(agent, head_id)
        stamp()                          # blocked != dead: keep heartbeat + lead-loop lease fresh
        last_hb = clock()
        sleep(fail_sleep)
        fail_sleep = min(max_idle_interval, fail_sleep * 2.0)

    # ---- a stand-down behind a HELD head (#488). The wrapper reads only its oldest unread message, and a held head
    # (a sticky config_blocked park, a usage-limit or provider park, a gateway hold that is re-driven every poll) is
    # not consumed, so a `release` queued behind it was never read and the wrapper never left. The cursor is one
    # position: reading the release would also consume the head. So the release is NOT consumed here. It is looked
    # at, validated by the same rules as any other release, recorded as honoured (durably, before the loop exits), and
    # the loop returns between turns without touching the head. The release stays unread until the head is resolved; a
    # later wrapper that reaches it consumes it WITHOUT standing down again (it was honoured already).
    # set by _hold_park: the gateway-hold park leaves no attempt record behind. It is also kept on disk, so a wrapper
    # that replaces this one (a restart, a crash) starts with the same knowledge and looks for a queued release
    # before it re-drives the head.
    held_head_id: str | None = store.read_gateway_held(agent)
    held_head_persisted: str | None = held_head_id

    def _head_is_held(record: dict, rec: dict) -> bool:
        head_id = record.get("id")
        return bool(
            rec.get("last_failure_class") == CLASS_CONFIG_BLOCKED
            or usage_park.is_parked(rec)
            or rec.get("park_state") in usage_park.PARK_STATES
            or (isinstance(head_id, str) and held_head_id == head_id))

    def _stand_down_behind_held_head(record: dict) -> bool:
        """True when a valid, not yet honoured release addressed to this agent waits behind the held head and
        was recorded as honoured. Fails closed: any doubt (the inbox cannot be read, the record cannot be
        written) is False and the head stays held, as before."""
        try:
            head_id = record.get("id")
            honoured = store.stand_down_honoured_ids(agent)      # read once, not once per inbox record
            found = [r["id"] for r in recv_api.records(store, agent, include_control=True)
                     if isinstance(r.get("id"), str) and r["id"] != head_id
                     and r.get("kind") in LOOP_CONTROL_KINDS
                     and r["id"] not in honoured
                     and classify_loop_control(store, r) == "stop"]
        except Exception:  # noqa: BLE001 - a doubt never stands the wrapper down
            return False
        if not found:
            if polls == 1:  # #147: reset only after checking for releases. Keep the interruption warning.
                data = store.dead_letter_attempts(agent)
                saved = data["messages"].get(head_id)
                if (isinstance(saved, dict) and saved.get("last_failure_class") == CLASS_CONFIG_BLOCKED
                        and not saved.get("in_progress") and not saved.get("promoted_by_generation")
                        and missing_answer.withdrawn(store, agent, record) is False):
                    saved.update(last_failure_class=None, escalated=False, escalation_routed=False,
                                 attempts_started=0, excluded_attempts=0, ambiguous_failures=0,
                                 poison_eligible_failures=0, infra_failures=0, interrupted_watchdog_consecutive=0)
                    try:
                        store._write_attempts(agent, data)
                    except OSError:
                        pass  # The ordinary check below still honours a saved stop.
            return False
        # Ownership first, OUTSIDE the broad except above and before anything is recorded: a managed controller
        # that lost its lease must not consume the operator's stand-down. The check raises and the loop exits
        # lease-lost, exactly as at every other boundary that advances the cursor.
        _guard_advance()
        try:
            return bool(store.record_stand_down_honoured(agent, found, at=now_iso()))
        except Exception:  # noqa: BLE001 - a doubt never stands the wrapper down
            return False

    def _cannot_read(path: Path, exc: Exception) -> None:   # also: a write that failed again
        if path not in set_aside_reported:
            set_aside_reported.add(path)
            sys.stderr.write(f"agenttalk wrap: {agent} cannot finish with {pc.line(str(path))} "
                             f"({pc.line(str(exc))}); "
                             "a set-aside that was cut short stays there, unfinished\n")

    from . import unsent_drafts

    reminder_scan = unsent_drafts.ReminderScan(store, agent)
    reminder_warnings: list[str] = []
    reminder_started = False

    def _scan_reminders(record: dict | None, monotonic: float | None):
        draft_proof.notify_pending(store, agent)
        current = record.get("id") if isinstance(record, dict) else None
        current = current if isinstance(current, str) else None
        if monotonic is None:
            if not reply_transport.stray_reply_drafts(store, agent, exclude_id=current):
                return [], []
            monotonic = clock()
        wall = _iso_epoch(now_iso())
        if wall is None:
            return reminder_scan.unknown_clock(current_id=current)
        return reminder_scan.scan(current_id=current, wall=wall, monotonic=monotonic)

    while True:
        if max_polls is not None and polls >= max_polls:
            return turns
        if max_wall is not None and (clock() - start) >= max_wall:
            return turns
        polls += 1
        _finish_stranded_releases()
        record = _read_position_patiently(lambda: _await_lock(
            LOCK_CONTENTION_PHASE_ADMISSION, recv_api.next_record, store, agent), stamp, sleep, clock)
        now = clock()
        if unfinished:                        # a set-aside that failed, or (at start) may have been cut short
            failed, again = unfinished if unfinished is not True else (None, None)
            cut = None if again else store.unfinished_dead_letter(agent, _cannot_read)
            stuck = None
            if cut is not None and (record is None or record["id"] > cut.id):
                stuck = recv_api.to_record(cut, mode=recv_api.GLOBAL, cursor_before=store.cursor(agent),
                                           cursor_after=cut.id)
            elif again and record is not None and record["id"] == failed["id"]:
                stuck = failed
            if stuck is None:
                unfinished = None if cut is None else True
                try:
                    _gc_attempts(store, agent)
                except OSError:
                    pass
            elif again and _stand_down_behind_held_head(stuck):
                return turns                  # a release behind a message that cannot be set aside
            else:  # retried here, ahead of the gate's admission: that writes too, and a full disk would end us
                last = store.attempt_record(agent, stuck["id"]) or {}
                again = again or {"failure_class": last.get("last_failure_class") or CLASS_AMBIGUOUS,
                                  "reason": last.get("last_failure_summary"), "preserve_interrupted_draft": True}
                if last.get("escalated"):     # an undelivered warning keeps its retry
                    _escalate_once(stuck, again["failure_class"], summary=again.get("summary"))
                _dispose(stuck, moved=cut is not None, recovery=True, **again)
                continue
        if not reminder_started:
            current = record.get("id") if isinstance(record, dict) else None
            if reply_transport.stray_reply_drafts(store, agent, exclude_id=current):
                _guard_advance()
                reminder_warnings, _ = _scan_reminders(record, now)
            reminder_started = True
        if marker_head is not None and (record is None or record.get("id") != marker_head):
            _drop_marker()                  # the parked head was consumed or is gone
        if held_head_id is not None and (record is None or record.get("id") != held_head_id):
            held_head_id = None             # the held head was consumed or is gone
            if held_head_persisted is not None:
                store.write_gateway_held(agent, None)
                held_head_persisted = None
        if on_idle_poll is not None:
            # Between turns by construction (no turn runs on this thread), on EVERY poll:
            # a head that is parked (usage limit, sticky config failure, blocked gate) must
            # not make a request wait for hours.
            on_idle_poll()
        if record is None:
            if last_hb is None or (now - last_hb) >= heartbeat_interval:
                if reply_transport.stray_reply_drafts(store, agent):
                    _guard_advance()
                    reminder_warnings, _ = _scan_reminders(None, now)
                else:
                    reminder_warnings = []
            # IDLE. First consult the proactive CADENCE hook (WP3): it gates due-ness
            # itself and, when due, drives at most ONE synthetic sweep turn - WITHOUT
            # ever advancing the cursor / recording an attempt / dead-lettering (this
            # idle branch contains none of that machinery, by construction).
            res = cadence() if cadence is not None else None
            if res is not None and res.ran and not res.ok:
                # FAILED sweep (controller-HEALTH, not poison): the hook already updated its
                # own backoff + escalation. WITHHOLD the idle heartbeat this poll so a
                # persistently-failing controller goes stale and the supervisor notices; do
                # NOT advance any cursor. Back off and keep listening.
                sleep(cur_sleep)
                cur_sleep = min(max_idle_interval, cur_sleep * 2.0)
                continue
            if res is not None and res.ran:
                _runtime_idle()
            # No cadence, not due, a no-op sweep, or a SUCCESSFUL sweep: keep the heartbeat
            # fresh (+ renew the lease for the managed lead-loop, via the injected stamp),
            # then back off while the bus is quiet.
            if last_hb is None or (now - last_hb) >= heartbeat_interval:
                stamp()
                if on_health_idle is not None:
                    if reminder_warnings:
                        on_health_idle(warnings=reminder_warnings)
                    else:
                        on_health_idle()
                last_hb = now
                _maybe_refresh_capacity(now)
            sleep(cur_sleep)
            cur_sleep = min(max_idle_interval, cur_sleep * 2.0)
            continue
        cur_sleep = idle_interval                       # reset backoff on activity
        if is_terminal_control(record):
            _commit(record)                             # consume + skip (control)
            continue
        control = classify_loop_control(store, record)
        if control == "stop":
            if store.stand_down_honoured(agent, record.get("id")):
                # #488: an earlier wrapper already stood down for this release while a held head sat in front of
                # it. The release is spent: consume it and keep running (the operator started this wrapper after it).
                _commit(record)
                continue
            # a VALID, authorized, human/emergency-marked release/end: the wrapper
            # owns loop-exit (the model is a pure handler). Consume it + STAND DOWN.
            _commit(record)
            return turns
        if control == "invalid_control":
            # an unauthorized / unmarked / reasonless release|end (incl. the old
            # unmarked-end bypass): COMMIT it so it never redelivers and is never
            # driven into the model, then KEEP LISTENING (idle stays listening).
            _commit(record)
            continue

        # #488: a release behind a HELD head is looked for here, before the admission gate's early waiting
        # branches (which `continue` before the park decisions below), before any re-probe and before any drive:
        # between turns, and no turn is started after the stand-down is accepted.
        held_rec = unsaved_waits.get(record.get("id")) or store.attempt_record(agent, record.get("id")) or {}
        if (_head_is_held(record, held_rec)
                and _stand_down_behind_held_head(record)):
            return turns

        # #475 `task --fresh`: before anything is counted or reserved for this message
        ready = prepare_head is None or prepare_head(record)
        if ready is None and _commit(record):
            continue                        # cancelled: consumed without a turn
        if not ready:
            _hold_park(record, notify=False)
            continue

        legacy_gate_resolution = None
        if commit_gate is not None:
            from .obligations import GateError, ResolverState

            resolution = _await_lock(
                LOCK_CONTENTION_PHASE_ADMISSION,
                _gate_step(commit_gate.admit_or_finalize),
                record,
            )
            if resolution.allows_legacy_commit:
                legacy_gate_resolution = resolution
            if not resolution.allows_legacy_commit:
                if resolution.state in {
                    ResolverState.BLOCKED,
                    ResolverState.BLOCKED_POLICY,
                    ResolverState.BLOCKED_COMPLIANCE,
                    ResolverState.INDETERMINATE,
                    ResolverState.IN_PROGRESS,
                    ResolverState.DEFERRED,
                }:
                    stamp()
                    if on_health_idle is not None:
                        on_health_idle()
                    sleep(fail_sleep)
                    fail_sleep = min(max_idle_interval, fail_sleep * 2.0)
                    continue
                if resolution.terminal:
                    _guard_advance()
                    finalized = _await_lock(
                        LOCK_CONTENTION_PHASE_FINALIZATION,
                        _gate_step(commit_gate.finalize),
                        record,
                        resolution,
                        expected_revision=resolution.ledger_revision,
                    )
                    if finalized.state == ResolverState.INDETERMINATE:
                        if (
                            resolution.key is not None
                            and finalized.reason == "finalization CAS contention exhausted"
                        ):
                            _settle_retry_exhaustion(
                                record,
                                resolution.key,
                                category="finalization",
                                reason="finalization CAS contention exhausted",
                            )
                        sleep(fail_sleep)
                        fail_sleep = min(max_idle_interval, fail_sleep * 2.0)
                        continue
                    if resolution.key is not None and resolution.compliance_success:
                        settled_gate.mark_satisfied(resolution.key)
                    consumed = _runtime_idle_if_consumed(record)
                    landed = (
                        finalized.terminal
                        and finalized.landed_evidence_id is not None
                        and finalized.landed_evidence_id == finalized.evidence_id
                    )
                    if consumed:
                        _disposed(record, site="admission_terminal", resolution=resolution, finalized=finalized)
                    if consumed and landed:
                        store.clear_attempt(agent, record.get("id"))
                        _gc_attempts(store, agent)
                        if on_health_idle is not None:
                            on_health_idle()
                        turns += 1
                    stamp()
                    if consumed:
                        last_hb = clock()
                        fail_sleep = idle_interval
                        if max_turns is not None and turns >= max_turns:
                            return turns
                    else:
                        sleep(fail_sleep)
                        fail_sleep = min(max_idle_interval, fail_sleep * 2.0)
                    continue
                if resolution.state != ResolverState.OWED_UNSATISFIED:
                    stamp()
                    sleep(fail_sleep)
                    fail_sleep = min(max_idle_interval, fail_sleep * 2.0)
                    continue

                key = resolution.key
                if key is None:
                    stamp()
                    sleep(fail_sleep)
                    continue
                captured = settled_gate.captured_operation(key)
                if captured is not None:
                    may_retry = settled_gate.record_retry_barrier(
                        key,
                        category="operation_infra",
                        expected_revision=resolution.scoped_revision,
                    )
                    if may_retry:
                        if published_gate.retry_captured_operation(captured, record):
                            settled_gate.mark_captured_operation_succeeded(captured)
                        else:
                            settled_gate.complete_retry_barrier(
                                key, category="operation_infra")
                    else:
                        latest = settled_gate.resolve(record)
                        should_settle = latest.terminal or latest.state in {
                            ResolverState.BLOCKED,
                            ResolverState.BLOCKED_POLICY,
                            ResolverState.BLOCKED_COMPLIANCE,
                        } or settled_gate.retry_bound_exhausted(
                            key,
                            category="operation_infra",
                        )
                        if not should_settle:
                            stamp()
                            sleep(fail_sleep)
                            fail_sleep = min(max_idle_interval, fail_sleep * 2.0)
                            continue
                        _guard_advance()
                        exhausted_at_admission = _settle_retry_exhaustion(
                            record,
                            key,
                            category="operation_infra",
                            reason="captured bus operation exhausted its durable retry bound",
                            permit=captured,
                        )
                        settled_gate.cleanup_permit(captured)
                        stamp()
                        if not recv_api.consume_boundary_complete(store, agent, record):
                            sleep(fail_sleep)
                            fail_sleep = min(max_idle_interval, fail_sleep * 2.0)
                        else:
                            _disposed(
                                record,
                                site="captured_exhausted_at_admission",
                                resolution=exhausted_at_admission,
                                finalized=exhausted_at_admission,
                            )
                        continue
                    resolution = settled_gate.resolve(record)
                    if resolution.terminal:
                        _guard_advance()
                        finalized = settled_gate.finalize(record, resolution)
                        if finalized.state != ResolverState.INDETERMINATE:
                            if resolution.compliance_success:
                                settled_gate.mark_satisfied(key)
                            settled_gate.cleanup_permit(captured)
                            consumed = _runtime_idle_if_consumed(record)
                            if consumed:
                                _disposed(record, site="captured_terminal", resolution=resolution, finalized=finalized)
                            stamp()
                            if consumed:
                                turns += 1
                            else:
                                sleep(fail_sleep)
                                fail_sleep = min(
                                    max_idle_interval,
                                    fail_sleep * 2.0,
                                )
                            if consumed and max_turns is not None and turns >= max_turns:
                                return turns
                        else:
                            if finalized.reason == "finalization CAS contention exhausted":
                                _settle_retry_exhaustion(
                                    record,
                                    key,
                                    category="finalization",
                                    reason="finalization CAS contention exhausted",
                                )
                    else:
                        sleep(fail_sleep)
                        fail_sleep = min(max_idle_interval, fail_sleep * 2.0)
                    continue

                held, usage_probe = _usage_wait(record)    # #1258: the saved wait holds a checked question too
                if held:
                    continue
                purpose = admitted_gate.next_dispatch_purpose(key)
                if purpose is None:
                    if admitted_gate.dispatch_exhausted(key):
                        _guard_advance()
                        failed_delivery = settled_gate.fail_delivery_or_block(
                            record,
                            key,
                            reason=(
                                "agent computed but did not emit the owed reply "
                                "(model/prompt-compliance gap)"
                            ),
                            expected_revision=resolution.scoped_revision,
                        )
                        consumed = _runtime_idle_if_consumed(record)
                        if consumed:
                            _disposed(
                                record,
                                site="dispatch_exhausted_at_admission",
                                resolution=failed_delivery,
                                finalized=failed_delivery,
                            )
                        stamp()
                        if consumed:
                            fail_sleep = idle_interval
                        else:
                            sleep(fail_sleep)
                            fail_sleep = min(max_idle_interval, fail_sleep * 2.0)
                    else:
                        stamp()
                        sleep(fail_sleep)
                        fail_sleep = min(max_idle_interval, fail_sleep * 2.0)
                    continue
                try:
                    permit = admitted_gate.reserve_dispatch(resolution, purpose=purpose)
                except GateError:
                    stamp()
                    sleep(fail_sleep)
                    fail_sleep = min(max_idle_interval, fail_sleep * 2.0)
                    continue
                try:
                    dispatch_record = admitted_gate.dispatch_record(record, permit)
                except GateError:
                    stamp()
                    sleep(fail_sleep)
                    fail_sleep = min(max_idle_interval, fail_sleep * 2.0)
                    continue
                # interruption accounting deliberately not wired for admitted
                # dispatches - commit-gate integration is the #201 PR-2 work; see
                # connector P1 2026-08-25
                _read_position_patiently(lambda: store.cursor(agent), stamp, sleep, clock)
                try:
                    store.record_attempt_start(agent, record, attempt_id=uuid.uuid4().hex[:12], at=now_iso(),
                                               **({} if usage_probe is None else {"usage_probe": usage_probe}))
                except OSError:  # nosec B110 - #1258: the turn starts anyway, as on main (the file serves the wait)
                    pass
                if usage_probe is not None:
                    _drop_marker()
                outcome = _as_outcome(drive(dispatch_record))
                if outcome.limit_detail == "connection":
                    # A resumed wait keeps its first-failure deadline, even after sleep.
                    started = _outage_state("connection", continued=usage_probe is not None)["connection_at"]
                    if _now_epoch() >= started + CONNECTION_OUTAGE_LIMIT_SECONDS:
                        outcome = replace(outcome, failure_class=CLASS_AMBIGUOUS, limit_fact=None)
                if (outcome.limit_fact not in (usage_park.FACT_OUTAGE, usage_park.FACT_THROTTLED,
                                               usage_park.FACT_OVERLOADED, usage_park.FACT_USAGE_LIMIT)
                        and outcome.limit_detail != "connection"
                        and _outage_state()):
                    _outage_state("clear")
                action_infra = (
                    outcome.bus_action_infra or outcome.failure_class == CLASS_INFRA
                )
                resolution = settled_gate.resolve(record)
                post_budget_composing = resolution.reason == "post_budget_composing"
                # #1258: the provider's usage limit or Codex's limit sentence (an overload stays with #1260).
                limit = (usage_limit_park and outcome.failure_class == CLASS_INFRA and not outcome.interrupted
                         and outcome.limit_fact in (usage_park.FACT_USAGE_LIMIT, usage_park.FACT_THROTTLED,
                                                    usage_park.FACT_OUTAGE, usage_park.FACT_SIGN_IN))
                waits = (limit and resolution.state == ResolverState.OWED_UNSATISFIED
                         and not post_budget_composing)
                # An unused turn is set back FIRST, then the wait is saved: a crash between the two costs one early try.
                sent = outcome.bus_action_attempted
                if waits and settled_gate.release_unused_dispatch(permit, action_attempted=sent):
                    _save_limit_wait(record, outcome)
                    continue
                action_rejected = outcome.bus_action_rejected or (
                    resolution.state == ResolverState.OWED_UNSATISFIED
                    and outcome.bus_action_attempted
                    and not action_infra
                )
                pre_write = settled_gate.mark_dispatch_result(
                    permit,
                    action_attempted=outcome.bus_action_attempted,
                    action_rejected=action_rejected,
                    action_infra=action_infra,
                    refused=_refused_write(outcome) if action_infra else None,
                )
                # #1257, #1285: a failed send with proof that nothing was saved has no operation to publish again:
                # an ordinary failed turn, bounded below like any other, also when the turn was cut off: stopping would
                # only delay a reply still on its way. Not for a provider outage, which would use up the queue (#1260).
                # A known refusal (#1257) and #1258's limit are handled as before.
                send_failed_alone = outcome.bus_action_infra and outcome.failure_class != CLASS_INFRA
                unsaved = (action_infra and (limit or send_failed_alone)
                           and settled_gate.captured_operation(key) is None and settled_gate.nothing_saved(permit))
                retry_capture = action_infra and not (pre_write or unsaved)
                if limit and unsaved:
                    if waits and not settled_gate.dispatch_exhausted(key):
                        _save_limit_wait(record, outcome)    # a used turn counts; the next turn waits
                        continue
                store.clear_attempt(agent, record.get("id"))
                if post_budget_composing:
                    resolution = settled_gate.resolve(record)
                    action_infra = settled_gate.captured_operation(key) is not None
                    retry_capture = action_infra
                if (
                    resolution.state == ResolverState.OWED_UNSATISFIED
                    and outcome.bus_action_attempted
                    and not action_infra and not post_budget_composing    # the expiry has already classified it
                ):
                    settled_gate.mark_unsatisfied_attempt(
                        permit,
                        reason="attempted action did not legally terminate this obligation",
                    )
                if resolution.terminal:
                    _guard_advance()
                    finalized = settled_gate.finalize(record, resolution)
                    if finalized.state != ResolverState.INDETERMINATE:
                        if resolution.compliance_success:
                            settled_gate.mark_satisfied(key)
                        settled_gate.cleanup_permit(permit)
                        consumed = _runtime_idle_if_consumed(record)
                        if consumed:
                            _disposed(record, site="admitted_terminal", resolution=resolution, finalized=finalized)
                        stamp()
                        if consumed:
                            last_hb = clock()
                            fail_sleep = idle_interval
                            turns += 1
                        else:
                            sleep(fail_sleep)
                            fail_sleep = min(max_idle_interval, fail_sleep * 2.0)
                        if consumed and max_turns is not None and turns >= max_turns:
                            return turns
                        continue
                    if finalized.reason == "finalization CAS contention exhausted":
                        _settle_retry_exhaustion(
                            record,
                            key,
                            category="finalization",
                            reason="finalization CAS contention exhausted",
                        )
                    sleep(fail_sleep)
                    fail_sleep = min(max_idle_interval, fail_sleep * 2.0)
                    continue
                if retry_capture:
                    may_retry = settled_gate.record_retry_barrier(
                        key,
                        category="operation_infra",
                        expected_revision=resolution.scoped_revision,
                    )
                    if may_retry:
                        if published_gate.retry_captured_operation(permit, record):
                            settled_gate.mark_captured_operation_succeeded(permit)
                            resolution = settled_gate.resolve(record)
                            if resolution.terminal:
                                _guard_advance()
                                finalized = settled_gate.finalize(record, resolution)
                                if finalized.state != ResolverState.INDETERMINATE:
                                    if resolution.compliance_success:
                                        settled_gate.mark_satisfied(key)
                                    settled_gate.cleanup_permit(permit)
                                    consumed = _runtime_idle_if_consumed(record)
                                    if consumed:
                                        _disposed(
                                            record,
                                            site="admitted_retry_terminal",
                                            resolution=resolution,
                                            finalized=finalized,
                                        )
                                    stamp()
                                    if consumed:
                                        turns += 1
                                    else:
                                        sleep(fail_sleep)
                                        fail_sleep = min(
                                            max_idle_interval,
                                            fail_sleep * 2.0,
                                        )
                                    if (
                                        consumed
                                        and max_turns is not None
                                        and turns >= max_turns
                                    ):
                                        return turns
                                    continue
                                if (
                                    finalized.reason
                                    == "finalization CAS contention exhausted"
                                ):
                                    settled = _settle_retry_exhaustion(
                                        record,
                                        key,
                                        category="finalization",
                                        reason="finalization CAS contention exhausted",
                                    )
                                    if settled.terminal:
                                        settled_gate.cleanup_permit(permit)
                                sleep(fail_sleep)
                                fail_sleep = min(
                                    max_idle_interval,
                                    fail_sleep * 2.0,
                                )
                                continue
                        else:
                            settled_gate.complete_retry_barrier(
                                key, category="operation_infra")
                    else:
                        latest = settled_gate.resolve(record)
                        should_settle = latest.terminal or latest.state in {
                            ResolverState.BLOCKED,
                            ResolverState.BLOCKED_POLICY,
                            ResolverState.BLOCKED_COMPLIANCE,
                        } or settled_gate.retry_bound_exhausted(
                            key,
                            category="operation_infra",
                        )
                        if not should_settle:
                            stamp()
                            sleep(fail_sleep)
                            fail_sleep = min(max_idle_interval, fail_sleep * 2.0)
                            continue
                        _guard_advance()
                        exhausted_after_drive = _settle_retry_exhaustion(
                            record,
                            key,
                            category="operation_infra",
                            reason="captured bus operation exhausted its durable retry bound",
                            permit=permit,
                        )
                        settled_gate.cleanup_permit(permit)
                        stamp()
                        if not recv_api.consume_boundary_complete(store, agent, record):
                            sleep(fail_sleep)
                            fail_sleep = min(max_idle_interval, fail_sleep * 2.0)
                        else:
                            _disposed(
                                record,
                                site="captured_exhausted_after_drive",
                                resolution=exhausted_after_drive,
                                finalized=exhausted_after_drive,
                            )
                        continue
                if settled_gate.dispatch_exhausted(key) and not retry_capture:
                    _guard_advance()
                    failed_after_drive = settled_gate.fail_delivery_or_block(
                        record,
                        key,
                        reason=(
                            "agent computed but did not emit the owed reply "
                            "(model/prompt-compliance gap)"
                        ),
                        expected_revision=resolution.scoped_revision,
                    )
                    consumed = _runtime_idle_if_consumed(record)
                    if consumed:
                        _disposed(
                            record,
                            site="dispatch_exhausted_after_drive",
                            resolution=failed_after_drive,
                            finalized=failed_after_drive,
                        )
                    settled_gate.cleanup_permit(permit)
                    stamp()
                    if consumed:
                        fail_sleep = idle_interval
                    else:
                        sleep(fail_sleep)
                        fail_sleep = min(max_idle_interval, fail_sleep * 2.0)
                    continue
                sleep(fail_sleep)
                fail_sleep = min(max_idle_interval, fail_sleep * 2.0)
                continue

        if (
            commit_gate is not None
            and legacy_gate_resolution is not None
            and legacy_gate_resolution.reason in {
                "no_admission_finalization_pending",
                "no_admission_disposition_pending",
            }
        ):
            _guard_advance()
            retained_finalized = _await_lock(
                LOCK_CONTENTION_PHASE_FINALIZATION,
                _gate_step(commit_gate.finalize),
                record,
                legacy_gate_resolution,
                expected_revision=legacy_gate_resolution.ledger_revision,
            )
            if _runtime_idle_if_consumed(record):
                _disposed(
                    record,
                    site="no_admission_pending",
                    resolution=legacy_gate_resolution,
                    finalized=retained_finalized,
                )
                store.clear_attempt(agent, record.get("id"))
                store.gc_attempts_below(agent, record.get("id"))
                stamp()
                last_hb = clock()
                fail_sleep = idle_interval
                turns += 1
                if max_turns is not None and turns >= max_turns:
                    return turns
                continue
            stamp()
            sleep(fail_sleep)
            fail_sleep = min(max_idle_interval, fail_sleep * 2.0)
            continue

        if commit_gate is not None and legacy_gate_resolution is not None:
            landed = _await_lock(
                LOCK_CONTENTION_PHASE_ADMISSION,
                _gate_step(commit_gate.resolve_landed_response),
                record,
            )
            if landed.unavailable_reason is not None:
                stamp()
                if on_health_idle is not None:
                    on_health_idle()
                last_hb = clock()
                sleep(fail_sleep)
                fail_sleep = min(max_idle_interval, fail_sleep * 2.0)
                continue
            if landed.proof is not None:
                if _commit_landed(record, legacy_gate_resolution, landed):
                    stamp()
                    if on_health_idle is not None:
                        on_health_idle()
                    last_hb = clock()
                    fail_sleep = idle_interval
                    turns += 1
                    if max_turns is not None and turns >= max_turns:
                        return turns
                else:
                    stamp()
                    sleep(fail_sleep)
                    fail_sleep = min(max_idle_interval, fail_sleep * 2.0)
                continue

        # ---- dead-letter: bound the at-least-once retry of a POISON head message ----
        # #7-fix-5: set below (non-None) only when this turn's drive() is the ONE
        # re-probe allowed by the generation-mismatch fall-through further down -
        # threaded through to the result-recording block so a re-probe that fails
        # (whether via direct config_blocked or via re-promotion) re-parks with THE
        # CURRENT generation, not the stale one that granted the re-probe. Without
        # this, a re-probe failing DIRECTLY as config_blocked (never_started False,
        # so the promotion path below never runs) would leave the old generation on
        # the record forever, granting every later generation a further free
        # re-probe.
        reprobe_generation_consumed: str | None = None
        head_id = record.get("id")
        if (store.attempt_record(agent, head_id) or {}).get("turn_finished_at"):
            if _commit(record, legacy_gate_resolution):
                missing_answer.notify(store, agent, record, gate=legacy_gate_resolution,
                                      told=record.get("warned"), sleep=sleep)
                store.clear_attempt(agent, head_id)
            continue
        waiting = unsaved_waits.get(head_id) or store.attempt_record(agent, head_id) or {}
        if ((waiting.get("park_detail") == "connection" or waiting.get("connection_exhausted"))
                and (missing_answer.withdrawn(store, agent, record)
                     or reply_transport.landed_reply_exists(store, agent=agent, record=record))
                and _commit(record, legacy_gate_resolution)):
            _disposed(record, site="withdrawn", counted_turn=False)
            store.clear_attempt(agent, head_id)
            unsaved_waits.pop(head_id, None)
            continue
        if waiting.get("connection_exhausted"):
            _dispose(record, failure_class=CLASS_AMBIGUOUS, reason="provider connection failed")
            continue
        held, usage_probe = _usage_wait(record)
        if held:
            continue
        rec = store.attempt_record(agent, head_id) or {}
        if rec.get("last_failure_class") == CLASS_CONFIG_BLOCKED:
            # #205 cold-review P1-A: a sticky config_blocked park never re-fires under
            # an unchanged class - but the operator CAN fix the underlying denial
            # (workspace trust, git, auth) and RESTART the wrapper. A restart mints a
            # NEW wrapper_generation (cli.py, once per process); when it differs from
            # the generation that PROMOTED this head, that is exactly "operator
            # intervention implies restart" - allow ONE re-probe drive instead of
            # re-parking blind. Fall through (no continue) WITHOUT calling
            # _park_config_blocked: the entry cap block below is gated on
            # last_failure_class != CLASS_CONFIG_BLOCKED, so it stays skipped too -
            # the re-probe reaches drive() untouched by the other ceilings. If the
            # workspace is still broken, the never-started counting (below) re-
            # promotes and re-parks recording the NEW generation, so a same-generation
            # entry after that re-parks immediately again (no re-probe storm).
            promoted_gen = rec.get("promoted_by_generation")
            if (wrapper_generation is not None
                    and isinstance(promoted_gen, str) and promoted_gen
                    and promoted_gen != wrapper_generation and head_id not in config_blocked_ids
                    and missing_answer.withdrawn(store, agent, record) is not True):
                reprobe_generation_consumed = wrapper_generation
            else:
                config_blocked_ids.add(head_id)
                _park_config_blocked(record)
                continue
        # AUTO-DISPOSE WITHOUT DRIVE if a cap is already reached on entry (covers the
        # relaunch/crash-accumulation path - test #3).
        if rec.get("last_failure_class") != CLASS_CONFIG_BLOCKED and usage_probe is None:
            cap_now = now_iso()
            # #202 D3 (rev 3 NEW-3, entry mirror): a head whose persisted
            # turn_watchdog-only counter is already AT the k_interrupted ceiling
            # (the process died between the result-write and the dispose, then
            # relaunched) is disposed WITHOUT burning another watchdog budget.
            # Strictly more specific than the caps below, so it is checked first.
            # Only turn_watchdog counts reach this counter - crash_mid_turn's
            # reconcile never increments it (the store.py ruling stands).
            if (k_interrupted > 0 and _safe_int(
                    rec.get("interrupted_watchdog_consecutive")) >= k_interrupted):
                # P2-3: name the preserved draft (if any) in the remedy, then keep it
                # through the dispose below instead of GC'ing it.
                preserved_for_remedy = _interrupted_draft_path(store, agent, head_id)
                if preserved_for_remedy is not None and not preserved_for_remedy.is_file():
                    preserved_for_remedy = None
                remedy = _interruption_remedy(
                    agent, head_id, k=k_interrupted, kind="turn_watchdog",
                    budget_seconds=interruption_budget_seconds,
                    preserved_draft=preserved_for_remedy)
                _escalate_once(record, CLASS_AMBIGUOUS, summary=remedy)
                _dispose(record, failure_class=CLASS_AMBIGUOUS,
                         reason=INTERRUPTION_BUDGET_EXHAUSTED, summary=remedy,
                         preserve_interrupted_draft=True)
                continue
            if k_poison > 0 and _safe_int(rec.get("poison_eligible_failures")) >= k_poison:
                _dispose(record, failure_class=CLASS_POISON,
                         reason=rec.get("last_failure_summary"))
                continue
            if (noninfra_sub_ceiling is not None and noninfra_sub_ceiling > 0
                    and _noninfra_failure_count(rec) >= int(noninfra_sub_ceiling)):
                cls = _noninfra_failure_class(rec)
                _dispose(record, failure_class=cls,
                         reason=rec.get("last_failure_summary"))
                continue
            if (rec.get("last_failure_class") == CLASS_INFRA
                    and _infra_retry_exhausted(
                        rec, now_text=cap_now,
                        after_seconds=infra_exhaust_after_seconds,
                        min_attempts=infra_exhaust_min_attempts)):
                _dispose(record, failure_class=CLASS_INFRA_RETRY_EXHAUSTED,
                         reason=rec.get("last_failure_summary"),
                         infra_exhausted=True)
                continue
            if k_escalate > 0 and usage_park.disposal_attempts(rec) >= k_escalate:
                last_class = rec.get("last_failure_class") or CLASS_AMBIGUOUS
                _escalate_once(record, last_class)
                if last_class != CLASS_INFRA and not _infra_dominant(rec):
                    # ambiguous/unknown at the ceiling -> last-resort dispose (the
                    # misclassified-poison escape hatch); a relaunch re-disposes here.
                    _dispose(record, failure_class=last_class,
                             reason=rec.get("last_failure_summary"))
                    continue
                # known infra OR a dominantly-infra history (codex ruling): escalated, but NEVER
                # auto-dead-letter and NEVER freeze - fall through to drive AGAIN (a real outage,
                # incl. a stale-kill mid-outage, must keep retrying until it clears).

        if commit_gate is not None and legacy_gate_resolution is not None:
            authorized = _await_lock(
                LOCK_CONTENTION_PHASE_ADMISSION,
                _gate_step(commit_gate.authorize_no_admission_drive),
                record,
                legacy_gate_resolution,
            )
            if authorized.terminal:
                _guard_advance()
                finalized = _await_lock(
                    LOCK_CONTENTION_PHASE_FINALIZATION,
                    _gate_step(commit_gate.finalize),
                    record,
                    authorized,
                    expected_revision=authorized.ledger_revision,
                )
                if _runtime_idle_if_consumed(record):
                    _disposed(
                        record,
                        site="no_admission_authorized_terminal",
                        resolution=authorized,
                        finalized=finalized,
                    )
                    store.clear_attempt(agent, record.get("id"))
                    store.gc_attempts_below(agent, record.get("id"))
                    if (
                        finalized.landed_evidence_id is not None
                        and finalized.landed_evidence_id == finalized.evidence_id
                    ):
                        if on_health_idle is not None:
                            on_health_idle()
                        turns += 1
                    stamp()
                    fail_sleep = idle_interval
                    if max_turns is not None and turns >= max_turns:
                        return turns
                    continue
                stamp()
                sleep(fail_sleep)
                fail_sleep = min(max_idle_interval, fail_sleep * 2.0)
                continue
            if not authorized.allows_legacy_commit:
                stamp()
                sleep(fail_sleep)
                fail_sleep = min(max_idle_interval, fail_sleep * 2.0)
                continue
            legacy_gate_resolution = authorized

        # #202 D2: supervisor-safe interruption backoff, computed HERE (head entry)
        # from the PERSISTED record - never from in-memory fail_sleep, which relaunch
        # amnesia resets. This single site therefore also covers crash_mid_turn's
        # immediate-redrive-at-relaunch path (the reconcile above just incremented
        # the counter). base x 2^(n-1), n = interrupted_consecutive (ANY kind -
        # turn_watchdog AND crash_mid_turn), HARD-CAPPED at
        # INTERRUPTION_BACKOFF_CAP_SECONDS (cold-review FIX 1: the earlier "no separate
        # cap needed" claim was wrong - n is bounded by k_interrupted ONLY for
        # turn_watchdog; crash_mid_turn's counter is bounded only by k_escalate
        # (default 20, so n=19 is reachable), and an infra-dominant crash history
        # evades even that ceiling (_infra_dominant keeps retrying through a sustained
        # outage instead of disposing) - so an uncapped exponent reaches hours (n=10)
        # to months (n=19) of head-of-line blocking while heartbeat-stamped healthy).
        # The sleep is CHUNKED at heartbeat_interval with a stamp per chunk
        # (blocked-but-alive, the same posture as the holds), so the supervisor can
        # never STUCK_RECOVER a wrapper that is deliberately backing off. Control
        # kinds are delayed for the duration - documented cost, bounded by the launch
        # validation (cli).
        interrupted_n = _safe_int(rec.get("interrupted_consecutive"))
        if interrupted_n > 0 and interruption_redrive_seconds > 0:
            # #7-fix-1: cap the EXPONENT before evaluating 2.0 ** x. A huge
            # persisted counter (repeated reconciled crashes in an
            # infra-dominant history) can push interrupted_n past ~1025,
            # where CPython's 2.0 ** 1025 raises OverflowError instead of
            # returning inf - crashing the loop before the cap below ever
            # applies. 2**32 seconds is already many orders past the 900s
            # cap, so clamping the exponent there changes no real behavior.
            required = min(
                float(interruption_redrive_seconds)
                * (2.0 ** min(interrupted_n - 1, 32)),
                INTERRUPTION_BACKOFF_CAP_SECONDS,
            )
            # #202 cold-review P2-4 belt: the cap above already bounds ordinary
            # cases, but a NaN/inf value (a corrupt knob past the resolver, a
            # bypassing run_loop() caller, or the CAP constant itself corrupted
            # by a future refactor) must never reach `sleep()` as a non-finite
            # duration. Not an assert (stripped under -O; bandit B101), and a
            # LITERAL fallback on purpose: falling back to the module constant
            # would re-feed the corruption when the constant is the bad value.
            if not math.isfinite(required):
                required = 900.0
            last_at = _iso_epoch(rec.get("last_failure_at"))
            now_at = _iso_epoch(now_iso())
            remaining = (required if last_at is None or now_at is None
                         else required - (now_at - last_at))
            # #7-fix-2: a backwards wall clock (last_failure_at recorded in
            # the future, or a clock step-back) can make elapsed negative,
            # pushing remaining above required. Clamp into [0, required] so
            # a clock anomaly can neither skip the backoff nor extend it.
            remaining = min(max(remaining, 0.0), required)
            while remaining > 0:
                stamp()
                last_hb = clock()
                chunk = min(max(0.1, float(heartbeat_interval)), remaining)
                sleep(chunk)
                remaining -= chunk
        # WRITE-AHEAD: count + mark in_progress BEFORE drive() so a crash mid-turn
        # still costs a durable attempt on relaunch. EXACTLY one attempt per drive().
        record = _with_reply_draft(store, agent, record)
        attempt_id = uuid.uuid4().hex[:12]
        offered = None
        reminder_warnings, candidates = _scan_reminders(record, None)
        for old_draft, old_digest in candidates:
            if unsent_drafts.offer(store, agent, old_draft, old_digest, attempt_id, owner_id=reminder_owner):
                offered = (old_draft, old_digest)
                record = dict(record)
                record["unsent_task_draft"] = {"task_id": old_draft.stem, "path": str(old_draft), "sha256": old_digest}
                break
        if usage_probe is not None:
            _drop_marker()                  # change the parked view before the probe starts
        _read_position_patiently(lambda: store.cursor(agent), stamp, sleep, clock)
        store.record_attempt_start(agent, record, attempt_id=attempt_id,
                                   at=now_iso(),
                                   **({} if usage_probe is None else {"usage_probe": usage_probe}))
        outcome = _as_outcome(drive(record))
        if (outcome.ok or outcome.failure_class != CLASS_INFRA) and _outage_state():
            _outage_state("clear")
        if offered is not None:
            old_draft, old_digest = offered
            settled = unsent_drafts.finish(store, agent, old_draft, old_digest, attempt_id,
                                           delivered=outcome.context_delivered, clean=outcome.ok)
            if settled == "ignored":
                unsent_drafts.notify(store, agent, old_draft, old_digest, "ignored")
        # #201: a CLEAN turn's child-written draft is published by the wrapper
        # itself BEFORE the landed-check below, which then finds and commits it
        # through the same proof machinery as a child-delivered reply. A dirty
        # outcome (watchdog kill, nonzero exit) never publishes — a truncated
        # draft must not become the agent's authoritative answer.
        draft_reason_code = None
        stray_draft_warnings: list[str] = []
        if outcome.ok:
            # #154: the turn is complete - from here on only publication and
            # finalization are retried (in place), never drive().
            draft_reason_code = _deliver_reply_draft(
                store, agent, record, retry=_await_lock, clock=clock, sleep=sleep, stamp=stamp)
            # #wrapper-reply-channels increment C: disk-based on every clean
            # turn, regardless of THIS turn's own kind - a stray from a past
            # turn must surface even while the current turn is unrelated.
            stray_draft_warnings, _ = _scan_reminders(record, None)
        if commit_gate is not None and legacy_gate_resolution is not None:
            landed = _await_lock(
                LOCK_CONTENTION_PHASE_FINALIZATION,
                _gate_step(commit_gate.resolve_landed_response),
                record,
            )
            if landed.proof is not None:
                if _commit_landed(
                    record,
                    legacy_gate_resolution,
                    landed,
                    outcome=outcome,
                ):
                    stamp()
                    if on_health_idle is not None:
                        # #wrapper-reply-channels increment C follow-up: only
                        # widen the call with `warnings=` when there is
                        # actually something to report. Every existing
                        # on_health_idle fixture across the test suite (4
                        # found, all `lambda: ...`, zero-arg) relied on the
                        # PRE-increment-C call shape (`on_health_idle()` /
                        # `on_health_idle(reason_code=...)`) being exactly
                        # preserved on the overwhelmingly common no-stray
                        # turn - unconditionally passing `warnings=[]` broke
                        # that shape for every one of them
                        # (test_owed_action_detection.py's own two failures,
                        # PR #189's red lanes). `Callable[..., None]` is a
                        # type hint, never enforced at runtime - it does not
                        # protect a narrower real callback from an added
                        # kwarg it was never written to accept.
                        health_kwargs: dict = {}
                        if draft_reason_code is not None:
                            health_kwargs["reason_code"] = draft_reason_code
                        if stray_draft_warnings:
                            health_kwargs["warnings"] = stray_draft_warnings
                        on_health_idle(**health_kwargs)
                    last_hb = clock()
                    _maybe_refresh_capacity(last_hb)
                    fail_sleep = idle_interval
                    turns += 1
                    if max_turns is not None and turns >= max_turns:
                        return turns
                else:
                    stamp()
                    sleep(fail_sleep)
                    fail_sleep = min(max_idle_interval, fail_sleep * 2.0)
                continue
        if outcome.ok:
            finalization_resolution = legacy_gate_resolution
            retained_success = False
            if (
                commit_gate is not None
                and legacy_gate_resolution is not None
                and legacy_gate_resolution.ledger_revision is not None
            ):
                finalization_resolution = _await_lock(
                    LOCK_CONTENTION_PHASE_FINALIZATION,
                    _gate_step(commit_gate.record_no_admission_success),
                    record,
                    legacy_gate_resolution,
                )
                retained_success = (
                    finalization_resolution.reason
                    == "no_admission_finalization_pending"
                )
                if not (
                    finalization_resolution.allows_legacy_commit
                    or finalization_resolution.terminal
                ):
                    store.record_attempt_result(
                        agent,
                        head_id,
                        failure_class=CLASS_AMBIGUOUS,
                        summary="commit-gate no-admission success retention miss",
                        at=now_iso(),
                    )
                    stamp()
                    sleep(fail_sleep)
                    fail_sleep = min(max_idle_interval, fail_sleep * 2.0)
                    continue
            with contextlib.suppress(OSError):
                store.mark_attempt_finished(agent, head_id, at=now_iso())
            if not _commit(record, finalization_resolution):
                if retained_success:
                    store.clear_attempt(agent, head_id)
                    stamp()
                    sleep(fail_sleep)
                    fail_sleep = min(max_idle_interval, fail_sleep * 2.0)
                    continue
                store.record_attempt_result(
                    agent,
                    head_id,
                    failure_class=CLASS_AMBIGUOUS,
                    summary="commit-gate no-admission CAS miss",
                    at=now_iso(),
                )
                sleep(fail_sleep)
                fail_sleep = min(max_idle_interval, fail_sleep * 2.0)
                continue
            missing_answer.notify(store, agent, record, gate=legacy_gate_resolution,
                                  told=record.get("warned"), sleep=sleep)
            _disposed(record, site="plain_commit", counted_turn=True)
            if on_health_idle is not None and (draft_reason_code is not None or stray_draft_warnings):
                health_kwargs = {}
                if draft_reason_code is not None:
                    health_kwargs["reason_code"] = draft_reason_code
                if stray_draft_warnings:
                    health_kwargs["warnings"] = stray_draft_warnings
                on_health_idle(**health_kwargs)
            store.clear_attempt(agent, head_id)
            store.gc_attempts_below(agent, head_id)
            # #7-fix-7: a clean retry that writes no live draft and sends no
            # direct reply (so neither _deliver_reply_draft branch above GC'd
            # it) would otherwise leave an earlier attempt's preserved
            # <id>.interrupted.md on disk FOREVER - nothing else ever revisits
            # a head once it commits clean. GC it here, unconditionally, once
            # the record has actually committed.
            preserved = _interrupted_draft_path(store, agent, head_id)
            if preserved is not None:
                try:
                    preserved.unlink(missing_ok=True)
                except OSError:
                    pass
            last_hb = clock()                           # drive already stamped on success
            _maybe_refresh_capacity(last_hb)
            fail_sleep = idle_interval                  # reset failure backoff
            turns += 1
            if max_turns is not None and turns >= max_turns:
                return turns
            continue
        # FAILED turn.
        if (usage_limit_park and outcome.limit_provider == "claude" and outcome.limit_detail == "connection"
                and outcome.failure_class == CLASS_INFRA and not outcome.interrupted
                and record.get("kind") in ("task", "review-request")):
            started = _outage_state("connection", continued=usage_probe is not None)["connection_at"]
            if (_now_epoch() >= started + CONNECTION_OUTAGE_LIMIT_SECONDS
                    or _safe_int((store.attempt_record(agent, head_id) or {}).get("connection_failures")) >= 2):
                if ((missing_answer.withdrawn(store, agent, record) or reply_transport.landed_reply_exists(
                        store, agent=agent, record=record)) and _commit(record, legacy_gate_resolution)):
                    _disposed(record, site="withdrawn", counted_turn=False)
                    store.clear_attempt(agent, head_id)
                    continue
                attempts = store.dead_letter_attempts(agent)
                attempts["messages"][head_id]["connection_exhausted"] = True
                store._write_attempts(agent, attempts)
                _dispose(record, failure_class=CLASS_AMBIGUOUS, reason="provider connection failed",
                         child_output_tail=outcome.child_output_tail)
                continue
        if (commit_gate is None and outcome.limit_fact is None and outcome.failure_class != CLASS_GATEWAY_HELD
                and missing_answer.withdrawn(store, agent, record) and _commit(record)):
            _disposed(record, site="withdrawn", counted_turn=True, outcome=outcome)
            store.clear_attempt(agent, head_id)
            fail_sleep = idle_interval
            turns += 1
            if max_turns is not None and turns >= max_turns:
                return turns
            continue
        if outcome.failure_class == CLASS_GATEWAY_HELD:
            # TRANSIENT, operator-resolvable gateway hold at mint time (#62): do NOT persist an
            # attempt result. A "blocked-but-alive re-driving park" - clears the write-ahead
            # attempt (no counter climbs -> never dead-lettered), keeps the heartbeat fresh, and
            # leaves the head UNCOMMITTED so it re-drives next poll and self-heals when the hold
            # clears. Must precede record_attempt_result so gateway_held is never written to the
            # ledger (and so it can never reach a dispose ceiling). See _hold_park.
            _hold_park(record)
            continue
        if (usage_limit_park and outcome.limit_fact == usage_park.FACT_USAGE_LIMIT
                and outcome.failure_class == CLASS_INFRA and not outcome.interrupted):
            # The drive PROVED a provider usage limit (a rejected usage event, then an error
            # result, in this invocation's own stream). Park the head: record the result
            # (no failure counter moves), then hold it. A stated reset only becomes a wake
            # when it lies in the future and at most 8 days ahead by THIS loop's clock.
            _save_limit_wait(record, outcome)
            continue
        quick_overload = False
        if (usage_limit_park and outcome.limit_fact in usage_park.COOLDOWN_FACTS
                and outcome.failure_class == CLASS_INFRA and not outcome.interrupted):
            # The drive saw the provider overloaded or throttling (a structured fact, nothing proven
            # about a usage limit). A throttle parks at once; an overload gets two quick ordinary
            # retries first - never a probe's, which takes the park rules (same kind: next step; another
            # fact: the kind changes). The attempt that starts the wait is excluded from disposal.
            before = store.attempt_record(agent, head_id) or {}
            quick_overload = (outcome.limit_fact == usage_park.FACT_OVERLOADED and usage_probe is None
                              and usage_park.soft_run(before) + 1 <= usage_park.OVERLOAD_QUICK_RETRIES)
            if not quick_overload:
                _save_limit_wait(record, outcome)
                continue
        # #205: a run of never-started results on the same head is a deterministic
        # launch/config denial, not an ambiguous hiccup - PROVIDED it is actually
        # separated in time from the FIRST one. cold-review P1-B: comparing against
        # the immediately-PRECEDING failure (as this used to) is wrong - fail_sleep
        # retries land 0.3-2.0s apart, so a child that ALWAYS fails never-started
        # (#205's motivating case: codex in a non-git dir) never satisfies a 60s
        # PAIRWISE gap and burns k_escalate=20 ambiguous retries again. Persist
        # ``never_started_first_at`` (set once, on the FIRST never-started result)
        # and ``never_started_consecutive``; promote once count >= 2 AND the window
        # has elapsed since the FIRST failure - so a fast, ALWAYS-failing loop
        # promotes at the first failure after ~60s (not never), while a genuine
        # transient (one or two, then success) never promotes (the fields are reset
        # to None/0 below whenever a non-never-started result lands). Missing/
        # unparseable timestamps fail CLOSED (keep retrying ambiguous) rather than
        # promote on unproven elapsed time.
        failure_now = now_iso()
        never_started = _is_never_started_failure(outcome.failure_class, outcome.summary)
        never_started_first_at: str | None = None
        never_started_consecutive = 0
        promoted_by_generation: str | None = None
        if never_started:
            prev = store.attempt_record(agent, head_id) or {}
            prev_first_at = prev.get("never_started_first_at")
            prev_count = _safe_int(prev.get("never_started_consecutive"))
            never_started_first_at = (
                prev_first_at
                if prev_count > 0 and isinstance(prev_first_at, str) and prev_first_at
                else failure_now
            )
            never_started_consecutive = prev_count + 1
            first_at_epoch = _iso_epoch(never_started_first_at)
            now_at_epoch = _iso_epoch(failure_now)
            elapsed_ok = (
                first_at_epoch is not None and now_at_epoch is not None
                and (now_at_epoch - first_at_epoch)
                    >= NEVER_STARTED_PROMOTION_MIN_ELAPSED_SECONDS
            )
            # connector P1 (final head): fail_sleep retries land 0.3-2.0s apart,
            # so a FAST deterministic refusal reaches the k_escalate attempt
            # ceiling (default 20, disposed below as ambiguous) in well under
            # the 60s window - the promotion would never fire exactly for the
            # fastest, most clearly deterministic refusals. An UNBROKEN run of
            # never-started results as long as the ceiling is deterministic
            # evidence regardless of wall time: promote it here, preempting the
            # generic ceiling dispose this same iteration. A mixed history
            # (count resets on any non-never-started result) still disposes
            # ambiguous at the ceiling - that run is not deterministic.
            ceiling_run_ok = (
                k_escalate > 0 and never_started_consecutive >= k_escalate
            )
            if never_started_consecutive >= 2 and (elapsed_ok or ceiling_run_ok):
                outcome = replace(outcome, failure_class=CLASS_CONFIG_BLOCKED,
                                  summary=f"{NEVER_STARTED_REMEDY} ({outcome.summary})")
                # #205 cold-review P1-A: name the wrapper generation active at THIS
                # promotion, so the entry-check park (above) can allow exactly one
                # re-probe drive after a restart following operator intervention.
                promoted_by_generation = wrapper_generation
            # else: window not yet elapsed (or timestamps unavailable) - keep
            # retrying ambiguous instead of permanently parking the head.
        if (outcome.failure_class == CLASS_CONFIG_BLOCKED
                and promoted_by_generation is None
                and reprobe_generation_consumed is not None):
            # #7-fix-5: this turn consumed the one allowed re-probe (entry-check
            # above), and it failed directly as config_blocked (not through the
            # never-started promotion above, so promoted_by_generation is still
            # unset). Record the CURRENT generation now, so the next generation's
            # entry-check sees a matching (not stale) value and re-parks instead
            # of granting yet another free re-probe.
            promoted_by_generation = reprobe_generation_consumed
        # record the classified failure (clears in_progress), then decide.
        store.record_attempt_result(agent, head_id, failure_class=outcome.failure_class,
                                    summary=outcome.summary, at=failure_now,
                                    interrupted=outcome.interrupted,
                                    interruption_kind=outcome.interruption_kind,
                                    never_started_first_at=never_started_first_at,
                                    never_started_consecutive=never_started_consecutive,
                                    promoted_by_generation=promoted_by_generation,
                                    soft_overload=quick_overload)
        rec = store.attempt_record(agent, head_id) or {}
        if outcome.failure_class == CLASS_CONFIG_BLOCKED:
            if isinstance(head_id, str):
                config_blocked_ids.add(head_id)
            _park_config_blocked(record)
            continue
        if outcome.failure_class == CLASS_POISON and outcome.summary == SAFETY_REFUSAL:
            _dispose(record, failure_class=CLASS_POISON, reason=SAFETY_REFUSAL,
                     child_output_tail=outcome.child_output_tail, summary=(
                         "The provider refused this request for safety reasons, so it was not tried again. "
                         "Sent once more as it is, it is a new message with the ordinary number of tries, except "
                         "that another refusal sets it aside at once. If the next requests are refused too, the "
                         "conversation itself may be the reason: "
                         "start a new one with "
                         + pc.cmd("agenttalk session fresh --for {a} --reason TEXT", a=agent)))
            continue
        # #202 D3: the interruption budget. Counts ONLY kind=turn_watchdog results
        # (crash_mid_turn's cause is unobserved - its disposal ceiling stays
        # k_escalate, per the codified store.py ruling). Checked BEFORE
        # k_poison/noninfra/k_escalate: strictly more specific. At the ceiling the
        # head DEAD-LETTERS (self-clearing: cursor advances, the seat keeps serving
        # the queue; `dead-letter requeue` is the operator's raised-budget retry)
        # and the escalation carries the concrete remedy - NOT a park, which would
        # wedge the seat with no un-park path (rev 1 F1/F2).
        if (k_interrupted > 0 and _safe_int(
                rec.get("interrupted_watchdog_consecutive")) >= k_interrupted):
            # #7-fix-6: THIS turn's drive() just ran (and was interrupted, so
            # _deliver_reply_draft above never published it) - if it left a LIVE
            # draft (<id>.md), that is the child's NEWEST recoverable progress,
            # newer than whatever older <id>.interrupted.md an earlier interrupted
            # attempt may have preserved. Move it over that older copy (pre-unlink
            # for Windows, via preserve_interrupted_draft) BEFORE the dispose below
            # keeps the interrupted.md sibling - so the remedy names the freshest
            # partial work, not a stale one, and the live copy is never orphaned.
            if isinstance(head_id, str) and head_id:
                live_draft = reply_transport.reply_draft_path(store, agent, head_id)
                if live_draft.is_file():
                    reply_transport.preserve_interrupted_draft(live_draft)
            # P2-3: name the preserved draft (if any) in the remedy, then keep it
            # through the dispose below instead of GC'ing it.
            preserved_for_remedy = _interrupted_draft_path(store, agent, head_id)
            if preserved_for_remedy is not None and not preserved_for_remedy.is_file():
                preserved_for_remedy = None
            remedy = _interruption_remedy(
                agent, head_id, k=k_interrupted, kind="turn_watchdog",
                budget_seconds=interruption_budget_seconds,
                preserved_draft=preserved_for_remedy)
            _escalate_once(record, outcome.failure_class or CLASS_AMBIGUOUS,
                           summary=remedy)
            _dispose(record, failure_class=CLASS_AMBIGUOUS,
                     reason=INTERRUPTION_BUDGET_EXHAUSTED,
                     child_output_tail=outcome.child_output_tail,
                     summary=remedy,
                     preserve_interrupted_draft=True)
            continue
        if (k_poison > 0 and outcome.failure_class == CLASS_POISON
                and _safe_int(rec.get("poison_eligible_failures")) >= k_poison):
            _dispose(record, failure_class=CLASS_POISON, reason=outcome.summary,
                     child_output_tail=outcome.child_output_tail)
            continue
        if (noninfra_sub_ceiling is not None and noninfra_sub_ceiling > 0
                and _noninfra_failure_count(rec) >= int(noninfra_sub_ceiling)):
            _dispose(record, failure_class=_noninfra_failure_class(rec),
                     reason=outcome.summary,
                     child_output_tail=outcome.child_output_tail)
            continue
        if (outcome.failure_class == CLASS_INFRA
                and _infra_retry_exhausted(
                    rec, now_text=now_iso(),
                    after_seconds=infra_exhaust_after_seconds,
                    min_attempts=infra_exhaust_min_attempts)):
            _dispose(record, failure_class=CLASS_INFRA_RETRY_EXHAUSTED,
                     reason=outcome.summary, infra_exhausted=True,
                     child_output_tail=outcome.child_output_tail)
            continue
        if k_escalate > 0 and usage_park.disposal_attempts(rec) >= k_escalate:
            _escalate_once(record, outcome.failure_class)
            # dispose at the ceiling ONLY when not infra AND the history is not dominantly-infra
            # (codex ruling: a dominantly-infra ledger keeps retrying through the outage). rec was
            # re-read AFTER record_attempt_result above, so the predicate counts the current result.
            if outcome.failure_class != CLASS_INFRA and not _infra_dominant(rec):
                _dispose(record, failure_class=outcome.failure_class,
                         reason=outcome.summary,
                         child_output_tail=outcome.child_output_tail)
                continue
        # Below the caps (or known-infra at the backstop): do NOT commit (re-delivers,
        # at-least-once) and do NOT stamp the heartbeat - so a persistent no-progress
        # failure goes stale and the supervisor restarts us. BACK OFF before retrying.
        sleep(fail_sleep)
        fail_sleep = min(max_idle_interval, fail_sleep * 2.0)


def _run_one_shot(store, agent: str, drive: Callable[[dict], bool], *, rid: str,
                  idle_interval: float, max_idle_interval: float,
                  heartbeat_interval: float, clock: Callable[[], float],
                  sleep: Callable[[float], None], max_turns: int | None,
                  max_polls: int | None, max_wall: float | None,
                  stamp: Callable[[], None] | None = None,
                  on_health_idle: Callable[..., None] | None = None,
                  on_runtime_idle: Callable[[], None] | None = None,
                  commit_gate=None, on_contention: Callable[[LockContention | None], None] | None = None,
                  on_reply_unsent: Callable[[str], None] = lambda reason: None,
                  prepare_head: Callable[[dict], bool] | None = None) -> int:
    """SCOPED one-shot loop for an ephemeral reviewer (see run_loop). Receives only
    messages on ``rid`` so unrelated traffic neither starves it nor is consumed from
    the global inbox; bounded so it always terminates."""
    turns = 0
    polls = 0
    last_hb: float | None = None
    cur_sleep = idle_interval
    fail_sleep = idle_interval
    start = clock()
    _stamp = stamp if stamp is not None else (lambda: store.write_heartbeat(agent))

    # #202 D4 (one-shot): this scoped loop has NO attempt ledger, so the previous
    # attempt's interruption is carried IN-MEMORY (single head by construction - a
    # local run suffices) and handed to the drive as a record decoration the cli's
    # rejoin_for consumes. D2's persisted-entry backoff deliberately does not apply
    # here (the one-shot is bounded by max_wall anyway).
    interrupted_run: dict = {"count": 0, "kind": None, "at": None}

    def _with_interruption_context(rec: dict) -> dict:
        if interrupted_run["count"] <= 0:
            return rec
        decorated = dict(rec)
        decorated["interrupted_redelivery"] = {
            "kind": interrupted_run["kind"],
            "consecutive": interrupted_run["count"],
            "last_failure_at": interrupted_run["at"],
        }
        return decorated

    def _note_interruption(outcome: DriveOutcome) -> None:
        if outcome.interrupted:
            interrupted_run["count"] += 1
            interrupted_run["kind"] = outcome.interruption_kind
            interrupted_run["at"] = _iso_now()
        else:
            interrupted_run.update({"count": 0, "kind": None, "at": None})

    def _runtime_idle() -> None:
        if on_runtime_idle is not None:
            on_runtime_idle()

    def _runtime_idle_if_consumed(record: dict) -> bool:
        consumed = recv_api.consume_boundary_complete(store, agent, record)
        if consumed:
            _runtime_idle()
        return consumed

    def _settle_retry_exhaustion(record: dict, *args, **kwargs):
        settled = commit_gate.settle_retry_exhaustion(record, *args, **kwargs)
        _runtime_idle_if_consumed(record)
        return settled

    def _commit_scoped_landed(
        rec: dict,
        gate_resolution,
        landed,
        *,
        outcome: DriveOutcome | None = None,
    ) -> bool:
        proof = landed.proof
        if proof is None:
            return False
        if gate_resolution.ledger_revision is not None:
            retained = commit_gate.retain_landed_response(
                rec,
                gate_resolution,
                proof,
            )
            if not (retained.allows_legacy_commit or retained.terminal):
                return False
            finalized = commit_gate.finalize(
                rec,
                retained,
                expected_revision=retained.ledger_revision,
            )
            if not (finalized.allows_legacy_commit or finalized.terminal):
                return False
        else:
            recv_api.commit(store, agent, rec)
        if not _runtime_idle_if_consumed(rec):
            return False
        if outcome is not None and not outcome.ok:
            try:
                commit_gate.record_landed_work_override(
                    rec,
                    proof,
                    failure_class=outcome.failure_class,
                    summary=outcome.summary,
                )
            except Exception:  # noqa: BLE001, S110 - advisory telemetry  # nosec B110
                # Progress is already durable; telemetry cannot revoke it.
                pass
        return True

    def _lock_busy(exc):    # another program holds a lock: stay visibly alive and look again, within this run's bounds
        nonlocal fail_sleep
        if on_contention is not None:
            on_contention(exc)
        _stamp()
        delay = fail_sleep if max_wall is None else min(fail_sleep, max(0.0, max_wall - (clock() - start)))
        if delay:
            sleep(delay)
        fail_sleep = min(max_idle_interval, fail_sleep * 2.0)

    while True:
        if max_polls is not None and polls >= max_polls:
            return turns                # bound hit: caller maps turns==0 -> nonzero
        if max_wall is not None and (clock() - start) >= max_wall:
            return turns                # wall timeout: never spin forever
        polls += 1
        env = _read_position_patiently(lambda: recv_api.poll(store, agent, scoped_request_id=rid), _stamp, sleep, clock)
        record = env.get("record")
        scoped = env.get("scoped") or {}
        now = clock()
        if record is None:
            # No scoped message pending. If the thread is terminal (rescinded/closed
            # or superseded) the request is dead -> stop waiting (turns==0 -> nonzero).
            if scoped.get("closed") or scoped.get("superseded"):
                return turns
            # Otherwise keep the heartbeat fresh so a waiting one-shot never looks
            # stale to the supervisor, then back off. An unrelated head-of-inbox
            # message is NOT returned here (scoped floor) and is NOT committed, so it
            # cannot starve us and stays unread for a later global sync.
            if last_hb is None or (now - last_hb) >= heartbeat_interval:
                _stamp()
                if on_health_idle is not None:
                    on_health_idle()
                last_hb = now
            sleep(cur_sleep)
            cur_sleep = min(max_idle_interval, cur_sleep * 2.0)
            continue
        cur_sleep = idle_interval
        # scoped record on a rescinded/closed thread, or a `task --fresh` cancelled (#475): consume + stop (terminal).
        if (is_terminal_control(record) and commit_gate is None
                or (ready := prepare_head is None or prepare_head(record)) is None):
            recv_api.commit(store, agent, record)
            _runtime_idle()
            return turns
        if not ready:
            _stamp()
            sleep(max_idle_interval)
            continue
        if commit_gate is None and (store.attempt_record(agent, record.get("id")) or {}).get("turn_finished_at"):
            recv_api.commit(store, agent, record)
            missing_answer.notify(store, agent, record, gate=None, told=record.get("warned"), sleep=sleep)
            _runtime_idle()
            return turns + 1
        legacy_gate_resolution = None
        if commit_gate is not None:
            from .obligations import LANDED_REPLAY_CONTENDED, GateError, ResolverState

            try:
                resolution = commit_gate.admit_or_finalize(record)
            except LockContention as exc:    # #1327: a busy hold file or ledger does not end the program
                _lock_busy(exc)
                continue
            if on_contention is not None:
                on_contention(None)
            if resolution.allows_legacy_commit:
                legacy_gate_resolution = resolution
            if not resolution.allows_legacy_commit:
                if resolution.terminal:
                    finalized = commit_gate.finalize(
                        record,
                        resolution,
                        expected_revision=resolution.ledger_revision,
                    )
                    if finalized.state != ResolverState.INDETERMINATE:
                        if resolution.key is not None and resolution.compliance_success:
                            commit_gate.mark_satisfied(resolution.key)
                        consumed = _runtime_idle_if_consumed(record)
                        landed = (
                            finalized.terminal
                            and finalized.landed_evidence_id is not None
                            and finalized.landed_evidence_id == finalized.evidence_id
                        )
                        if consumed and landed:
                            if on_health_idle is not None:
                                on_health_idle()
                            turns += 1
                        if consumed:
                            return turns
                    if (
                        resolution.key is not None
                        and finalized.reason == "finalization CAS contention exhausted"
                    ):
                        _settle_retry_exhaustion(
                            record,
                            resolution.key,
                            category="finalization",
                            reason="finalization CAS contention exhausted",
                        )
                if resolution.state != ResolverState.OWED_UNSATISFIED:
                    _stamp()
                    sleep(fail_sleep)
                    fail_sleep = min(max_idle_interval, fail_sleep * 2.0)
                    continue
                key = resolution.key
                if key is None:
                    _stamp()
                    sleep(fail_sleep)
                    continue
                captured = commit_gate.captured_operation(key)
                if captured is not None:
                    may_retry = commit_gate.record_retry_barrier(
                        key,
                        category="operation_infra",
                        expected_revision=resolution.scoped_revision,
                    )
                    if not may_retry:
                        latest = commit_gate.resolve(record)
                        should_settle = latest.terminal or latest.state in {
                            ResolverState.BLOCKED,
                            ResolverState.BLOCKED_POLICY,
                            ResolverState.BLOCKED_COMPLIANCE,
                        } or commit_gate.retry_bound_exhausted(
                            key,
                            category="operation_infra",
                        )
                        if not should_settle:
                            _stamp()
                            sleep(fail_sleep)
                            fail_sleep = min(max_idle_interval, fail_sleep * 2.0)
                            continue
                        _settle_retry_exhaustion(
                            record,
                            key,
                            category="operation_infra",
                            reason="captured bus operation exhausted its durable retry bound",
                            permit=captured,
                        )
                        commit_gate.cleanup_permit(captured)
                        if recv_api.consume_boundary_complete(store, agent, record):
                            return turns
                        _stamp()
                        sleep(fail_sleep)
                        fail_sleep = min(max_idle_interval, fail_sleep * 2.0)
                        continue
                    if commit_gate.retry_captured_operation(captured, record):
                        commit_gate.mark_captured_operation_succeeded(captured)
                    else:
                        commit_gate.complete_retry_barrier(
                            key, category="operation_infra")
                    resolved = commit_gate.resolve(record)
                    if resolved.terminal:
                        finalized = commit_gate.finalize(record, resolved)
                        if finalized.state != ResolverState.INDETERMINATE:
                            if resolved.compliance_success:
                                commit_gate.mark_satisfied(key)
                            commit_gate.cleanup_permit(captured)
                            if _runtime_idle_if_consumed(record):
                                turns += 1
                                return turns
                        if finalized.reason == "finalization CAS contention exhausted":
                            _settle_retry_exhaustion(
                                record,
                                key,
                                category="finalization",
                                reason="finalization CAS contention exhausted",
                            )
                    _stamp()
                    sleep(fail_sleep)
                    fail_sleep = min(max_idle_interval, fail_sleep * 2.0)
                    continue
                purpose = commit_gate.next_dispatch_purpose(key)
                if purpose is None:
                    if commit_gate.dispatch_exhausted(key):
                        commit_gate.fail_delivery_or_block(
                            record,
                            key,
                            reason=(
                                "agent computed but did not emit the owed reply "
                                "(model/prompt-compliance gap)"
                            ),
                            expected_revision=resolution.scoped_revision,
                        )
                        if _runtime_idle_if_consumed(record):
                            return turns
                        _stamp()
                        sleep(fail_sleep)
                        fail_sleep = min(max_idle_interval, fail_sleep * 2.0)
                        continue
                    _stamp()
                    sleep(fail_sleep)
                    continue
                try:
                    permit = commit_gate.reserve_dispatch(resolution, purpose=purpose)
                except GateError:
                    _stamp()
                    sleep(fail_sleep)
                    continue
                try:
                    dispatch_record = commit_gate.dispatch_record(record, permit)
                except GateError:
                    _stamp()
                    sleep(fail_sleep)
                    fail_sleep = min(max_idle_interval, fail_sleep * 2.0)
                    continue
                outcome = _as_outcome(
                    drive(_with_interruption_context(dispatch_record)))
                _note_interruption(outcome)
                action_infra = (
                    outcome.bus_action_infra or outcome.failure_class == CLASS_INFRA
                )
                resolved = commit_gate.resolve(record)
                post_budget_composing = resolved.reason == "post_budget_composing"
                action_rejected = outcome.bus_action_rejected or (
                    resolved.state == ResolverState.OWED_UNSATISFIED
                    and outcome.bus_action_attempted
                    and not action_infra
                )
                commit_gate.mark_dispatch_result(
                    permit,
                    action_attempted=outcome.bus_action_attempted,
                    action_rejected=action_rejected,
                    action_infra=action_infra,
                    refused=_refused_write(outcome) if action_infra else None,
                )
                if post_budget_composing:
                    resolved = commit_gate.resolve(record)
                    action_infra = commit_gate.captured_operation(key) is not None
                if (
                    resolved.state == ResolverState.OWED_UNSATISFIED
                    and outcome.bus_action_attempted
                    and not action_infra and not post_budget_composing    # the expiry has already classified it
                ):
                    commit_gate.mark_unsatisfied_attempt(
                        permit,
                        reason="attempted action did not legally terminate this obligation",
                    )
                if resolved.terminal:
                    finalized = commit_gate.finalize(record, resolved)
                    if finalized.state != ResolverState.INDETERMINATE:
                        if resolved.compliance_success:
                            commit_gate.mark_satisfied(key)
                        commit_gate.cleanup_permit(permit)
                        if _runtime_idle_if_consumed(record):
                            turns += 1
                            return turns
                    if finalized.reason == "finalization CAS contention exhausted":
                        _settle_retry_exhaustion(
                            record,
                            key,
                            category="finalization",
                            reason="finalization CAS contention exhausted",
                        )
                    _stamp()
                    sleep(fail_sleep)
                    fail_sleep = min(max_idle_interval, fail_sleep * 2.0)
                    continue
                if action_infra:
                    _stamp()
                    sleep(fail_sleep)
                    fail_sleep = min(max_idle_interval, fail_sleep * 2.0)
                    continue
                if commit_gate.dispatch_exhausted(key) and not action_infra:
                    commit_gate.fail_delivery_or_block(
                        record,
                        key,
                        reason=(
                            "agent computed but did not emit the owed reply "
                            "(model/prompt-compliance gap)"
                        ),
                        expected_revision=resolved.scoped_revision,
                    )
                    commit_gate.cleanup_permit(permit)
                    if _runtime_idle_if_consumed(record):
                        return turns
                    _stamp()
                    sleep(fail_sleep)
                    fail_sleep = min(max_idle_interval, fail_sleep * 2.0)
                    continue
                sleep(fail_sleep)
                fail_sleep = min(max_idle_interval, fail_sleep * 2.0)
                continue
        if (
            commit_gate is not None
            and legacy_gate_resolution is not None
            and legacy_gate_resolution.reason in {
                "no_admission_finalization_pending",
                "no_admission_disposition_pending",
            }
        ):
            commit_gate.finalize(
                record,
                legacy_gate_resolution,
                expected_revision=legacy_gate_resolution.ledger_revision,
            )
            if _runtime_idle_if_consumed(record):
                turns += 1
                return turns
            _stamp()
            sleep(fail_sleep)
            fail_sleep = min(max_idle_interval, fail_sleep * 2.0)
            continue

        if commit_gate is not None and legacy_gate_resolution is not None:
            landed = commit_gate.resolve_landed_response(record)
            if landed.unavailable_reason is not None:
                if landed.unavailable_reason == LANDED_REPLAY_CONTENDED and on_contention is not None:
                    on_contention(LockContention(
                        "message publication lock busy", what="message publication",
                        lock_file=".message-publication.generation",
                    ))
                _stamp()
                if on_health_idle is not None:
                    on_health_idle()
                last_hb = clock()
                sleep(fail_sleep)
                fail_sleep = min(max_idle_interval, fail_sleep * 2.0)
                continue
            if landed.proof is not None:
                if _commit_scoped_landed(
                    record,
                    legacy_gate_resolution,
                    landed,
                ):
                    _stamp()
                    if on_health_idle is not None:
                        on_health_idle()
                    last_hb = clock()
                    fail_sleep = idle_interval
                    turns += 1
                    if max_turns is not None and turns >= max_turns:
                        return turns
                else:
                    _stamp()
                    sleep(fail_sleep)
                    fail_sleep = min(max_idle_interval, fail_sleep * 2.0)
                continue

        # A scoped record carries ``rid`` by construction - it is the work this ephemeral
        # reviewer was spawned for. Normalize ONCE, then commit/thread-seen/turns++ ONLY when
        # ok - drive() returns a DriveOutcome (frozen dataclass, no __bool__ -> always truthy),
        # so a bare ``if drive(record):`` would treat a FAILED turn as success and mark the
        # scoped request seen (lead 4th-verify P1 #1; mirrors _run_continuous's _as_outcome).
        if commit_gate is not None and legacy_gate_resolution is not None:
            try:
                authorized = commit_gate.authorize_no_admission_drive(
                    record,
                    legacy_gate_resolution,
                )
            except LockContention as exc:
                _lock_busy(exc)
                continue
            if on_contention is not None:
                on_contention(None)
            if authorized.terminal:
                finalized = commit_gate.finalize(
                    record,
                    authorized,
                    expected_revision=authorized.ledger_revision,
                )
                consumed = _runtime_idle_if_consumed(record)
                if consumed:
                    landed = (
                        finalized.terminal
                        and finalized.landed_evidence_id is not None
                        and finalized.landed_evidence_id == finalized.evidence_id
                    )
                    if landed:
                        _stamp()
                        if on_health_idle is not None:
                            on_health_idle()
                        turns += 1
                    return turns
                _stamp()
                sleep(fail_sleep)
                fail_sleep = min(max_idle_interval, fail_sleep * 2.0)
                continue
            if not authorized.allows_legacy_commit:
                _stamp()
                sleep(fail_sleep)
                fail_sleep = min(max_idle_interval, fail_sleep * 2.0)
                continue
            legacy_gate_resolution = authorized
        # cold-review FIX 5: decorate with the in-memory interruption context BEFORE
        # _with_reply_draft, so its ledger-less preservation gate (see there) can see
        # THIS attempt's "previously interrupted" fact on the record itself.
        record = _with_reply_draft(store, agent, _with_interruption_context(record))
        outcome = _as_outcome(drive(record))
        _note_interruption(outcome)
        # connector P2 (final head): one-shot is LEDGER-LESS, so the FIX 5
        # decoration above is the only carrier of "previously interrupted" -
        # and it only helps if THIS invocation gets another iteration. If the
        # bound (max_wall/max_polls) expires first, the killed attempt's
        # partial draft stays at the LIVE path, and a LATER invocation (fresh
        # memory, empty ledger) deletes it as ordinary stale residue. Preserve
        # it NOW, at the interrupted outcome itself; the next attempt's
        # preservation gate then finds no live file (a no-op) and the
        # preserved copy survives the exit either way.
        if outcome.interrupted:
            inbound_id = record.get("id")
            if isinstance(inbound_id, str) and inbound_id:
                live_draft = reply_transport.reply_draft_path(
                    store, agent, inbound_id)
                if live_draft.is_file():
                    reply_transport.preserve_interrupted_draft(live_draft)
        # #201: same wrapper-owned draft delivery as _run_continuous — the
        # one-shot path must not strand a sandbox-blocked child's answer.
        draft_reason_code = None
        stray_draft_warnings: list[str] = []
        if outcome.ok:
            draft_reason_code = _deliver_reply_draft(store, agent, record, clock=clock, sleep=sleep, stamp=_stamp)
            if draft_reason_code == "reply_unsent":
                on_reply_unsent(draft_reason_code)
                return turns
            # #wrapper-reply-channels increment C: same disk-based scan as
            # the continuous loop - one-shot invocations are exactly the
            # shape (a fresh process per turn) most likely to strand a draft
            # across a restart with no later turn to notice it otherwise.
            stray_draft_warnings = _report_stray_reply_drafts(store, agent, record)
        if commit_gate is not None and legacy_gate_resolution is not None:
            landed = commit_gate.resolve_landed_response(record)
            if landed.proof is not None:
                if _commit_scoped_landed(
                    record,
                    legacy_gate_resolution,
                    landed,
                    outcome=outcome,
                ):
                    _stamp()
                    if on_health_idle is not None:
                        # See the continuous-loop branch's own comment above
                        # (same fix, same reason: only widen the call when
                        # there is actually something to report).
                        health_kwargs: dict = {}
                        if draft_reason_code is not None:
                            health_kwargs["reason_code"] = draft_reason_code
                        if stray_draft_warnings:
                            health_kwargs["warnings"] = stray_draft_warnings
                        on_health_idle(**health_kwargs)
                    last_hb = clock()
                    fail_sleep = idle_interval
                    turns += 1
                    if max_turns is not None and turns >= max_turns:
                        return turns
                else:
                    _stamp()
                    sleep(fail_sleep)
                    fail_sleep = min(max_idle_interval, fail_sleep * 2.0)
                continue
        if outcome.ok:
            if legacy_gate_resolution is not None and legacy_gate_resolution.ledger_revision is not None:
                retained = commit_gate.record_no_admission_success(
                    record,
                    legacy_gate_resolution,
                )
                if not (retained.allows_legacy_commit or retained.terminal):
                    _stamp()
                    sleep(fail_sleep)
                    fail_sleep = min(max_idle_interval, fail_sleep * 2.0)
                    continue
                commit_gate.finalize(
                    record,
                    retained,
                    expected_revision=retained.ledger_revision,
                )
                if not _read_position_patiently(
                    lambda record=record: recv_api.consume_boundary_complete(store, agent, record), _stamp, sleep, clock
                ):
                    _stamp()
                    sleep(fail_sleep)
                    fail_sleep = min(max_idle_interval, fail_sleep * 2.0)
                    continue
            else:
                recv_api.commit(store, agent, record)   # SCOPED: thread-seen only
            missing_answer.notify(store, agent, record, gate=legacy_gate_resolution,
                                  told=record.get("warned"), sleep=sleep)
            _runtime_idle()
            last_hb = clock()
            fail_sleep = idle_interval
            turns += 1
            if max_turns is not None and turns >= max_turns:
                return turns
        else:
            # FAILED: do NOT commit (the scoped request stays unseen -> redelivers/pending on
            # relaunch), back off, and let the bound exit nonzero at the caller.
            if commit_gate is None and outcome.limit_fact is None and missing_answer.withdrawn(store, agent, record):
                recv_api.commit(store, agent, record)
                _runtime_idle()
                turns += 1
                if max_turns is not None and turns >= max_turns:
                    return turns
                continue
            sleep(fail_sleep)
            fail_sleep = min(max_idle_interval, fail_sleep * 2.0)
