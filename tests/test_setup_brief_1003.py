"""The first-team instructions must give safe, usable choices."""

import re
import shlex
from pathlib import Path

from agenttalk import cli
from agenttalk.store import Store

ROOT = Path(__file__).resolve().parents[1]
README = (ROOT / "README.md").read_text(encoding="utf-8")
BRIEF = (ROOT / "docs/LEAD-SETUP-BRIEF.md").read_text(encoding="utf-8")


def section(text: str, start: str, end: str) -> str:
    return " ".join(text.split(start, 1)[1].split(end, 1)[0].lower().split())


def test_readme_offers_alternative_setup_routes():
    text = section(README, "## Get started", "Once the team runs")
    assert "choose one route" in text
    assert "manual" in text and "brief" in text and "do not also" in text
    tag = re.search(r"agenttalk\.git@(v\d+\.\d+\.\d+)", README).group(1)
    assert f"/blob/{tag}/docs/LEAD-SETUP-BRIEF.md" in README


def flat(text: str) -> str:
    return " ".join(text.lower().split())


BRIEF_FLAT = flat(BRIEF)
DECISION = "never change the existing lead, contact or roles"


def test_every_existing_team_entry_points_to_step_3():
    """The README and every wizard stop send a team that already exists to step 3, where the decision is."""
    readme = flat(README.split("## Get started", 1)[1].split("\n## ", 1)[0])
    assert "existing team, follow the brief's manual route (step 3)" in readme
    wizard = flat(BRIEF.split("## Run the first-team wizard", 1)[1].split("## Step 1.", 1)[0])
    entries = [wizard[m.start() : m.start() + 300] for m in re.finditer("existing team", wizard)]
    assert len(entries) >= 4
    for entry in entries:
        assert "(step 3)" in entry, entry


def test_the_existing_team_decision_comes_before_any_role_command():
    step_3 = BRIEF.split("## Step 3.", 1)[1]
    # at the very start of step 3, so a reader sent to "step 3" meets it before 3a and 3b
    start = flat(step_3.split("### 3a.", 1)[0])
    assert DECISION in start
    assert "which of steps 3 to 5 apply" in start
    assert "add only your own missing names with `roster add`" in start
    assert "do not overwrite" in start and "--root" in start and "w3" in start
    # 3b's role, contact and vendor commands are for a new team only
    before_commands = flat(step_3.split("### 3b.", 1)[1].split("```powershell", 1)[0])
    assert "new team only" in before_commands and "start of step 3" in before_commands
    assert "roster set-role" not in flat(step_3.split("### 3b.", 1)[0])
    # 2c sends a store that already exists there instead of running init
    step_2c = flat(BRIEF.split("### 2c.", 1)[1].split("```powershell", 1)[0])
    assert "start of step 3" in step_2c and "--force" in step_2c and "stop and ask your human" in step_2c


def test_advice_the_wizard_already_gives_is_written_once():
    assert BRIEF_FLAT.count(DECISION) == 1
    # the wizard's own sentences stay single; the manual route points to them
    for wizard_text in (
        "a separate user account is not isolation by itself",
        "never move or delete a store, and never use `init --force`",
        "`agenttalk wrap` cannot start a claude shim",
        "the version to install is the one in the readme's install line",
    ):
        assert BRIEF_FLAT.count(wizard_text) == 1, wizard_text
    assert BRIEF_FLAT.count("not proof of isolation") == 1
    assert BRIEF_FLAT.count("version against") == 1
    assert "w2" in section(BRIEF, "## How to use this brief", "## Run the first-team wizard")
    assert "how to use this brief" in section(BRIEF, "### 2a.", "```powershell")
    assert "w1a" in section(BRIEF, "### 5b.", "### 5c.")


def test_tools_are_available_in_the_launch_environment():
    text = section(BRIEF, '"Not found" is not', "**Signed in")
    for phrase in ("full path", "$codex", "--cli codex", "portable", "path", "start script", "git --version", "w1a"):
        assert phrase in text
    assert "`codex_bin`" in text and "%userprofile%\\.local\\bin" in text and "~/.local/bin" in text


def test_portable_git_path_examples_are_local_to_each_script():
    windows = BRIEF.split("### 5b.", 1)[1].split("### 5c.", 1)[0]
    unix = BRIEF.split("### 5c.", 1)[1].split("### 5d.", 1)[0]
    assert "$env:PATH = '<portable Git folder>;' + $env:PATH" in windows
    assert 'export PATH="<portable Git folder>:$PATH"' in unix


def test_separate_account_access_check_is_not_a_guarantee():
    assert "check in step 10" in section(BRIEF, "## Step 1.", "Then, **inside")
    text = section(BRIEF, "**Options to offer", "> **Tell your human:**")
    for phrase in ("w3", "inherited", "not proof of isolation"):
        assert phrase in text
    assert "do not change" in text


def test_current_release_comes_from_readme_and_record_stays_historical():
    text = section(BRIEF, "**Covers:**", "## Run the first-team wizard")
    assert "release tag" in text and "readme" in text and "--version" in text and "--help" in text
    assert "if it does not say `0.101.1`" not in text
    assert "older release" in text and "historical" in BRIEF.lower()
    assert "what this brief was checked against" in text


def test_documented_command_shapes_parse():
    parser = cli.build_parser()
    commands = BRIEF.split("### 2c.", 1)[1].split("Since 0.101.1", 1)[0]
    shown = re.findall(r"-m agenttalk (.+)", commands)
    init = parser.parse_args(shlex.split(shown[0]))
    status = parser.parse_args(shlex.split(shown[1]))
    assert init.path == "<team>" and init.agents == "lead,builder-1,builder-2,reviewer"
    assert status.root == "<team>"
    args = parser.parse_args(
        ["wrap", "--for", "reviewer", "--cli", "codex", "--loop", "--", "C:/tools with spaces/codex.exe"]
    )
    assert args.cmd[-1] == "C:/tools with spaces/codex.exe"


def test_init_existing_store_keeps_roster_and_rejects_nested(tmp_path, monkeypatch, capsys):
    monkeypatch.delenv("AGENTTALK_ROOT", raising=False)
    assert cli.main(["init", "--path", str(tmp_path), "--agents", "first", "--no-packs"]) == 0
    assert cli.main(["init", "--path", str(tmp_path), "--agents", "second", "--no-packs"]) == 0
    assert Store(tmp_path).load_config()["agents"] == ["first"]
    child = tmp_path / "child"
    assert cli.main(["init", "--path", str(child), "--agents", "second", "--no-packs"]) == 2
    assert not (child / ".agenttalk").exists()
    capsys.readouterr()


def test_quick_setup_does_not_lead_into_a_second_store():
    """The #1003 collision: a newcomer ran Quick setup's `init --here` and then the brief's `init`."""
    text = flat(README.split("### Initialize a project", 1)[1].split("```powershell", 1)[0])
    assert "if your assistant sets up the team from the brief, skip this" in text


def test_the_brief_says_which_route_a_reader_takes():
    text = section(BRIEF, "## How to use this brief", "## Run the first-team wizard")
    assert "take one route" in text
    assert "windows with powershell 7" in text and "run the first-team wizard" in text
    assert "linux or macos" in text and "manual route" in text
    assert "team that already exists" in text and "step 3" in text


def test_the_account_check_says_why():
    text = section(BRIEF, "**Options to offer", "> **Tell your human:**")
    assert "every signed-in user can change" in text
