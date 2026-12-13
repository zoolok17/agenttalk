"""The project profile: the skill wording, the shared reference and agenttalk's own profile stay in step.

- the four skills (craft-code, review-code, refactor-code, definition-of-done) each point at the profile, name the
  trigger (production behaviour) and say that documentation-only and test-only work meets no new step;
- the shared reference exists, is stamped, is listed by _shared and is pinned with the skill text;
- agenttalk's own profile: every row has a status and a source, no module is left out of the areas, no pattern matches
  nothing, and every known violation names a dependency row that exists.
"""
from __future__ import annotations

import re
from pathlib import Path

import pytest

from agenttalk import install_skills as iskl

ROOT = Path(__file__).resolve().parents[1]
DEVKIT = iskl.SKILLS_ROOT / "devkit"
REFERENCE = DEVKIT / "_shared" / "references" / "project-profile.md"
PROFILE = ROOT / "docs" / "profile" / "PROJECT-PROFILE.md"
PACKAGE = ROOT / "src" / "agenttalk"
STATUSES = {"confirmed", "inferred", "disputed"}
SOURCES = ("document", "docstring", "observed", "none")


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


@pytest.mark.parametrize("skill", ["craft-code", "review-code", "refactor-code", "definition-of-done"])
def test_each_skill_names_the_profile_and_leaves_out_documentation_and_test_only_work(skill: str) -> None:
    text = _read(DEVKIT / skill / "SKILL.md")
    assert "profile" in text
    assert "documentation-only and test-only" in text.lower() or "Documentation-only and test-only" in text
    if skill != "refactor-code":
        assert "production behaviour" in text


def test_craft_code_asks_for_one_handoff_line_with_both_forms() -> None:
    text = _read(DEVKIT / "craft-code" / "SKILL.md")
    assert "../_shared/references/project-profile.md" in text
    assert "`placement: <row id>`" in text and "`profile silent: <what is missing>`" in text


def test_review_code_never_lets_profile_silence_hide_a_correctness_or_security_finding() -> None:
    text = _read(DEVKIT / "review-code" / "SKILL.md")
    assert "profile silence never suppresses a correctness or security finding" in text
    assert '"not checked", not "compliant"' in text


def test_definition_of_done_adds_the_profile_only_to_feature_and_project_rows() -> None:
    text = _read(DEVKIT / "definition-of-done" / "SKILL.md")
    rows = {m.group(1): m.group(0) for m in re.finditer(r"^\| `([a-z-]+)` \| .*$", text, re.M)}
    assert "`placement: <row id>`" in rows["feature"] and "`profile silent: <what is missing>`" in rows["feature"]
    assert "A new project has a confirmed profile before its first code." in rows["project-or-release"]
    for kind in ("documentation", "review-only"):
        assert "profile" not in rows[kind].lower(), kind
    overlay = _read(DEVKIT / "definition-of-done" / "references" / "project-overlay.md")
    assert "profile: <path> blob <id>" in overlay


def test_the_reference_is_stamped_listed_and_pinned_with_the_skill_text() -> None:
    assert _read(REFERENCE).startswith('---\nreviewed-against: "')
    assert "references/project-profile.md" in _read(DEVKIT / "_shared" / "SKILL.md")
    pinning = _read(DEVKIT / "definition-of-done" / "SKILL.md")
    assert "_shared/references/project-profile.md" in pinning and "profile-ref <blob>" in pinning


# ---- agenttalk's own profile -------------------------------------------------------------------------------------

def _table_rows(prefix: str) -> list[list[str]]:
    rows = []
    for line in _read(PROFILE).splitlines():
        if re.match(rf"\| {prefix}\d+ \|", line):
            rows.append([cell.strip() for cell in line.strip().strip("|").split("|")])
    return rows


def test_every_profile_row_has_a_status_and_a_source() -> None:
    for prefix, status_at, source_at in (("A", -2, -1), ("P", -2, -1), ("D", -2, -1)):
        rows = _table_rows(prefix)
        assert rows, prefix
        for row in rows:
            assert row[status_at] in STATUSES, row[0]
            assert row[source_at].startswith(SOURCES), row[0]
            if row[source_at].startswith("observed"):
                assert row[status_at] != "confirmed" or "reason" in _read(PROFILE), row[0]


def _modules() -> set[str]:
    found = set()
    for path in PACKAGE.rglob("*.py"):
        relative = path.relative_to(PACKAGE).with_suffix("")
        parts = relative.parts[:-1] if relative.name == "__init__" else relative.parts
        found.add(".".join(("agenttalk", *parts)))  # the root package itself is a module too
    return found


def _patterns() -> dict[str, list[str]]:
    # `__init__` in a row names the root package `agenttalk` itself.
    patterns = {}
    for row in _table_rows("A"):
        names = re.findall(r"`([^`]+)`", row[3])
        patterns[row[0]] = ["agenttalk" if name == "__init__" else "agenttalk." + name for name in names]
    return patterns


def _owners(module: str, patterns: dict[str, list[str]]) -> list[str]:
    best, owners = -1.0, []
    for area, names in patterns.items():
        for name in names:
            if name.endswith(".*"):
                base = name[:-2]
                length, hit = len(base), module == base or module.startswith(base + ".")
            else:
                length, hit = len(name) + 0.5, module == name
            if hit and length > best:
                best, owners = length, [area]
            elif hit and length == best:
                owners.append(area)
    return owners


def test_every_module_belongs_to_exactly_one_area_and_every_pattern_matches_something() -> None:
    patterns, modules = _patterns(), _modules()
    unplaced = sorted(m for m in modules if not _owners(m, patterns))
    ambiguous = sorted(m for m in modules if len(_owners(m, patterns)) > 1)
    assert unplaced == [], f"modules in no area: {unplaced}"
    assert ambiguous == [], f"modules in two areas with equal specificity: {ambiguous}"
    for area, names in patterns.items():
        for name in names:
            base = name[:-2] if name.endswith(".*") else name
            matches = any(m == base or (name.endswith(".*") and m.startswith(base + ".")) for m in modules)
            assert matches, f"{area}: {name}"


def test_the_root_package_has_an_exact_area_and_the_profile_counts_every_module() -> None:
    assert "agenttalk" in _modules()
    assert _owners("agenttalk", _patterns()) == ["A6"]
    stated = re.search(r"checked against the (\d+) modules", _read(PROFILE))
    assert stated and int(stated.group(1)) == len(_modules())


def test_the_most_specific_pattern_wins_for_the_shared_rules_module() -> None:
    assert _owners("agenttalk.wrapper.usage_park", _patterns()) == ["A12"]
    assert _owners("agenttalk.wrapper.run", _patterns()) == ["A5"]


def test_every_known_violation_names_a_dependency_row_and_two_modules() -> None:
    text = _read(PROFILE)
    section = text.split("## Today's known violations", 1)[1].split("## Reader note", 1)[0]
    dependency_ids = {row[0] for row in _table_rows("D")}
    violations = [[c.strip() for c in line.strip().strip("|").split("|")]
                  for line in section.splitlines() if re.match(r"\| \d+ \|", line)]
    assert violations
    for number, rule, importer, imported, *_ in violations:
        assert rule in dependency_ids, number
        assert importer.startswith("`") and imported.startswith("`") and importer != imported, number


def test_the_profile_carries_the_reader_note_and_the_exceptions_part() -> None:
    text = _read(PROFILE)
    assert "## Reader note" in text and "write for the least experienced person who could plausibly inherit it" in text
    assert "## Exceptions" in text


# ---- the project-setup wizard's additions to the format (slice 1) -------------------------------------------------

WIZARD = ROOT / "docs" / "PROJECT-SETUP-WIZARD.md"


def _template_map() -> str:
    pattern = r"<!-- project-setup:template-map -->\n```markdown\n(.*?)\n```"
    return re.search(pattern, _read(WIZARD), re.S).group(1)


def test_the_starting_map_template_is_the_998_format_with_the_x_rows_added() -> None:
    template = _template_map()
    for heading in ("## Areas", "## Where a new thing goes", "## Dependency rows", "## Today's known violations",
                    "## Reader note", "## Exceptions"):
        assert heading in template, heading
    rows = [[c.strip() for c in line.strip().strip("|").split("|")] for line in template.splitlines()
            if re.match(r"\| [APDX]\d+ \|", line)]
    assert {row[0] for row in rows} >= {"A1", "P1", "D1", "X1", "X2", "X3"}
    for row in rows:  # the same status and source words as agenttalk's own profile
        assert row[-2] in STATUSES and row[-1].startswith(SOURCES), row[0]


def test_the_skills_and_the_reference_carry_the_access_duty_and_the_reference_stays_current() -> None:
    for skill in ("craft-code", "review-code", "definition-of-done"):
        text = " ".join(_read(DEVKIT / skill / "SKILL.md").split())
        assert "access: not applicable: <true reason>" in text, skill
        assert "an entry point or a way to reach data" in text, skill
    reference = " ".join(_read(REFERENCE).split())
    for words in ("X1", "X2", "X3", "`target: T<n> blob <id>`", "The access duty needs no profile",
                  "never \"none, deliberately\" for access"):
        assert words in reference, words
    version = re.search(r'^version = "(\d+)\.(\d+)', _read(ROOT / "pyproject.toml"), re.M)
    assert f'reviewed-against: "{version.group(1)}.{version.group(2)}"' in reference  # the stamp moves with the package


def test_the_reference_gives_one_answer_about_which_rule_wins_for_new_code() -> None:
    reference = " ".join(_read(REFERENCE).split())
    general = "conventions win over the profile, except that for new code a confirmed placement or dependency row wins"
    detail = "For new code a confirmed placement or dependency row wins over \"match the surrounding code\""
    assert general in reference and detail in reference
    assert "The code's own conventions win over the profile." not in reference  # the unqualified statement is gone
