"""Derive open request/reply *threads* from the message log.

The bus has always had the data needed to answer "did the reviewer
ever respond to what I sent?" — every review-request / question /
proposal carries a ``meta.request_id`` that the reply echoes back. But
nothing surfaced it, so an implementer could send work for review and
simply forget to come back for the verdict (the motivating bug for
0.10.0). This module turns the raw log into a small set of *threads*,
each with a single ``state`` from the perspective of one agent:

    reply-waiting   a valid correlated response addressed to me is sitting
                    unread past my cursor — go consume it.
    owed-inbound    the ball is on me: the peer opened a thread I haven't
                    answered, OR a review-result(needs-info) bounced it back.
    open-outbound   the ball is on the peer: my opener has no response yet,
                    OR I asked for info (needs-info) and await it.
    closed          a terminal correlated response exists.
    closed-superseded  the requester rescinded the request (0.14.0): a
                    valid `rescind` from the thread's requester postdates
                    the opener (or the message it pins via
                    meta.target_msg_id). Terminal for every perspective;
                    a re-ask on the same request_id does NOT reopen it —
                    a fresh exchange needs a new request_id.

Derivation is a PURE function of (validated messages, my cursor, now) —
no persisted state. It MUST be fed ``Store.valid_messages()`` (roster +
signature validated), never ``all_messages()``: otherwise a forged or
unsigned response could falsely close a real open thread even though
``wait`` / ``recv`` would have skipped it.
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import datetime, timezone
import time

from agenttalk import printed_commands as pc
from agenttalk.gates import TERMINAL_RESPONSE_STATUSES, task_response_is_terminal
from agenttalk.store import (
    CONTROL_KINDS,
    Message,
    NOT_ANSWER_KINDS,
    OPENER_KINDS,
    Store,
    _ID_RE,
    _unread_refusal,
)

# OPENER_KINDS — kinds that OPEN a trackable thread, mapped to the
# kind(s) that COUNT as the peer's response — moved to store.py in
# 0.14.0 (rescind validation needs it and store cannot import threads);
# re-exported here so existing importers keep working. A response only
# closes (or bounces) a thread when it is one of these kinds AND flows
# from the opener's recipient back to the opener — a generic ack on the
# same id must not silently close a review request (Codex review gap #3).

# Expected-response map (documented contract — the actual transitions
# live in `_classify_event`):
#   review-request -> review-result   (approved/rejected close; needs-info
#                                       bounces the ball back to the requester,
#                                       who answers with a message/note, which
#                                       bounces it back to the reviewer — a
#                                       ping-pong, not a single response)
#   proposal       -> proposal-response (accepted/rejected/countered all close)
#   question       -> message/note      (the first answer closes it; a new
#                                       request sent back does not)
#   task           -> task-response     (declined/done or verdict without status close;
#                                        accepted keeps
#                                        the ball on the assignee - they still
#                                        owe the actual completion)
ACTIONABLE_STATES = ("reply-waiting", "owed-inbound", "open-outbound")


def answers_question(kind: str, status: object) -> bool:
    """Whether a reply of this kind and status answers a question, direct or to a group (#1165). A new request sent back
    does not; a typed response does only with a final status, so not a task ``accepted`` or a review ``needs-info``."""
    return kind not in NOT_ANSWER_KINDS and (
        kind not in TERMINAL_RESPONSE_STATUSES or status in TERMINAL_RESPONSE_STATUSES[kind])


def _classify_event(opener_kind: str, m: Message, requester: str, responder: str, ball: str):
    """Classify a post-opener message as a thread *event*.

    ``requester`` is the opener's sender; ``responder`` is its recipient.
    Returns ``None`` (not an event — chatter), ``("terminal", None)`` (a
    terminal response that closes the thread), or ``("ball", who)`` (the
    obligation passes to ``who``). Only messages flowing in the right
    direction for the current ball owner count, so a responder chatting
    on a thread can't close their own obligation and a requester's
    pre-verdict aside can't masquerade as the needs-info answer.
    """
    meta = m.meta or {}
    if opener_kind == "review-request":
        if m.kind == "review-result" and m.sender == responder and m.recipient == requester:
            if meta.get("status") == "needs-info":
                return ("ball", requester)   # reviewer kicked it back to requester
            if meta.get("status") in TERMINAL_RESPONSE_STATUSES["review-result"]:
                return ("terminal", None)    # approved / rejected
            return None
        # The requester answering a needs-info: a plain message/note, or the request sent again (#1386), from
        # requester -> responder, but ONLY while the ball is on the requester.
        if (
            m.kind in ("message", "note", "review-request")
            and m.sender == requester and m.recipient == responder
            and ball == requester
        ):
            return ("ball", responder)       # answered — back to the reviewer
        return None
    if opener_kind == "proposal":
        if m.kind == "proposal-response" and m.sender == responder and m.recipient == requester:
            if meta.get("status") in TERMINAL_RESPONSE_STATUSES["proposal-response"]:
                return ("terminal", None)    # accepted/rejected/countered all close
        return None
    if opener_kind == "task":
        if m.kind == "task-response" and m.sender == responder and m.recipient == requester:
            if meta.get("status") == "accepted":
                return ("ball", responder)   # acked, still on the hook to finish
            if task_response_is_terminal(meta):
                return ("terminal", None)    # declined / done or answered, including FIX
        return None
    if opener_kind == "question":
        # A question is open-ended: any response from the asked party closes
        # it, except a new request sent back (#1165). (0.12.0 — fixes the
        # production case where a `review-result` was the real answer to a
        # broadcast question but a strict message/note check left it owed.)
        answers = answers_question(m.kind, meta.get("status"))
        if answers and m.sender == responder and m.recipient == requester:
            return ("terminal", None)
        # A question sent back hands the move to the asker, as a review's needs-info does; the asker's reply, also a
        # new question, hands it back (#1165).
        if m.kind == "question" and ball and m.sender == responder and m.recipient == requester:
            return ("ball", requester)
        replies = answers or m.kind == "question"
        if replies and ball == requester and m.sender == requester and m.recipient == responder:
            return ("ball", responder)
        return None
    return None


@dataclass
class Thread:
    request_id: str
    opener_kind: str
    subject: str
    opener_sender: str
    opener_recipient: str
    peer: str
    role: str          # "opener" | "responder" (relative to perspective)
    state: str         # reply-waiting | owed-inbound | open-outbound | closed | closed-superseded
    age_seconds: float | None
    last_msg_id: str
    unread: bool
    # Broadcast (multi-party) fields — populated only when is_broadcast.
    is_broadcast: bool = False
    audience: list[str] = field(default_factory=list)
    responded: list[str] = field(default_factory=list)
    pending: list[str] = field(default_factory=list)
    # 0.18.0: audience members who have since been retired. The frozen
    # `audience` (immutable history) still lists them, but they are excluded
    # from `pending`/`next_owner` (a tombstone can never reply, so it is not an
    # owed obligation). Surfaced additively for observability.
    audience_retired: list[str] = field(default_factory=list)
    # #1349: on a group review's sender row, the reviewers who asked for more information and wait for the sender.
    waiting_on_sender: list[str] = field(default_factory=list)
    # Supersession (0.14.0, #12) — populated only when state is
    # closed-superseded: who rescinded, with what message, when, and why.
    rescind_msg_id: str | None = None
    rescinded_by: str | None = None
    rescind_at: str | None = None
    rescind_reason: str | None = None
    # Operator escalation labels (0.14.0, #18) — populated only when the
    # opener carried meta.needs_operator. Pure labeling on top of the
    # existing closure mechanics; never affects state computation.
    # "answered" = the liaison actually replied (FR-014); "closed" =
    # terminal without an answer (manual ack / supersession) — leaves
    # the pending bucket without fabricating an operator answer.
    needs_operator: bool = False
    operator_state: str | None = None   # "pending" | "answered" | "closed"
    # Team-scope labels (0.15.0, #15/#16) — pure labeling, additive:
    # responded_na: broadcast members whose closing reply was marked
    # not-applicable (subset of `responded`); na_response: the pairwise
    # thread's terminal reply was not-applicable; batch_total /
    # audience_kind: frozen fan-out facts passed through from the opener
    # meta for display + the incomplete-batch warning. Obligation
    # derivation is untouched — it stays opener-copy-based (C-004).
    responded_na: list[str] = field(default_factory=list)
    na_response: bool = False
    batch_total: int | None = None
    audience_kind: str | None = None
    # Read-only "who owes the next move" hint (0.16.0, #19 Phase A, FR-014/015).
    # A PURE projection of the derived state — never sender-settable, never
    # affects delivery/unread/closure. `next_owner` is an agent name, or (for an
    # outstanding broadcast) the list of non-responders. Omitted on terminal
    # threads. `next_action` is a closed vocabulary of the values actually
    # produced by `_derive_next`: reply | read-reply | await-reply | answer-operator.
    next_owner: str | list[str] | None = None
    next_action: str | None = None
    warning: str | None = None

    def to_dict(self) -> dict:
        d = {
            "request_id": self.request_id,
            "opener_kind": self.opener_kind,
            "subject": self.subject,
            "peer": self.peer,
            "role": self.role,
            "state": self.state,
            "age_seconds": (round(self.age_seconds, 3)
                            if self.age_seconds is not None else None),
            "last_msg_id": self.last_msg_id,
            "unread": self.unread,
        }
        # Keep pairwise output byte-identical; only broadcasts add fields.
        if self.is_broadcast:
            d["is_broadcast"] = True
            d["audience"] = self.audience
            d["responded"] = self.responded
            d["pending"] = self.pending
            # Additive (0.18.0): only when a frozen audience member is now
            # retired — keeps clean-broadcast output byte-identical.
            if self.audience_retired:
                d["audience_retired"] = self.audience_retired
            if self.waiting_on_sender:  # additive, as above (#1349)
                d["waiting_on_sender"] = self.waiting_on_sender
        # Additive: superseded threads carry the rescind provenance.
        if self.state == "closed-superseded":
            d["rescind"] = {
                "id": self.rescind_msg_id,
                "by": self.rescinded_by,
                "at": self.rescind_at,
                "reason": self.rescind_reason,
            }
        # Additive: escalation threads carry the operator labels.
        if self.needs_operator:
            d["needs_operator"] = True
            d["operator_state"] = self.operator_state
        # Additive (0.15.0): NA labels + frozen fan-out facts — emitted
        # only when present so pre-0.15 shapes stay byte-identical.
        if self.responded_na:
            d["responded_na"] = self.responded_na
        if self.na_response:
            d["na_response"] = True
        if self.batch_total is not None:
            d["batch_total"] = self.batch_total
        if self.audience_kind is not None:
            d["audience_kind"] = self.audience_kind
        # NOTE (0.16.0, #19): next_owner / next_action are derived onto the
        # Thread object (see `_derive_next`) but are deliberately NOT emitted
        # here. They appear on EVERY open thread, so emitting them from to_dict
        # would change the baseline thread JSON shape. Surfacing into
        # `threads`/`sync --json` is done at the CLI layer (WP03/T015), which
        # also owns the additivity gate tests — keeping the shape change in one
        # place. Read `t.next_owner` / `t.next_action` off the Thread directly.
        if self.warning:
            d["warning"] = self.warning
        return d


def _is_na(m: Message) -> bool:
    """True when a message is marked not-applicable (#15)."""
    return (m.meta or {}).get("response") == "not-applicable"


def _derive_next(t: "Thread", agent: str,
                 retired: set[str] | None = None) -> tuple[str | None, object]:
    """Map a derived thread to ``(next_action, next_owner)`` — who owes the next
    move and what it is (0.16.0, #19 Phase A, FR-014/015).

    A PURE projection of already-computed fields (``state``, ``needs_operator``,
    ``operator_state``, ``peer``, broadcast ``pending``); it never reads
    sender-supplied input and never affects delivery/unread/closure. Terminal
    threads owe nothing → ``(None, None)``.

    Note the state semantics (see ``derive_threads``): ``reply-waiting`` means a
    reply addressed to ``agent`` is sitting UNREAD — the ball is back with
    ``agent`` — whereas ``open-outbound`` means ``agent`` is waiting on the peer.

    Produced ``next_action`` vocabulary (closed set — only these are emitted):
    ``reply`` | ``read-reply`` | ``await-reply`` | ``answer-operator``.
    """
    retired = retired or set()
    # An open operator escalation dominates: `agent` must get the operator's
    # answer before the thread can progress.
    if t.needs_operator and t.operator_state == "pending":
        return "answer-operator", agent
    if t.state in ("closed", "closed-superseded"):
        return None, None
    if t.state == "owed-inbound":
        return "reply", agent
    if t.state == "reply-waiting":
        # a reply to `agent` is unread — the ball is back with self
        return "read-reply", agent
    if t.state == "open-outbound":
        if t.is_broadcast:
            return "await-reply", (list(t.pending) if t.pending else None)
        # Pairwise: don't name a RETIRED peer as the awaited owner — a
        # tombstone can never reply, so pointing the requester at it is a
        # stranded obligation (review M3). Mirror the broadcast path, which
        # already drops retired members from `pending`/next_owner. The thread
        # stays open-outbound (observability), but the hint owner is None so
        # nobody is told to wait on a dead identity. Gating callers
        # (_open_thread_for/_drain_check) pass retired=set(), so they are
        # unaffected and open threads stay visible for forwarding/drain.
        return "await-reply", (None if t.peer in retired else t.peer)
    return None, None


def _find_superseding_rescind(
    group: list[Message], requester: str, anchor_id: str,
) -> Message | None:
    """Return the first valid rescind that supersedes this thread, or None.

    The D2 ordering rule: a thread is superseded when any rescind on its
    request_id, **sent by the thread's requester**, is newer (by message
    id — the bus's total order) than the anchor: the opener, or the
    message a rescind explicitly pins via ``meta.target_msg_id``. The
    first qualifying rescind decides; later duplicates are idempotent.
    The requester-only rule means a responder cannot cancel its own
    obligations, and (because callers feed ``valid_messages()``) a
    forged rescind is gated by the same roster/HMAC rules as any other
    message.
    """
    for r in group:  # group is id-sorted: first qualifying == decider
        if r.kind != "rescind" or r.sender != requester:
            continue
        tgt = (r.meta or {}).get("target_msg_id")
        threshold = tgt if isinstance(tgt, str) and tgt else anchor_id
        if r.id > threshold:
            return r
    return None


def cancelled_request(
    history: list[Message], kind: str, requester: str, member: str, request_id: str | None,
) -> tuple[Message, Message] | None:
    """``(first opener, rescind)`` when ``requester`` cancelled its ``kind`` request to ``member``, else None.

    The one rule for refusing an answer and for refusing a direct task that could not be answered (#1104). It is
    request-wide: it does not matter which member the rescind was addressed to. ``history`` is validated, and its
    rescinds are id-sorted.
    """
    group = [m for m in history if request_id and m.meta.get("request_id") == request_id]
    openers = [m for m in group if m.kind == kind and m.sender == requester]
    opener = min((m for m in openers if m.recipient == member), key=lambda m: m.id, default=None)
    if opener is None:
        return None
    bid = opener.meta.get("broadcast_id")
    if bid:  # #1043: a broadcast is cancelled from its first valid copy, for every member
        opener = min((m for m in openers if m.meta.get("broadcast_id") == bid), key=lambda m: m.id)
    rescind = _find_superseding_rescind(group, requester, opener.id)
    return None if rescind is None else (opener, rescind)


def _needs_operator(opener: Message) -> bool:
    """True when the opener carries the escalation discriminator."""
    v = (opener.meta or {}).get("needs_operator")
    return v is True or (isinstance(v, str) and v.lower() == "true")


@dataclass(frozen=True)
class OperatorAnswerResolution:
    ok: bool
    recipient: str | None = None
    denial_code: str | None = None
    detail: str = ""
    question_id: str | None = None


def wrapper_notice_has_canonical_row(store, meta: dict, sender: str, resolutions=None) -> bool:
    """True iff a wrapper dead-letter/config-blocked escalation is redundant.

    Fail-safe: any doubt returns False so a lone needs_operator signal is kept.
    Only a proven twin of an existing canonical sink/hold row is coalesced.

    #311 round 1 gave the usage-limit park notice an unconditional branch here (it is
    always redundant with the live ``usage_limit_park`` attention item). Round 2 replaced
    that with a simpler fix at the source: the notice is now sent informationally (kind
    "message", no ``needs_operator`` meta - see ``cli._send_usage_limit_notice``), so it
    is never tracked as an obligation to begin with and never reaches this coalescing
    path at all. No special case is needed here any more.
    """
    if str((meta or {}).get("dead_letter", "")).lower() != "true":
        return False
    try:
        if str(meta.get("config_blocked", "")).lower() == "true":
            hold = store.read_config_blocked_hold(sender) if sender is not None else None
            return hold is not None and hold.get("state") == "config_blocked"
        if str(meta.get("dl_disposed", "")).lower() == "true":
            dl_id = str(meta.get("dl_msg_id") or "")
            from agenttalk import attention as A
            # A resolved card is not listed: a notice still pending then, with its answer unsent, stands alone.
            return any(
                d.get("agent") == sender and d.get("message_id") == dl_id
                and not A.dead_letter_resolved_for_state(store, agent=sender, message_id=dl_id, events=resolutions,
                                                         source_hash_value=A.dead_letter_entry_source_hash(d))
                for d in store.list_dead_letters(sender)
            )
    except (OSError, ValueError):
        return False
    return False


def _operator_opener_for(messages: list[Message], row: Thread) -> Message | None:
    for m in messages:
        if (
            (m.meta or {}).get("request_id") == row.request_id
            and m.sender == row.opener_sender
            and m.recipient == row.opener_recipient
            and m.kind == row.opener_kind
        ):
            return m
    return None


def unread_message_ids(messages: list[Message]) -> list[str]:
    """The messages that a read of the history (``Store.valid_messages``) left out because their file could not be read
    just then: while there are any, what is missing is unknown (#1122)."""
    return [path.stem for path, _, reason in getattr(messages, "raw_scan", ((), ()))[1]
            if reason.startswith("cannot read file:") and _ID_RE.match(path.stem)]


def read_for_operator_answer(store) -> list[Message]:
    """The validated history for deciding who gets an operator answer; a file that is in use is tried again, and
    ``unread_message_ids`` of the result names any file that still could not be read (#1122)."""
    for wait in (0.05, 0.05, 0):  # a file that is in use can often be read a moment later
        messages = store.valid_messages()
        if not unread_message_ids(messages):
            break
        time.sleep(wait)
    return messages


def resolve_operator_answer_target(store, actor: str, request_id: str, *, to_id: str | None = None,
                                   asker: str | None = None, legacy: bool = False,
                                   messages=None) -> OperatorAnswerResolution:
    """Resolve the only valid target for an operator answer.

    This is the shared authority boundary used by CLI relay, dashboard drain,
    and read-only action annotations. It deliberately uses validated messages
    only, and each fail-closed predicate returns a distinct denial code.

    Several seats may ask under one request_id (#1122). Once a second seat has asked the operator, the request id
    alone is refused, also when one question is left: a repeated command would give that seat the first one's answer.
    ``to_id`` (one of the asker's open questions, which the answer is linked to, #1256) or ``asker`` names whom to
    answer.
    """
    if messages is None:
        messages = read_for_operator_answer(store)
    unread = unread_message_ids(messages)  # also when the caller read the history itself (#1256)
    if unread:
        return OperatorAnswerResolution(False, denial_code="unreadable_history", detail=_unread_refusal(
            "which agents asked the operator", unread, "no answer was sent", answer=True).rstrip("."))
    rows = [t for t in derive_threads(messages, agent=actor, cursor="", closed_rids=set(), legacy_operator=True)
            if t.request_id == request_id]
    if not rows:
        return OperatorAnswerResolution(
            False, denial_code="not_found",
            detail=f"no validated thread {request_id!r} involving {actor!r}",
        )
    if to_id is not None:
        senders = {m.sender for m in messages if m.id == to_id and (m.meta or {}).get("request_id") == request_id}
        rows = [t for t in rows if t.opener_sender in senders]
        if not rows:
            return OperatorAnswerResolution(False, denial_code="unknown_message", detail=(
                f"message {to_id!r} is not from an asker of request id {request_id!r}"))
    results = [(t, _operator_answer_for_row(store, actor, messages, t, legacy=legacy)) for t in rows]
    pending = {t.opener_sender: r for t, r in results if r.ok}
    command = "agenttalk relay operator-answer --to-request {r} --to-id {m}"
    group = [m for m in messages if (m.meta or {}).get("request_id") == request_id]
    askers = {m.sender for m in group if m.recipient == actor and m.kind in OPENER_KINDS and _needs_operator(m)}
    if pending and len(askers) > 1 and to_id is None and asker is None:  # a ready command per open question (#1319)
        lines = "".join(f"\n  from {pc.line(who)}:\n  {pc.cmd(command, r=request_id, m=q.id)}" for who in sorted(askers)
                        for q in _open_operator_questions(asker_part(group, who), actor))
        return OperatorAnswerResolution(False, denial_code="several_askers", detail=(
            f"{len(askers)} agents asked the operator under request id {request_id!r}, so nothing was sent; answer one "
            f"with:{lines}"))
    if pending:
        return pending.get(asker) or next(iter(pending.values()))
    return next((r for _, r in results if r.denial_code not in ("not_found", "not_operator")), results[0][1])


def _operator_answer_for_row(store, actor: str, messages: list[Message], row: Thread, *,
                             legacy: bool = False) -> OperatorAnswerResolution:
    request_id = row.request_id
    if row.is_broadcast:
        return OperatorAnswerResolution(False, denial_code="not_operator",
                                        detail="broadcast is not an operator question")
    opener = _operator_opener_for(messages, row)
    if opener is None:
        return OperatorAnswerResolution(
            False, denial_code="not_found",
            detail=f"thread {request_id!r} has no validated opener",
        )
    if not _needs_operator(opener):
        return OperatorAnswerResolution(
            False, denial_code="not_operator",
            detail=f"thread {request_id!r} is not an operator escalation",
        )
    if row.opener_recipient != actor:
        return OperatorAnswerResolution(
            False, denial_code="not_owed",
            detail=(f"escalation {request_id!r} is addressed to "
                    f"{row.opener_recipient!r}, not {actor!r}"),
        )
    if row.opener_sender == actor:
        return OperatorAnswerResolution(
            False, denial_code="self_answer",
            detail=f"escalation {request_id!r} cannot be answered by its opener",
        )
    question = opener if legacy else _open_operator_question(
        asker_part([m for m in messages if (m.meta or {}).get("request_id") == request_id], row.opener_sender), actor)
    if (row.operator_state != "pending" if legacy else question is None):
        return OperatorAnswerResolution(
            False, denial_code="not_pending",
            detail=f"escalation {request_id!r} is {row.operator_state!r}",
        )
    if wrapper_notice_has_canonical_row(store, opener.meta or {}, row.opener_sender):
        return OperatorAnswerResolution(
            False, denial_code="superseded_by_canonical",
            detail=(f"escalation {request_id!r} is a redundant wrapper notice; "
                    "answer the canonical attention item instead"),
        )
    return OperatorAnswerResolution(True, recipient=row.opener_sender, question_id=question.id)


def asker_part(group: list[Message], asker: str) -> list[Message]:
    """The messages of one request group that belong to ``asker``'s operator questions (#1122 with #1256): its part when
    the request is split per asker, and within it only its own messages and the replies to it while other agents asked
    the operator too. The questions of one asker are then never read as another asker's."""
    part = _split_by_asker(group).get(asker, group)
    if len({m.sender for m in part if m.kind in OPENER_KINDS and _needs_operator(m)}) > 1:
        part = _question_events(part, asker)
    return part


def _open_operator_question(group: list[Message], actor: str) -> Message | None:
    """Earliest still-owed operator question in one validated request group."""
    return next(_open_operator_questions(group, actor), None)


def _open_operator_questions(group: list[Message], actor: str, marked: bool = True) -> Iterator[Message]:
    """All still-owed questions in the same order used by the relay.

    The opener counts whatever its kind, as on master: a proposal or review request marked needs_operator by hand is
    an operator question too, answered by its own message id. Later ones count only as marked questions (with
    ``marked`` False, #1319: the asker's open questions, marked or not)."""
    group = sorted(group, key=lambda m: m.id)
    opener = next((m for m in group if m.kind in OPENER_KINDS), None)
    if (opener is None or (opener.meta or {}).get("broadcast_id") or (marked and not _needs_operator(opener))
            or opener.recipient != actor or opener.sender == actor
            or _find_superseding_rescind(group, opener.sender, opener.id) is not None):
        return
    for question in group:
        if question is not opener and (
                question.kind != "question" or (marked and not _needs_operator(question))
                or question.sender != opener.sender or question.recipient != actor):
            continue
        if not _operator_question_answered(group, question, opener.sender, actor):
            yield question


def operator_question_status(group: list[Message], actor: str, question_id: str) -> str | None:
    """``open``, ``answered`` or ``withdrawn`` for a question the relay could answer for ``actor``, else None.

    None means the relay never takes that question (it is not a marked question from the request's asker to
    ``actor``, or the request does not open with one); the other three use the relay's own rules."""
    group = sorted(group, key=lambda m: m.id)
    question = next((m for m in group if m.id == question_id), None)
    group = asker_part(group, question.sender) if question is not None else []
    opener = next((m for m in group if m.kind in OPENER_KINDS), None)
    if (opener is None or question is None or (opener.meta or {}).get("broadcast_id")
            or opener.kind != "question" or not _needs_operator(opener)
            or opener.recipient != actor or opener.sender == actor or question.kind != "question"
            or not _needs_operator(question) or question.sender != opener.sender or question.recipient != actor):
        return None
    if _find_superseding_rescind(group, opener.sender, opener.id) is not None:
        return "withdrawn"
    return "open" if any(q.id == question_id for q in _open_operator_questions(group, actor)) else "answered"


def _operator_question_answered(group: list[Message], question: Message, asker: str, actor: str) -> bool:
    """A final answer from ``actor`` to ``asker`` after ``question``, linked to no message, or by a reply chain that
    reaches ``question`` as the first of ``asker``'s requests on the way, also through a clarification (#1234)."""
    by_id = {m.id: m for m in group}
    return any(
        m.id > question.id and m.kind in ("message", "note", "task-response", "review-result", "proposal-response")
        and _classify_event(question.kind, m, asker, actor, actor) == ("terminal", None)
        and ((m.meta or {}).get("in_reply_to") is None or _linked_opener(m, by_id, asker) is question)
        for m in group
    )


def _linked_opener(m: Message, by_id: dict[str, Message], sender: str) -> Message | None:
    """The first opener of ``sender`` that ``m``'s ``in_reply_to`` chain reaches through earlier messages of ``by_id``
    (one request), or None. Each step must go back in history, so a looped chain ends (#1234)."""
    while (before := by_id.get(str((m.meta or {}).get("in_reply_to")))) is not None and before.id < m.id:
        if before.kind in OPENER_KINDS and before.sender == sender:
            return before
        m = before
    return None


def _parse_ts(ts: str) -> datetime | None:
    """Parse a message ``ts`` (ISO-8601, trailing Z) to an aware datetime."""
    if not isinstance(ts, str) or not ts:
        return None
    normalized = ts[:-1] + "+00:00" if ts.endswith("Z") else ts
    try:
        dt = datetime.fromisoformat(normalized)
    except ValueError:
        return None
    if dt.tzinfo is None:
        return None
    return dt


def _broadcast_responses(group: list[Message], openers: list[Message]) -> tuple[set[str], dict[str, bool],
                                                                                list[Message]]:
    """``(responded members, member -> was their LATEST reply NA, the reply messages)`` of one broadcast group.

    The one scan ``_derive_broadcast`` and ``terminal_responses`` share, so a lead's derived result follows the
    same completion rule as the thread view."""
    sender = openers[0].sender
    audience = {m.recipient for m in openers}
    first_opener_id = min(m.id for m in openers)
    latest_openers = {member: max(m.id for m in openers if m.recipient == member) for member in audience}
    responded: set[str] = set()
    last_na: dict[str, bool] = {}  # member -> was their LATEST reply NA?
    responses: list[Message] = []
    for m in group:  # id-sorted (chronological): a later reply overwrites earlier
        if m.id <= latest_openers.get(m.sender, first_opener_id):
            continue
        # A broadcast question is open-ended: any reply from a member counts as
        # that member responding (e.g. a final review-result), as for a direct question (#1165).
        # A rescind is an event ABOUT the thread, not a response on it —
        # without this exclusion a (forged/odd) member rescind would count
        # as that member answering.
        if (answers_question(m.kind, (m.meta or {}).get("status")) and m.kind != "rescind"
                and m.sender in audience and m.recipient == sender):
            responded.add(m.sender)
            # NA closes like any answer; the label (#15) lets the broadcaster
            # distinguish "answered" from "not my role". Last-write-wins per
            # member, so a later substantive reply CLEARS a prior accidental NA
            # (and vice versa) — the rollup reflects the member's latest answer
            # instead of stickily flagging NA forever (review nit).
            last_na[m.sender] = _is_na(m)
            responses.append(m)
    return responded, last_na, responses


def _task_copies(group: list[Message]) -> list[Message]:
    """Delivered copies of a task or marked review broadcast, one per member, oldest first.

    The first opener must carry a ``broadcast_id`` and be a task or a review marked ``owed_by=each``. Copies have
    the same kind, sender and broadcast id; other messages are never copies."""
    first = next((m for m in group if m.kind in OPENER_KINDS), None)
    eligible = first is not None and (first.kind == "task" or
        (first.kind == "review-request" and (first.meta or {}).get("owed_by") == "each"))
    bid = (first.meta or {}).get("broadcast_id") if eligible else None
    if not bid:
        return []
    copies: dict[str, Message] = {}
    for m in group:
        if m.kind == first.kind and m.sender == first.sender and (m.meta or {}).get("broadcast_id") == bid:
            copies.setdefault(m.recipient, m)
    return sorted(copies.values(), key=lambda m: m.id)


def _task_broadcast_replay(group: list[Message], copies: list[Message]):
    """Each member's own replay over its own copy (#1037): ``(finished, last_na, events, timeline, handed, waiting)``.

    ``finished``: the members whose replay has ended (done, declined, a verdict without a status; never accepted or
    chatter). ``events``: the members' replay events to the sender (what may wake it). ``timeline``: every replay
    event with the finished set right after it, for the lead's result. ``handed``: per member, the newest message
    that handed it the task, its copy or a later re-ask (#1042), for the sender row's age. ``waiting``: per member
    whose review now waits for the sender (a needs-info, #1349), the message that handed the step back."""
    sender = copies[0].sender
    by_member = {c.recipient: c for c in copies}
    handed = dict(by_member)
    ball = {member: member for member in by_member}
    ended = dict.fromkeys(by_member, False)
    last_na: dict[str, bool] = {}
    handed_back: dict[str, Message] = {}
    events: list[Message] = []
    timeline: list[tuple[Message, frozenset[str]]] = []
    for m in group:
        member = m.recipient if m.sender == sender else m.sender
        copy = by_member.get(member)
        if copy is None or m.id <= copy.id or m.kind in CONTROL_KINDS or m.kind == "rescind":
            continue
        moved, ball[member], ended[member] = _replay_step(copy, m, sender, member, ball[member], ended[member])
        if moved:
            if ended[member]:
                last_na[member] = _is_na(m)
            if m.recipient == sender:
                events.append(m)
                handed_back[member] = m  # a review's needs-info hands the next step to the sender
            else:
                handed[member] = m  # a re-ask hands the task over again
            timeline.append((m, frozenset(who for who, done in ended.items() if done)))
    finished = {who for who, done in ended.items() if done}
    waiting = {who: handed_back[who] for who in by_member if ball[who] == sender and not ended[who]}
    return finished, {who: na for who, na in last_na.items() if who in finished}, events, timeline, handed, waiting


def _derive_broadcast(
    rid: str,
    group: list[Message],
    openers: list[Message],
    *,
    agent: str,
    cursor: str,
    now: datetime,
    forced_closed: bool = False,
    retired: set[str] | None = None,
    task_replay: tuple | None = None,
    sent_back: tuple[Message, ...] | list[Message] = (),
) -> Thread | None:
    """Derive the multi-party thread for a broadcast (fan-out) correlation.

    ``openers`` are the per-recipient copies the broadcaster fanned out
    (same sender, distinct recipients, all carrying ``meta.audience``).
    A response is any message from an audience member back to the broadcaster
    echoing ``rid`` that ``answers_question``. ``forced_closed`` (the agent
    explicitly ack'd the thread) overrides the computed state to
    ``closed``. Returns ``None`` if ``agent`` is neither the broadcaster
    nor an audience member. ``task_replay`` (a task broadcast's sender row,
    #1037) replaces the question count with each member's own task replay.
    """
    sender = openers[0].sender
    audience = sorted({m.recipient for m in openers})
    opener_kind = openers[0].kind
    audience_label = (openers[0].meta or {}).get("audience") or "all"
    first_opener_id = min(m.id for m in openers)

    responded, last_na, responses = task_replay[:3] if task_replay else _broadcast_responses(group, openers)
    responded_na = {who for who, na in last_na.items() if na}
    retired = retired or set()
    # 0.18.0: a retired audience member can never reply, so it is not an owed
    # obligation — exclude it from `pending`/`next_owner`. The frozen
    # `audience` (history) still lists it; `audience_retired` surfaces it.
    audience_retired = [a for a in audience if a in retired]
    # A reviewer who asked for more information waits for the sender: the sender owes it the next step (#1349)
    waiting = {who: m for who, m in (task_replay[5] if task_replay else {}).items() if who not in retired}
    pending = [a for a in audience if a not in responded and a not in retired and a not in waiting]

    # Frozen fan-out facts (0.15.0, #16) — display/warning passthrough
    # only; obligations above derive from the COPIES, never this meta.
    opener_meta = openers[0].meta or {}
    try:
        batch_total = int(opener_meta.get("batch_total", ""))
    except (TypeError, ValueError):
        batch_total = None
    audience_kind = opener_meta.get("audience_kind")
    if not isinstance(audience_kind, str) or not audience_kind:
        audience_kind = None

    # Supersession (D2): only the broadcaster (the thread's requester)
    # can rescind its own fan-out; doing so closes the whole thread for
    # every perspective — remaining obligations are void.
    superseding = _find_superseding_rescind(group, sender, first_opener_id)

    if agent == sender:
        role, peer = "opener", f"@{audience_label}"
        # what a member sent back is no answer, but the sender reads it first (#1165), as for a direct question
        unconsumed = any(m.recipient == sender and m.id > cursor for m in (*responses, *sent_back))
        if unconsumed:
            state = "reply-waiting"
            last = group[-1]
        elif waiting:  # the others' answers do not clear it
            state = "owed-inbound"
            last = min(waiting.values(), key=lambda m: m.id)
        elif pending:
            state = "open-outbound"
            # Age from the BROADCAST itself (oldest opener), not the latest
            # partial reply — otherwise a half-answered broadcast whose
            # remaining members go silent would never trip the stale-thread
            # warning (its age would reset on every reply received). A task
            # broadcast ages from the newest hand-over to each still-pending
            # member, so a re-ask after the batch is not stale at once (#1042).
            if task_replay:
                last = min((task_replay[4][who] for who in pending), key=lambda m: m.id)
            else:
                # A question asked again ages from its newest round (#1122): the latest copy of everyone who had not
                # answered yet when the oldest waiting copy was sent. So an answer does not change the round's id.
                latest = {m.recipient: m for m in openers}
                round_id = min(latest[who].id for who in pending)
                before = {m.sender for m in responses if m.id < round_id}
                last = min((m for who, m in latest.items() if who in pending or who in responded - before),
                           key=lambda m: m.id)
        else:
            state = "closed"
            last = group[-1]
        unread = any(m.recipient == sender and m.id > cursor for m in group)
    elif agent in audience:
        role, peer = "responder", sender
        # The broadcast question addressed to me is an opener, not a
        # response — so it's owed-inbound until I reply, then closed.
        state = "closed" if agent in responded else "owed-inbound"
        # `last` spans both my inbound copy AND my own reply (which is
        # addressed to the sender, not me) so a closed thread's age/id
        # reflect my answer, not the original ask. `unread` stays
        # inbound-only.
        mine_in = [m for m in group if m.recipient == agent]
        mine_all = [
            m for m in group
            if m.recipient == agent or (m.sender == agent and m.recipient == sender)
        ]
        last = mine_all[-1] if mine_all else group[-1]
        unread = any(m.id > cursor for m in mine_in)
    else:
        return None  # not my thread

    if forced_closed:
        state = "closed"  # explicit ack --to-request override
    if superseding is not None and not forced_closed:
        # Supersession overrides DERIVED states (incl. partial-response
        # progress), but never relabels a per-agent manual ack: the agent
        # explicitly handled the thread, and existing closure paths stay
        # untouched (WP01 contract). The rescind itself remains in the
        # validated log either way — `check --to-request` computes
        # supersession directly and is unaffected by view labels.
        state = "closed-superseded"

    ts = _parse_ts(last.ts)
    age = (now - ts).total_seconds() if ts is not None else None
    return Thread(
        request_id=rid,
        opener_kind=opener_kind,
        subject=openers[0].subject or "",
        opener_sender=sender,
        opener_recipient=audience_label,
        peer=peer,
        role=role,
        state=state,
        age_seconds=age,
        last_msg_id=last.id,
        unread=unread,
        is_broadcast=True,
        audience=audience,
        responded=sorted(responded),
        pending=pending,
        audience_retired=audience_retired,
        waiting_on_sender=sorted(waiting) if agent == sender and not state.startswith("closed") else [],
        rescind_msg_id=superseding.id if superseding else None,
        rescinded_by=superseding.sender if superseding else None,
        rescind_at=superseding.ts if superseding else None,
        rescind_reason=(superseding.body or "") if superseding else None,
        responded_na=sorted(responded_na),
        batch_total=batch_total,
        audience_kind=audience_kind,
    )


def group_messages_by_request_id(messages: list[Message]) -> dict[str, list[Message]]:
    """Group ``messages`` by ``meta.request_id``, each group sorted by id.

    Messages without a request_id are untracked by design (you can't
    correlate what was never tagged). This grouping is agent-INDEPENDENT —
    ``derive_threads`` used to redo it fresh on every call, which is
    wasteful for a caller deriving threads for every roster agent in a
    loop (#184); compute it once and pass it to every call via
    ``derive_threads(..., grouped=...)`` instead.
    """
    groups: dict[str, list[Message]] = {}
    for m in messages:
        rid = (m.meta or {}).get("request_id")
        if isinstance(rid, str) and rid:
            groups.setdefault(rid, []).append(m)
    for group in groups.values():
        group.sort(key=lambda m: m.id)
    return groups


def _replay_step(opener: Message, m: Message, requester: str, responder: str, ball: str | None,
                 terminal: bool) -> tuple[bool, str | None, bool]:
    """One step of the thread replay: ``(moved, ball, terminal)``.

    ``moved`` is False for chatter (``ball`` and ``terminal`` come back unchanged). A re-ask on the same
    request_id (same opener kind, requester -> responder) after a close re-opens the thread: the ball is
    the responder's again and the earlier terminal response no longer stands. The one place this rule lives,
    for ``derive_threads`` and ``terminal_responses`` alike."""
    ev = _classify_event(opener.kind, m, requester, responder, ball)
    # A group's question keeps every member's own move; its reviews, tasks and proposals hand over as before.
    grouped = opener.kind == "question" and (opener.meta or {}).get("broadcast_id")
    if ev is not None and not (ev[0] == "ball" and grouped):
        kind_, who = ev
        return (True, None, True) if kind_ == "terminal" else (True, who, False)
    if terminal and m.kind == opener.kind and m.sender == requester and m.recipient == responder:
        return True, responder, False
    return False, ball, terminal


# A response kind -> the opener kind it answers.
RESPONSE_TO_OPENER = {"review-result": "review-request", "proposal-response": "proposal", "task-response": "task"}


def reply_anchor(messages: list[Message], agent: str, request_id: str, *, kind: str | None = None,
                 latest_asker: bool = True) -> Message | None:
    """Select the received message that most recently handed this seat the move.

    When several seats asked questions under the id, an answer goes to the latest asker; but a reply whose ``kind``
    answers work goes to the latest work of that kind sent to this seat (#1122), also when that work was withdrawn,
    and without such work to nobody (#1145). ``latest_asker=False`` leaves out the latest asker, as master did: a
    plain answer by number when nobody waits for it (Rule 3).

    The input must be the validated history. Broadcast members answer their newest
    received message from the broadcaster. Superseded requests and threads without
    a usable opener retain the previous newest-message rule.
    """
    group = sorted((m for m in messages if (m.meta or {}).get("request_id") == request_id), key=lambda m: m.id)
    matches = [m for m in group if m.recipient == agent and m.kind not in CONTROL_KINDS]
    if not matches:
        return None
    fallback = matches[-1]
    broadcasters = {
        m.sender for m in group if m.kind == "question" and ((m.meta or {}).get("broadcast_id") or m.recipient == agent)
    }
    work_opener = None
    if kind in RESPONSE_TO_OPENER:
        # a typed answer belongs to the latest work of its kind, before any count of askers, or to nobody (#1145).
        # Withdrawn work is answered by its own message, which the reply then refuses: never by another seat's, and
        # never by other work of the same seat, which this kind does not answer
        work = [m for m in matches if m.kind == RESPONSE_TO_OPENER[kind]]
        if not work:
            return None
        # the replay starts at that sender's first copy: a repeat before the answer is chatter
        work_opener, fallback = next(m for m in work if m.sender == work[-1].sender), work[-1]
    elif latest_asker and len(broadcasters) > 1:  # off: a plain answer by number that nobody waits for, as on master
        received = [m for m in matches if m.kind == "question" and m.sender in broadcasters]
        if received:
            sender = received[-1].sender
            return next(m for m in reversed(matches) if m.sender == sender)
    opener = work_opener or next((m for m in group if m.kind in OPENER_KINDS), None)
    if opener is None:
        return fallback
    if _find_superseding_rescind(group, opener.sender, opener.id) is not None:
        return fallback
    if any((m.meta or {}).get("supersedes") == request_id and m.kind in OPENER_KINDS for m in messages):
        return fallback
    if (opener.meta or {}).get("broadcast_id"):
        return next((m for m in reversed(matches) if m.sender == opener.sender), fallback)
    if agent not in (opener.sender, opener.recipient):
        return fallback
    requester, responder = opener.sender, opener.recipient
    anchor = opener if responder == agent else None
    ball, terminal = responder, False
    asked_back = {m.id for m in group if m.sender == agent and m.kind == "question"}
    for m in group:
        if m.id <= opener.id or m.kind in CONTROL_KINDS or m.kind == "rescind":
            continue
        old_ball, old_terminal = ball, terminal
        moved, ball, terminal = _replay_step(opener, m, requester, responder, ball, terminal)
        if moved and m.recipient == agent and ball == agent and (old_terminal or old_ball != agent):
            anchor = m
        # a question that answers this seat's question takes the place of the one before it, as in 0.109.0 (#1165);
        # an answer to work stays with the sender of that work
        elif (m.kind == "question" and m.recipient == agent and (m.meta or {}).get("in_reply_to") in asked_back
              and (work_opener is None or m.sender == requester)):
            anchor = m
    return anchor or fallback


def pair_anchor(messages: list[Message], agent: str, request_id: str, other: str) -> Message | None:
    """The message that a printed answer command names (#1145): ``reply_anchor`` over only the messages between
    ``agent`` and ``other``, so a seat that asks under the id after the command is printed does not change it."""
    return reply_anchor([m for m in messages if {m.sender, m.recipient} == {agent, other}], agent, request_id)


def closed_rids(store, agent: str) -> dict[str, str | None]:
    """The request ids ``agent`` closed with ``ack --to-request``, each with its boundary (``closed_through``): a
    question asked after it opens the thread again. The one reader for the CLI, the dashboard and its intents."""
    return {rid: e.get("closed_through") for rid, e in store.read_threadstate(agent).items()
            if isinstance(e, dict) and e.get("closed") is True}


def waiting_answers(messages: list[Message], agent: str, request_id: str,
                    closed_rids: dict[str, str | None] | None = None) -> dict[str, Message]:
    """Rule 3 (#1145): each seat that waits for a plain answer from ``agent`` under ``request_id``, with the message
    that ``pair_anchor`` names for it. A seat waits when ``sync`` would say that ``agent`` owes it an answer once
    everything is read, in the whole history or in the messages between the two seats alone: a second seat under one
    number is not hidden behind the first one's line. While one seat waits, a seat that ``agent`` sent something
    under the number, and that wrote to ``agent`` last, counts too: the answer could be meant for either (7978331501).
    """
    def rows(history: list[Message]) -> list[Thread]:
        return [t for t in derive_threads(history, agent=agent, cursor="\uffff", closed_rids=closed_rids)
                if t.request_id == request_id]  # everything read

    whole = rows(messages)
    shown = {t.peer for t in whole if t.state == "owed-inbound"}
    finished = {who for t in whole if t.waiting_on_sender for who in t.responded}  # their verdict asks nothing (#1349)
    found, wrote = {}, {}
    for other in sorted({m.sender for m in messages if m.recipient == agent and m.sender != agent
                         and (m.meta or {}).get("request_id") == request_id}):
        pair = [m for m in messages if {m.sender, m.recipient} == {agent, other}]
        anchor, mine = pair_anchor(pair, agent, request_id, other), rows(pair)
        if anchor is not None and (other in shown or any(t.state == "owed-inbound" for t in mine)):
            found[other] = anchor
        else:
            boundary = (closed_rids or {}).get(request_id)
            said = [m for m in pair if (m.meta or {}).get("request_id") == request_id
                    and m.kind not in CONTROL_KINDS and m.kind != "rescind"
                    and (request_id not in (closed_rids or {}) or (isinstance(boundary, str) and m.id > boundary))]
            if (said and said[-1].sender == other and any(m.sender == agent for m in said)
                    and not (other in finished and said[-1].kind == "review-result")):
                wrote[other] = said[-1]
    return {**found, **wrote} if found else found


def latest_question(messages: list[Message], agent: str, request_id: str, sender: str) -> Message | None:
    """The latest question of ``sender`` to ``agent`` under ``request_id``, directly or to a group; else None.

    ``reply --to-request`` answers the latest of several askers (#1122), and another one can ask after a command is
    printed. So a command that answers a question names it with ``--to-id``, also while there is one asker.
    """
    return next((m for m in reversed(messages) if m.kind == "question" and m.recipient == agent
                 and m.sender == sender and (m.meta or {}).get("request_id") == request_id), None)


def question_turn_answer(messages: list[Message], agent: str, request_id: str, sender: str,
                         message_id: str) -> tuple[str | None, str | None]:
    """The message id that answers a wrapped turn for a follow-up, and the id that a typed review result answers
    instead, if another one (#1122). A printed command never names the request id alone (#1145).

    The thread is what ``sender`` had last opened to ``agent`` under ``request_id`` when it sent the turn's message
    ``message_id``, else the first opener; what is opened later does not change what that message is about. A follow-up
    to the sender's own task, review or proposal is answered by its own id: the request id could reach a seat that asks
    after the command is printed. Any other message, for example about ``agent``'s own work, is answered by the message
    that ``pair_anchor`` finds between the two seats (#1145). Only a review result, once ``sender`` has asked for a
    review, does not name it: the work board orders review results by ``in_reply_to``, so it names the message that the
    request id would lead to (the review request instead of a question or of a message before it) without other seats'
    messages and without the messages about other work of the sender. A message is about the work that its replies
    lead back to, else about the work that the sender had last sent.
    """
    openers = [m for m in messages if m.kind in OPENER_KINDS and m.id <= message_id
               and (m.meta or {}).get("request_id") == request_id]
    own = [m for m in openers if m.sender == sender and m.recipient == agent]
    work = any(m.kind != "question" for m in own[-1:] or openers[:1])
    if work and not own:
        anchor = pair_anchor(messages, agent, request_id, sender)
        return (anchor.id if anchor is not None else message_id), None
    answer = message_id if work or not own else own[-1].id
    review = next((m for m in reversed(own) if m.kind == "review-request"), None)
    if review is None:
        return answer, None
    by_id = {m.id: m for m in messages}
    works = [m for m in messages if m.kind in RESPONSE_TO_OPENER.values() and m.sender == sender
             and m.recipient == agent and (m.meta or {}).get("request_id") == request_id]

    def answered(m: Message | None) -> Message | None:
        while m is not None and m not in works:
            before = by_id.get(str((m.meta or {}).get("in_reply_to")))
            m = before if before is not None and before.id < m.id else None
        return m

    def last_sent(message_id: str) -> Message | None:
        return next((m for m in reversed(works) if m.id <= message_id), None)

    linked = answered(by_id.get(message_id))
    if linked is not None and linked.kind == "review-request":
        review = linked
    about = (None, review, review if linked else last_sent(message_id))
    part = [m for m in messages if sender in (m.sender, m.recipient) and (
        (m.meta or {}).get("request_id") != request_id or (answered(m) or last_sent(m.id)) in about)]
    anchor = reply_anchor(part, agent, request_id, kind="review-result")
    return answer, review.id if anchor is None or anchor.kind == "question" else max(anchor.id, review.id)


def _question_events(group: list[Message], sender: str) -> list[Message]:
    """Keep the broadcaster's messages and replies to it, not another sender's question."""
    return [m for m in group if m.sender == sender or (
        m.recipient == sender and m.kind not in OPENER_KINDS and m.kind != "rescind"
    )]


def _came_back(m: Message) -> bool:
    """Whether a message an asked agent sent back on the request is one its asker reads first: not a control kind, not
    a rescind, and not a group question of the agent's own (that has its own row)."""
    return m.kind not in CONTROL_KINDS and m.kind != "rescind" and not (m.meta or {}).get("broadcast_id")


def _split_by_asker(group: list[Message]) -> dict[str | None, list[Message]]:
    """One part per asker when several seats asked questions under one request_id and one of them asked directly
    (#1122): each asker's questions, the messages between it and the seats it asked, and its rescinds to any seat (a
    rescind is request-wide). Another asker's group question stays in that asker's part only: in two parts it gave the
    asker two waiting rows for one request id. A question asked back to an asker does not make another asker; it is
    asked back only when its sender received that asker's question before (#1234). Otherwise ``{None: group}`` (group
    questions alone are split per sender later).
    """
    questions = [m for m in group if m.kind == "question"]
    askers: list[str] = []
    for m in questions:
        if m.sender not in askers and not (
            m.recipient in askers
            and any(q.sender == m.recipient and q.recipient == m.sender and q.id < m.id for q in questions)
        ):
            askers.append(m.sender)
    asked = {s: {m.recipient for m in questions if m.sender == s} for s in askers}
    first = next((m for m in group if m.kind in OPENER_KINDS), None)
    direct = any(m.sender in asked and not (m.meta or {}).get("broadcast_id") for m in questions)
    if len(asked) < 2 or not direct or first is None or first.kind != "question":
        return {None: group}
    return {
        s: [m for m in group if (m.sender == s and (m.recipient in to or m.kind == "rescind"))
            or (m.recipient == s and m.sender in to
                and not (m.kind == "question" and m.sender in asked and (m.meta or {}).get("broadcast_id")))]
        for s, to in asked.items()
    }


def terminal_responses(messages: list[Message], requester: str, *,
                       grouped: dict[str, list[Message]] | None = None,
                       retired: set[str] | None = None) -> dict[str, tuple[Message, Message]]:
    """``{request_id: (opener, terminal_message)}`` for every thread ``requester`` OPENED
    that a terminal response has closed.

    The replay is the one ``derive_threads`` runs (same ``_classify_event`` transitions, same
    ball tracking), but it returns the terminal MESSAGE, which ``Thread`` does not expose, and
    it does not depend on any reader's cursor (a ``Thread`` stays ``reply-waiting`` until its
    result is read). A thread re-opened by a re-ask after the close has no terminal response
    (the re-ask rule is ``_replay_step``, shared with ``derive_threads``). A request the requester rescinded
    has no result (``_find_superseding_rescind``, the same supersession rule), and a broadcast has one only when
    every non-retired audience member has replied (``_broadcast_responses``, the same completion rule); its
    result is the reply that completed it. A task broadcast has one only when every delivered member's own task
    replay has ended (``_task_broadcast_replay``, #1037).
    ``messages`` MUST be the roster+signature-validated set (``Store.valid_messages()``).
    """
    from agenttalk import tagged_reask

    groups = grouped if grouped is not None else group_messages_by_request_id(messages)
    ambiguity_groups = tagged_reask.grouped_history(messages)
    retired = retired or set()
    found: dict[str, tuple[Message, Message]] = {}
    for rid, group in groups.items():
        if tagged_reask.ambiguous(ambiguity_groups.get(rid, [])):
            continue
        group = _split_by_asker(group).get(requester, group)
        bcast = [m for m in group if m.kind == "question" and (m.meta or {}).get("broadcast_id")]
        if bcast:
            if len({m.sender for m in bcast}) > 1:
                group = _question_events(group, requester)
            bcast = [m for m in bcast if m.sender == requester]
            if not bcast or _find_superseding_rescind(
                    group, requester, min(m.id for m in bcast)) is not None:
                continue
            responded, _, replies = _broadcast_responses(group, bcast)
            pending = [m.recipient for m in bcast if m.recipient not in responded and m.recipient not in retired]
            if replies and not pending:
                # the reply that FIRST completed the audience stays the result: a later follow-up from a member must
                # not change its id (relay closings are keyed by it)
                audience = {m.recipient for m in bcast}
                # retirement stands in only for a member who never replied: one who replied (and retired later)
                # keeps their reply, so the completing reply, and the id relay closings are keyed by, cannot move
                excused = retired - {r.sender for r in replies}
                heard: set[str] = set()
                completing = replies[-1]
                for reply in replies:
                    heard.add(reply.sender)
                    if all(a in heard or a in excused for a in audience):
                        completing = reply
                        break
                found[rid] = (min(bcast, key=lambda m: m.id), completing)
            continue
        copies = _task_copies(group)
        if copies:  # a task broadcast (#1037): a result only when every delivered member's own task has ended
            if copies[0].sender != requester or _find_superseding_rescind(group, requester, copies[0].id):
                continue
            finished, _, _, timeline, *_ = _task_broadcast_replay(group, copies)
            # as for a question, retirement stands in only for a member without a standing answer: one whose task has
            # ended keeps its answer, so the completing answer cannot move; one re-asked after finishing has none
            # (#1042), so retirement excuses it like a member that never answered
            excused = retired - finished
            completing = None
            for m, done in timeline:
                if not done or any(c.recipient not in done and c.recipient not in excused for c in copies):
                    completing = None
                elif completing is None:
                    completing = m
            if completing is not None:
                found[rid] = (copies[0], completing)
            continue
        opener = next((m for m in group if m.kind in OPENER_KINDS), None)
        if opener is None or opener.sender != requester:
            continue
        if _find_superseding_rescind(group, requester, opener.id) is not None:
            continue
        resp = opener.recipient
        ball: str | None = resp
        terminal: Message | None = None
        for m in group:
            if m.id <= opener.id or m.kind == "rescind":
                continue
            moved, ball, is_terminal = _replay_step(opener, m, requester, resp, ball, terminal is not None)
            if moved:
                terminal = m if is_terminal else None
        if terminal is not None:
            found[rid] = (opener, terminal)
    return found


def derive_threads(
    messages: list[Message],
    *,
    agent: str,
    cursor: str,
    now: datetime | None = None,
    closed_rids: set[str] | dict[str, str | None] | None = None,
    retired: set[str] | None = None,
    grouped: dict[str, list[Message]] | None = None,
    legacy_operator: bool = False,
) -> list[Thread]:
    """Return one :class:`Thread` per correlated request_id involving ``agent``.

    ``messages`` MUST be the roster+signature-validated set
    (``Store.valid_messages()``). ``cursor`` is ``agent``'s ack cursor,
    used to decide ``reply-waiting`` / ``unread``. ``closed_rids`` are
    request_ids ``agent`` has explicitly closed (``ack --to-request``):
    those threads report ``closed`` regardless of derived state — the
    manual escape hatch for off-contract / already-handled threads.
    Threads where ``agent`` is neither the opener's sender nor recipient
    are omitted.

    ``grouped``, when given, is a caller-supplied
    ``group_messages_by_request_id(messages)`` result — skips this
    function's own (agent-independent) grouping pass. Must be grouped from
    the SAME ``messages`` list; passing a mismatched grouping silently
    derives threads from the wrong message set.
    """
    now = now or datetime.now(timezone.utc)
    cursor = cursor or ""
    closed_rids = closed_rids or set()
    retired = retired or set()

    groups = grouped if grouped is not None else group_messages_by_request_id(messages)

    threads: list[Thread] = []
    units = [(rid, part) for rid, group in groups.items() for part in _split_by_asker(group).values()]
    for rid, group in units:
        # Broadcast (multi-party) thread: question copies carrying a
        # broadcast_id (a task broadcast follows below, #1037). Gate
        # PRECISELY — `agenttalk broadcast` always sets broadcast_id, so
        # this matches real broadcasts and nothing else. Keying on `audience` alone would misroute a plain
        # `send --kind review-request --meta audience=...` into the
        # multi-party path (where a review-result wouldn't close it).
        bcast_openers = [
            m for m in group
            if m.kind == "question" and (m.meta or {}).get("broadcast_id")
        ]
        if bcast_openers:
            senders = dict.fromkeys(m.sender for m in bcast_openers)
            for sender in senders:
                copies = [m for m in bcast_openers if m.sender == sender]
                events = group if len(senders) == 1 else _question_events(group, sender)
                border = closed_rids.get(rid) if isinstance(closed_rids, dict) else None
                if not isinstance(border, str):
                    border = None
                relevant = [m for m in copies if agent == sender or m.recipient == agent]
                audience = {m.recipient for m in copies}
                t = _derive_broadcast(
                    rid, events, copies, agent=agent, cursor=cursor, now=now,
                    forced_closed=(rid in closed_rids and (border is None or
                                   all(m.id <= border for m in relevant))), retired=retired,
                    sent_back=[m for m in group if m.recipient == sender and m.sender in audience
                               and m.id > copies[0].id and _came_back(m)],
                )
                if t is not None:
                    threads.append(t)
            continue
        # A task broadcast (#1037): the sender gets one combined row, counted from each member's own task replay;
        # each member gets its own row below, replayed from its own copy.
        copies = _task_copies(group)
        if copies and agent == copies[0].sender:
            threads.append(_derive_broadcast(
                rid, group, copies, agent=agent, cursor=cursor, now=now, forced_closed=(rid in closed_rids),
                retired=retired, task_replay=_task_broadcast_replay(group, copies),
            ))
            continue
        opener = next((c for c in copies if c.recipient == agent), None) or next(
            (m for m in group if m.kind in OPENER_KINDS), None)
        if opener is None:
            # Orphan responses (opener in an archived/older session, or a
            # bare reply that never had an opener) — nothing to track.
            continue
        requester, responder = opener.sender, opener.recipient
        if agent not in (requester, responder):
            continue  # not my thread

        # Replay the thread chronologically, tracking who owes the next
        # move (`ball`) and whether a terminal response has closed it.
        # `_classify_event` encodes the per-kind transitions, including
        # the review-request needs-info ping-pong (reviewer -> requester
        # -> reviewer). A single-response model is NOT enough: after a
        # `needs-info`, the requester answers with a plain message and the
        # ball must swing back to the reviewer, or the reviewer is left
        # told to wait while the answer sits unread in their inbox.
        ball: str | None = responder
        terminal = False
        terminal_msg: Message | None = None  # the event that closed it (0.15.0 NA label)
        events: list[Message] = []  # post-opener messages that moved the thread
        for m in group:
            if m.id <= opener.id:
                continue
            # Rescinds are events ABOUT the thread, handled separately by
            # the supersession rule below — they must never classify as a
            # response (a question's open-ended closure would otherwise
            # treat a responder's rescind as the answer) nor as a re-ask.
            if m.kind == "rescind":
                continue
            moved, ball, terminal = _replay_step(opener, m, requester, responder, ball, terminal)
            if moved:
                events.append(m)
                terminal_msg = m if terminal else None

        # reply-waiting: an unconsumed thread *event* addressed to me (a
        # response, a needs-info answer, or a re-ask). The opener itself is
        # NOT an event — an unread opener is owed-inbound, not reply-waiting.
        # A question's asker also reads first what the asked agent sent back without answering (#1165): it waits again
        # only after that.
        unconsumed_to_me = any(
            m.recipient == agent and m.id > cursor for m in events
        ) or (opener.kind == "question" and agent == requester and any(
            m.sender == responder and m.recipient == agent and m.id > max(opener.id, cursor) and _came_back(m)
            for m in group))

        if unconsumed_to_me:
            state = "reply-waiting"
        elif terminal:
            state = "closed"
        elif ball == agent:
            state = "owed-inbound"
        else:
            state = "open-outbound"
        # explicit ack --to-request override, up to its boundary: a question asked after it waits again, as for a
        # group question (#1145)
        border = closed_rids.get(rid) if isinstance(closed_rids, dict) else None
        held = rid in closed_rids and not (isinstance(border, str) and any(
            m.kind == "question" and m.sender == requester and m.recipient == agent and m.id > border
            for m in group))
        if held:
            state = "closed"

        # Supersession (D2) outranks every DERIVED state above, including
        # the re-ask reopen: it is a global thread fact every perspective
        # derives identically from the validated log, and
        # `closed-superseded` (vs plain `closed`) tells an agent WHY it
        # must not act. A re-ask on a superseded rid does NOT reopen — a
        # fresh exchange needs a new request_id, the same contract as
        # manual ack closure. The one thing it does NOT relabel is an
        # explicit per-agent ack that still holds (`held`): the agent
        # already handled the thread and existing closure paths stay
        # untouched. A row a later question reopened is judged like any
        # open row (#1145). The barrier is unaffected — `check --to-request`
        # computes supersession from the log, not from view labels.
        # A task broadcast is rescinded as one request (#1042): anchored to its first copy, as the sender's row and
        # the lead's result are, so a copy delivered later (by --resume) is superseded too.
        superseding = _find_superseding_rescind(group, requester, copies[0].id if copies else opener.id)
        if superseding is not None and not held:
            state = "closed-superseded"

        # A task broadcast member's last activity is its own (#1042): its copy and its exchange with the sender, as
        # for a question broadcast member, never another member's answer.
        mine = [m for m in group if m.recipient == agent or (m.sender == agent and m.recipient == requester)]
        last = mine[-1] if copies and mine else group[-1]
        ts = _parse_ts(last.ts)
        age = (now - ts).total_seconds() if ts is not None else None
        unread = any(m.recipient == agent and m.id > cursor for m in group)

        # Escalation labels (#18): pure labeling. FR-014 — `answered`
        # means exactly "the liaison sent a correlated non-control reply
        # to the requester", which is precisely a replay-terminal event
        # (`_classify_event`'s question closure). A thread that went
        # terminal WITHOUT such a reply (manual ack, supersession) is
        # `closed`: it leaves the pending bucket, but never fabricates
        # an operator answer that didn't happen.
        needs_op = _needs_operator(opener)
        op_state = None
        if needs_op:
            if terminal:
                op_state = "answered"
            elif state in ("closed", "closed-superseded"):
                op_state = "closed"
            else:
                op_state = "pending"
            if not legacy_operator and state != "closed-superseded" and rid not in closed_rids:
                if _open_operator_question(group, responder) is not None:
                    op_state = "pending"
                elif op_state in ("pending", "answered") and opener.kind != "question" and requester != responder:
                    # A marked proposal or review request stays owed under its own kind, but its operator question
                    # was answered (#1256): the pending count agrees with the cards. Answered means an answer to
                    # this person's own copy, also when a final response closed the task: an answer linked to a
                    # later question or to another member's copy leaves it waiting.
                    own = _operator_question_answered(group, opener, requester, responder)
                    op_state = "answered" if own else "pending"

        threads.append(Thread(
            request_id=rid,
            opener_kind=opener.kind,
            subject=opener.subject or "",
            opener_sender=requester,
            opener_recipient=responder,
            peer=(responder if agent == requester else requester),
            role=("opener" if agent == requester else "responder"),
            state=state,
            age_seconds=age,
            last_msg_id=last.id,
            unread=unread,
            rescind_msg_id=superseding.id if superseding else None,
            rescinded_by=superseding.sender if superseding else None,
            rescind_at=superseding.ts if superseding else None,
            rescind_reason=(superseding.body or "") if superseding else None,
            needs_operator=needs_op,
            operator_state=op_state,
            # NA label (#15): the reply that closed this thread was marked
            # not-applicable. Labeling only — closure mechanics unchanged.
            na_response=bool(terminal_msg is not None and _is_na(terminal_msg)),
        ))

    # Read-only next-owner / next-action hint (#19 Phase A): a post-pass over
    # the assembled rows (covers pairwise AND broadcast) — a pure projection of
    # state, so it cannot affect any derivation above.
    from agenttalk import tagged_reask, work_tags

    ambiguity_groups = tagged_reask.grouped_history(messages)
    for t in threads:
        group = ambiguity_groups.get(t.request_id, [])
        if tagged_reask.ambiguous(group):
            t.warning = tagged_reask.WARNING
        elif work_tags.ambiguous_work(work_tags.request_openers(group, t.request_id)):
            t.warning = work_tags.AMBIGUOUS_WARNING
        t.next_action, t.next_owner = _derive_next(t, agent, retired)

    # Stable, useful ordering: actionable first (by the ACTIONABLE_STATES
    # order), then terminal (closed / closed-superseded share a rank);
    # within a state, oldest activity first so the most-stale obligation
    # is at the top.
    state_rank = {s: i for i, s in enumerate(ACTIONABLE_STATES)}
    state_rank["closed"] = len(ACTIONABLE_STATES)
    state_rank["closed-superseded"] = len(ACTIONABLE_STATES)
    threads.sort(key=lambda t: (
        state_rank.get(t.state, 99),
        -(t.age_seconds or 0.0),
    ))
    return threads


def pending_operator_questions(store: Store, messages: list[Message], *,
                               for_agent: str | None = None, now=None, resolutions=None) -> list[Thread]:
    """Pending operator questions from validated messages, without transferring threads.

    The current liaison sees every recipient; an explicit other view stays scoped.
    Group once, then derive once per distinct recipient in the validated roster.
    """
    grouped = group_messages_by_request_id(messages)
    # Keep each asker's row while excluding broadcasts, which are not operator questions.
    openers = {(rid, asker): m for rid, group in grouped.items() for asker, part in _split_by_asker(group).items()
               if (m := next((m for m in part if m.kind in OPENER_KINDS), None)) is not None
               and not (m.meta or {}).get("broadcast_id") and _needs_operator(m)}
    recipients = {m.recipient for m in openers.values()}
    if for_agent and for_agent != (store.operator_facing() or store.sole_lead()):
        recipients &= {for_agent}
    retired = set(store.retired_agents())
    pending = []
    for recipient in sorted(recipients):
        closed = {rid: entry.get("closed_through") for rid, entry in store.read_threadstate(recipient).items()
                  if isinstance(entry, dict) and entry.get("closed") is True}
        rows = derive_threads(messages, agent=recipient, cursor=store.cursor_unknown(recipient)[0] or "",
                              now=now, closed_rids=closed, retired=retired, grouped=grouped)
        for t in rows:
            opener = openers.get((t.request_id, t.opener_sender)) or openers.get((t.request_id, None))
            if (opener is not None and t.operator_state == "pending"
                    and t.opener_recipient == recipient and t.opener_sender != recipient
                    and not wrapper_notice_has_canonical_row(store, opener.meta or {}, t.opener_sender, resolutions)):
                pending.append(t)
    return pending


def counts(threads: list[Thread]) -> dict[str, int]:
    """Tally threads by state (every state key present, even at 0)."""
    out = dict.fromkeys((*ACTIONABLE_STATES, "closed", "closed-superseded"), 0)
    for t in threads:
        out[t.state] = out.get(t.state, 0) + 1
    return out
