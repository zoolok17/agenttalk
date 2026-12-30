"""#1063: the work board shows a stored check key only when it is a valid key (red first; no product code).

The maintainers' ruling (2026-12-10), following the final #1027 part 2 rule: a stored check key that matches
``[a-z0-9-]{1,24}`` is shown as is. Any other key is shown by its position (counted from 1) and the first rule it
breaks, in this order: "is empty", "is longer than 24 characters", "has an uppercase letter", "contains another
character". Its own text is never shown, on the board, in its feed or in the web view, and it still counts toward
the item's required checks.

Decision pinned here (the ruling gives the content, not the form): a bad key's entry in ``check_keys`` is the text
``check key at position <n> <rule>``, the same words #1027 part 2's refusal uses, so the list keeps its length and
order and every valid key keeps its exact place and text.

Surfaces: the reducer's item (the board's JSON), the feed (``work_board_feed.build``) and the web view
``GET /api/work-board``, which serves that feed. No command prints the board as text (``agenttalk board`` only has
``verify-merges``) and the browser board reads the ``checks`` label, never ``check_keys``.

A non-string key cannot be stored on the board: ``work_board._parse`` makes the item "malformed work metadata".
That is pinned as a control below.
"""

from __future__ import annotations

import json
import threading
from urllib.request import urlopen

import pytest

from agenttalk import gates, web
from agenttalk import work_board as W
from agenttalk.store import Store
from test_work_board_feed import project, snapshot
from test_work_board_reducer import BUILDER, EXTERNAL, HEAD, ITEM, LEAD, POLICY, REVIEWER, Bus, card

SECRET = "ghp_MARKER1063" + "q" * 20  # a pasted, secret-looking value; the marker must appear nowhere
BAD = {  # kind: (stored key, the rule the board must name)
    "trailing-newline": ("unit\n", "contains another character"),
    "path": ("src/agenttalk/x.py", "contains another character"),
    "over-24": ("a" * 25, "is longer than 24 characters"),
    "uppercase": ("Unit-Tests", "has an uppercase letter"),
    "uppercase-and-other": ("Unit_tests", "has an uppercase letter"),
    "empty": ("", "is empty"),
    "secret": (SECRET, "is longer than 24 characters"),
    "underscore": ("unit_tests", "contains another character"),
}
MIXED = ["unit", "src/agenttalk/x.py", "a" * 25, "Unit-Tests", "", SECRET, "lint"]
MIXED_SHOWN = [
    "unit",
    "check key at position 2 contains another character",
    "check key at position 3 is longer than 24 characters",
    "check key at position 4 has an uppercase letter",
    "check key at position 5 is empty",
    "check key at position 6 is longer than 24 characters",
    "lint",
]
NEVER_SHOWN = ["src/agenttalk/x.py", "a" * 25, "Unit-Tests", "unit_tests", "MARKER1063"]


def _declared(stage: str, keys: list) -> Bus:
    bus = Bus()
    bus.task(f"tk-{stage}", BUILDER, stage, required_gates=keys)
    return bus


def _assert_never_shown(payload) -> None:
    text = json.dumps(payload, ensure_ascii=False)
    for value in NEVER_SHOWN:
        assert value not in text, "a bad check key's text reached the board"


# ---------------------------------------------------------------- red: each kind, by position and rule


@pytest.mark.parametrize("stage", ["design", "build"])
@pytest.mark.parametrize("kind", sorted(BAD))
def test_each_bad_key_kind_is_shown_by_position_and_rule_on_the_board(stage, kind):
    key, rule = BAD[kind]
    bus = _declared(stage, ["unit", key, "lint"])
    item = card(bus)
    assert item["check_keys"] == ["unit", f"check key at position 2 {rule}", "lint"]
    _assert_never_shown(W.reduce(bus.messages, lead=LEAD))


@pytest.mark.parametrize("stage", ["design", "build"])
@pytest.mark.parametrize("kind", sorted(BAD))
def test_each_bad_key_kind_is_shown_by_position_and_rule_in_the_feed(stage, kind):
    key, rule = BAD[kind]
    feed = project(_declared(stage, ["unit", key, "lint"]))
    assert feed["items"][0]["check_keys"] == ["unit", f"check key at position 2 {rule}", "lint"]
    _assert_never_shown(feed)


@pytest.mark.parametrize("stage", ["design", "build"])
def test_mixed_keys_keep_order_count_and_positions_on_board_and_feed(stage):
    bus = _declared(stage, MIXED)
    item, feed_item = card(bus), project(bus)["items"][0]
    for shown in (item["check_keys"], feed_item["check_keys"]):
        assert shown == MIXED_SHOWN
        assert len(shown) == len(MIXED)  # every stored key still counts toward the required checks
    assert item["checks"] == feed_item["checks"] == "required check evidence unavailable"
    _assert_never_shown(W.reduce(bus.messages, lead=LEAD))
    _assert_never_shown(project(bus))


def test_web_work_board_endpoint_never_serves_a_bad_key(tmp_path):
    store = Store(tmp_path)
    store.init(["alpha", "beta"])
    store.set_role("alpha", "lead")
    store.send(
        sender="alpha",
        recipient="beta",
        kind="task",
        body="work",
        meta={"request_id": "tk-http", "work_item": "http-item", "stage": "build", "required_gates": MIXED},
    )
    server = web.make_server(store, "127.0.0.1", 0)
    worker = threading.Thread(target=server.serve_forever)
    worker.start()
    try:
        url = f"http://127.0.0.1:{server.server_address[1]}/api/work-board"
        with urlopen(url, timeout=10) as response:  # noqa: S310 - fixed loopback test server
            raw = response.read().decode("utf-8")
    finally:
        server.shutdown()
        server.server_close()
        worker.join(3)
    feed = json.loads(raw)
    assert feed["coverage"]["status"] == "complete"
    assert feed["items"][0]["work_item"] == "http-item"
    assert feed["items"][0]["check_keys"] == MIXED_SHOWN
    for value in NEVER_SHOWN:
        assert value not in raw


# ---------------------------------------------------------------- controls, green today


@pytest.mark.parametrize("stage", ["design", "build"])
def test_valid_keys_are_shown_byte_identical(stage):
    keys = ["unit", "lint-py", "e2e-3", "a" * 24]
    bus = _declared(stage, keys)
    item, feed_item = card(bus), project(bus)["items"][0]
    assert item["check_keys"] == feed_item["check_keys"] == keys
    expected = json.dumps(keys)
    assert json.dumps(item["check_keys"]) == json.dumps(feed_item["check_keys"]) == expected
    assert f'"check_keys": {expected}' in json.dumps(item)


@pytest.mark.parametrize("stage", ["design", "build"])
def test_items_without_keys_are_unchanged(stage):
    reason_only = Bus()
    reason_only.task(f"tk-{stage}", BUILDER, stage, **POLICY)
    assert card(reason_only)["check_keys"] is None
    assert card(reason_only)["checks"] == "local checks not tracked"
    undeclared = Bus()
    undeclared.task(f"tk-{stage}", BUILDER, stage)
    assert card(undeclared)["check_keys"] is None
    assert card(undeclared)["checks"] is None
    empty = Bus()
    empty.task(f"tk-{stage}", BUILDER, stage, required_gates=[], **POLICY)
    assert card(empty)["check_keys"] == []  # paired: a declared empty list stays an empty list


def test_a_non_string_key_cannot_be_stored_on_the_board():
    """The board refuses the whole declaration, so 'must be a string' never needs showing."""
    bus = Bus()
    bus.task("tk-build", BUILDER, "build", raw=True, required_gates=[12345, "unit"])
    item = card(bus)
    assert item["workflow_column"] == "unknown" and "malformed work metadata" in item["issues"]
    assert item["check_keys"] is None
    assert "12345" not in json.dumps(item)


def _feed_item_with_green_unit(root, keys):
    """A built, GO-reviewed item whose only green evidence is for the key 'unit'."""
    from agenttalk.work_board_feed import build as feed_build

    store = Store(root)
    store.init(["alpha", "beta"])
    bus = Bus()
    bus.reply(bus.task("tk-build", BUILDER, "build", required_gates=keys), verdict="done")
    bus.reply(bus.task("tk-read", REVIEWER, "read", work_head=HEAD), verdict="GO")
    gates.set_gate(
        store.root,
        name=f"wb.{ITEM}.c1.unit",
        status="green",
        severity="blocker",
        scope=f"p/{ITEM}/c1",
        actor="alpha",
        evidence_source="automation_ci",
        evidence=["tests"],
        revision=HEAD,
    )
    return feed_build(snapshot(bus), project="p", lead=LEAD, gate_state=gates.load_gate_state(store.root))["items"][0]


@pytest.mark.parametrize(
    "keys,label", [(["unit"], "required checks green"), (["unit", "Unit-Tests"], "required check evidence unavailable")]
)
def test_a_bad_key_still_counts_and_keeps_the_item_from_green(tmp_path, keys, label):
    """Paired: valid keys with green evidence make the item green; one bad key keeps the evidence unavailable."""
    item = _feed_item_with_green_unit(tmp_path, keys)
    assert item["checks"] == label
    assert len(item["check_keys"]) == len(keys)


@pytest.mark.parametrize("bad", ["Unit", "src/x.py", "", "a" * 25])
def test_external_deliverable_refusal_is_untouched(bad):
    """Publication still refuses a bad key on an external declaration; a valid one is still accepted (paired)."""
    declared = {k: v for k, v in EXTERNAL.items() if k != "no_gates_reason"}
    refused = Bus()
    with pytest.raises(ValueError):
        refused.task("tk-read", REVIEWER, "read", work_head=HEAD, **dict(declared, required_gates=json.dumps([bad])))
    assert refused.messages == []
    accepted = Bus()
    accepted.task("tk-read", REVIEWER, "read", work_head=HEAD, **dict(declared, required_gates='["unit"]'))
    assert card(accepted)["check_keys"] == ["unit"]
