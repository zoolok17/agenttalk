"""Duplicate requests and their answers through the real command interface."""
import itertools
import json

import pytest

from agenttalk import cli
from agenttalk.store import Store

KINDS = ("task", "question", "review-request", "proposal")
ANSWERS = {"task": ("task-response", ["--meta", "status=done", "--meta", "verdict=done"]),
           "question": ("message", []),
           "review-request": ("review-result", ["--meta", "status=rejected", "--meta", "verdict=FIX"]),
           "proposal": ("proposal-response", ["--meta", "status=accepted"])}


def command(store, capsys, *args):
    capsys.readouterr()
    code = cli.main(["--root", str(store.root), *args])
    output = capsys.readouterr()
    assert code == 0, (args, code, output.out, output.err)
    return output.out


@pytest.mark.parametrize("kind,way,timing", tuple(itertools.product(
    KINDS, ("number", "first-id", "second-id", "no-link"), ("before", "after"))))
def test_duplicate_requests_match_owed_threads_and_compaction(tmp_path, capsys, kind, way, timing):
    if timing == "before" and way == "second-id":
        pytest.skip("the second ID does not exist before the second request")
    store = Store(tmp_path)
    store.init(["alice", "carol"])
    store.set_role("alice", "lead")
    store.write_health("carol", {"state": "running", "agenttalk_version": "0.108.0"})
    rid = "matrix-1305"
    request_cmd = (["task"] if kind == "task" else ["send", "--kind", kind])

    def request():
        command(store, capsys, *request_cmd, "--from", "alice", "--to", "carol",
                "--meta", f"request_id={rid}", "-m", "work", "--quiet")
        return store.valid_messages()[-1].id

    def answer(target):
        response, metadata = ANSWERS[kind]
        if way == "no-link":
            args = ["send", "--from", "carol", "--to", "alice", "--kind", response,
                    "--meta", f"request_id={rid}", *metadata, "-m", "done", "--quiet"]
        else:
            args = ["reply", "--from", "carol", *target]
            if kind != "question":
                args += ["--kind", response, *metadata]
            args += ["-m", "done", "--quiet"]
        command(store, capsys, *args)
        return (store.valid_messages()[-1].meta or {}).get("in_reply_to")

    first = request()
    if timing == "before":
        link = answer(["--to-request", rid] if way == "number" else ["--to-id", first])
    second = request()
    if timing == "after":
        target = (["--to-request", rid] if way == "number" else
                  ["--to-id", second if way == "second-id" else first])
        link = answer(target)
    expected_link = None if way == "no-link" else second if way == "second-id" else first
    assert link == expected_link
    rows = json.loads(command(store, capsys, "threads", "--for", "carol", "--all", "--json"))["threads"]
    owed = any(row["request_id"] == rid and row["state"] == "owed-inbound" for row in rows)
    tail = command(store, capsys, "send", "--from", "alice", "--to", "carol", "--kind", "note",
                   "-m", "tail", "--quiet", "--print-id").strip()
    for seat in ("alice", "carol"):
        store.set_cursor(seat, tail)
    result = json.loads(command(store, capsys, "compact", "--keep-count", "0", "--keep-age-days", "0", "--json"))
    moved = set(result["archived_ids"])
    print("MATRIX", kind, way, timing, "link", ("none" if link is None else "second" if link == second else "first"),
          "owed", owed, "archived", first in moved, second in moved)
    assert not owed or (first not in moved and second not in moved)
    if timing == "before":
        assert second not in moved
    else:
        assert not owed
        assert first in moved and second in moved
