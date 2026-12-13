from pathlib import Path

import pytest

from agenttalk.install_skills import SKILLS_ROOT
from agenttalk.wrapper.prompt import _LESSON_LOOKUP_RULES

HINT_RULE = "A hint is not a finding; zero verified results plus a hint still permits the one retry."
REPORT = "In the reply, use trial self-report: hint=yes|no; reran=yes|no; relevant=yes|no; cited=yes|no."
FULL_READ = (
    "For a hit found with `--include-uncurated`, add `--include-uncurated` before `--` in the full-read command."
)


@pytest.mark.parametrize(
    "surface",
    [
        "prompt",
        SKILLS_ROOT / "claude" / "agenttalk.listen.md",
        SKILLS_ROOT / "codex" / "agenttalk-listen" / "SKILL.md",
    ],
)
def test_lookup_instructions_pin_hint_retry_and_trial_report(surface):
    text = _LESSON_LOOKUP_RULES if surface == "prompt" else Path(surface).read_text(encoding="utf8")
    normalized = " ".join(text.split())
    assert HINT_RULE in normalized
    assert REPORT in normalized
    assert FULL_READ in normalized
