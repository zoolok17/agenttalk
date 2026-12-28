"""Tell the requester when a committed turn left its request unanswered."""

import sys
from datetime import datetime, timezone

from agenttalk import printed_commands as pc, threads, work_tags
from agenttalk.store import OPENER_KINDS, _ID_RE

SECOND_LOOK_SECONDS = 5


def log_line(text):
    """Write one line to the log. A log that nobody can read must not stop the work (#1227)."""
    try:
        sys.stderr.write(f"{text}\n")
    except (OSError, ValueError, AttributeError):  # reader gone, stream closed, no stream
        pass


def withdrawn(store, agent, record):
    try:
        if record.get("kind") not in OPENER_KINDS or record.get("to") != agent:
            return False
        messages, problems = store.validated_messages_with_problems(locked=False)
        if any(not p.get("id") or (_ID_RE.fullmatch(p["id"]) and p["id"] > record["id"]) for p in problems):
            return None
        opener = next((m for m in messages if m.id == record["id"] and m.recipient == agent
                       and m.kind in OPENER_KINDS), None)
        if opener is None or not (rid := (opener.meta or {}).get("request_id")):
            return None if opener is None else False
        group = [m for m in messages if (m.meta or {}).get("request_id") == rid]
        return threads._find_superseding_rescind(group, opener.sender, opener.id) is not None
    except Exception:  # A failed check keeps the normal retry behavior.
        return None


def still_owed(store, agent, record):
    """Return None when the lock-free history or scoped state is incomplete."""
    try:
        messages, problems = store.validated_messages_with_problems(locked=False)
        if any(not p.get("id") or (_ID_RE.fullmatch(p["id"]) and p["id"] > record["id"]) for p in problems):
            return None
        state = store._threadstate_or_none(agent)
        if state is None:
            return None
        closed = {rid: row.get("closed_through") for rid, row in state.items()
                  if isinstance(row, dict) and row.get("closed") is True}
        opener = next((m for m in messages if m.id == record["id"] and m.kind in OPENER_KINDS
                       and m.recipient == agent), None)
        if opener is None and any(p.get("id") == record["id"] for p in problems):
            return None  # the request itself cannot be read; the delivery still says who asked
        if opener is None or not (rid := (opener.meta or {}).get("request_id")):
            return False
        retired = set(store.retired_agents())
        if agent in retired or any((m.meta or {}).get("forwarded_from") == agent
                                   and m.meta.get("forwarded_request_id") == rid for m in messages):
            return False
        for m in messages:
            if (m.kind == "task" and m.sender == opener.sender and m.id > opener.id
                    and (m.meta or {}).get("supersedes") == rid):
                try:
                    original = work_tags.replacement_target(m.meta, [n for n in messages if n.id < m.id])
                    if original.sender == opener.sender:
                        return False
                except (TypeError, ValueError):
                    pass
            if (opener.kind == "task" and m.id > opener.id and m.sender == agent and m.kind == "task-response"
                    and (m.meta or {}).get("request_id") == rid and m.meta.get("status") == "accepted"):
                return False
        # A turn for the original request sent again has read up to that copy, which is then not unread news (#1386).
        # For anything else under this number, such as a question sent back, the check stays as it was.
        first = next(m for m in messages if m.kind in OPENER_KINDS and (m.meta or {}).get("request_id") == rid
                     and {m.sender, m.recipient} == {opener.sender, agent})  # each asker has its own thread (#1122)
        seen = record["id"] if (first.sender, first.kind) == (opener.sender, opener.kind) else ""
        return any(t.request_id == rid and t.peer == opener.sender and t.state == "owed-inbound"
                   and t.next_action == "reply" for t in threads.derive_threads(
                       messages, agent=agent, cursor=seen, closed_rids=closed, retired=retired))
    except Exception:  # A failed check must not change the turn's outcome.
        return None


def notify(store, agent, record, *, gate, told, sleep):
    """Send at most one uncorrelated notice, without affecting the turn."""
    try:
        meta = record.get("meta") or {}
        rid, asker = meta.get("request_id"), record.get("from")
        if (record.get("kind") not in OPENER_KINDS or record.get("to") != agent or not rid
                or not asker or asker == agent or asker == told  # told: who a warning about this answer reached
                or (gate is not None and not gate.allows_legacy_commit)):
            return
        checked_at = datetime.now(timezone.utc)
        owed = still_owed(store, agent, record)
        if owed is True:
            sleep(SECOND_LOOK_SECONDS)
            owed = still_owed(store, agent, record)
        if owed is False:
            return
        request = (f"{pc.meta_text(record['kind'])} {pc.meta_text(record['id'])} (request {pc.meta_text(rid)}) "
                   f"from {pc.meta_text(asker)} to {pc.meta_text(agent)}")
        if owed:
            body = f"[missing-answer] At {checked_at:%H:%M:%S}Z, agenttalk found {request} still open."
        else:
            body = f"[missing-answer] We could not check whether {request} is still open."
        body += (" A message may already be there. Check your messages and the state of the request before you "
                 "ask again: ")
        body += pc.cmd("agenttalk threads --for {a} --all", a=agent)
        store.send(sender=agent, recipient=asker, kind="note", subject="missing answer", body=body,
                   meta={"missing_answer_request_id": rid, "missing_answer_message_id": record["id"],
                         "missing_answer_kind": record["kind"], "missing_answer_agent": agent,
                         "missing_answer_checked": "yes" if owed else "no"}, _single_wait=True)
    except Exception as exc:
        log_line(f"[missing-answer] could not tell {pc.meta_text(str(record.get('from', '')))}: {pc.line(str(exc))}")
