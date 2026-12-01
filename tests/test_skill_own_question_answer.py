"""#988: a seat that asked a question it needs reads the answer before it continues or reports.

A seat asked the lead a question in the middle of a task, kept working, and sent its task-response
saying there was no answer while the answer sat unread in its inbox. The tool showed the answer
everywhere (`status`, `threads`, `wait`); nothing told the seat to look.

The send and listen skills (Claude and Codex) now carry one rule with two branches: not wrapped (a
wait scoped to the question, or at the latest `threads` and the REPLY-WAITING row) and wrapped (send
the question with `--await-reply` and end the turn; never `threads`, `wait` or `drain` inside a
wrapped turn). They also say what the investigation found: a scoped wait shows the answer but leaves
it unread for `status` and `threads`.

The tests read the shipped files as text; they need no network and no store.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

SKILLS = Path(__file__).resolve().parents[1] / "src" / "agenttalk" / "skills"
FILES = [
    SKILLS / "claude" / "agenttalk.send.md",
    SKILLS / "claude" / "agenttalk.listen.md",
    SKILLS / "codex" / "agenttalk-send" / "SKILL.md",
    SKILLS / "codex" / "agenttalk-listen" / "SKILL.md",
]
LEAD_IN = "If you asked a question whose answer you need"
SELF = r'"?\$SELF"?'  # the Codex skills quote it


def ids(paths: list[Path]) -> list[str]:
    return [f"{p.parent.name}/{p.name}" for p in paths]


def rule(path: Path) -> str:
    """The rule's lead-in paragraph and the list of branches after it, with white space made single spaces."""
    paragraphs = path.read_text(encoding="utf-8").replace("\r\n", "\n").split("\n\n")
    found = [i for i, paragraph in enumerate(paragraphs) if LEAD_IN in paragraph.replace("**", "")]
    assert len(found) == 1, f"{path.name}: the rule should appear exactly once, found {len(found)}"
    block = [paragraphs[found[0]]]
    if found[0] + 1 < len(paragraphs) and paragraphs[found[0] + 1].startswith("- "):
        block.append(paragraphs[found[0] + 1])
    return " ".join("\n".join(block).replace("**", "").split())


@pytest.mark.parametrize("path", FILES, ids=ids(FILES))
def test_the_rule_holds_back_the_dependent_work_and_the_task_response(path: Path) -> None:
    text = rule(path)
    assert "do not continue the work that depends on it" in text
    assert "do not send your task-response" in text
    assert "until you have read the answer" in text


@pytest.mark.parametrize("path", FILES, ids=ids(FILES))
def test_the_not_wrapped_branch_names_the_scoped_wait_threads_and_drain(path: Path) -> None:
    text = rule(path)
    assert "Not wrapped:" in text
    assert re.search(rf"wait --for {SELF} --to-request <q-id>", text)
    assert re.search(rf"threads --for {SELF}", text) and "REPLY-WAITING" in text
    assert re.search(rf"drain --for {SELF}", text)


@pytest.mark.parametrize("path", FILES, ids=ids(FILES))
def test_the_wrapped_branch_awaits_and_ends_the_turn_without_inbox_commands(path: Path) -> None:
    text = rule(path)
    assert "Wrapped" in text
    assert "--await-reply" in text and "end your turn" in text
    assert "Never run `threads`, `wait` or `drain` inside a wrapped turn" in text


@pytest.mark.parametrize("path", FILES, ids=ids(FILES))
def test_the_rule_says_a_scoped_wait_leaves_the_answer_unread(path: Path) -> None:
    text = rule(path)
    assert "A scoped wait shows the answer but leaves it unread" in text
    assert "`status` and `threads`" in text


def test_the_four_copies_say_the_same_thing() -> None:
    """Only the command form may differ: bare `agenttalk` for Claude, `python -I -m agenttalk` and a quoted
    $SELF for Codex."""
    normalized = {path: rule(path).replace("python -I -m ", "").replace('"$SELF"', "$SELF") for path in FILES}
    assert len(set(normalized.values())) == 1, normalized
