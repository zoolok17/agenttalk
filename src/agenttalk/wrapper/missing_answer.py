"""Tell the requester when a committed turn left its request unanswered."""

import json
import sys

from agenttalk import printed_commands as pc, reply_transport, threads, work_tags
from agenttalk.store import OPENER_KINDS, _ID_RE, Message

SECOND_LOOK_SECONDS = 5


def pending_answers(store, agent, record, started):
    found = set()
    try:
        paths = list(store.messages_dir.glob(".*.pending"))
    except OSError:  # This search failed. The plain notice is still tried; sending may fail too.
        return found
    for path in paths:
        try:
            data = json.loads(reply_transport._read_bounded_regular(path, reply_transport.MAX_DRAFT_BYTES) or b"{}")
            info = path.lstat()  # never the file a link points at
            # Only what would end the request if it were stored: the rule for stored answers.
            if (info.st_mtime_ns > started and data["meta"]["request_id"] == record["meta"]["request_id"]
                    and data["kind"] != "rescind"  # a withdrawal is no answer, as for stored messages
                    and threads._classify_event(record["kind"], Message.from_raw(data), record["from"], agent, agent)
                    == ("terminal", None)):
                found.add((path.name, info.st_ino))
        except (OSError, ValueError, TypeError, KeyError, RecursionError):
            continue
    return found


def withdrawn(store, agent, record):
    try:
        if record.get("kind") not in OPENER_KINDS or record.get("to") != agent:
            return False
        messages, problems = store.validated_messages_with_problems(locked=False)
        if any(not p.get("id") or (_ID_RE.fullmatch(p["id"]) and p["id"] > record["id"]) for p in problems):
            return False
        opener = next((m for m in messages if m.id == record["id"] and m.recipient == agent
                       and m.kind in OPENER_KINDS), None)
        if opener is None or not (rid := (opener.meta or {}).get("request_id")):
            return False
        group = [m for m in messages if (m.meta or {}).get("request_id") == rid]
        return threads._find_superseding_rescind(group, opener.sender, opener.id) is not None
    except Exception:  # A failed check keeps the normal retry behavior.
        return False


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
        return any(t.request_id == rid and t.peer == opener.sender and t.state == "owed-inbound"
                   and t.next_action == "reply" for t in threads.derive_threads(
                       messages, agent=agent, cursor="", closed_rids=closed, retired=retired))
    except Exception:  # A failed check must not change the turn's outcome.
        return None


def notify(store, agent, record, *, gate, told, sleep, started=0):
    """Send at most one uncorrelated notice, without affecting the turn."""
    try:
        meta = record.get("meta") or {}
        rid, asker = meta.get("request_id"), record.get("from")
        if (record.get("kind") not in OPENER_KINDS or record.get("to") != agent or not rid
                or not asker or asker == agent or asker == told  # told: who a warning about this answer reached
                or (gate is not None and not gate.allows_legacy_commit)):
            return
        owed = still_owed(store, agent, record)
        pending = pending_answers(store, agent, record, started) if owed is True else set()
        if owed is True:
            sleep(SECOND_LOOK_SECONDS)
            owed = still_owed(store, agent, record)
            pending &= pending_answers(store, agent, record, started)
        if owed is False:
            return
        body = (f"[missing-answer] {pc.meta_text(agent)} ended its turn on {pc.meta_text(record['kind'])} "
                f"{pc.meta_text(record['id'])} (request {pc.meta_text(rid)}) from {pc.meta_text(asker)}. ")
        body += ("An answer was started, but it is not stored. It may still arrive; look before you ask again. "
                 if owed and pending else
                 "For this request, no answer was stored. Its answer may have been cut off, or it may still arrive; "
                 "look before you ask again. The request is still open. " if owed else
                 "We could not check whether an answer was stored; look before you ask again. ")
        body += "Look: " + pc.cmd("agenttalk threads --for {a} --all", a=agent)
        store.send(sender=agent, recipient=asker, kind="note", subject="missing answer", body=body,
                   meta={"missing_answer_request_id": rid, "missing_answer_message_id": record["id"],
                         "missing_answer_kind": record["kind"], "missing_answer_agent": agent,
                         "missing_answer_checked": "yes" if owed else "no"}, _single_wait=True)
    except Exception as exc:
        print(f"[missing-answer] could not tell {pc.meta_text(str(record.get('from', '')))}: {pc.line(str(exc))}",
              file=sys.stderr)
