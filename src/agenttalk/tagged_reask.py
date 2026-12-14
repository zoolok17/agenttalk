"""Detect completed tagged tasks that cannot safely reuse a request id."""

WARNING = "ambiguous tagged re-ask; send a new task with a fresh request id for the same work item"


class TaggedReaskRefused(ValueError):
    """A completed tagged task needs a fresh request id."""


def done_answers(messages, request_id, sender, recipients):
    return [
        m
        for m in messages
        if m.kind == "task-response"
        and m.sender in recipients
        and (sender is None or m.recipient == sender)
        and m.meta.get("request_id") == request_id
        and (
            m.meta.get("status") == "done"
            or (m.meta.get("status") is None and str(m.meta.get("verdict", "")).casefold() == "done")
        )
    ]


def ambiguous(messages):
    tasks = [m for m in messages if m.kind == "task"]
    if not any("work_item" in m.meta for m in tasks):
        return []
    evidence = []
    for task in tasks:
        copies = [m for m in tasks if m.recipient == task.recipient]
        if len(copies) < 2:
            continue
        answers = done_answers(messages, task.meta.get("request_id"), task.sender, {task.recipient})
        if answers:
            evidence.extend(m.id for m in copies + answers)
    return sorted(set(evidence))


def refuse(store, cfg, sender, recipients, meta, *, history=None):
    """Called while the publication lock is held; inspect live validated history."""
    from agenttalk import printed_commands as pc

    rid = meta.get("request_id")
    if not rid:
        return
    if history is None:
        history = store.valid_messages()
    answers = done_answers(history, rid, None, recipients)
    if not answers:
        return
    openers = [m for m in history if m.kind == "task" and m.recipient in recipients and m.meta.get("request_id") == rid]
    tagged = "work_item" in meta or any("work_item" in m.meta for m in openers)
    by_id = {m.id: m for m in history if m.meta.get("request_id") == rid}
    live_ids = {m.id for m in history}

    def has_opener(answer):
        anchor = answer.meta.get("in_reply_to")
        if not anchor:
            return any(o.sender == answer.recipient and o.recipient == answer.sender for o in openers)
        seen = set()
        while isinstance(anchor, str) and anchor and anchor not in seen:
            seen.add(anchor)
            message = by_id.get(anchor)
            if message is None:
                from agenttalk.store import _ID_RE

                if anchor not in live_ids and _ID_RE.fullmatch(anchor):
                    try:
                        compacted = (store.compacted_dir / f"{anchor}.json").is_file()
                    except OSError:
                        compacted = False  # cannot tell: untraceable, so refuse
                    if compacted:
                        return None
                return False
            if message.kind == "task":
                return message.sender == answer.recipient and message.recipient == answer.sender
            anchor = message.meta.get("in_reply_to")
        return False

    resolved = [has_opener(answer) for answer in answers]
    resolved = [result for result in resolved if result is not None]
    if not resolved:
        return
    missing = any(not result for result in resolved)
    if tagged or missing:
        raise TaggedReaskRefused(
            f"request {pc.meta_text(rid)} was completed; send a new task with a fresh request id for the same work item"
        )
