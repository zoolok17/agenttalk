"""A heading mentioned within an entry is not a release boundary."""

import re
from pathlib import Path

import pytest

import test_changelog_tool
import test_docs_plain_voice
import test_install_skills
import test_lessons_lookup_text
import test_skill_fixes_0105
import test_skill_pinned_runtime


@pytest.fixture
def sample_heading_entry(monkeypatch):
    original = Path.read_text

    def with_entry(path, *args, **kwargs):
        text = original(path, *args, **kwargs)
        if path.name == "CHANGELOG.md":
            entry = ("- **Heading links work (#701).** Previously the links to `## [0.106.0]`, "
                     "`## [0.105.0]`, `## [0.100.0]` and `## [0.96.0]` failed. Now they work.\n\n")
            text = text.replace("## [Unreleased]\n", "## [Unreleased]\n\n" + entry, 1)
        return text

    monkeypatch.setattr(Path, "read_text", with_entry)


@pytest.mark.parametrize("check", [
    test_skill_pinned_runtime.test_the_changelog_entry_says_only_what_the_change_does,
    test_skill_fixes_0105.test_the_claude_lead_skill_says_the_bare_command_and_carries_the_0105_stamp,
    test_install_skills.test_changelog_tells_existing_installs_to_force_refresh,
    test_lessons_lookup_text.test_the_policy_documents_the_rollout_for_manual_seats,
    test_lessons_lookup_text.test_the_taught_install_commands_are_the_bus_skill_only_recipe,
])
def test_mentioning_release_headings_does_not_change_release_checks(sample_heading_entry, check):
    check()


@pytest.mark.parametrize("check", [
    test_skill_pinned_runtime.test_later_changelog_entry_does_not_change_this_release_check,
    test_skill_fixes_0105.test_later_changelog_entry_does_not_change_this_release_check,
    test_install_skills.test_later_changelog_entry_does_not_change_this_release_check,
])
def test_later_release_checks_allow_heading_mentions(sample_heading_entry, monkeypatch, check):
    check(monkeypatch)


@pytest.mark.parametrize("check", ["policy", "install"])
def test_later_lesson_checks_allow_heading_mentions(sample_heading_entry, monkeypatch, check):
    test_lessons_lookup_text.test_later_changelog_entry_does_not_change_this_release_check(monkeypatch, check)

def test_shipped_skill_changelog_example_passes_the_entry_check():
    root = Path(__file__).resolve().parents[1]
    skill = (root / "src/agenttalk/skills/devkit/write-for-humans/SKILL.md").read_text(encoding="utf-8")
    section = skill.split("### Release notes and changelog entries", 1)[1]
    example = re.search(r"```markdown\n(.*?)\n```", section, re.DOTALL).group(1)
    good, errors = test_changelog_tool.tool.parse_entries({"changelog.d/42-forecast.fixed.md": example.encode()})
    assert not errors and len(good) == 1


@pytest.mark.parametrize(("version", "phrase", "check"), [
    ("0.106.0", "standard input uses the Windows code page",
     test_skill_fixes_0105.test_the_changelog_warning_says_when_it_happens),
    ("0.96.0", "release-profile build is not gated by `network_allowed`",
     test_docs_plain_voice.test_readme_lists_the_built_in_network_integrations),
])
def test_wording_in_a_different_release_does_not_satisfy_a_release_check(monkeypatch, version, phrase, check):
    original = Path.read_text

    def move_wording(path, *args, **kwargs):
        text = original(path, *args, **kwargs)
        if path.name == "CHANGELOG.md":
            before, release = text.split(f"\n## [{version}]", 1)
            release, after = release.split("\n## [", 1)
            assert phrase in release
            release = release.replace(phrase, "other wording")
            text = before + "\n- " + phrase + f"\n## [{version}]" + release + "\n## [" + after
        return text

    monkeypatch.setattr(Path, "read_text", move_wording)
    with pytest.raises(AssertionError):
        check()
