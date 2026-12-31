"""#1076: a leftover reply draft is offered back to the seat only on proof that a turn which ended well wrote exactly
its bytes. Only such a turn writes proof; a refused, crashed or raising turn, a turn that overlapped another turn of
the same seat, and any failure here leave none, so the draft can only go to the lead (the stray-draft notice)."""

from __future__ import annotations

import contextlib
import json
import os
import re
import secrets
import threading
import time
from pathlib import Path

from agenttalk import reply_transport
from agenttalk.store import _ID_RE, _atomic_write_text, _owner_identity_gone, _process_start_token, validate_agent_name

from . import usage_park

UNREADABLE = "unreadable"
_NOTICE_BATCH_SECONDS = 2.0  # quick notices go out together; after a slow one the rest wait for the next look
_SHA256_RE = re.compile(r"\A[0-9a-f]{64}\Z")
_turn_lock = threading.RLock()
_turns = {}
_notice_cursors = {}


def _path(store, agent: str) -> Path:
    return store.state_dir / "draft-proofs" / f"{validate_agent_name(agent)}.json"


def _proof_lock(store, agent: str):
    return store._exclusive_lock(store.state_dir / f"{agent}.draft-proofs.lock", what="draft proofs")


def _absent(path: Path) -> bool:
    """True only when ``path`` is confirmed not there. ``os.path.lexists`` and ``Path.exists`` also answer False when
    the lookup itself fails; "could not look" is not absent here, so each caller takes its careful path."""
    try:
        os.lstat(path)
    except FileNotFoundError:
        return True
    except OSError:
        return False
    return False


def read(store, agent: str) -> dict | None:
    """Strict: {draft name: sha256} proven by good turns; {} when there is no file; None when it cannot be trusted."""
    path = _path(store, agent)
    if _absent(path):
        return {}
    raw = reply_transport._read_bounded_regular(path, reply_transport.MAX_DRAFT_BYTES)
    try:
        data = json.loads(raw.decode("utf-8")) if raw is not None else None
    except (UnicodeError, ValueError, RecursionError):
        return None
    proofs = data.get("proofs") if isinstance(data, dict) else None
    if not isinstance(proofs, dict) or data.get("schema_version") != 1 or data.get("agent") != agent:
        return None
    for name, digest in proofs.items():
        if not (name.endswith(".md") and _ID_RE.fullmatch(name[:-3]) and isinstance(digest, str)):
            return None
        if not _SHA256_RE.fullmatch(digest):
            return None
    return proofs


def record(store, agent: str, changed: dict) -> bool | None:
    """Prove changed drafts, preserving a readable damaged proof before starting a new one."""
    path = _path(store, agent)
    with _proof_lock(store, agent):
        proofs = read(store, agent)
        if proofs is None:
            # Only quarantine a file that was actually read as a regular file. Failed
            # metadata or read access is not evidence of corruption.
            raw = reply_transport._read_bounded_regular(path, reply_transport.MAX_DRAFT_BYTES)
            if raw is None:
                return None
            proofs = read(store, agent)
            if proofs is None:
                moved = path.with_name(f"{agent}.corrupt-{secrets.token_hex(16)}.pending.bad")
                try:
                    path.rename(moved)
                except OSError:
                    return None
                proofs = {}
        proofs.update(changed)
        directory = reply_transport.reply_draft_dir(store, agent)
        live = [n for n in proofs
                if any(os.path.lexists(directory / (n[:-3] + s)) for s in (".md", ".interrupted.md", ".earlier.md"))]
        kept = {n: proofs[n] for n in live}
        path.parent.mkdir(parents=True, exist_ok=True)
        _atomic_write_text(path, json.dumps({"schema_version": 1, "agent": agent, "proofs": kept}, sort_keys=True))
    notify_pending(store, agent)
    return any(name in kept for name in changed)


def notify_pending(store, agent: str) -> None:
    """Retry notices after releasing the proof lock; the preserved file is the durable outbox."""
    folder = _path(store, agent).parent
    try:
        if _absent(folder) or not _listed(folder, ".bad"):
            return
        pattern = re.compile(rf"\A{re.escape(agent)}\.corrupt-([0-9a-f]{{32}})\.(pending|[0-9a-f]+)\.bad\Z")
        recipient = store.operator_facing() or store.sole_lead()
        with _proof_lock(store, agent):
            for moved in _listed(folder, ".bad"):
                match = pattern.fullmatch(moved.name)
                if not match or match.group(2) != "pending" or not recipient or recipient == agent:
                    continue
                target = moved.with_name(f"{agent}.corrupt-{match.group(1)}.{recipient.encode('utf-8').hex()}.bad")
                if _absent(target):
                    moved.rename(target)
            pending = _listed(folder, ".bad")
        key = (folder, agent)
        previous = _notice_cursors.get(key)
        if previous in pending:
            offset = pending.index(previous) + 1
            pending = pending[offset:] + pending[:offset]
        started = time.monotonic()
        for moved in pending:
            match = pattern.fullmatch(moved.name)
            if not match or match.group(2) == "pending":
                continue
            nonce = match.group(1)
            _notice_cursors[key] = moved
            recipient = validate_agent_name(bytes.fromhex(match.group(2)).decode("utf-8"))
            intent = store.read_operation_intent(agent, nonce)
            if intent and intent.get("state") == "published":
                continue
            body = f"A damaged draft proof was moved to {moved}. Later safe turns can create a new proof file."
            meta = {"request_id": "proof-" + nonce, "damaged_proof_path": str(moved)}
            identity = store._operation_intent_identity(operation="terminal", kind="question", recipient=recipient,
                                                        meta=meta)
            digest = store._operation_digest_for_intent(identity, body)
            with contextlib.suppress(Exception):  # leave a failed notice for a later retry
                store.send_operation(sender=agent, recipient=recipient, kind="question", subject="damaged draft proof",
                                     body=body, meta=meta, operation_nonce=nonce, operation_digest=digest,
                                     _single_wait=True)  # a notice (#171): a long wait here would age the heartbeat
            if time.monotonic() - started > _NOTICE_BATCH_SECONDS:
                return  # nothing renews the heartbeat between notices, so slow waits must not add up (#171)
    except Exception:  # noqa: BLE001 - a failed notice must not stop the wrapper
        return  # Leave the preserved file for a later retry.


def offerable(store, agent: str, draft: Path, digest: str) -> bool:
    """The one offer rule: a strict read finds the proof for this draft's name equal to these exact bytes."""
    proofs = read(store, agent)
    return proofs is not None and proofs.get(draft.name) == digest


def _listed(folder: Path, suffix: str) -> list[Path]:
    """The entries of ``folder`` whose names end with ``suffix``. Never ``Path.glob``: on Python 3.14 it swallows a
    failed scan and yields nothing, and "could not look" must never read as "nobody there". This raises instead."""
    return [folder / name for name in os.listdir(folder) if name.endswith(suffix)]


def snapshot(store, agent: str) -> dict | None:
    """The sha256 of each live draft ("unreadable" when it cannot be read); None when the folder cannot be listed."""
    directory = reply_transport.reply_draft_dir(store, agent)
    try:
        if _absent(directory):
            return {}
        if not reply_transport._plain_draft_directory(store, agent):
            return None
        drafts = [p for p in _listed(directory, ".md") if len(p.suffixes) == 1]
    except OSError:
        return None
    return {p.name: reply_transport._draft_hash(p) or UNREADABLE for p in drafts}


def ended_well(outcome) -> bool:
    """Only outcomes known not to be refusals can prove draft bytes."""
    from .loop import (CLASS_AMBIGUOUS, CLASS_CONFIG_BLOCKED, CLASS_GATEWAY_HELD, CLASS_INFRA,
                       CLASS_INFRA_RETRY_EXHAUSTED, CLASS_USAGE_LIMIT)

    allowed_fact = outcome.limit_fact in (None, usage_park.FACT_USAGE_LIMIT, usage_park.FACT_OVERLOADED,
                                          usage_park.FACT_THROTTLED)
    known_failure = outcome.failure_class in (CLASS_INFRA, CLASS_INFRA_RETRY_EXHAUSTED, CLASS_USAGE_LIMIT,
                                               CLASS_GATEWAY_HELD, CLASS_CONFIG_BLOCKED)
    watchdog = (outcome.interrupted and outcome.interruption_kind == "turn_watchdog"
                and outcome.failure_class in (None, CLASS_AMBIGUOUS))
    return allowed_fact and (outcome.ok or watchdog or known_failure)


def _marker_owner(path: Path) -> dict:
    raw = reply_transport._read_bounded_regular(path, reply_transport.MAX_DRAFT_BYTES)
    return json.loads((raw or b"").decode("utf-8"))  # rejected bytes are invalid JSON, hence uncertain


def _other_turns(mine: Path) -> list[Path] | None:
    """Markers of the other turns of this seat that may be running (two loops for one seat); None on any doubt."""
    try:
        others = [p for p in _listed(mine.parent, ".json") if p != mine]
        owners = [_marker_owner(p) for p in others]
        live = zip(others, owners, strict=True)
        return [p for p, o in live if not _owner_identity_gone(o.get("pid"), o.get("start"))]
    except Exception:  # noqa: BLE001 - doubt means "maybe": prove nothing
        return None


def _sweep(turns: Path) -> None:
    """Remove what provably belongs to no running turn: markers of owners confidently gone (a killed turn cannot
    clean up) and flags without a marker (a late touch). A flag is only ever made for a marker seen live, and a
    marker's name is never reused, so neither removal can take a live turn's evidence."""
    for marker in _listed(turns, ".json"):
        with contextlib.suppress(Exception):  # doubt keeps the marker
            owner = _marker_owner(marker)
            if _owner_identity_gone(owner.get("pid"), owner.get("start")):
                marker.unlink()
    for flag in _listed(turns, ".overlapped"):
        if _absent(flag.with_suffix(".json")):
            flag.unlink(missing_ok=True)


@contextlib.contextmanager
def registration(store, agent: str):
    """Register overlap evidence and clean up, even after partial failure.

    Yield (marker path, token, registered). Marker or overlap-flag failures are reported
    by the third value, rather than raised.
    """
    mine = _path(store, agent).with_suffix(".turns") / f"{secrets.token_hex(8)}.json"
    overlapped = mine.with_suffix(".overlapped")
    key = (os.path.normcase(str(store.root.resolve())), agent)
    token = {"safe": True, "unmarked": False}
    with _turn_lock:
        active = _turns.setdefault(key, [])
        if any(t["unmarked"] for t in active):
            token["safe"] = False
        active.append(token)
    try:
        registered = False
        try:
            mine.parent.mkdir(parents=True, exist_ok=True)
            with contextlib.suppress(OSError):
                _sweep(mine.parent)
            _atomic_write_text(mine, json.dumps({"pid": os.getpid(), "start": _process_start_token(os.getpid())}))
            for other in _listed(mine.parent, ".json"):
                if other != mine:
                    other.with_suffix(".overlapped").touch()
            registered = True
        except Exception:  # noqa: BLE001 - all local overlaps are unsafe when registration fails
            with _turn_lock:
                token["unmarked"] = True
                for turn in _turns[key]:
                    turn["safe"] = False
        yield mine, token, registered
    finally:
        with _turn_lock:
            active = _turns[key]
            active[:] = [turn for turn in active if turn is not token]
            if not _turns[key]:
                del _turns[key]
        for path in (mine, overlapped):
            with contextlib.suppress(OSError):
                path.unlink()


def proving(store, agent: str, drive, on_marker_failure=None, on_proof_success=None):
    """Prove drafts changed by successful turns only when no other turn overlaps.

    A turn that cannot register still runs but proves nothing; overlapping turns also prove nothing.
    """
    from .loop import _as_outcome

    def proven_drive(*args, **kwargs):
        with registration(store, agent) as (mine, token, registered):
            if not registered:
                if on_marker_failure is not None:
                    with contextlib.suppress(Exception):
                        on_marker_failure()
                return drive(*args, **kwargs)
            overlapped = mine.with_suffix(".overlapped")
            try:
                others = _other_turns(mine)
                before = snapshot(store, agent) if others == [] else None
            except Exception:  # noqa: BLE001 - registered, so it may drive; it proves nothing
                before = None
            ret = drive(*args, **kwargs)
            if before is not None and ended_well(_as_outcome(ret)):
                after = snapshot(store, agent)
                # Looked for after the final snapshot: a turn not seen here wrote its marker, and so began its
                # drive, after that snapshot, so none of its bytes are among those proven.
                alone = _other_turns(mine) == [] and _absent(overlapped)
                changed = {
                    n: h for n, h in (after or {}).items() if h != UNREADABLE and before.get(n) not in (h, UNREADABLE)
                }
                if changed and alone:
                    with _turn_lock:
                        if token["safe"]:
                            try:
                                result = record(store, agent, changed)
                            except Exception:  # noqa: BLE001 - no proof: those drafts go to the lead
                                result = None
                            with contextlib.suppress(Exception):  # advisory callbacks cannot stop the turn
                                if result is None and on_marker_failure is not None:
                                    on_marker_failure()
                                elif result and on_proof_success is not None:
                                    on_proof_success()
            return ret

    return proven_drive
