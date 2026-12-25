"""Shared reply-construction rules for the CLI and the wrapper.

#201 (the dogfood migration's retro finding 1): a wrapped child that cannot run shell commands
cannot deliver `agenttalk reply`, so the wrapper delivers a child-written
draft file itself. The CLI and the wrapper MUST apply byte-identical
correlation-echo and digest rules or nonce dedupe silently forks (the
broadcast request_id/broadcast_id echo was the concrete divergence the #201
design review caught). This module is the single copy of those rules:
`cmd_reply` calls the same functions the wrapper does.
"""
from __future__ import annotations

import hashlib
import os
import re
import secrets
import stat
from pathlib import Path
from typing import TYPE_CHECKING

from agenttalk import gates as gate_mod
from agenttalk.store import LockContention

if TYPE_CHECKING:  # pragma: no cover - typing only
    from agenttalk.store import Message, Store

# A reply that is ITSELF a thread-opening kind starts a NEW correlation
# thread and must not inherit the anchor's ids (aliasing two request/response
# pairs makes later responses ambiguous).
_THREAD_OPENING_REPLY_KINDS = ("review-request", "proposal")

# Draft bound mirrors the owed-action transport bound (obligations.py).
MAX_DRAFT_BYTES = 1024 * 1024

# #wrapper-reply-channels increment A: the outbound kind the draft channel
# publishes as, keyed by the INBOUND record's own kind. Every kind not listed
# here (question/message/wake) keeps the original kind=message publish - only
# `task` gets a typed pairing (`task-response`), matching what a CLI
# `agenttalk reply --kind task-response` would set for the same thread. This
# is intentionally a narrow, explicit map rather than a passthrough of the
# inbound kind: widening the draft channel to an arbitrary typed response
# (review-result, proposal-response) needs evidence/status meta the draft
# channel still cannot carry (see module docstring), so those stay excluded
# at the loop.py decoration gate (`_REPLY_DRAFT_KINDS`) rather than mapped
# here to an unreachable no-op.
DRAFT_REPLY_KIND = {"task": "task-response"}


def draft_reply_kind_for(inbound_kind: object) -> str:
    """The outbound kind a draft-channel publish uses for one inbound kind."""
    return DRAFT_REPLY_KIND.get(inbound_kind, "message")


def is_challenge_question(record: dict) -> bool:
    """True for an agenttalk.challenge QUESTION (``meta.challenge == "true"``).

    Its verdict owes typed meta (challenge, verdict, confidence, basis, exposed,
    minutes) that a body-only reply draft cannot carry. The marker is matched
    exactly: a major-work dispatch reuses the ``challenge`` key for a reference
    (``ch-...``, ``exempt:...``) and is not a challenge question.
    """
    if record.get("kind") != "question":
        return False
    meta = record.get("meta") if isinstance(record.get("meta"), dict) else {}
    value = meta.get("challenge")
    return value is True or (isinstance(value, str) and value.strip().lower() == "true")


def echo_reply_correlation(
    meta: dict,
    *,
    anchor_id: str,
    anchor_meta: dict | None,
    kind: str,
) -> dict:
    """Attach the reply correlation anchors exactly as `agenttalk reply` does.

    The correlation id identifies the conversation; in_reply_to identifies
    this delivery. request_id is echoed unless the reply opens a new thread;
    broadcast_id is echoed ONLY when no request_id is present (a broadcast
    copy carries both, and the reply must echo just the request_id — echoing
    both forks the operation digest between producers of the same reply).
    Explicit caller-provided meta always wins.
    """
    anchor_meta = anchor_meta or {}
    meta["in_reply_to"] = anchor_id
    if (
        kind not in _THREAD_OPENING_REPLY_KINDS
        and "request_id" not in meta
        and "request_id" in anchor_meta
    ):
        meta["request_id"] = anchor_meta["request_id"]
    if (
        kind not in _THREAD_OPENING_REPLY_KINDS
        and "request_id" not in meta
        and "broadcast_id" not in meta
        and "broadcast_id" in anchor_meta
    ):
        meta["broadcast_id"] = anchor_meta["broadcast_id"]
    return meta


def operation_digest_for(
    meta: dict,
    *,
    operation: str,
    body: str,
    kind: str,
    recipient: str,
) -> str:
    """Canonical payload digest for one bus operation, from its FINAL meta."""
    from agenttalk.wrapper.obligations import operation_payload_digest

    return operation_payload_digest(
        operation=operation,
        body=body,
        kind=kind,
        recipient=recipient,
        in_reply_to=meta.get("in_reply_to"),
        request_id=meta.get("request_id"),
        broadcast_id=meta.get("broadcast_id"),
        origin_request_id=meta.get("origin_request_id"),
        origin_inbound_id=meta.get("origin_inbound_id"),
        origin_obligation_key_digest=meta.get("origin_obligation_key_digest"),
        expected_roster_revision=meta.get("expected_roster_revision"),
    )


def reply_draft_path(store: "Store", agent: str, inbound_id: str) -> Path:
    """The wrapper-declared draft location for one inbound message."""
    return store.state_dir / "reply-drafts" / agent / f"{inbound_id}.md"


def reply_draft_dir(store: "Store", agent: str) -> Path:
    """The directory holding every draft (live + sidecars) for one agent."""
    return store.state_dir / "reply-drafts" / agent


def _plain_draft_directory(store: "Store", agent: str) -> bool:
    directory = reply_draft_dir(store, agent)
    try:
        for parent in (store.state_dir, directory.parent, directory):
            info = parent.lstat()
            if not stat.S_ISDIR(info.st_mode) or getattr(info, "st_file_attributes", 0) & 1024:
                return False
        return True
    except OSError:
        return False


def stray_reply_drafts(
    store: "Store", agent: str, *, exclude_id: str | None = None,
) -> list[Path]:
    """Live draft files in ``agent``'s own directory that do NOT belong to
    ``exclude_id`` (#wrapper-reply-channels increment C).

    Each turn writes its own deterministic ``<id>.md`` (see
    ``loop._with_reply_draft``) and a successful delivery unlinks it — so any
    OTHER live ``.md`` file surviving here was orphaned by a PAST turn that
    committed without ever delivering it. "Live" excludes every sidecar this
    module already tracks (``.refused.md``, ``.refused.reason.txt``,
    ``.superseded.md``, ``.interrupted.md``, ``.stray-notified.txt`` below) —
    those are already-accounted-for outcomes, not silent loss. Matched by
    ``len(path.suffixes) == 1`` (only the trailing ``.md``): every sidecar
    above has a second suffix (``.refused``, ``.superseded``, ...) that a
    bare ``<id>.md`` never does, since message ids never themselves contain
    a literal dot.

    One further exception: a live ``<id>.md`` that has a
    :func:`superseded_sidecar_path` sibling is the DELIBERATE task-kind race
    trace from increment A — the draft was left in place on purpose (its
    reply already landed via the other channel; deleting it would erase the
    evidence of the race). It is already accounted for, so it is not an
    orphan either (#258: without this, the next turn's scan false-alarmed
    on it as a stray).
    """
    directory = reply_draft_dir(store, agent)
    try:
        if not _plain_draft_directory(store, agent):
            return []
        candidates = sorted(directory.glob("*.md"))
    except OSError:
        return []
    return [
        path for path in candidates
        if len(path.suffixes) == 1 and path.stem != exclude_id
        and not _superseded_covers_draft(path)
    ]


def stray_draft_notified_path(draft_path: Path) -> Path:
    """The dedup sidecar recording that a stray draft was already reported to
    the lead once (#wrapper-reply-channels increment C) - an ongoing stray
    still counts toward the health-warnings list on every subsequent tick,
    but the ACTIVE bus notice fires only once per file, not once per turn."""
    return draft_path.with_suffix(".stray-notified.txt")


def landed_reply_exists(store: "Store", *, agent: str, record: dict) -> bool:
    """True when a validated reply from `agent` to this record already landed.

    The dedupe guard for the two freeform channels: a capable child that ran
    `agenttalk reply` itself publishes strictly before the wrapper's
    end-of-turn check, so a match here means the wrapper must NOT publish the
    draft too. Matches by exact ``in_reply_to`` OR by the thread request_id —
    a reply can explicitly target a later nudge carrying the same request_id,
    which must also count. Both
    matches are bounded to messages AFTER this inbound (``since_id``), so an
    answer to an EARLIER question on the same thread never suppresses this
    one's draft. Only an answer counts: a typed response, unless it only says
    accepted, or a message sent as a reply. For a task only a task-response that
    ends it counts. Questions, notes and progress sent during the turn leave the
    draft to be published (#1280). For a task or question, an answer that names
    an older message answers that one, also under the same request number.
    """
    requester = record.get("from")
    inbound_id = record.get("id")
    if not isinstance(requester, str) or not isinstance(inbound_id, str):
        return False
    record_meta = record.get("meta") if isinstance(record.get("meta"), dict) else {}
    thread_rid = record_meta.get("request_id")
    try:
        inbox = store.messages_for(requester, since_id=inbound_id)
    except Exception:
        # Reporting "already landed" on an error would LOSE the reply; the
        # open failure risks at worst a duplicate the requester can correlate
        # by in_reply_to. Prefer not losing work.
        return False
    for msg in inbox:
        meta = msg.meta or {}
        if record.get("kind") == "task":
            answer = msg.kind == "task-response" and gate_mod.task_response_is_terminal(meta)
        elif msg.kind in gate_mod.TERMINAL_RESPONSE_STATUSES:  # accepted: the move stays with the agent
            answer = (msg.kind, meta.get("status")) != ("task-response", "accepted")
        else:  # `send` sets no in_reply_to; rather a second copy than a lost report
            answer = msg.kind == "message" and "in_reply_to" in meta
        if msg.sender != agent or not answer:
            continue
        if meta.get("in_reply_to") == inbound_id:
            return True
        older = record.get("kind") in ("task", "question") and str(meta.get("in_reply_to") or inbound_id) < inbound_id
        if thread_rid and meta.get("request_id") == thread_rid and not older:
            return True
    return False


def thread_opener_kind(store: "Store", *, agent: str, request_id: str) -> str | None:
    """The kind of the message that OPENED this request_id's thread.

    Used to withhold the draft channel from a kind=message that arrives on a
    review-request/proposal thread (e.g. the author's answer to a needs-info
    review-result): the next response there must be a TYPED kind the draft
    cannot carry, and a kind=message publish would commit the turn while the
    typed response stays owed. Returns None when unknown (fail open: an
    unknown thread is treated as an ordinary message thread).
    """
    try:
        for msg in store.valid_messages():
            if (msg.meta or {}).get("request_id") == request_id:
                return msg.kind
    except Exception:
        return None
    return None


def preserve_refused_draft(draft_path: Path) -> Path | None:
    """Rename a refused draft to an observable ``.refused.md`` sibling.

    A refused draft on a turn that still commits would otherwise vanish —
    behaviorally the same silent loss #201 exists to fix. The preserved file
    keeps the child's bytes recoverable by an operator and, because the live
    draft path is now clear, can never be published by a later attempt.
    """
    target = draft_path.with_suffix(".refused.md")
    try:
        target.unlink(missing_ok=True)
        draft_path.rename(target)
    except OSError:
        return None
    return target


def refused_reason_path(draft_path: Path) -> Path:
    """The observable sidecar path for a refused draft's reason (#162).

    Derived from the LIVE draft path (before any rename), same convention as
    :func:`preserve_refused_draft` - both are simple ``with_suffix`` siblings of
    the original ``<id>.md``, so writing this sidecar never collides with the
    live draft and needs no ordering relative to the rename.
    """
    return draft_path.with_suffix(".refused.reason.txt")


def write_refused_reason(draft_path: Path, reason: str) -> Path | None:
    """Best-effort write of the refusal reason beside the draft (#162).

    Called BEFORE the draft is renamed to ``.refused.md`` - the reason sidecar
    and the preserved draft are independent siblings of the same original
    stem, so this can run in either order relative to
    :func:`preserve_refused_draft`. Never raises: a failure to record the
    reason must not turn a refusal into a crash - the ``.refused.md`` file
    (with no explanation) is still strictly better than nothing, matching
    this module's existing never-raise convention throughout.
    """
    target = refused_reason_path(draft_path)
    try:
        target.write_text(reason, encoding="utf-8")
    except OSError:
        return None
    return target


def superseded_sidecar_path(draft_path: Path) -> Path:
    """The observable sidecar recording that a draft was superseded (#wrapper-
    reply-channels increment A) by a reply that landed via the OTHER channel
    (typically a CLI `agenttalk reply`) before the wrapper's end-of-turn
    draft-delivery check ran for the same thread.

    Task-kind drafts only: publishing over an already-landed reply would
    double-post a task-response on the same thread, so the wrapper does not
    publish here — but silently deleting the draft (the existing behavior for
    question/message/wake, unchanged) would erase the only visible trace that
    two channels raced on the same task. This sidecar makes that race
    observable without double-posting. The draft itself is left at its LIVE
    path untouched (unlike a refusal, which renames it away) — an operator
    inspecting the thread sees both the landed CLI reply and the
    superseded draft side by side.
    """
    return draft_path.with_suffix(".superseded.md")


def _read_bounded_regular(path: Path, limit: int) -> bytes | None:
    """Read bounded bytes only when the opened file is the same plain file checked."""
    try:
        before = path.lstat()
        if (not stat.S_ISREG(before.st_mode) or before.st_size > limit
                or getattr(before, "st_file_attributes", 0) & 1024 or before.st_nlink != 1):
            return None
        flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
        fd = os.open(path, flags)
        try:
            opened, after = os.fstat(fd), path.lstat()
            if (not stat.S_ISREG(opened.st_mode) or not stat.S_ISREG(after.st_mode)
                    or getattr(after, "st_file_attributes", 0) & 1024
                    or opened.st_nlink != 1 or after.st_nlink != 1
                    or any(getattr(before, k) != getattr(current, k) for current in (opened, after)
                           for k in ("st_dev", "st_ino", "st_mode"))):
                return None
            with os.fdopen(fd, "rb", closefd=False) as stream:
                raw = stream.read(limit + 1)
            return raw if len(raw) <= limit else None
        finally:
            os.close(fd)
    except (OSError, ValueError):
        return None


def _draft_hash(draft_path: Path) -> str | None:
    raw = _read_bounded_regular(draft_path, MAX_DRAFT_BYTES)
    return hashlib.sha256(raw).hexdigest() if raw is not None else None


def _superseded_covers_draft(draft_path: Path) -> bool:
    sidecar = superseded_sidecar_path(draft_path)
    try:
        sidecar.lstat()
    except FileNotFoundError:
        return False
    except OSError:
        return True
    raw = _read_bounded_regular(sidecar, MAX_DRAFT_BYTES)
    if raw is None:
        return True
    try:
        text = raw.decode("utf-8")
    except UnicodeError:
        return True
    match = re.search(r"(?m)^draft-sha256: ([0-9a-f]{64})$", text)
    if match is None:
        return True  # legacy or damaged markers remain conservative
    digest = _draft_hash(draft_path)
    return digest is None or digest == match.group(1)


def write_superseded_note(draft_path: Path, *, at: str, digest: str | None = None) -> Path | None:
    """Best-effort write of the supersession note beside the LIVE draft.

    Never raises: exactly like :func:`write_refused_reason`, a failure to
    record the note must not turn a race into a crash.
    """
    target = superseded_sidecar_path(draft_path)
    note = (
        f"superseded at {at}: a reply for this thread already landed via the "
        "other channel (typically a CLI `agenttalk reply`) before the "
        "wrapper's end-of-turn draft-delivery check ran. This draft was left "
        "unpublished, in place, to avoid double-posting."
    )
    digest = digest if isinstance(digest, str) and re.fullmatch(r"[0-9a-f]{64}", digest) else _draft_hash(draft_path)
    if digest is not None:
        note += f"\ndraft-sha256: {digest}\n"
    try:
        from agenttalk.store import _atomic_write_text
        if target.is_symlink():
            return None
        _atomic_write_text(target, note)
    except OSError:
        return None
    return target


def preserve_interrupted_draft(draft_path: Path) -> Path | None:
    """Rename an interrupted attempt's leftover draft to ``.interrupted.md``.

    #202 D5: a draft cut short by a watchdog kill / crash is the child's
    recoverable progress, not stale garbage — the next attempt's rejoin context
    names this path so the child can resume instead of redoing. Single suffix;
    the target is unlinked first (Windows rename-over-existing throws —
    mirrors preserve_refused_draft). The LIVE draft path is left clear, and
    delivery reads only the exact declared live path, so the preserved copy
    can never publish.
    """
    target = draft_path.with_suffix(".interrupted.md")
    if os.path.lexists(target) and keep_earlier_draft(target) is None:
        return None
    try:
        draft_path.rename(target)
    except OSError:
        return None
    return target


def keep_earlier_draft(draft_path: Path) -> Path | None:
    """#1302: rename to the first free ``.earlier.md`` name; no wrapper step sends or removes that file."""
    target, n = draft_path.with_suffix(".earlier.md"), 1
    while os.path.lexists(target):
        n += 1
        target = draft_path.with_suffix(f".earlier-{n}.md")
    try:
        draft_path.rename(target)
    except OSError:
        return None
    return target


def read_reply_draft(draft_path: Path) -> str | None:
    """Read and bound a child-written draft; None means 'no deliverable draft'.

    read_text(encoding='utf-8') deliberately matches the CLI `--file` read
    (universal newlines) so a CRLF draft digests identically on every path.
    """
    try:
        if draft_path.is_symlink():
            return None
        if not draft_path.is_file():
            return None
        if draft_path.stat().st_size > MAX_DRAFT_BYTES:
            return None
        body = draft_path.read_text(encoding="utf-8")
    except (OSError, UnicodeError, ValueError):
        return None
    if not body.strip():
        return None
    return body


def _classify_unreadable_draft(draft_path: Path) -> str:
    """Diagnostic-only re-derivation of which :func:`read_reply_draft` check
    failed (#162) - never the source of truth for behavior, only for the
    refusal-reason sidecar text. Order matches ``read_reply_draft`` exactly."""
    try:
        if draft_path.is_symlink():
            return "draft path is a symlink, not a plain file"
        if not draft_path.is_file():
            return "draft path is not a regular file"
        size = draft_path.stat().st_size
        if size > MAX_DRAFT_BYTES:
            return f"draft is {size} bytes, over the {MAX_DRAFT_BYTES}-byte bound"
        body = draft_path.read_text(encoding="utf-8")
    except (OSError, UnicodeError, ValueError) as e:
        return f"draft unreadable: {type(e).__name__}: {e}"
    if not body.strip():
        return "draft is empty (whitespace-only)"
    return "draft was readable - refusal reason undetermined"  # pragma: no cover - defensive


def deliver_draft_reply(
    store: "Store",
    *,
    agent: str,
    record: dict,
    draft_path: Path,
    operation_nonce: str | None = None,
) -> "Message | None":
    """Validate a child-written draft and publish it as the agent's reply.

    Returns the published Message, or None when there is nothing deliverable
    (missing/oversize/empty draft, malformed record). Never raises on a
    refusal path: the caller's turn disposition must not change because
    freeform replies are not obligatory.

    #154: a caller that supplies ``operation_nonce`` owns this publication's
    identity AND its retry. Store lock contention then propagates as
    ``LockContention`` with the draft left live and unrefused, so the caller
    can retry with the SAME nonce: ``send_operation`` dedupes on it, which also
    covers a publication that landed before its lock release timed out.
    Without a nonce, a fresh one is minted and contention is refused like any
    other publish failure (unchanged).
    """
    inbound_id = record.get("id")
    requester = record.get("from")
    if not isinstance(inbound_id, str) or not isinstance(requester, str):
        return None
    if requester == agent:
        return None
    body = read_reply_draft(draft_path)
    if body is None:
        # #162: a malformed record (checked above) is not a draft refusal - no
        # draft was ever declared to have failed. An unreadable/invalid DRAFT
        # (the only way execution reaches here with draft_path meaningful) is,
        # so it earns a reason - re-derive WHICH read_reply_draft check failed
        # for the sidecar text; read_reply_draft's own contract (a bare body-or-
        # None) is untouched, this is diagnostic-only and never changes behavior.
        if draft_path.exists() or draft_path.is_symlink():
            # #162 review nit: a dangling symlink returns False from exists()
            # (it follows the link) but True from is_symlink() - without the
            # second check, a dangling-symlink draft would leave no sidecar.
            write_refused_reason(draft_path, _classify_unreadable_draft(draft_path))
        return None
    kind = draft_reply_kind_for(record.get("kind"))
    record_meta = record.get("meta") if isinstance(record.get("meta"), dict) else {}
    meta: dict = {}
    echo_reply_correlation(
        meta, anchor_id=inbound_id, anchor_meta=record_meta, kind=kind,
    )
    if kind == "task-response":
        # #wrapper-reply-channels increment A2 (reviewer-3 cold-review
        # finding on A): the draft channel carries no typed --meta at all,
        # so a draft-published task-response could never set status -
        # threads.py's own classifier (opener_kind == "task") then returns
        # None for a status-less reply (neither "ball" nor "terminal"), so
        # the thread stayed open-outbound for the sender and owed-inbound
        # for the responder FOREVER, and doctor.py's staleness check raised
        # a false "neither accepted, declined, nor done" ERROR 30 minutes
        # later - on a task the responder HAD already answered, through the
        # very channel A exists to make reliable. A seat that answers a
        # task by writing its draft is declaring the task done - that is
        # the channel's own semantics (it carries no way to say "in
        # progress, more to come" - see DRAFT_REPLY_KIND's own docstring).
        # A seat that needs to keep the task open (an --meta status=accepted
        # acknowledgment, still on the hook) must use the CLI path instead;
        # the draft channel does not support that shape.
        meta["status"] = "done"
    nonce = operation_nonce if operation_nonce is not None else secrets.token_hex(16)
    digest = operation_digest_for(
        meta, operation="terminal", body=body, kind=kind, recipient=requester,
    )
    meta["operation_nonce"] = nonce
    meta["operation_digest"] = digest
    try:
        # Parity with cmd_reply's validator step (no-ops for kind=message
        # today; inside the refusal boundary so a future typed-kind extension
        # inherits both the validators AND the never-raise contract).
        gate_mod.validate_response_status(kind, meta)
        gate_mod.validate_review_result_evidence(kind, meta)
        msg, _published = store.send_operation(
            sender=agent,
            recipient=requester,
            body=body,
            kind=kind,
            # Empty subject on purpose: byte-parity with a CLI-path reply
            # (cmd_reply defaults --subject to "").
            subject="",
            meta=meta,
            operation_nonce=nonce,
            operation_digest=digest,
        )
    except Exception as e:  # noqa: BLE001 - refusal contract: the caller preserves
        if operation_nonce is not None and isinstance(e, LockContention):
            raise  # #154: the nonce's owner retries; see the docstring
        # ValueError (nonce/validator) AND operational failures (publication
        # lock timeout, I/O): returning None routes ALL of them into the
        # caller's observable refused-draft preservation instead of a silent
        # drop. In-process durable retry of publish failures is PR-2 scope
        # (the captured-operation machinery). #162: the reason is no longer
        # discarded here - write it beside the draft BEFORE returning, so the
        # caller's rename-to-.refused.md never races an unwritten sidecar.
        write_refused_reason(draft_path, f"{type(e).__name__}: {e}")
        return None
    try:
        draft_path.unlink(missing_ok=True)
    except OSError:
        pass
    return msg
