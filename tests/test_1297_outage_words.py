"""Every kind of wait for the AI provider has its own words wherever a person reads about it (#1297).

The four places: the attention item, the notice, the classic web console and the new one. A new kind in
``COOLDOWN_KINDS`` without a row here, or without words of its own in one of the places, fails.
"""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

from agenttalk import attention, cli
from agenttalk.wrapper import usage_park as park

HERE = Path(__file__).resolve().parent

# kind: (the cause in the attention item and the notice, the classic console's label, the new console's words)
WORDS = {
    park.KIND_OVERLOADED: ("its AI provider looks overloaded", "Waiting · provider busy",
                           "Waiting for an overloaded AI provider"),
    park.KIND_THROTTLED: ("looks like a usage limit but could not be confirmed", "Waiting · possible limit",
                          "Waiting on a possible usage limit"),
    park.KIND_OUTAGE: ("its AI provider could not be reached or answered with a server error",
                       "Waiting · connection or server error", "Waiting · connection or server error"),
    park.KIND_SIGN_IN: ("its AI provider refused the sign-in (sign in again)", "Waiting · sign in again",
                        "Sign in again at the AI provider"),
}


def test_every_cool_down_kind_has_a_row() -> None:
    assert set(WORDS) == set(park.COOLDOWN_KINDS)


@pytest.mark.parametrize("kind", park.COOLDOWN_KINDS)
def test_the_attention_item_and_the_notice_name_the_cause(kind: str) -> None:
    cause = WORDS[kind][0]
    item = attention._usage_limit_park_item({"agent": "beta", "kind": kind, "state": "parked", "present": True,
                                             "message_id": "m-1", "park_rev": 1})
    notice = cli._usage_limit_notice_body({"agent": "beta", "msg_id": "m-1", "from": "lead",
                                           "usage_limit": {"kind": kind}})
    assert cause in item["why_it_matters"] and cause in notice


@pytest.mark.skipif(shutil.which("node") is None, reason="node not available")
def test_both_web_consoles_name_the_cause() -> None:
    result = subprocess.run(["node", str(HERE / "park_kind_words.mjs"), *park.COOLDOWN_KINDS],
                            capture_output=True, text=True, encoding="utf-8", timeout=120)
    assert result.returncode == 0, result.stderr
    shown = json.loads(result.stdout)
    for kind in park.COOLDOWN_KINDS:
        _, label, line = WORDS[kind]
        assert shown[kind]["label"] == label
        assert shown[kind]["line"].startswith(line + " · tries again at ")
    assert "could not be reached or answered with a server error; it tries again at " in shown["outage"]["desc"]
