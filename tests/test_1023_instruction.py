from pathlib import Path

import pytest

from agenttalk.install_skills import SKILLS_ROOT
from agenttalk.wrapper.prompt import _LESSON_LOOKUP_RULES

HINT_RULE = "A hint is not a finding; zero verified results plus a hint still permits the one retry."
HINT_RERUN = (
    "When a search prints an unverified hint, you may run its named rerun once with exactly its --limit; "
    "it is not a new search and does not use the retry."
)
REPORT = "In the reply, use trial self-report: hint=yes|no; reran=yes|no; relevant=yes|no; cited=yes|no."
REPORT_RULE = (
    "Put it at the end of the reply: hint means the first search printed the hint; reran means its rerun "
    "ran; relevant means that rerun showed an unreviewed lesson relevant to this task; cited means such "
    "a lesson appears in lessons_used. If no lookup ran or it failed, write trial self-report: unavailable."
)
FULL_READ = (
    "For a hit found with `--include-uncurated`, add `--include-uncurated` before `--` in the full-read command."
)


@pytest.mark.parametrize(
    "surface",
    [
        "prompt",
        SKILLS_ROOT / "claude" / "agenttalk.listen.md",
        SKILLS_ROOT / "codex" / "agenttalk-listen" / "SKILL.md",
        Path(__file__).resolve().parents[1] / "docs" / "ops" / "lessons-lookup.md",
    ],
)
def test_lookup_instructions_pin_hint_retry_and_trial_report(surface):
    text = _LESSON_LOOKUP_RULES if surface == "prompt" else Path(surface).read_text(encoding="utf8")
    normalized = " ".join(text.split())
    assert HINT_RULE in normalized
    assert HINT_RERUN in normalized
    assert REPORT in normalized
    assert REPORT_RULE in normalized
    assert FULL_READ in normalized


def test_policy_records_the_dated_trial_change():
    policy = Path(__file__).resolve().parents[1] / "docs" / "ops" / "lessons-lookup.md"
    text = " ".join(policy.read_text(encoding="utf8").split())
    assert "2026-12-13: #1023 adds the unverified hint, permits its bounded rerun once" in text
    assert "trial self-report line" in text
