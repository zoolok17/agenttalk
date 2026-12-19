"""Every place that makes a request id marks it "made just now" (#1104).

``store.fresh_request_id`` explains why. This file reads the source of the package and lists the places: those that
call it, and those that make an id without it, each with its reason. A new place fails here until somebody has decided
which of the two it is.

What the scan finds without the marker: a random value after a short prefix (``"esc-" + uuid4().hex``, also in an
f-string), and any id that is built or drawn at random right where it gets a request id's name (``rid``, ``bid``, or
a name that ends in ``request_id`` or ``broadcast_id``). It cannot see an id without a prefix that gets such a name
only later.
"""

import ast
import re
from collections import Counter
from pathlib import Path

import pytest

import agenttalk

MARKER = "fresh_request_id"
RANDOM = {"uuid1", "uuid4", "token_hex", "token_urlsafe", "token_bytes"}
ID_NAME = re.compile(r"rid|bid|\w*(?:request|broadcast)_id")
PREFIX = re.compile(r"(?:^|=)([a-z]+(?:-[a-z]+)*-)$")

MARKED = {
    ("cli.py", "_maybe_autogen_request_id", "prefix"): 1,  # task, send, propose, reply
    ("cli.py", "_relay_operator_command", "opc-"): 1,
    ("cli.py", "cmd_broadcast", "b-"): 1,
    ("cli.py", "cmd_escalate", "esc-"): 1,
    ("cli.py", "emit", "esc-"): 4,  # the wrapper's notices to the lead
    ("comprehension/escalation.py", "escalate_attended_action_required", "esc-"): 1,
    ("intents.py", "_mint_stable_meta", "b-"): 1,
    ("intents.py", "_mint_stable_meta", "pp-"): 1,
    ("intents.py", "_mint_stable_meta", "q-"): 1,
    ("wrapper/loop.py", "_notify_reply_refusal", "esc-"): 1,
    ("wrapper/loop.py", "_notify_stray_reply_draft", "esc-"): 1,
    ("wrapper/run.py", "_notify_resume_continuity_loss", "esc-"): 1,
    ("wrapper/run.py", "cadence_drive", "esc-"): 1,
}

# No marker, by reason. The first group does open requests: the marker would be untrue there, so two message files
# that cannot be read refuse even the first send.
UNMARKED = {
    "another process may have sent, or will send, under this id": {
        ("cli.py", "_requeue_route", "tk-"): 1,  # in a command that is printed for a person
        ("ephemeral.py", "new_request_id", "lr-"): 1,  # the supervisor sends it
        ("wrapper/draft_proof.py", "notify_pending", "proof-"): 1,  # the same id again after a restart
        ("wrapper/obligations.py", "_apply_delivery_exhaustion", "esc-owed-breaker-"): 1,  # the same
        ("wrapper/obligations.py", "dispatch_record", "esc-"): 1,  # the wrapped agent sends it
    },
    "opens no request: a plain message": {("cli.py", "_send_usage_limit_notice", "esc-"): 1},
    "names a restart or a fresh start, not a message": {
        ("cli.py", "cmd_request_restart", "rr-"): 1,
        ("cli.py", "cmd_session_fresh", "fr-"): 1,
        ("wrapper/run.py", "escalate", "rr-"): 1,
    },
    "names something else: an event, a note, a turn, a wait, a file, a token": {
        ("attention.py", "process_tree_hold_items", "invalid-"): 1,
        ("cli.py", "_cmd_attention_disposition", "att-"): 1,
        ("cli.py", "_cmd_dead_letter_resolve", "att-"): 1,
        ("cli.py", "_cmd_wait_core", "wait-"): 1,
        ("cli.py", "_prepare_await_reply", "await-"): 1,
        ("cli.py", "cmd_dead_letter", "att-"): 1,
        ("dev_gate.py", "write_preflight_block_evidence", "agenttalk-dev-gate-preflight-"): 2,
        ("knowledge.py", "new_note_id", "kn-"): 1,
        ("lesson_context.py", "build_exposure_event", "lex-"): 1,
        ("lesson_context.py", "build_exposure_event", "turn-"): 1,
        ("onboarding.py", "new_run_id", "ob-"): 1,
        ("ovh_gateway.py", "generate_token", "atgw-"): 1,
        ("ovh_gateway.py", "open_child_turn", "atgw-child-"): 1,
        ("store.py", "write_intent", "wi-"): 1,
        ("wrapper/run.py", "_run_one", "cadence-"): 1,
        ("wrapper/run.py", "drive", "turn-"): 1,
        ("wrapper_runtime.py", "dead_letter", "disposition-"): 1,
        ("wrapper_runtime.py", "starting", "turn-"): 1,
    },
}


def _name(node):
    return node.attr if isinstance(node, ast.Attribute) else node.id if isinstance(node, ast.Name) else ""


def _calls(node, names):
    return [n for n in ast.walk(node) if isinstance(n, ast.Call) and _name(n.func) in names]


def _text_before(node):
    """``(fixed text, the value right after it)`` for every such pair in a concatenation or an f-string."""
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        pairs = [(node.left, node.right)]
    elif isinstance(node, ast.JoinedStr):
        pairs = zip(node.values, node.values[1:], strict=False)
    else:
        return
    for text, value in pairs:
        if isinstance(text, ast.Constant) and isinstance(text.value, str):
            yield text.value, value


def _named_values(node):
    """The values that get a request id's name: by assignment, as a dict key, or as a keyword argument."""
    if isinstance(node, ast.Assign):
        for target in node.targets:
            key = target.slice.value if isinstance(target, ast.Subscript) and isinstance(
                target.slice, ast.Constant) else _name(target)  # fmt: skip
            if ID_NAME.fullmatch(str(key)):
                yield node.value
    elif isinstance(node, ast.Dict):
        for key, value in zip(node.keys, node.values, strict=True):
            if isinstance(key, ast.Constant) and ID_NAME.fullmatch(str(key.value)):
                yield value
    elif isinstance(node, ast.keyword) and ID_NAME.fullmatch(node.arg or ""):
        yield node.value


def _places(source, file):
    """``(marked, unmarked)``: how often each ``(file, function, prefix)`` makes an id, with and without the marker."""
    tree = ast.parse(source)
    function = {}
    for outer in ast.walk(tree):  # outer functions come first, so the innermost name wins
        if isinstance(outer, (ast.FunctionDef, ast.AsyncFunctionDef)):
            function.update(dict.fromkeys(ast.walk(outer), outer.name))
    marked, unmarked = Counter(), {}
    for node in ast.walk(tree):
        where = file, function.get(node, "")
        if isinstance(node, ast.Call) and _name(node.func) == MARKER:
            [prefix] = node.args
            marked[(*where, prefix.value if isinstance(prefix, ast.Constant) else ast.unparse(prefix))] += 1
        for text, value in _text_before(node):
            if (prefix := PREFIX.search(text)) and _calls(value, RANDOM):
                unmarked[value.lineno, value.col_offset] = (*where, prefix[1])
        for value in _named_values(node):
            built = [(text, part) for n in ast.walk(value) for text, part in _text_before(n) if PREFIX.search(text)]
            for text, part in built:
                unmarked[part.lineno, part.col_offset] = (*where, PREFIX.search(text)[1])
            if not built:
                for call in _calls(value, RANDOM):
                    unmarked[call.lineno, call.col_offset] = (*where, "")
    return marked, Counter(unmarked.values())


def _package():
    root = Path(agenttalk.__file__).parent
    marked, unmarked = Counter(), Counter()
    for path in root.rglob("*.py"):
        found = _places(path.read_text(encoding="utf-8-sig"), path.relative_to(root).as_posix())
        marked += found[0]
        unmarked += found[1]
    return marked, unmarked


def test_every_place_that_makes_a_request_id_is_listed():
    marked, unmarked = _package()
    listed = {place: count for places in UNMARKED.values() for place, count in places.items()}
    assert unmarked == listed, (
        "an id is made without the marker: call store.fresh_request_id for a new request, or list it with the reason"
    )
    assert marked == MARKED, "list the new place here; store.fresh_request_id says when the marker is right"
    assert sum(marked.values()) == 16


@pytest.mark.parametrize("line", [
    'request_id = "esc-" + uuid.uuid4().hex[:12]',
    'meta["request_id"] = f"esc-{uuid4().hex}"',
    'send(meta={"request_id": uuid.uuid4().hex})',
    'send(request_id="q-" + secrets.token_hex(6))',
    'bid = supplied or ("b-" + secrets.token_hex(6))',
    'rid = "esc-" + digest',
    'ident = "zz-" + uuid.uuid4().hex',
])  # fmt: skip
def test_a_new_place_without_the_marker_is_found(line):
    marked, unmarked = _places(f"def notice():\n    {line}\n", "new.py")
    assert not marked and [place[:2] for place in unmarked.elements()] == [("new.py", "notice")]


def test_a_new_place_with_the_marker_is_found_too():
    marked, unmarked = _places('def notice():\n    rid = store.fresh_request_id("esc-")\n', "new.py")
    assert marked == {("new.py", "notice", "esc-"): 1} and not unmarked
