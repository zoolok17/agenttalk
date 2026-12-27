"""The first-team instructions must give safe, usable choices."""

import os
import re
import shlex
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from agenttalk import cli
from agenttalk.store import Store

ROOT = Path(__file__).resolve().parents[1]
README = (ROOT / "README.md").read_text(encoding="utf-8")
BRIEF = (ROOT / "docs/LEAD-SETUP-BRIEF.md").read_text(encoding="utf-8")
PWSH = shutil.which("pwsh")


def find_sh() -> str | None:
    """A POSIX sh: on Windows the one that comes with Git, never WSL's."""
    if sys.platform != "win32":
        return shutil.which("sh")
    git = shutil.which("git")
    parents = list(Path(git).parents)[:3] if git else []
    return next((str(p / "bin" / "sh.exe") for p in parents if (p / "bin" / "sh.exe").is_file()), None)


SH = find_sh()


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
    step_2c = flat(BRIEF.split("### 2c.", 1)[1].split("-m agenttalk init", 1)[0])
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
    assert "let every signed-in user change files on another drive" in text


def code_block(after: str, until: str, language: str, holding: str) -> str:
    part = BRIEF.split(after, 1)[1].split(until, 1)[0]
    [block] = [code for code in re.findall(rf"```{language}\n(.*?)```", part, re.S) if holding in code]
    return block


def run(command: list[str], **env: str) -> str:
    done = subprocess.run(command, capture_output=True, text=True, timeout=120, env={**os.environ, **env})  # noqa: S603
    assert done.returncode == 0, done.stdout + done.stderr
    return done.stdout


def store_check(language: str, team: Path, elsewhere: Path) -> str:
    """Step 2c's look for a store, run as written, in a shell whose AGENTTALK_ROOT names another folder."""
    block = code_block("### 2c.", "### 2d.", language, "STORE FOUND")
    if language == "powershell":
        command, value = [PWSH, "-NoProfile", "-NonInteractive", "-Command"], str(team).replace("'", "''")
    else:
        command, value = [SH, "-c"], team.as_posix().replace("'", "'\\''")  # the brief's spelling for sh
    return run([*command, block.replace("<team>", value)], AGENTTALK_ROOT=str(elsewhere))


def test_the_brief_gives_sh_its_own_spelling_of_an_apostrophe():
    text = section(BRIEF, "## How to use this brief", "## Run the first-team wizard")
    assert "in powershell, write each single quote inside it twice" in text
    assert "in sh, write each one as `'\\''`" in text


@pytest.mark.parametrize("language", ["powershell", "sh"])
def test_step_2c_finds_a_store_although_agenttalk_root_names_another_folder(language, tmp_path):
    if not (PWSH if language == "powershell" else SH):
        pytest.skip(f"no {language} here")
    team = tmp_path / "O'Brien's team"
    (team / ".agenttalk").mkdir(parents=True)
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    shown = str if language == "powershell" else Path.as_posix
    for folder in (team, team / "not" / "there yet"):
        assert f"STORE FOUND in {shown(team)}" in store_check(language, folder, elsewhere).splitlines(), folder
    fresh = store_check(language, elsewhere / "new team", elsewhere)
    assert f"no store in {shown(elsewhere)}" in fresh.splitlines()
    assert f"STORE FOUND in {shown(elsewhere)}" not in fresh


def test_step_2c_says_what_does_not_prove_a_new_store():
    text = section(BRIEF, "### 2c.", "### 2d.")
    assert "agenttalk_root" in text and "is no proof" in text and "the store's owner" in text


@pytest.mark.skipif(not PWSH, reason="the Windows script needs PowerShell 7")
def test_the_windows_script_starts_the_codex_it_names_and_finds_a_portable_git(tmp_path):
    script = code_block("### 5b.", "### 5c.", "powershell", "function Start-Seat").split("function Q(", 1)[0]
    portable = tmp_path / "portable git"
    portable.mkdir()
    line = "# $env:PATH = '<portable Git folder>;' + $env:PATH"
    assert line in script
    script = script.replace(line, line[2:]).replace("<portable Git folder>", str(portable))
    script = script.replace("<env>", str(tmp_path))
    file = tmp_path / "team" / "start-team.ps1"
    file.parent.mkdir()
    file.write_text(script + "\"codex=[$env:AGENTTALK_CODEX]\"; ($env:PATH -split ';')[0]\n", encoding="utf-8")
    out = run([PWSH, "-NoProfile", "-NonInteractive", "-File", str(file)], AGENTTALK_CODEX="C:/stale/codex.exe")
    assert out.splitlines()[-2:] == ["codex=[]", str(portable)], out


def test_the_unix_script_and_a_hand_start_drop_an_inherited_codex():
    script = code_block("### 5c.", "### 5d.", "sh", "start_seat()")
    assert "unset AGENTTALK_CODEX" in script.split("start_seat()", 1)[0]
    assert "agenttalk_codex" in section(BRIEF, "### 5a.", "### 5b.")
    assert "agenttalk_codex" in section(BRIEF, '"Not found" is not', "**Signed in")


def test_the_readme_asks_for_git_before_the_install_that_uses_it():
    text = flat(README.split("Give agenttalk its own Python environment", 1)[1].split("Windows (PowerShell):", 1)[0])
    assert "git --version" in text and "portable git" in text and "path" in text
