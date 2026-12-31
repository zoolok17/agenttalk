"""Safely identify an older task draft that still needs its seat's answer."""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
import threading
from pathlib import Path

from agenttalk import reply_transport, threads, work_tags
from agenttalk.wrapper import draft_proof
from agenttalk.store import _ID_RE, _atomic_write_text, _now_iso, _owner_identity_gone, _process_start_token


_STATES = frozenset({"discovered", "offered", "shown", "ignored", "notified", "resolved"})
_owners_lock = threading.Lock()
_owners: dict[str, bool] = {}


def register_owner(owner_id: str) -> None:
    with _owners_lock:
        _owners[owner_id] = True


def unregister_owner(owner_id: str) -> None:
    with _owners_lock:
        _owners[owner_id] = False
        while len(_owners) > 1024:
            _owners.pop(next(iter(_owners)))


def _owner_finished(owner: dict) -> bool:
    owner_id = owner.get("id")
    if owner.get("pid") == os.getpid() and isinstance(owner_id, str):
        with _owners_lock:
            if _owners.get(owner_id) is False:
                return True
    return _owner_identity_gone(owner.get("pid"), owner.get("start"))


def _valid_state(data, task_id: str) -> bool:
    if (
        not isinstance(data, dict)
        or type(data.get("version")) is not int
        or data["version"] != 1
        or data.get("task_id") != task_id
        or _ID_RE.fullmatch(task_id) is None
    ):
        return False
    contents = data.get("contents")
    if not isinstance(contents, dict):
        return False
    for digest, row in contents.items():
        if not isinstance(digest, str) or len(digest) != 64 or any(c not in "0123456789abcdef" for c in digest):
            return False
        if not isinstance(row, dict) or row.get("sha256") != digest or row.get("state") not in _STATES:
            return False
        if not isinstance(row.get("corrected"), bool):
            return False
        stamp = row.get("first_seen")
        if isinstance(stamp, bool) or not isinstance(stamp, (int, float)) or not math.isfinite(stamp):
            return False
        attempt = row.get("attempt")
        if attempt is not None and (not isinstance(attempt, str) or re.fullmatch(r"[0-9a-f]{12}", attempt) is None):
            return False
        if row["state"] in {"offered", "shown", "ignored"} and attempt is None:
            return False
        if row["state"] == "notified" and (
            not isinstance(row.get("notice_id"), str)
            or _ID_RE.fullmatch(row["notice_id"]) is None
            or row.get("notice_reason") not in {"ignored", "unresolved"}
        ):
            return False
        if row["state"] in {"offered", "shown"}:
            owner = row.get("owner")
            if not isinstance(owner, dict) or type(owner.get("pid")) is not int or owner["pid"] <= 0:
                return False
            if owner.get("start") is not None and not isinstance(owner["start"], str):
                return False
            if owner.get("id") is not None and (
                not isinstance(owner["id"], str) or re.fullmatch(r"[0-9a-f]{32}", owner["id"]) is None
            ):
                return False
    return True


def discover(store, agent: str, draft: Path, *, now: float) -> dict | None:
    """Persist the first discovery of these bytes; invalid state remains unknown."""
    if isinstance(now, bool) or not isinstance(now, (int, float)) or not math.isfinite(now):
        return None
    directory = reply_transport.reply_draft_dir(store, agent)
    try:
        if not reply_transport._plain_draft_directory(store, agent) or draft.parent.resolve() != directory.resolve():
            return None
        with store._exclusive_lock(store.state_dir / f"{agent}.unsent-drafts.lock", what="unsent draft state"):
            digest = reply_transport._draft_hash(draft)
            if digest is None:
                return None
            path = draft.with_suffix(".unsent.json")
            try:
                stat = path.lstat()
            except FileNotFoundError:
                data = {"version": 1, "task_id": draft.stem, "contents": {}}
            else:
                if stat.st_size > 1024 * 1024:
                    return None
                raw = reply_transport._read_bounded_regular(path, 1024 * 1024)
                if raw is None:
                    return None
                data = json.loads(raw.decode("utf-8"))
                if not _valid_state(data, draft.stem):
                    return None
            row = data["contents"].get(digest)
            changed = False
            if row is None:
                row = {
                    "sha256": digest,
                    "first_seen": float(now),
                    "corrected": False,
                    "state": "discovered",
                    "attempt": None,
                }
                data["contents"][digest] = row
                changed = True
            elif (row["first_seen"] < 0 or row["first_seen"] > now) and not row["corrected"]:
                row["first_seen"] = float(now)
                row["corrected"] = True
                changed = True
            if changed:
                _atomic_write_text(path, json.dumps(data, sort_keys=True))
            return dict(row)
    except (OSError, UnicodeError, ValueError, TypeError, AttributeError, TimeoutError, OverflowError, RecursionError):
        return None


def _mark_notice(draft: Path, digest: str) -> None:
    marker = reply_transport.stray_draft_notified_path(draft)
    value = f"sha256:{digest}\n"
    if reply_transport._read_bounded_regular(marker, 256) != value.encode():
        _atomic_write_text(marker, value)


def _fallback_notice(store, agent: str, draft: Path, digest: str, reason: str, *, sent: bool = False) -> bool:
    """Use the legacy marker when the message snapshot cannot prove deduplication."""
    marker = reply_transport.stray_draft_notified_path(draft)
    if marker.exists():
        raw = reply_transport._read_bounded_regular(marker, 256)
        recorded = re.fullmatch(rb"sha256:([0-9a-f]{64})\n?", raw or b"")
        if recorded is None or digest == "unknown" or recorded.group(1).decode() == digest:
            return True
    try:
        data = _load_state(draft)
    except (OSError, UnicodeError, ValueError, TypeError, AttributeError, OverflowError, RecursionError):
        data = None
    row = data["contents"].get(digest) if data is not None else None
    if row is not None and row["state"] == "notified":
        try:
            _mark_notice(draft, digest)
        except OSError:
            return False  # Keep the confirmed state and retry the marker later.
        return True
    if not sent:
        from .loop import _notify_stray_reply_draft

        if not _notify_stray_reply_draft(store, agent=agent, draft=draft, digest=digest, reason=reason):
            return False
    _mark_notice(draft, digest)
    return True


def notify(store, agent: str, draft: Path, digest: str, reason: str) -> bool:
    """Send one operator notice per draft content, reconciling a landed notice first."""
    if reason not in {"ignored", "unresolved"}:
        return False
    try:
        with store._exclusive_lock(store.state_dir / f"{agent}.unsent-drafts.lock", what="unsent draft state"):
            path = draft.with_suffix(".unsent.json")
            raw = reply_transport._read_bounded_regular(path, 1024 * 1024)
            if raw is None:
                return False
            data = json.loads(raw.decode("utf-8"))
            if not _valid_state(data, draft.stem) or reply_transport._draft_hash(draft) != digest:
                return False
            row = data["contents"].get(digest)
            if row is None:
                return False
            history = []
            if eligible_task(store, agent, draft, history) is None:
                _, problems, _ = history[0] if history else (*store.validated_messages_with_problems(), {})
                return _fallback_notice(store, agent, draft, digest, "unresolved") if problems else False
            recipient = store.operator_facing() or store.sole_lead()
            if not recipient or recipient == agent:
                return False
            messages, problems = store.validated_messages_with_problems()
            messages += history[0][0]
            if any((p["id"], p["reason"]) not in history[0][2].get("found", ()) for p in problems):
                return _fallback_notice(store, agent, draft, digest, "unresolved")
            existing = next(
                (
                    m
                    for m in messages
                    if m.sender == agent
                    and m.meta.get("stray_reply_draft") == "true"
                    and m.meta.get("srd_message_id") == draft.stem
                    and m.meta.get("srd_sha256") == digest
                ),
                None,
            )
            if existing is not None and row["state"] == "notified" and row.get("notice_id") == existing.id:
                _mark_notice(draft, digest)
                return True
            if existing is None:
                from .loop import _notify_stray_reply_draft

                if not _notify_stray_reply_draft(store, agent=agent, draft=draft, digest=digest, reason=reason):
                    return False
                messages, problems = store.validated_messages_with_problems()
                problems = [p for p in problems if (p["id"], p["reason"]) not in history[0][2].get("found", ())]
                if problems:
                    return _fallback_notice(store, agent, draft, digest, "unresolved", sent=True)
                existing = next(
                    (
                        m
                        for m in messages
                        if m.sender == agent
                        and m.meta.get("stray_reply_draft") == "true"
                        and m.meta.get("srd_message_id") == draft.stem
                        and m.meta.get("srd_sha256") == digest
                    ),
                    None,
                )
                if existing is None:
                    return False
            row["state"] = "notified"
            row["notice_id"] = existing.id
            row["notice_reason"] = reason
            _atomic_write_text(path, json.dumps(data, sort_keys=True))
            _mark_notice(draft, digest)
            return True
    except (OSError, UnicodeError, ValueError, TypeError, AttributeError, TimeoutError, OverflowError, RecursionError):
        return False


def _load_state(draft: Path):
    path = draft.with_suffix(".unsent.json")
    raw = reply_transport._read_bounded_regular(path, 1024 * 1024)
    if raw is None:
        return None
    data = json.loads(raw.decode("utf-8"))
    return data if _valid_state(data, draft.stem) else None


def notify_unknown(store, agent: str, draft: Path) -> bool:
    """Report an uncertain draft once without creating misleading state evidence."""
    try:
        with store._exclusive_lock(store.state_dir / f"{agent}.unsent-drafts.lock", what="unsent draft state"):
            digest = reply_transport._draft_hash(draft) or "unknown"
            history = store.validated_messages_with_problems(archived=True, task_id=draft.stem)
            if digest != "unknown" and _terminal_answer(store, agent, draft, history):
                reply_transport.write_superseded_note(draft, at=_now_iso(), digest=digest)
                return True
            if _known_closed(store, agent, draft, history):
                return True
            messages, problems = history
            if problems:
                return _fallback_notice(store, agent, draft, digest, "unresolved")
            if any(
                m.sender == agent
                and m.meta.get("stray_reply_draft") == "true"
                and m.meta.get("srd_message_id") == draft.stem
                and m.meta.get("srd_sha256") == digest
                for m in messages
            ):
                _mark_notice(draft, digest)
                return True
            recipient = store.operator_facing() or store.sole_lead()
            if not recipient or recipient == agent:
                return False
            from .loop import _notify_stray_reply_draft

            if not _notify_stray_reply_draft(store, agent=agent, draft=draft, digest=digest, reason="unresolved"):
                return False
            _mark_notice(draft, digest)
            return True
    except (OSError, UnicodeError, ValueError, TypeError, AttributeError, TimeoutError, OverflowError, RecursionError):
        return False


def offer(store, agent: str, draft: Path, digest: str, attempt: str, *, owner_id: str | None = None) -> bool:
    if not isinstance(attempt, str) or re.fullmatch(r"[0-9a-f]{12}", attempt) is None:
        return False
    try:
        with store._exclusive_lock(store.state_dir / f"{agent}.unsent-drafts.lock", what="unsent draft state"):
            data = _load_state(draft)
            if data is None or reply_transport._draft_hash(draft) != digest:
                return False
            row = data["contents"].get(digest)
            if row is None or row["state"] != "discovered" or eligible_task(store, agent, draft) is None:
                return False
            row.update(
                state="offered",
                attempt=attempt,
                owner={"pid": os.getpid(), "start": _process_start_token(os.getpid()), "id": owner_id},
            )
            _atomic_write_text(draft.with_suffix(".unsent.json"), json.dumps(data, sort_keys=True))
            return True
    except (OSError, UnicodeError, ValueError, TypeError, AttributeError, TimeoutError, OverflowError, RecursionError):
        return False


def _terminal_answer(store, agent: str, draft: Path, history=None) -> bool:
    messages, problems = history or store.validated_messages_with_problems(archived=True, task_id=draft.stem)
    if problems:
        return False
    task = next((m for m in messages if m.id == draft.stem and m.kind == "task" and m.recipient == agent), None)
    if task is None:
        return False
    rid = task.meta.get("request_id")
    if not isinstance(rid, str) or not rid:
        return False
    return any(
        m.id > task.id
        and (
            m.meta.get("request_id") == rid
            or (m.meta.get("request_id") is None and m.meta.get("in_reply_to") == task.id)
        )
        and threads._classify_event("task", m, task.sender, agent, agent) == ("terminal", None)
        for m in messages
    )


def _known_closed(store, agent: str, draft: Path, history=None) -> bool:
    """Suppress a notice only when current validated evidence proves closure."""
    messages, problems = history or store.validated_messages_with_problems(archived=True, task_id=draft.stem)
    if problems:
        return False
    task = next((m for m in messages if m.id == draft.stem and m.kind == "task" and m.recipient == agent), None)
    if task is None:
        return False
    rid = task.meta.get("request_id")
    if not isinstance(rid, str) or not rid:
        return False
    group = [m for m in messages if m.meta.get("request_id") == rid]
    if threads._find_superseding_rescind(group, task.sender, task.id) is not None:
        return True
    for replacement in messages:
        if (
            replacement.kind != "task"
            or replacement.sender != task.sender
            or replacement.id <= task.id
            or replacement.meta.get("supersedes") != rid
        ):
            continue
        try:
            original = work_tags.replacement_target(replacement.meta, [m for m in messages if m.id < replacement.id])
        except (TypeError, ValueError):
            continue
        if original.sender == task.sender:
            return True
    raw = reply_transport._read_bounded_regular(store.state_dir / f"{agent}.threadstate.json", 1024 * 1024)
    if raw is None:
        return False
    try:
        state = json.loads(raw.decode("utf-8"))
    except (UnicodeError, ValueError, OverflowError, RecursionError):
        return False
    entry = state.get(rid) if isinstance(state, dict) else None
    return isinstance(entry, dict) and entry.get("closed") is True


def finish(store, agent: str, draft: Path, digest: str, attempt: str, *, delivered: bool, clean: bool) -> str | None:
    """Record an outcome only if the bytes and offered attempt still match."""
    try:
        with store._exclusive_lock(store.state_dir / f"{agent}.unsent-drafts.lock", what="unsent draft state"):
            data = _load_state(draft)
            if data is None:
                return None
            row = data["contents"].get(digest)
            if row is None or row["state"] != "offered" or row["attempt"] != attempt:
                return None
            if reply_transport._draft_hash(draft) != digest:
                row.update(state="discovered", attempt=None)
                row.pop("owner", None)
                _atomic_write_text(draft.with_suffix(".unsent.json"), json.dumps(data, sort_keys=True))
                return None
            history = []
            eligible = eligible_task(store, agent, draft, history) if clean and delivered else None
            if _terminal_answer(store, agent, draft, history[0][:2] if history else None):
                state = "resolved"
            elif clean and delivered:
                row["state"] = "shown"
                _atomic_write_text(draft.with_suffix(".unsent.json"), json.dumps(data, sort_keys=True))
                state = "ignored" if eligible is not None else "discovered"
            else:
                state = "discovered"
            row["state"] = state
            if state == "discovered":
                row["attempt"] = None
                row.pop("owner", None)
            _atomic_write_text(draft.with_suffix(".unsent.json"), json.dumps(data, sort_keys=True))
            if state == "resolved":
                reply_transport.write_superseded_note(draft, at=_now_iso(), digest=digest)
            return state
    except (OSError, UnicodeError, ValueError, TypeError, AttributeError, TimeoutError, OverflowError, RecursionError):
        return None


def reconcile(store, agent: str, draft: Path, digest: str) -> str | None:
    """Release an offered chance only when its owner is proven gone."""
    try:
        with store._exclusive_lock(store.state_dir / f"{agent}.unsent-drafts.lock", what="unsent draft state"):
            data = _load_state(draft)
            if data is None or reply_transport._draft_hash(draft) != digest:
                return None
            row = data["contents"].get(digest)
            if row is None:
                return None
            if row["state"] in {"offered", "shown"} and _owner_finished(row["owner"]):
                row.update(state="discovered", attempt=None)
                row.pop("owner", None)
                _atomic_write_text(draft.with_suffix(".unsent.json"), json.dumps(data, sort_keys=True))
            return row["state"]
    except (OSError, UnicodeError, ValueError, TypeError, AttributeError, TimeoutError, OverflowError, RecursionError):
        return None


class ReminderScan:
    """Track monotonic elapsed time while persisting the original wall time."""

    def __init__(self, store, agent: str):
        self.store = store
        self.agent = agent
        self.elapsed: dict[tuple[str, str], tuple[float, float]] = {}

    def unknown_clock(self, *, current_id: str | None):
        warnings = []
        for draft in reply_transport.stray_reply_drafts(self.store, self.agent, exclude_id=current_id):
            label = (
                "unsent_task_draft" if eligible_task(self.store, self.agent, draft) is not None else "stray_reply_draft"
            )
            warnings.append(f"{label}:{draft.stem}")
            notify_unknown(self.store, self.agent, draft)
        return warnings, []

    def scan(self, *, current_id: str | None, wall: float, monotonic: float):
        warnings = []
        candidates = []
        for draft in reply_transport.stray_reply_drafts(self.store, self.agent, exclude_id=current_id):
            if eligible_task(self.store, self.agent, draft) is None:
                warnings.append(f"stray_reply_draft:{draft.stem}")
                notify_unknown(self.store, self.agent, draft)
                continue
            warnings.append(f"unsent_task_draft:{draft.stem}")
            row = discover(self.store, self.agent, draft, now=wall)
            if row is None:
                notify_unknown(self.store, self.agent, draft)
                continue
            digest = row["sha256"]
            state = reconcile(self.store, self.agent, draft, digest)
            if state is None:
                continue
            key = (draft.stem, digest)
            if key not in self.elapsed:
                self.elapsed[key] = (monotonic, max(0.0, wall - row["first_seen"]))
            origin, before = self.elapsed[key]
            expired = (row["corrected"] and (row["first_seen"] < 0 or row["first_seen"] > wall)) or before + max(
                0.0, monotonic - origin
            ) >= 1800
            if state == "ignored":
                notify(self.store, self.agent, draft, digest, "ignored")
            elif state == "notified":
                notify(self.store, self.agent, draft, digest, row["notice_reason"])
            elif expired and state in {"discovered", "offered", "shown"}:
                notify(self.store, self.agent, draft, digest, "unresolved")
            elif state == "discovered":
                candidates.append((draft, digest))
        return warnings, candidates


def eligible_task(store, agent: str, draft: Path, captured=None):
    """Return the exact currently owed task, or None when evidence is uncertain."""
    try:
        directory = reply_transport.reply_draft_dir(store, agent)
        if (
            not reply_transport._plain_draft_directory(store, agent)
            or draft.parent.resolve() != directory.resolve()
            or not directory.resolve().is_relative_to(store.state_dir.resolve())
        ):
            return None
        raw = reply_transport._read_bounded_regular(draft, reply_transport.MAX_DRAFT_BYTES)
        if raw is None or not raw.decode("utf-8").strip():
            return None
        if not draft_proof.offerable(store, agent, draft, hashlib.sha256(raw).hexdigest()):
            return None  # #1076: only bytes a turn that ended well wrote are offered; all else goes to the lead
        archive = {}
        messages, problems = store.validated_messages_with_problems(archived=True, task_id=draft.stem, archive=archive)
        if captured is not None:
            captured.append((messages, problems, archive))
        if problems:
            return None
        task = next((m for m in messages if m.id == draft.stem), None)
        if task is None or task.kind != "task" or task.recipient != agent:
            return None
        rid = task.meta.get("request_id")
        if not isinstance(rid, str) or not rid:
            return None
        broadcast_id = task.meta.get("broadcast_id")
        if broadcast_id:
            copies = [
                m
                for m in messages
                if m.kind == "task"
                and m.sender == task.sender
                and m.meta.get("broadcast_id") == broadcast_id
                and m.meta.get("request_id") == rid
            ]
            if archive.get("old") or not copies or task.id != min(m.id for m in copies):
                return None
        closure = store.state_dir / f"{agent}.threadstate.json"
        try:
            closure.lstat()
        except FileNotFoundError:
            state = {}
        else:
            raw = reply_transport._read_bounded_regular(closure, 1024 * 1024)
            if raw is None:
                return None
            state = json.loads(raw.decode("utf-8"))
        if not isinstance(state, dict):
            return None
        if rid in state and (not isinstance(state[rid], dict) or state[rid].get("closed") is not False):
            return None
        openers = [
            m
            for m in messages
            if m.kind == "task" and m.sender == task.sender and m.recipient == agent and m.meta.get("request_id") == rid
        ]
        opener_ids = {m.id for m in openers}
        group = [
            m
            for m in messages
            if m.meta.get("request_id") == rid
            or (
                m.kind == "task-response"
                and m.meta.get("request_id") is None
                and m.meta.get("in_reply_to") in opener_ids
            )
        ]
        if threads._find_superseding_rescind(group, task.sender, task.id) is not None:
            return None
        if any(
            m.kind == "task" and m.sender == task.sender and m.id > task.id and m.meta.get("supersedes") == rid
            for m in messages
        ):
            return None
        if not openers:
            return None
        opener = min(openers, key=lambda m: m.id)
        current = opener
        ball, terminal = agent, False
        for message in group:
            if message.id <= opener.id or message.kind == "rescind":
                continue
            was_terminal = terminal
            moved, ball, terminal = threads._replay_step(opener, message, task.sender, agent, ball, terminal)
            if (
                moved
                and was_terminal
                and message.kind == "task"
                and message.sender == task.sender
                and message.recipient == agent
            ):
                current = message
        return task if current.id == task.id and not terminal and ball == agent else None
    except (OSError, UnicodeError, ValueError, TypeError, AttributeError, OverflowError, RecursionError):
        return None
