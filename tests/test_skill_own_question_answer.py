"""#988: an agent that asked a question it needs reads the answer before it continues or reports.

An agent asked the lead a question in the middle of a task, kept working, and sent its task-response
saying there was no answer while the answer sat unread in its inbox. `status` and `threads` showed
that an answer was waiting, and `wait` printed its text; nothing told the agent to look.

The send and listen skills (Claude and Codex) carry one rule with two branches: not wrapped (read the
answer with a wait scoped to the question; `threads` only shows that an answer is waiting) and inside a
managed wrapper turn (send the question with `--await-reply`, end the turn, and never run `threads`,
`wait` or `drain` inside it). These checks are structural and keep the four copies the same; the last
one runs the documented steps in a throwaway store, to show they expose the answer.
"""

from __future__ import annotations

import os
import re
from pathlib import Path

import pytest

from agenttalk import cli
from agenttalk.store import Store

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


def branches(path: Path) -> tuple[str, list[str]]:
    """The rule's lead-in paragraph and its list items, each with white space made single spaces."""
    paragraphs = path.read_text(encoding="utf-8").replace("\r\n", "\n").split("\n\n")
    found = [i for i, paragraph in enumerate(paragraphs) if LEAD_IN in paragraph.replace("**", "")]
    assert len(found) == 1, f"{path.name}: the rule should appear exactly once, found {len(found)}"
    lead_in = paragraphs[found[0]]
    following = paragraphs[found[0] + 1] if found[0] + 1 < len(paragraphs) else ""
    items = [item for item in re.split(r"\n(?=- )", following) if item.startswith("- ")]
    return " ".join(lead_in.split()), [" ".join(item.split()) for item in items]


@pytest.mark.parametrize("path", FILES, ids=ids(FILES))
def test_the_rule_has_an_unwrapped_and_a_wrapped_branch(path: Path) -> None:
    _, items = branches(path)
    assert len(items) == 2
    assert items[0].startswith("- Not wrapped")
    assert "AGENTTALK_WRAPPER_GENERATION" in items[1] and "--await-reply" in items[1]


@pytest.mark.parametrize("path", FILES, ids=ids(FILES))
def test_the_unwrapped_branch_reads_the_answer_with_a_scoped_wait(path: Path) -> None:
    unwrapped = branches(path)[1][0]
    assert re.search(rf"wait --for {SELF} --to-request <q-id>", unwrapped)
    assert "--await-reply" not in unwrapped


@pytest.mark.parametrize("path", FILES, ids=ids(FILES))
def test_the_wrapped_branch_names_the_inbox_commands_it_must_not_run(path: Path) -> None:
    wrapped = branches(path)[1][1]
    assert all(f"`{command}`" in wrapped for command in ("threads", "wait", "drain"))
    assert "inside a wrapped turn" in wrapped


def test_the_four_copies_say_the_same_thing() -> None:
    """Only the command form may differ: bare `agenttalk` for Claude, `python -I -m agenttalk` and a quoted
    $SELF for Codex."""
    def normalized(path: Path) -> str:
        lead_in, items = branches(path)
        return " ".join([lead_in, *items]).replace("python -I -m ", "").replace('"$SELF"', "$SELF")

    assert len({normalized(path) for path in FILES}) == 1


def test_the_documented_scoped_wait_prints_the_answer_and_leaves_it_unread(
    tmp_path: Path, capsys: pytest.CaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An agent asks, the lead answers with a note on the question's request id, and the unwrapped branch's
    steps run against a real store: `threads` says an answer waits without showing it, the scoped wait prints
    it, and `status` still reports it unread afterwards."""
    for name in [name for name in os.environ if name.startswith("AGENTTALK_")]:
        monkeypatch.delenv(name)
    Store(tmp_path).init(["lead", "agent"])

    def run(*argv: str) -> str:
        assert cli.main(["--root", str(tmp_path), *argv]) == 0
        captured = capsys.readouterr()
        return captured.out + captured.err

    asked = run("send", "--from", "agent", "--to", "lead", "--kind", "question", "-m", "Should I still do part 2?")
    question = re.search(r"q-[0-9a-f]{12}", asked).group(0)
    run("send", "--from", "lead", "--to", "agent", "--kind", "note", "--meta", f"request_id={question}",
        "-m", "Part 2 is withdrawn.")

    listed = run("threads", "--for", "agent")
    assert "REPLY-WAITING" in listed and question in listed and "Part 2 is withdrawn." not in listed

    read = run("wait", "--for", "agent", "--to-request", question, "--timeout", "1", "--heartbeat-interval", "0")
    assert "Part 2 is withdrawn." in read

    assert f"unconsumed response(s) in inbox [{question}]" in run("status")
