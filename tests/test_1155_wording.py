import re
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[1]
SOURCES = [
    "README.md",
    "docs/AGENT-MANUAL.md",
    "docs/USER-MANUAL.md",
    "docs/AGENTTALK-NEW-USER-MANUAL.md",
    "docs/LEAD-SETUP-BRIEF.md",
    "docs/ROLES-SKILLS-PROCEDURES.md",
    "src/agenttalk/skills/claude/agenttalk.listen.md",
    "src/agenttalk/skills/claude/agenttalk.lead.md",
    "src/agenttalk/skills/claude/agenttalk.handoff.md",
    "src/agenttalk/skills/codex/agenttalk-listen/SKILL.md",
    "src/agenttalk/skills/codex/agenttalk-lead/SKILL.md",
    "src/agenttalk/skills/codex/agenttalk-handoff/SKILL.md",
    "src/agenttalk/wrapper/prompt.py",
    "src/agenttalk/cli.py",
    "changelog.d/1155-check-refuses-damaged.fixed.md",
]


@pytest.mark.parametrize("source", SOURCES)
def test_check_damage_wording_names_validation_limit(source):
    text = " ".join((ROOT / source).read_text(encoding="utf-8").split())
    assert "team, signature or unknown kind" in text
    assert "does not stop" in text
    assert "doctor" in text


@pytest.mark.parametrize("source", SOURCES)
def test_validation_limit_names_the_follow_up(source):
    text = " ".join((ROOT / source).read_text(encoding="utf-8").split())
    matches = list(re.finditer("team, signature or unknown kind", text))
    assert matches
    assert all("#1156" in text[m.end() : m.end() + 100] for m in matches)


@pytest.mark.parametrize("source", SOURCES)
def test_wording_scopes_the_limit_and_names_invalid_barriers(source):
    text = " ".join((ROOT / source).read_text(encoding="utf-8").lower().split())
    assert "non-barrier file" in text
    assert "invalid barrier stops" in text


@pytest.mark.parametrize("source", SOURCES[:-1])
def test_check_damage_wording_names_unknown_id_precedence(source):
    text = " ".join((ROOT / source).read_text(encoding="utf-8").split())
    assert "even for an unknown request" in text
