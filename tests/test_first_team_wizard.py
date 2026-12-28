"""#866 slice 1: the first-team wizard in the lead set-up brief.

The wizard is a conversation the lead runs from `docs/LEAD-SETUP-BRIEF.md`, section "Run the first-team wizard". These
tests treat that section as the program the lead follows: they take its command lines, tables, templates and rules out
of the text, fill the placeholders, and run the real commands in throwaway stores (and, on Windows, the real start
script with the real `agenttalk wrap` and a stand-in assistant). A rule removed from the text makes the lead below
stop following it, so the planted faults of the plan are faults in the text that these tests catch.

The numbered groups follow the plan's slice 1 tests (revision 9 on #866): 1 the command lines, 2 the walk-through,
3 an existing store (refused: W8 builds only in a new or empty team folder), 4 a store above the team folder, 5 the
launch lines, 6 stop, report and hand over,
7 the documentation, 9 which assistants the person has.
"""

from __future__ import annotations

import ctypes
import functools
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import time
from pathlib import Path, PurePosixPath, PureWindowsPath

import pytest

from agenttalk import cli
from agenttalk import acceptance_registry, work_tags
from agenttalk.git_index_safety import GIT_REPOSITORY_OVERRIDES
from agenttalk.store import RESERVED_NEW_AGENT_NAMES, Store, refuse_reserved_new_agent_name, validate_agent_name

REPO = Path(__file__).resolve().parents[1]
BRIEF = REPO / "docs" / "LEAD-SETUP-BRIEF.md"
README = REPO / "README.md"
STUB_CLI = Path(__file__).parent / "support" / "stub_cli.py"
PREFIX = "& $env:AGENTTALK_PY -I -m agenttalk"
WINDOWS_PWSH = sys.platform == "win32" and shutil.which("pwsh") is not None
LABEL = "Instructions for assistants; not a technical restriction."
STOP_IF = (
    "> Stop if ordinary set-up needs a seat to widen its own permissions, overwrites project rules, or grows into "
    "machine provisioning or a supervisor replacement."
)
# The rules the lead below follows only while the text states them.
RULE_SEAT_CHECK = (
    "Before each seat's `roster add`, check the roster you read: if a seat of that\nname exists with another role or "
    "group, or is active, stop and explain."
)
RULE_FILES = "**Write only files that do not exist yet.**"
# Claude Code reads every CLAUDE.md above its working folder: an instruction file above the seats is read by them too.
RULE_LEAD_FOLDER = "your own block as the instruction file in your own folder, `<team>\\lead`"
INSTRUCTION_FILES = ("CLAUDE.md", ".claude\\CLAUDE.md", "CLAUDE.local.md", "AGENTS.md", "AGENTS.override.md")
RULE_MODES = "**The wizard offers only these modes:**"
RULE_FOLDER_CHECK = "**Before anything else, check the folders.**"
RULE_BUILD_EXIT = "**Each command must exit 0.**"
RULE_NEW_FOLDER = "**the team folder must be new or empty:**"
NOT_EMPTY = "The team folder is not empty"
RULE_DEFAULT_FOLDERS = "this wizard offers no other folders"
RULE_W3_ASK = "**If your human said no in W1, ask again here.**"
RULE_UNIQUE_NAMES = "**Every name must be its own:**"
RULE_ONE_REVIEWER = "**One reviewer, at least one builder.**"
ROLES = {"builder": "builders", "reviewer": "reviewers"}
# The owner's ten questions and defaults (plan revision 9, section 1.3), word for word.
QUESTIONS = [
    (
        "How large is the team?",
        "A lead, 2 builders and 1 reviewer. The reviewer uses the other tool than the builders "
        "when both Claude and Codex are available",
    ),
    ("How freely may agents talk to each other?", "Directly at decision points, with the lead copied"),
    (
        "What may agents do without asking?",
        "Build, test and review inside the team's folders. Ask first before "
        "installs, sign-ins, spending money, deleting anything but their own leftovers, publishing or merging",
    ),
    (
        "How much of the computer may they use?",
        "At most one heavy test run at a time; nothing heavy starts below a free-memory floor (3 GB)",
    ),
    ("When may they work?", "Any time; lighter while the person is at the computer; big runs preferably at night"),
    (
        "Usage limits?",
        "Above 60% of the weekly allowance: important work only. Above 80%: urgent only. At 90%: stop and "
        'tell the person. Optional daily cap (for example "stop at 80% of daily usage")',
    ),
    ("Paid extras (cloud machines, paid models)?", "None unless the person allows them, then with a monthly cap"),
    (
        "How do agents reach the person?",
        "In the terminal; optionally phone notifications for urgent things and one daily summary",
    ),
    (
        "Working rules?",
        'On: a worth-doing check before big work, review by the other tool, a written "done" check, '
        "agents clean up their own leftovers",
    ),
]
ASSISTANTS_QUESTION = "Which assistants will the team use?"


# ------------------------------------------------------------------ reading the wizard out of the brief


def _section() -> str:
    return _section_of(BRIEF.read_text(encoding="utf-8"))


@functools.lru_cache(maxsize=4)
def _section_of(text: str) -> str:
    match = re.search(r"^## Run the first-team wizard\n(.*?)(?=^## Step 1\. )", text, re.M | re.S)
    assert match, "the brief has no 'Run the first-team wizard' section"
    return match.group(1)


def _block(name: str) -> str:
    match = re.search(rf"<!-- wizard:{re.escape(name)} -->\n```[a-z]*\n(.*?)\n```", _section(), re.S)
    assert match, f"the wizard section has no {name} block"
    return match.group(1)


def _lines(name: str) -> list[str]:
    return [line for line in _block(name).splitlines() if line.strip()]


def _table(name: str) -> list[dict]:
    match = re.search(rf"<!-- wizard:{re.escape(name)} -->\n((?:\|.*\n)+)", _section())
    assert match, f"the wizard section has no {name} table"
    rows = [[cell.strip() for cell in line.strip().strip("|").split("|")] for line in match.group(1).splitlines()]
    head, body = rows[0], rows[2:]
    return [dict(zip(head, row, strict=True)) for row in body]


def _prose() -> str:
    """The section's text with its code blocks left out, lines joined."""
    return _prose_of(_section())


@functools.lru_cache(maxsize=4)
def _prose_of(section: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"```.*?```", "", section, flags=re.S))


def _fill(text: str, values: dict) -> str:
    for key, value in values.items():
        text = text.replace(f"<{key}>", value)
    return text


def _ps_words(line: str) -> list[str]:
    """The words of a filled PowerShell command line, as PowerShell reads them: bare words, and single-quoted strings in
    which '' is one quote. A double-quoted string is refused: PowerShell would run a $(...) or read a $ inside it."""
    words, i = [], 0
    while i < len(line):
        if line[i].isspace():
            i += 1
            continue
        word = ""
        while i < len(line) and not line[i].isspace():
            assert line[i] != '"', f"a double-quoted string in {line!r}"
            if line[i] == "'":
                end = i + 1
                while True:
                    end = line.index("'", end)
                    if line[end + 1 : end + 2] != "'":
                        break
                    end += 2
                word += line[i + 1 : end].replace("''", "'")
                i = end + 1
            else:
                word += line[i]
                i += 1
        words.append(word)
    return words


def _argv(line: str, values: dict) -> list[str]:
    filled = _fill(line, _script_values(values))
    assert filled.startswith(PREFIX), filled
    rest = _ps_words(filled[len(PREFIX) :])
    assert not [part for part in rest if re.search(r"<[a-z][^>]*>", part)], f"a placeholder is left in {filled!r}"
    return rest


def _cli(capsys, argv: list[str]) -> tuple[int, str]:
    capsys.readouterr()
    try:
        rc = cli.main(argv)
    except SystemExit as exc:  # argparse refusals
        rc = exc.code if isinstance(exc.code, int) else 2
    captured = capsys.readouterr()
    return rc, captured.out + captured.err


# A value a person gives or the wizard finds may hold anything Windows allows in a folder name. Between double quotes
# PowerShell would run the $(...), read $m as a variable and `t as a tab; between single quotes it is text.
# Short on purpose (ni is New-Item's own alias): a team folder named with it stays at least 20 characters inside the
# length rule on the Windows CI test folder (#1011 item 13: 88 characters; the longest such team is 109).
CANARY = "zc"  # the file the $(...) would make if a value ever ran
HOSTILE = f"[1] $(ni {CANARY})`t $m'"


# --- the whole guide: every PowerShell example that takes a filled-in value (the maintainers' final read) ------------

PLACEHOLDER = re.compile(r"<([A-Za-z][^<>\n]*)>")
# Placeholders that stand for a path or free text: never bare in PowerShell code, always between single quotes.
PATH_LIKE = {
    "team",
    "env",
    "git",
    "claude",
    "codex",
    "full path of claude.exe",
    "reason",
    "folder",
    "clone",
    "rules folder",
    "codex seat folder",
    "agenttalk python",
    "seat folder",
}
# Inline commands in the guide's prose that a person can run in PowerShell. Permission-rule spellings (`Bash(...)`,
# `"<py>" -I -m agenttalk`) and sh-only lines (`export`, `chmod`, `python3`) are not commands of this kind.
INLINE_COMMANDS = ("agenttalk ", "& ", "git ", "$env:", "python ", "claude ", ".\\", "Set-", "New-", "Start-", "--root")


def _ps_pieces(code: str) -> list[tuple[str, str]]:
    """PowerShell code cut into (kind, text): kind ' for a single-quoted string ('' is one quote), " for a
    double-quoted one (` escapes, "" is one quote), and - for everything else. Comments are left out. A placeholder's
    name is not code: a quote mark in it (<the seat's folder>) is dropped first."""
    code = PLACEHOLDER.sub(lambda m: "<" + m.group(1).replace("'", "").replace('"', "") + ">", code)
    pieces, i, n, bare = [], 0, len(code), ""
    while i < n:
        c = code[i]
        if c == "#" and (i == 0 or code[i - 1] in " \t\n"):
            end = code.find("\n", i)
            i = n if end < 0 else end
        elif c == "'" or c == '"':
            j = i + 1
            while True:
                assert j < n, f"an unclosed string in {code!r}"
                if c == '"' and code[j] == "`":
                    j += 2
                elif code[j] != c:
                    j += 1
                elif code[j + 1 : j + 2] == c:
                    j += 2
                else:
                    break
            pieces += [("-", bare), (c, code[i + 1 : j])]
            bare, i = "", j + 1
            continue
        elif c == "`":
            bare, i = bare + code[i : i + 2], i + 2
            continue
        else:
            bare += c
        i += 1
    return [*pieces, ("-", bare)]


def _guide_powershell() -> list[tuple[int, str]]:
    """Every PowerShell block of the whole guide (also one indented in a list), with the line it starts on."""
    text = BRIEF.read_text(encoding="utf-8")
    return [
        (text[: m.start()].count("\n") + 2, re.sub(rf"(?m)^{m.group(1)}", "", m.group(2)))
        for m in re.finditer(r"^([ \t]*)```powershell\n(.*?)^\1```", text, re.M | re.S)
    ]


def _guide_inline_commands() -> list[tuple[int, str]]:
    text = re.sub(
        r"^([ \t]*)```.*?^\1```",
        lambda m: "\n" * m.group(0).count("\n"),
        BRIEF.read_text(encoding="utf-8"),
        flags=re.M | re.S,
    )
    return [
        (number, span)
        for number, line in enumerate(text.splitlines(), 1)
        for span in re.findall(r"`([^`\n]+)`", line)
        if PLACEHOLDER.search(span) and span.startswith(INLINE_COMMANDS)
    ]


def test_1_no_filled_value_goes_between_double_quotes_anywhere_in_the_guide() -> None:
    loose = []
    blocks = {start for start, _code in _guide_powershell()}
    for start, code in _guide_powershell() + _guide_inline_commands():
        for kind, text in _ps_pieces(code):
            names = PLACEHOLDER.findall(text)
            if kind == '"' and names:
                loose.append(f'{start}: "{text}"')
            # a path left bare in a block; prose may name a command's shape (`git -C <folder> ...`) bare
            if kind == "-" and set(names) & PATH_LIKE and start in blocks:
                loose.append(f"{start}: bare {sorted(set(names) & PATH_LIKE)}")
    assert not loose, loose
    assert RULE_QUOTES in _prose()
    # the rule is stated where the manual route begins too, not only in the wizard
    assert (
        "Put a filled-in value between single quotes"
        in BRIEF.read_text(encoding="utf-8").split("## Run the first-team wizard")[0]
    )


# Stand-ins for every program the guide's PowerShell runs: each records its name, the folder it ran in and its
# arguments, one per line, and runs nothing. A function wins over a cmdlet or program of the same name, and an alias
# named by a full path wins over the program at that path.
STAND_IN_PRELUDE = r"""
function global:Save-Call([string]$Name, [object[]]$Arguments) {
    $lines = @("CALL $Name", "CWD $((Get-Location).Path)") + @($Arguments | ForEach-Object { "ARG $_" })
    [System.IO.File]::AppendAllLines($env:CALL_LOG, [string[]]$lines)
}
function global:Invoke-StandIn { Save-Call $MyInvocation.InvocationName $args }
function global:python { Save-Call 'python' $args }
function global:Start-Process {
    param($FilePath, $ArgumentList, $WorkingDirectory, $WindowStyle, $RedirectStandardOutput, $RedirectStandardError,
        [switch]$PassThru, [switch]$Wait)
    $places = @($WorkingDirectory, $RedirectStandardOutput, $RedirectStandardError)
    Save-Call 'Start-Process' (@($FilePath) + @($ArgumentList) + $places)
    [pscustomobject]@{ Id = 999999 }
}
function global:Get-CimInstance { }
function global:Stop-Process { Save-Call 'Stop-Process' $args }
# a fragment of the step-5b script calls that script's own functions
function global:Start-Seat { Save-Call 'Start-Seat' $args }
# and the cmdlets that write into a file: recorded, not run (New-Item stays real: it makes the canary)
function global:Add-Content { Save-Call 'Add-Content' $args }
function global:Out-File { Save-Call 'Out-File' $args }
function global:Q([string]$s) { '"' + $s + '"' }
# the start line runs the script in a new PowerShell 7
function global:pwsh { Save-Call 'pwsh' $args }
$env:AGENTTALK_PY = 'Invoke-StandIn'
"""


def _quoted(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


@pytest.mark.skipif(not WINDOWS_PWSH, reason="the guide's PowerShell examples are checked on Windows")
def test_1_no_powershell_example_of_the_guide_runs_a_filled_value(tmp_path) -> None:
    """Every PowerShell block of the whole guide that takes a filled-in value, filled with folders and a reason that
    hold $(...), $m, a backquote, brackets and an apostrophe, and run by the real PowerShell with stand-ins for every
    program: no canary appears, and each value reaches its command exactly as given."""
    team = tmp_path / f"t {HOSTILE}"
    team.mkdir(parents=True)  # new and empty, as W8 requires
    tools = tmp_path / f"tools {HOSTILE}"
    paths = {
        "team": str(team),
        "env": str(tmp_path / f"e {HOSTILE}"),
        "agenttalk python": str(tmp_path / f"py {HOSTILE}" / "python.exe"),
        "git": str(tools / "git.exe"),
        "claude": str(tools / "claude.exe"),
        "full path of claude.exe": str(tools / "claude.exe"),
        "codex": str(tools / "codex.exe"),
        "rules folder": str(tmp_path / f"rules {HOSTILE}"),
        "codex seat folder": str(team / "seats" / "codex-rev"),
        "seat folder": str(tmp_path / f"seat {HOSTILE}"),
    }
    names = {
        "lead": "claude-lead",
        "seat": "claude-dev-1",
        "name": "claude-dev-1",
        "role": "builder",
        "group": "builders",
        "vendor": "anthropic",
        "mode": "auto",
        "claude seat": "claude-dev-1",
        "codex seat": "codex-rev",
        "tag": "v0.0.0",
        "full commit id": "0123456789abcdef0123456789abcdef01234567",
        "reason": f"paused {HOSTILE}",
        "short-stable-name": "a-lesson",
        "request id or commit": "tk-0123456789ab",
        "tag1,tag2": "shell,start-script",
        "a date about 30 days from now, YYYY-MM-DD": "2027-01-04",
        "a date about 6 months from now, YYYY-MM-DD": "2027-06-04",
        "word": "shell",
        "key": "a-lesson",
    }
    commands = [paths["git"], paths["claude"], paths["codex"], paths["env"] + r"\Scripts\python.exe"]
    commands.append(paths["agenttalk python"])
    commands.append(paths["team"] + r"\start-team.ps1")
    prelude = tmp_path / "prelude.ps1"
    prelude.write_text(
        STAND_IN_PRELUDE
        + "".join(  # one stand-in per program path, which records that path (the call itself shows only "&")
            f"function global:Invoke-StandIn{i} {{ Save-Call {_quoted(c)} $args }}\n"
            f"Set-Alias -Name {_quoted(c)} -Value Invoke-StandIn{i} -Scope Global\n"
            for i, c in enumerate(commands)
        ),
        encoding="utf-8",
    )
    ran, problems = [], []
    for start, code in _guide_powershell():
        used = {name for kind, text in _ps_pieces(code) for name in PLACEHOLDER.findall(text)}
        if not used:
            continue  # takes no filled-in value
        unknown = used - set(paths) - set(names)
        assert not unknown, (start, unknown)
        values, hostile = {**paths, **names}, HOSTILE
        if "'The folders do not overlap: '" in code:  # W8's folder check refuses a [ or ] in the team's paths first
            hostile = HOSTILE.replace("[1] ", "")
            values["team"] = str(tmp_path / f"t {hostile}")
            values["seat folder"] = str(tmp_path / f"seat {hostile}")
            _room_for(values["team"], [names["seat"]], names["lead"])  # the block's length rule, before its last line
        filled = _fill(code, {key: value.replace("'", "''") for key, value in values.items()})
        # beside the team folder: W8 builds only in a new or empty one, and the scripts carry its path written in
        block = tmp_path / f"block-{start}.ps1"
        if "start-team.lock" in code:
            (team / ".agenttalk").mkdir(exist_ok=True)  # the start script runs after W8 made the store
            Path(paths["seat folder"]).mkdir(exist_ok=True)  # and the seat's folder
        block.write_text(filled, encoding="utf-8")
        log = tmp_path / f"calls-{start}.log"
        log.write_text("", encoding="utf-8")
        work = tmp_path / f"work-{start}"
        work.mkdir()
        run = subprocess.run(
            [
                "pwsh",
                "-NoProfile",
                "-NonInteractive",
                "-Command",
                f". {_quoted(str(prelude))}; & {_quoted(str(block))}",
            ],
            cwd=work,
            env={**_script_env(tmp_path), "CALL_LOG": str(log)},  # noqa: S603
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=120,
        )
        calls = log.read_text(encoding="utf-8") + run.stdout  # a block that runs no program shows its values itself
        ran.append(start)
        mangled = [line for line in calls.splitlines() if f"(ni {CANARY})" in line and hostile not in line]
        if mangled or hostile not in calls:
            problems.append(f"block at line {start}: {mangled or 'no filled value reached a command'}\n{run.stderr}")
    canaries = [str(p) for p in tmp_path.rglob(f"{CANARY}*")]
    assert not canaries and not (REPO / CANARY).exists(), canaries
    assert not problems, problems
    assert len(ran) == 27, ran  # every block of the guide that takes a value (29 blocks, 2 take none)


@pytest.mark.skipif(not WINDOWS_PWSH, reason="the wizard's commands are PowerShell; checked on Windows")
def test_1_a_filled_value_is_never_read_as_powershell(tmp_path) -> None:
    """Every wizard line that takes a value, filled with folder names and a reason that hold $(...), $m, a
    backquote, brackets and an apostrophe, and run by the real PowerShell: nothing in a value runs, and each command
    gets exactly the value given."""
    tools = _stand_ins(tmp_path / f"tools {HOSTILE}", dict.fromkeys(STAND_IN, "answers"))
    team = tmp_path / f"t {HOSTILE}"
    _room_for(team, ["claude-dev-1"], "claude-lead")  # the store's files need the room the length rule keeps
    team.mkdir()
    (team / "start-team.ps1").write_text("Write-Output 'START STAND-IN RAN'\n", encoding="utf-8")
    reason = f"paused {HOSTILE}"
    values = {
        **{name: str(tools / f"{name}.cmd") for name in STAND_IN},
        "team": str(team),
        "lead": "claude-lead",
        "seat": "claude-dev-1",
        "role": "builder",
        "group": "builders",
        "vendor": "anthropic",
        "reason": reason,
    }
    lines = [line for line in _lines("detect") if "<" in line]
    lines += [line for line in _lines("build") if "install-skills" not in line and "--role lead" not in line]
    lines += [line for line in _lines("facts") if "doctor" not in line]
    lines += _lines("release") + _lines("status") + _lines("start")
    script = tmp_path / "lines.ps1"
    script.write_text("\n".join(_fill(line, _script_values(values)) for line in lines) + "\n", encoding="utf-8")
    work = tmp_path / "work"
    work.mkdir()
    env = {**_script_env(tmp_path), "AGENTTALK_PY": sys.executable, "PYTHONUTF8": "1"}
    run = subprocess.run(
        ["pwsh", "-NoProfile", "-NonInteractive", "-File", str(script)],  # noqa: S603
        cwd=work,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=300,
    )
    out = run.stdout + run.stderr
    assert not [str(p) for p in tmp_path.rglob(f"{CANARY}*")] and not (REPO / CANARY).exists(), out
    for version in STAND_IN.values():
        assert version in out, out
    assert re.search(rf"^root:\s+{re.escape(str(team))}$", out, re.M), out  # Set-Location went to the exact folder
    assert (team / ".agenttalk").is_dir() and "claude-dev-1" in _roster(team)["agents"], out
    released = [m for m in Store(team).messages_for("claude-dev-1") if m.kind == "release"]
    assert [m.body for m in released] == [reason], out
    assert "START STAND-IN RAN" in out, out


def _location(line: str, team: Path) -> str:
    """The folder a Set-Location line of the wizard goes to: its last word, filled."""
    return _ps_words(_fill(line, _script_values({"team": str(team)})))[-1]


def _seat_line(status: str, seat: str) -> str:
    for line in status.splitlines():
        parts = line.split()
        if parts and parts[0] == seat:
            return line
    raise AssertionError(f"status shows no line for {seat}:\n{status}")


def _roster(team: Path) -> dict:
    return Store(team).load_config() if (team / ".agenttalk").is_dir() else {}


def _config_bytes(team: Path) -> bytes:
    return Store(team).config_path.read_bytes()


# ------------------------------------------------------------------ the lead, following the wizard's text


class Lead:
    """Runs the wizard's command lines, in the text's order, under the text's rules, and records what it ran."""

    def __init__(
        self,
        capsys,
        team: Path,
        skills: Path,
        *,
        shape: dict | None = None,
        mode: str = "auto",
        folders: dict | None = None,
        companies: dict | None = None,
        table_confirmed: bool = True,
    ):
        self.capsys, self.team, self.skills, self.mode = capsys, team, skills, mode
        # W6's model-company table: the person's answers (by default the proposed ones), confirmed explicitly or not
        self.companies, self.table_confirmed = companies or {}, table_confirmed
        self.folders = {seat: str(folder) for seat, folder in (folders or {}).items()}  # W6: folders the person gave
        self.answers: list[str] = []  # what the lead told the person instead of doing what was asked
        self.shape = shape or _table("shapes")[0]
        names = [name.strip() for name in self.shape["Seats"].split(",")]
        self.lead, self.seats = names[0], names[1:]
        self.ran: list[list[str]] = []
        self.git: list[list[str]] = []  # the Git commands of W8's Codex-folder step, as run
        self.looked: list[str] = []  # W8's lookups inside the team folder, in order: the lead's own and the spy's
        self.spy_env: dict | None = None  # with LOOKUP_LOG set: W8's folder check runs under LOOKUP_SPY
        self.check_stand_ins = ""  # more stand-ins for W8's folder check under the spy (a stubbed drive list)
        self.temp = team.parent / "temp"  # W8's folder check runs with this temporary folder, beside the team folder
        self.temp.mkdir(exist_ok=True)
        self.renamed_after_build = False  # a team folder that got a [ or ] after W8: only the start script can see it
        self.long_ok = False  # True only in the length rule's own test: elsewhere a length stop skips (_too_long)
        self.git_path = GIT  # W1's full path of Git, as the lead fills <git>
        self.env_changes: dict = {}  # the lead's terminal differs from the tests' own (None: the variable is not set)
        self.trials = 0  # how often W8's Git trial ran

    def role(self, seat: str) -> str:
        return "reviewer" if seat == self.shape["Reviewer"] else "builder"

    def folder(self, seat: str) -> Path:
        return Path(self.folders.get(seat, self.team / "seats" / seat))

    def folder_check(self) -> tuple[int, str]:
        """W8's folder check, run by the real PowerShell with every seat's folder (one line per seat). With `spy_env`
        it runs under LOOKUP_SPY, and the folders it looked up are added to `looked`."""
        folders = {seat: self.folders.get(seat, str(self.folder(seat))) for seat in self.seats}
        if self.spy_env is None:
            return _folder_check(self.team, folders, env=self.terminal_env(), long_ok=self.long_ok, lead=self.lead)
        before = "; ".join(part for part in (LOOKUP_SPY, self.check_stand_ins) if part)
        code, out = _folder_check(self.team, folders, before, self.spy_env, long_ok=self.long_ok, lead=self.lead)
        log = Path(self.spy_env["LOOKUP_LOG"])
        self.looked += _lookups(log)
        log.unlink(missing_ok=True)
        return code, out

    def terminal_env(self) -> dict:
        """The lead's terminal: the tests' environment with the temporary folders beside the team folder, and
        `env_changes` on top. PATHEXT too: without it PowerShell does not run subst.exe, and the TEMP check refuses."""
        pathext = os.environ.get("PATHEXT") or ".COM;.EXE;.BAT;.CMD"
        env = {**os.environ, "PATHEXT": pathext, "TEMP": str(self.temp), "TMP": str(self.temp), **self.env_changes}
        return {name: value for name, value in env.items() if value is not None}

    def git_trial(self) -> tuple[int, str]:
        """W8's Git trial, filled with the lead's Git and run by the real PowerShell in the lead's terminal."""
        self.trials += 1
        script = _fill(_block("git-trial"), _script_values({"git": self.git_path}))
        command = f"try {{ {script} }} catch {{ [Console]::Error.WriteLine($_.Exception.Message); exit 1 }}"
        run = subprocess.run(  # noqa: S603
            ["pwsh", "-NoProfile", "-NonInteractive", "-Command", command],
            capture_output=True,
            text=True,
            timeout=120,
            env=self.terminal_env(),
        )
        return run.returncode, run.stdout + run.stderr

    def look(self, path: Path) -> Path:
        """A lookup the lead makes itself inside the team folder, recorded in `looked`."""
        self.looked.append(str(path))
        return path

    def company(self, seat: str) -> str:
        """What W8 records for a seat: the person's answer, or `unverified` when the answer is not one of the labels."""
        answer = self.companies.get(seat, _proposed(seat))
        return answer if answer in work_tags.MODEL_VENDORS or RULE_UNSURE not in _prose() else "unverified"

    def values(self, **more) -> dict:
        return {"team": str(self.team), "lead": self.lead, "vendor": self.company(self.lead), **more}

    def run(self, line: str, **more) -> tuple[int, str]:
        argv = _argv(line, self.values(**more))
        if argv[:1] == ["install-skills"]:
            argv += [
                "--claude-dir",
                str(self.skills / "claude"),
                "--codex-dir",
                str(self.skills / "codex"),
                "--claude-skills-dir",
                str(self.skills / "claude-skills"),
                "--codex-skills-dir",
                str(self.skills / "codex-skills"),
            ]
        self.ran.append(argv)
        return _cli(self.capsys, argv)

    def files(self) -> dict[Path, str]:
        companies = {seat: self.company(seat) for seat in [self.lead, *self.seats]}
        folders = {s: self.folder(s) for s in self.seats}
        return _render_files(self.team, self.shape, self.mode, folders=folders, companies=companies)

    def walk(self) -> str:
        """W8, then W13's files. Returns what the lead reports."""
        if RULE_UNIQUE_NAMES in _prose():  # W6, before the plan
            seen: dict[str, str] = {}
            for name in [self.lead, *self.seats]:
                try:
                    validate_agent_name(name)
                except ValueError:
                    return f"stop: {name} is not a valid seat name"
                if name.casefold() in seen:
                    return f"stop: {seen[name.casefold()]} and {name} are the same name"
                seen[name.casefold()] = name
                if RULE_RESERVED_NAMES in _prose():
                    try:
                        refuse_reserved_new_agent_name(name)  # what roster add applies, after W8 made the store
                    except ValueError:
                        return f"stop: {name} is a name agenttalk keeps for itself"
                if RULE_PORTABLE in _prose() and _not_portable(name):
                    return f"stop: {name} is a name Windows may read as a device or shorten"
            odd = [part for part in self.team.parts[1:] if RULE_PORTABLE in _prose() and _not_portable(part)]
            if odd:
                return f"stop: the team folder's path has a part Windows may read as a device or shorten: {odd[0]}"
        if RULE_COMPANY_TABLE in _prose() and not self.table_confirmed:  # W6: never by "accept all defaults"
            return "stop: the model-company table needs your human's own explicit yes"
        if RULE_ONE_REVIEWER in _prose():  # W4: the team size the person asked for
            reviewer = self.shape.get("Reviewer")
            builders = [seat for seat in self.seats if seat != reviewer]
            if reviewer not in self.seats or not builders:
                return "stop: the wizard builds a team with exactly one reviewer and at least one builder"
        offered = _offered_modes()
        claude_seats = [seat for seat in self.seats if not seat.startswith("codex")]
        if claude_seats and offered is not None and self.mode.lower() not in [m.lower() for m in offered]:
            return f"stop: the wizard offers only {', '.join(offered)}"
        if RULE_PATH_LENGTH in _prose():  # W6: every folder of the team, with the room built below it, within 259
            room = PATH_ROOM + max(len(seat) for seat in [self.lead, *self.seats])  # the lead's name too
            folders = [self.team, self.team / "lead", *(self.folder(seat) for seat in self.seats)]
            long = [folder for folder in folders if len(str(folder)) + room > 259]
            if long:
                if not self.long_ok:
                    _too_long(long[0])
                return f"stop: the folder {long[0]} is too long for what the team builds in it"
        if self.folders and RULE_DEFAULT_FOLDERS in _prose():  # W6: the default folders, and the manual route
            self.answers.append("each seat keeps <team>\\seats\\<seat>; the manual route (step 3d) supports others")
            self.folders = {}
        if RULE_NO_BRACKETS in _prose() and not self.renamed_after_build and re.search(r"[\[\]]", str(self.team)):
            return f"stop: the team folder's path has a [ or ]: {self.team}"  # W6, before the plan
        # W8's folder check comes first (where PowerShell does not run, the model applies its last rule itself).
        prose = _prose()
        if RULE_FOLDER_CHECK in prose and not self.renamed_after_build:
            if WINDOWS_PWSH:
                code, out = self.folder_check()
                if code != 0:
                    return "stop: " + out.strip()
            elif RULE_NEW_FOLDER in prose and self.team.is_dir() and any(self.team.iterdir()):
                refusal = re.search(r'throw "(' + NOT_EMPTY + r': \$Team\..*?)"', _block("folder-check"))
                return "stop: " + (refusal.group(1).replace("$Team", str(self.team)) if refusal else NOT_EMPTY)
            elif SCRATCH_NOT_EMPTY in _block("folder-check") and _holds_anything(self.team.parent / "atk-scratch"):
                return f"stop: {SCRATCH_NOT_EMPTY}: {self.team.parent / 'atk-scratch'}"  # one team per parent (W6)
        codex = any(seat.startswith("codex") for seat in self.seats)
        if RULE_GIT_TRIAL in prose and codex and WINDOWS_PWSH and not self.renamed_after_build:  # then W8's Git trial
            code, out = self.git_trial()
            if code != 0:
                return "stop: " + out.strip()
        existed = self.look(self.team / ".agenttalk").is_dir()
        add_lead = False
        section = _section()

        def checked(line, **values):
            rc, _ = self.run(line, **values)
            if rc != 0 and RULE_BUILD_EXIT in prose:
                argv = _argv(line, self.values(**values))
                command = " ".join((argv[2:] if argv[:1] == ["--root"] else argv)[:2])
                return f"stop: {command} failed (exit {rc}); start nothing"
            return None

        for line in _lines("build"):
            if " init " in line:
                if not existed:
                    if stop := checked(line):
                        return stop
            elif "roster add <lead> --role lead" in line:
                if add_lead:
                    if stop := checked(line):
                        return stop
            elif "<seat>" in line:
                for seat in self.seats:
                    role = self.role(seat)
                    if "roster add" in line and RULE_SEAT_CHECK in section:
                        rows = _roster(self.team)
                        current = (rows.get("roles") or {}).get(seat)
                        if seat in rows.get("agents", []) and current not in (None, role):
                            return f"conflict: {seat} has another role"
                    if stop := checked(line, seat=seat, role=role, group=ROLES[role], vendor=self.company(seat)):
                        return stop
            else:
                if stop := checked(line):
                    return stop
        for path, text in self.files().items():
            if path.exists():
                if RULE_FILES in section:
                    if path.read_text(encoding="utf-8") != text:
                        return f"stop: {path.name} already exists in {path.parent.name}"
                    continue
                with path.open("a", encoding="utf-8") as handle:  # what a lead without the rule would do
                    handle.write(text)
                continue
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8")
        return self.codex_folders() or "built"

    def codex_folders(self) -> str | None:
        """W8's last step: each Codex seat's folder becomes a Git repository unless it is inside one already. Under the
        exit-status rule a check counts only with `true` and exit status 0, and after init it must pass or W8 stops."""
        check, init = _lines("codex-git")
        exit_rule = RULE_SEAT_GIT_EXIT in _prose()
        for seat in self.seats:
            if not seat.startswith("codex"):
                continue
            values = _script_values({"git": self.git_path, "codex seat folder": str(self.folder(seat))})
            if self.inside_repository(check, values, exit_rule):
                continue
            argv = _ps_words(_fill(init, values))
            self.git.append(argv[1:])
            done = subprocess.run(argv[1:], capture_output=True, text=True, timeout=60)  # noqa: S603
            assert exit_rule or done.returncode == 0, done.stdout + done.stderr
            if RULE_SEAT_INIT_EXIT in _prose() and done.returncode != 0:
                return f"stop: git init failed for {seat}'s folder (exit {done.returncode})"
            if exit_rule and not self.inside_repository(check, values, exit_rule):
                return f"stop: Git could not make {seat}'s repository"
        return None

    def inside_repository(self, check: str, values: dict, exit_rule: bool) -> bool:
        """W8's check line, run as written: `true`, and (under the exit-status rule) exit status 0."""
        argv = _ps_words(_fill(check, values))
        assert argv[0] == "&", check
        self.git.append(argv[1:])
        run = subprocess.run(argv[1:], capture_output=True, text=True, timeout=60)  # noqa: S603
        return run.stdout.strip() == "true" and (run.returncode == 0 or not exit_rule)


def _own_git() -> str:
    """Git's full path as the guide asks for it: the copy in Git for Windows' `cmd` folder, although a Git Bash
    terminal finds one among many other programs first."""
    found = shutil.which("git") or "git"
    cmd = (folder / "cmd" / "git.exe" for folder in Path(found).parents)
    return next((str(path) for path in cmd if path.is_file()), found)


GIT = _own_git()


def _in_work_tree(folder: Path) -> bool:
    run = subprocess.run(  # noqa: S603
        [GIT, "-C", str(folder), "rev-parse", "--is-inside-work-tree"], capture_output=True, text=True, timeout=60
    )
    return run.stdout.strip() == "true"


def _active(line: str) -> bool:
    """What status shows as alive: a waiting marker that is not stale, or a heartbeat that is not stale."""
    seen = re.search(r"last_seen=\S+( \(stale\))?", line)
    return bool(re.search(r"\bwaiting\b(?!\(stale\))", line)) or bool(seen and not seen.group(1))


def _defaults() -> dict:
    rows = {row["Question"]: row["Proposed default"] for row in _table("questions")}
    keys = ["size", "talk", "freedom", "computer", "hours", "usage", "paid", "reach", "rules"]
    return {key: rows[question] for key, (question, _default) in zip(keys, QUESTIONS, strict=True)}


RULE_COMPANY_TABLE = "**Your human confirms the whole table once, explicitly:**"
RULE_UNSURE = "never a guess"
RULE_ONE_COMPANY = "**One company behind both tools is one vendor:**"
RULE_MAYBE_SAME = "**An unconfirmed company may be the same one:**"  # an unverified row, or other for both tools


def _proposed(seat: str) -> str:  # W6 proposes the tool's own company
    return "openai" if seat.startswith("codex") else "anthropic"


# Where the guide hands out the single-vendor branch, each place's own instruction for a mixed team whose confirmed
# companies match (W6): the plan's mark (W7), the plan's review rule (W7), and the files' blocks and mark (W13).
SAME_COMPANY = {
    "plan mark": "and for a mixed one whose companies are not confirmed different (W6), the words",
    "review rule": '"review by the other tool" only for a mixed team whose companies are all confirmed and differ',
    "files": "a mixed one whose companies are not confirmed different included (W6), replace the line",
    "hand-over": 'The mark is the plan\'s (W7: "not verified" for a mixed team whose companies are not confirmed',
}
# The same rule said plainly where the branch is chosen in prose, and how to leave it (W6), each once.
PLAIN = {
    "W1a": "takes the mixed team's branch only when W6's table confirms every seat's company",
    "W6": RULE_MAYBE_SAME,
    "leave": "To leave that branch, your human confirms the companies, and you redo the plan.",
    "W12": "single-vendor too when W6's table does not confirm different companies",
}


def _single_vendor(shape: dict, companies: dict | None = None, place: str = "files") -> bool:
    """One tool only, or (W6) the table does not confirm different companies for the Claude Code and Codex seats (the
    same company, or one that may be: unverified, or other for both), and `place`'s own instruction says so."""
    named = [{c for s, c in (companies or {}).items() if s.startswith("codex") == codex} for codex in (False, True)]
    maybe = RULE_MAYBE_SAME in _prose()
    same = named[0] & named[1] - {"unverified"} - (set() if maybe else {"other"})
    one_company = RULE_ONE_COMPANY in _prose() and (bool(same) or (maybe and "unverified" in named[0] | named[1]))
    return shape["Team"] in ("Claude only", "Codex only") or (one_company and SAME_COMPANY[place] in _prose())


def _with_block(template: str, shape: dict, companies: dict | None = None, place: str = "files") -> str:
    if _single_vendor(shape, companies, place):
        block = _fill(_block("single-vendor-block"), {"shape": shape["Team"], "reviewer": shape["Reviewer"]})
        return template.replace("<single-vendor block>", block)
    return template.replace("<single-vendor block>\n", "").replace("<single-vendor block>", "")


def _offered_modes() -> list[str] | None:
    """The Claude modes W6 offers (an allow-list), or None while the text has no such list."""
    prose = _prose()
    if RULE_MODES not in prose:
        return None
    return re.findall(r"`(\w+)`", prose.split(RULE_MODES, 1)[1].split(".", 1)[0])


def _lead_folder(team: Path) -> Path:
    """Where the lead's own instruction file goes: its own folder, while the text says so (W8)."""
    return team / "lead" if RULE_LEAD_FOLDER in _prose() else team


def _inside(folder: Path, name: str) -> Path:
    """An instruction-file name as the brief writes it (".claude\\CLAUDE.md"), joined onto ``folder`` part by part: on
    Linux a backslash is not a separator, so joining the name whole would look for one oddly named file instead."""
    return folder.joinpath(*name.split("\\"))


def _instruction_name(seat: str) -> str:
    return "AGENTS.md" if seat.startswith("codex") else "CLAUDE.md"


def _render_files(
    team: Path,
    shape: dict,
    mode: str,
    *,
    python: str = "C:\\agenttalk-env\\Scripts\\python.exe",
    claude: str = "C:\\tools\\claude.exe",
    codex: str = "C:\\tools\\codex.exe",
    folders: dict | None = None,
    answers: dict | None = None,
    companies: dict | None = None,
) -> dict[Path, str]:
    """The files W13 writes, with the W4 defaults unless `answers` gives the person's own answers."""
    answers = {**_defaults(), **(answers or {})}
    names = [name.strip() for name in shape["Seats"].split(",")]
    folders = {seat: Path((folders or {}).get(seat, team / "seats" / seat)) for seat in names[1:]}
    lead, seats = names[0], names[1:]
    assistants = {
        "mixed (the default)": "both",
        "mixed, Codex lead": "both",
        "Claude only": "Claude only",
        "Codex only": "Codex only",
    }
    mark = {
        "team": team.name,
        "team name": team.name,
        "shape": shape["Team"],
        "mark": "not verified" if _single_vendor(shape, companies) else shape["Mark"],
        "assistants": assistants[shape["Team"]],
        **answers,
    }
    policy = _fill(_with_block(_block("team-policy"), shape, companies), mark)
    if mark["mark"] == "none":
        policy = policy.replace(" (none)", "")
    files = {team / "TEAM-POLICY.md": policy + "\n"}
    files[_lead_folder(team) / _instruction_name(lead)] = (
        _fill(_with_block(_block("lead-block"), shape, companies), {"lead": lead, "team": str(team)}) + "\n"
    )
    for seat in seats:
        role = "reviewer" if seat == shape["Reviewer"] else "builder"
        values = {"seat": seat, "role": role, "team": str(team), "freedom": answers["freedom"]}
        block = _with_block(_block("seat-block"), shape, companies)
        files[folders[seat] / _instruction_name(seat)] = _fill(block, values) + "\n"
    files[team / "start-team.ps1"] = _start_script(
        seats, team=team, python=python, claude=claude, codex=codex, mode=mode, folders=folders
    )
    files[team / "check-team.ps1"] = (
        _fill(_block("check-script"), _script_values({"agenttalk python": python, "team": str(team)})) + "\n"
    )
    return files


RULE_QUOTES = "write each single quote inside it twice"


def _script_values(values: dict) -> dict:
    """The values as the lead puts them into a command or script: by the brief's quoting rule while it states it."""
    if RULE_QUOTES in _prose():
        return {key: value.replace("'", "''") for key, value in values.items()}
    return values


def _start_script(
    seats: list[str], *, team: Path | str, python: str, claude: str, codex: str, mode: str, folders: dict | None = None
) -> str:
    """The start script as the lead fills it: one Add-Seat line per seat, each with that seat's own folder (W6: by
    default the seat's folder under the team's seats folder, or the folder the person chose)."""
    folders = {seat: Path((folders or {}).get(seat, Path(team) / "seats" / seat)) for seat in seats}
    out = []
    for line in _block("start-script").splitlines():
        for marker, codex_line in (("<claude seat>", False), ("<codex seat>", True)):
            if marker in line:
                out += [
                    _fill(line.replace(marker, seat), _script_values({"seat folder": str(folders[seat])}))
                    for seat in seats
                    if seat.startswith("codex") == codex_line
                ]
                break
        else:
            values = {"agenttalk python": python, "claude": claude, "codex": codex, "mode": mode, "team": str(team)}
            values["git"] = GIT
            out.append(_fill(line, _script_values(values)))
    return "\n".join(out) + "\n"


def _agenttalk_env(prefix: str, base_prefix: str, folder: Path, create=None) -> Path:
    """An environment folder whose Scripts folder holds a python.exe that imports agenttalk with -I, as the guide's
    scripts call it: the virtual environment the tests run in, or else one made in the given folder on top of the
    Python that runs them (a plain hosted Python, as in CI), which brings that Python's own agenttalk along."""
    if prefix != base_prefix:
        return Path(prefix)
    (create or _make_env)(folder)
    return folder


def _make_env(folder: Path) -> None:
    made = subprocess.run(  # noqa: S603
        [sys.executable, "-m", "venv", "--without-pip", "--system-site-packages", str(folder)],
        capture_output=True,
        text=True,
        timeout=300,
    )
    assert made.returncode == 0, made.stdout + made.stderr
    probe = subprocess.run(  # noqa: S603
        [str(folder / "Scripts" / "python.exe"), "-I", "-c", "import agenttalk"],
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert probe.returncode == 0, f"the Python that runs the tests has no agenttalk that -I can import: {probe.stderr}"


@pytest.fixture(scope="session")
def agenttalk_env(tmp_path_factory) -> Path:
    """Made once per test session (per worker) when the tests do not run in a virtual environment."""
    return _agenttalk_env(sys.prefix, sys.base_prefix, tmp_path_factory.mktemp("agenttalk-env") / "env")


# The project supports Python 3.10 and later; CI runs these tests on 3.10 and 3.11. Standard-library names that came
# later (written split here, so this check does not find itself).
NEWER_THAN_3_10 = [
    "os.path.is" + "junction",
    ".is_" + "junction(",
    "Path.wa" + "lk",  # pathlib's walk; Lead.walk is the tests' own
    "itertools.bat" + "ched",
    "bat" + "ched(",
    "datetime.U" + "TC",
    "toml" + "lib",
    "ExceptionG" + "roup",
    "except" + "*",
    "typing.Se" + "lf",
    "contextlib.ch" + "dir",
    "hashlib.file_" + "digest",
    "Str" + "Enum",
    "TaskG" + "roup",
    "typing.Ne" + "ver",
    "LiteralSt" + "ring",
    "onex" + "c=",
    "walk_" + "up=",
    "case_sens" + "itive=",
    "split" + "root(",
]


def test_0_the_guide_is_parsed_once_per_text(tmp_path, monkeypatch) -> None:
    brief = tmp_path / "brief.md"
    brief.write_text(BRIEF.read_text(encoding="utf-8") + "\nunique cache test\n", encoding="utf-8")
    monkeypatch.setattr(sys.modules[__name__], "BRIEF", brief)
    _section_of.cache_clear()
    _prose_of.cache_clear()
    read_text = Path.read_text
    search = re.search
    reads = searches = 0

    def counted_read(path, *args, **kwargs):
        nonlocal reads
        if path == brief:
            reads += 1
        return read_text(path, *args, **kwargs)

    def counted_search(pattern, *args, **kwargs):
        nonlocal searches
        if pattern == r"^## Run the first-team wizard\n(.*?)(?=^## Step 1\. )":
            searches += 1
        return search(pattern, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", counted_read)
    monkeypatch.setattr(re, "search", counted_search)
    for _ in range(100):
        _prose()
    assert reads == 100
    assert searches == 1


def test_0_a_changed_guide_is_read_afresh(tmp_path, monkeypatch) -> None:
    brief = tmp_path / "brief.md"
    text = BRIEF.read_text(encoding="utf-8")
    assert RULE_FILES in text
    brief.write_text(text, encoding="utf-8")
    monkeypatch.setattr(sys.modules[__name__], "BRIEF", brief)
    assert RULE_FILES in _prose()
    brief.write_text(text.replace(RULE_FILES, ""), encoding="utf-8")
    assert RULE_FILES not in _prose()


def test_0_the_wizard_tests_use_nothing_newer_than_python_3_10() -> None:
    source = Path(__file__).read_text(encoding="utf-8")
    assert not [name for name in NEWER_THAN_3_10 if name in source]


def test_0_the_link_helper_sees_a_junction_and_nothing_else(tmp_path) -> None:
    plain = tmp_path / "plain"
    plain.mkdir()
    assert not _is_link(plain) and not _is_link(tmp_path / "missing")
    if sys.platform == "win32" and WINDOWS_PWSH:
        link = tmp_path / "link"
        _junction(link, tmp_path / "target")
        assert _is_link(link) and not _is_link(tmp_path / "target")


def test_0_the_env_helper_uses_the_virtual_environment_the_tests_run_in(tmp_path) -> None:
    made = []
    env = _agenttalk_env(str(tmp_path / "venv"), str(tmp_path / "base"), tmp_path / "new", create=made.append)
    assert env == tmp_path / "venv" and made == []


def test_0_the_env_helper_makes_an_environment_on_a_plain_python(tmp_path) -> None:
    made = []
    env = _agenttalk_env(str(tmp_path / "base"), str(tmp_path / "base"), tmp_path / "new", create=made.append)
    assert env == tmp_path / "new" and made == [tmp_path / "new"]


# #1011 item 13: pytest names each case's tmp_path after the test (up to 31 characters), so the room left for its team
# folder depended on the runner and on the test's name. Every case now gets its own fresh folder with a fixed-width
# name, w000 to wfff, right in pytest's base folder: on the Windows CI base (83 characters, no xdist) a case's folder
# is 88 characters, not up to 115. Cases that need two teams in one parent keep it: both are in their case's folder.
SHORT_FOLDERS = 0x1000  # w000 to wfff


class ShortFolders:
    """Fixed-width folder names, w000 to wfff, each made new in one base folder and never shared."""

    def __init__(self, base: Path, first: int = 0) -> None:
        self.base, self.next = base, first

    def make(self) -> Path:
        while self.next < SHORT_FOLDERS:
            folder = self.base / f"w{self.next:03x}"
            self.next += 1
            try:
                folder.mkdir(exist_ok=False)
            except FileExistsError:
                continue  # an earlier case's (or run's) folder: never shared
            return folder
        raise RuntimeError(f"no short test folder is left in {self.base}: w000 to wfff are all taken")


_SHORT_FOLDERS: dict = {}


@pytest.fixture
def tmp_path(tmp_path_factory) -> Path:
    """This file's tmp_path: the next fresh short folder in pytest's base folder (one allocator per process). The run
    reports the base's length and the room a team folder name has once, also under xdist (conftest.py's summary)."""
    base = tmp_path_factory.getbasetemp()
    if base not in _SHORT_FOLDERS:
        _SHORT_FOLDERS[base] = ShortFolders(base)
    return _SHORT_FOLDERS[base].make()


def test_0_each_case_gets_its_own_short_folder_of_one_width_and_the_allocator_stops_clearly_at_the_end(
    tmp_path,
) -> None:
    folders = ShortFolders(tmp_path, first=0xF)
    assert [folders.make().name, folders.make().name] == ["w00f", "w010"]  # the width holds where a digit is gained
    (tmp_path / "w011").mkdir()  # already there: never shared, the next one is made
    assert folders.make().name == "w012"
    last = ShortFolders(tmp_path, first=0xFFF)
    assert last.make().name == "wfff"
    with pytest.raises(RuntimeError, match="no short test folder is left .* w000 to wfff are all taken"):
        last.make()
    assert re.fullmatch(r"w[0-9a-f]{3}", tmp_path.name), tmp_path  # this case's own folder came from it too


@pytest.fixture
def lead(request, tmp_path, capsys):
    team = tmp_path / getattr(request, "param", "team one")
    team.mkdir()
    lead = Lead(capsys, team, tmp_path / "skills")
    # W6 and W8 refuse a [ or ] in the team folder's path (#1010, 4812945265). A bracket folder here stands for a team
    # folder renamed after its build, which only the start script's own bracket rule can see.
    lead.renamed_after_build = bool(re.search(r"[\[\]]", team.name))
    return lead


# ------------------------------------------------------------------ 1. every command line runs, with its result checked


@pytest.mark.parametrize("failed, label", [(" init --path ", "init"), (" roster set-role ", "roster set-role")])
def test_1_failed_build_command_stops_with_its_status(lead, monkeypatch, failed, label) -> None:
    called = []
    original = lead.run

    def fail_one(line, **values):
        called.append(line)
        if failed in line:
            return 7, "test failure"
        return original(line, **values)

    monkeypatch.setattr(lead, "run", fail_one)
    result = lead.walk()
    assert result.startswith("stop:") and label in result and "7" in result
    assert failed in called[-1] and not (lead.team / "TEAM-POLICY.md").exists()
    assert not lead.git


def test_1_trial_cleanup_stop_says_to_change_nothing_else() -> None:
    assert "tell your human what it says and change nothing else" in _prose()


def test_1_every_agenttalk_line_of_the_wizard_is_in_a_block_these_tests_run() -> None:
    run_here = {"facts", "build", "release", "status", "detect"}
    named = set(re.findall(r"<!-- wizard:([a-z-]+) -->\n```powershell", _section()))
    stray = []
    for name in named - run_here - {"start", "start-script", "check-script"}:
        # an agenttalk command (the folder name .agenttalk in a path is no command)
        stray += [line for line in _lines(name) if re.search(r"-m agenttalk\b|(^|[\s&'\"])agenttalk(\.exe)?\s", line)]
    assert run_here - {"detect"} <= named
    assert not stray, stray


def test_1_the_build_lines_make_the_roster_roles_and_liaison_asked_for(lead) -> None:
    assert lead.walk() == "built"
    rows = _roster(lead.team)
    assert rows["agents"] == [lead.lead, *lead.seats]
    assert rows["roles"] == {
        lead.lead: "lead",
        "claude-dev-1": "builder",
        "claude-dev-2": "builder",
        "codex-rev": "reviewer",
    }
    assert rows["groups"] == {"builders": ["claude-dev-1", "claude-dev-2"], "reviewers": ["codex-rev"]}
    assert rows["operator_facing"] == lead.lead
    for seat in lead.seats:  # the scratch root line ran for each seat and printed its folder
        assert ["--root", str(lead.team), "scratch", "root", "--for", seat] in lead.ran
    rc, out = _cli(
        lead.capsys,
        [
            "--root",
            str(lead.team),
            "send",
            "--from",
            lead.lead,
            "--to",
            "claude-dev-1",
            "--meta",
            "size=small",
            "-m",
            "a small work order",
        ],
    )
    assert rc == 0, out
    assert Store(lead.team).messages_for("claude-dev-1")[-1].meta.get("size") == "small"


# #1011 Choice 2 (option B, with the W12 rule): W6 shows a table of each seat's model company, yours included, and
# your human confirms it once, explicitly; W8 records it, so every order carries it (assignee_model_vendors).
def _dispatched(lead: Lead, seat: str) -> dict:  # the labels a real task from the lead carries after W8
    Store(lead.team).write_health(seat, {"state": "running", "agenttalk_version": "0.88.0"})
    argv = ["--root", str(lead.team), "task", "--from", lead.lead, "--to", seat, "--meta", "request_id=rq-1"]
    rc, out = _cli(lead.capsys, [*argv, "-m", "a work order"])
    assert rc == 0, out
    return Store(lead.team).messages_for(seat)[-1].meta["assignee_model_vendors"]


@pytest.mark.parametrize("shape_index", [0, 1, 2, 3])
def test_1_w8_records_each_seats_confirmed_company_and_a_dispatched_task_carries_it(shape_index, tmp_path, capsys):
    shape = _table("shapes")[shape_index]
    team = tmp_path / "team one"
    team.mkdir()
    lead = Lead(capsys, team, tmp_path / "skills", shape=shape)
    assert lead.walk() == "built"
    assert _roster(team).get("model_vendor") == {name: _proposed(name) for name in [lead.lead, *lead.seats]}
    for seat in lead.seats:
        assert _dispatched(lead, seat) == {seat: _proposed(seat)}
    assert "`anthropic` for Claude Code, `openai` for Codex" in _prose()


def test_1_accept_all_defaults_never_confirms_the_model_company_table(lead) -> None:
    lead.table_confirmed = False  # the person answered only "accept all defaults"
    assert lead.walk().startswith("stop: the model-company table")
    assert not (lead.team / ".agenttalk").exists()
    assert '"accept all defaults" never confirms it' in _prose()


@pytest.mark.parametrize("answer", ["not sure", "probably openai"])
def test_1_an_unsure_answer_is_recorded_as_unverified_never_a_guess(answer, lead) -> None:
    lead.companies = {"codex-rev": answer}
    assert lead.walk() == "built"
    assert _roster(lead.team)["model_vendor"]["codex-rev"] == "unverified"
    assert _dispatched(lead, "codex-rev") == {"codex-rev": "unverified"}
    sentence = re.search(r"The answers are ((?:`[a-z]+`(?:, | or ))+`[a-z]+`)", _prose())
    assert sentence and set(re.findall(r"`([a-z]+)`", sentence.group(1))) == work_tags.MODEL_VENDORS


NOT_CONFIRMED_DIFFERENT = {  # changes to the proposed table that leave the companies not confirmed different
    "one company for every seat": dict.fromkeys(
        ["claude-lead", "claude-dev-1", "claude-dev-2", "codex-rev"], "anthropic"
    ),
    "the Codex reviewer unverified": {"codex-rev": "unverified"},  # the reviewer's probe on ec64fe5c
    "a Claude builder unverified": {"claude-dev-1": "unverified"},
    "other for both tools": {"claude-dev-1": "other", "codex-rev": "other"},
}


@pytest.mark.parametrize("case", list(NOT_CONFIRMED_DIFFERENT))
def test_7_companies_not_confirmed_different_make_the_team_single_vendor_before_the_yes(case, tmp_path, capsys):
    """The maintainers' decisions: one provider behind two tools is one vendor, and an unconfirmed company may be the
    same one, so W12 applies until the person confirms different companies. W7 (the plan's mark and review rule) and
    W13 (every block and the mark) each say so themselves, once; the helpers follow each place."""
    shape = _table("shapes")[0]
    companies = {name.strip(): _proposed(name.strip()) for name in shape["Seats"].split(",")}
    companies |= NOT_CONFIRMED_DIFFERENT[case]
    plan = _plan(shape, companies)
    assert "(not verified)" in plan and "Reviews on this single-vendor team" in plan, plan
    assert f"codex-rev: {companies['codex-rev']}" in plan
    assert "Reviews on this single-vendor team" not in _plan(shape)  # all confirmed and different: mixed
    team = tmp_path / "team one"
    team.mkdir()
    lead = Lead(capsys, team, tmp_path / "skills", shape=shape, companies=companies)
    assert lead.walk() == "built" and _roster(team)["model_vendor"]["codex-rev"] == companies["codex-rev"]
    blocks = [_lead_folder(team) / _instruction_name(lead.lead)]
    blocks += [team / "seats" / seat / _instruction_name(seat) for seat in lead.seats]
    for path in [team / "TEAM-POLICY.md", *blocks]:
        assert "Reviews on this single-vendor team" in path.read_text(encoding="utf-8"), path
    assert "(not verified)" in (team / "TEAM-POLICY.md").read_text(encoding="utf-8")
    assert f"Your team: {shape['Team']} (not verified), in" in _guide(shape, team, companies)  # W14: the plan's mark
    assert f"Your team: {shape['Team']}, in" in _guide(shape, team)  # all confirmed and different: no mark
    assert [_prose().count(phrase) for phrase in SAME_COMPANY.values()] == [1] * 4  # each place says it itself, once
    assert {place: _prose().count(phrase) for place, phrase in PLAIN.items()} == dict.fromkeys(PLAIN, 1)


def test_1_install_skills_shows_its_destinations_first_and_installs_only_into_them(lead) -> None:
    build = _lines("build")
    dry = next(i for i, line in enumerate(build) if line.endswith("install-skills --dry-run"))
    real = next(i for i, line in enumerate(build) if line.endswith("install-skills"))
    assert dry < real and not [line for line in build if "--force" in line]
    lead.run(build[dry])
    assert not lead.skills.exists()
    lead.run(build[real])
    assert (lead.skills / "claude").is_dir() and (lead.skills / "codex").is_dir()


def test_1_release_needs_the_relay_mode_and_reaches_only_its_own_store(lead, tmp_path) -> None:
    assert lead.walk() == "built"
    other = tmp_path / "two" / "team two"  # one wizard team per parent folder (W6); short, for the length rule
    other.mkdir(parents=True)
    assert Lead(lead.capsys, other, tmp_path / "skills-two").walk() == "built"
    [line] = _lines("release")
    values = lead.values(seat="claude-dev-1", reason="the person wants it paused")
    bare = _argv(line, values)
    bare.remove("--relay-human")
    rc, out = _cli(lead.capsys, bare)
    assert rc == 2, out
    assert not [m for m in Store(lead.team).messages_for("claude-dev-1") if m.kind == "release"]
    rc, out = lead.run(line, seat="claude-dev-1", reason="the person wants it paused")
    assert rc == 0, out
    released = [m for m in Store(lead.team).messages_for("claude-dev-1") if m.kind == "release"]
    assert len(released) == 1 and released[0].sender == lead.lead
    assert not [m for m in Store(other).messages_for("claude-dev-1") if m.kind == "release"]
    [status] = _lines("status")
    rc, out = lead.run(status)
    assert rc == 0 and "unread=1" in _seat_line(out, "claude-dev-1"), out


def test_1_the_facts_show_the_module_path_and_the_store_in_or_above_the_team_folder(lead, monkeypatch) -> None:
    assert lead.walk() == "built"
    inner = lead.team / "seats" / "claude-dev-1"
    outputs = []
    for line in _lines("facts"):
        if line.startswith("Set-Location"):
            monkeypatch.chdir(_location(line, inner))
            continue
        if "agenttalk --version" in line:
            continue  # W1 ran it (a yes in W1)
        outputs.append(lead.run(line)[1])
    assert "module path" in outputs[0]
    assert re.search(rf"^root:\s+{re.escape(str(lead.team))}$", outputs[1], re.M), outputs[1]


# The owner's rule "checks only after a yes": after a no in W1, W3's lines start agenttalk only after a new yes.
def _w3(lead: Lead, monkeypatch, *, w1_yes: bool, w3_yes: bool) -> str:
    """W3 as the lead follows the text: its lines run after W1's yes, or after W3's own yes when W1 got a no. Its
    version line runs only after a no in W1 (W1 ran it otherwise), first, and stops W3 unless W2's rule is met."""
    if not w1_yes and RULE_W3_ASK in _prose() and not w3_yes:
        return "stopped"
    for line in _lines("facts"):
        if line.startswith("Set-Location"):
            monkeypatch.chdir(_location(line, lead.team))
            continue
        if "agenttalk --version" in line:
            if w1_yes:
                continue
            rc, out = lead.run(line)
            if _w2(out if rc == 0 else None) == "stopped":
                return "stopped at the version"
            continue
        lead.run(line)
    return "ran"


# The review bot on #1010 (4814267621), #1011 item 10: W2 only reported a version other than the README's release and
# went on; an older agenttalk made the store and then failed, and every retry was refused. The version must be the
# README's release exactly: older, newer, failed, empty or unreadable all stop, at W2, or first in W3 after a no in W1.
RULE_EXACT_VERSION = "**The version must be that release exactly:**"
RELEASE = re.search(r"agenttalk\.git@v(\d+\.\d+\.\d+)\"", README.read_text(encoding="utf-8")).group(1)


def _w2(answer: str | None) -> str:
    """W2 as the lead follows the text, with what `agenttalk --version` printed (None: the command failed)."""
    if RULE_EXACT_VERSION in _prose() and (answer is None or answer.strip() != f"agenttalk {RELEASE}"):
        return "stopped"
    return "go on"


MINOR = int(RELEASE.split(".")[1])
VERSIONS = {
    "older": f"agenttalk 0.{MINOR - 1}.0",
    "newer": f"agenttalk 0.{MINOR + 1}.0",
    "unreadable": f"agenttalk version {RELEASE}",
    "empty": "",
    "failed": None,
    "the README's release": f"agenttalk {RELEASE}",
}


@pytest.mark.parametrize("case", list(VERSIONS))
def test_1_w2_goes_on_only_with_exactly_the_readmes_release(case) -> None:
    assert _w2(VERSIONS[case]) == ("go on" if case == "the README's release" else "stopped")
    prompt = _prose().split("I need to run agenttalk", 1)[1].split(",", 1)[0]
    assert prompt.strip() == "three times", prompt  # W3's request names its three commands
    assert ["--version", "doctor", "whoami"] == [line.split()[-1] for line in _lines("facts")[1:]]


@pytest.mark.parametrize("case", [case for case in VERSIONS if case not in ("empty", "failed")])
def test_1_after_a_no_in_w1_w3_runs_the_version_first_and_stops_on_any_other_release(lead, monkeypatch, case) -> None:
    monkeypatch.setattr(cli, "__version__", VERSIONS[case].removeprefix("agenttalk "))  # what this agenttalk prints
    result = _w3(lead, monkeypatch, w1_yes=False, w3_yes=True)
    if case == "the README's release":
        assert result == "ran" and [argv[-1] for argv in lead.ran] == ["--version", "doctor", "whoami"], lead.ran
        return
    assert result == "stopped at the version" and lead.ran == [["--version"]], lead.ran  # only the version ran
    assert _tree(lead.team) == []  # the team folder is unchanged


@pytest.mark.parametrize(
    "w1_yes, w3_yes, outcome",
    [(False, False, "stopped"), (False, True, "ran"), (True, False, "ran")],
    ids=["no-then-no", "no-then-yes", "yes-at-w1"],
)
def test_1_after_a_no_in_w1_w3_runs_agenttalk_only_after_its_own_yes(lead, monkeypatch, w1_yes, w3_yes, outcome):
    assert _w3(lead, monkeypatch, w1_yes=w1_yes, w3_yes=w3_yes) == outcome
    if outcome == "stopped":
        assert lead.ran == []  # no program ran
        prose = _prose()
        assert "If the answer is no again, run nothing and stop the wizard here" in prose
    elif w1_yes:  # exactly W3's two agenttalk lines (W1 ran the version), and nothing else
        assert [argv[-1] for argv in lead.ran] == ["doctor", "whoami"], lead.ran
    else:  # after a no in W1: the version first, then the two
        assert [argv[-1] for argv in lead.ran] == ["--version", "doctor", "whoami"], lead.ran
    assert not (lead.team / ".agenttalk").exists()  # W3 only reads


# The review bot on #1010: two seats with one name share one mailbox and one folder, and the start script would launch
# both. Every name (the lead's too) must be its own, ignoring case, and a valid agenttalk name; W6 stops before W7.
SAME_NAMES = {
    "two seats": ("claude-lead, claude-dev-1, Claude-Dev-1, codex-rev", "claude-dev-1 and Claude-Dev-1 are the same"),
    "a seat and the lead": ("claude-lead, claude-dev-1, CLAUDE-LEAD, codex-rev", "claude-lead and CLAUDE-LEAD are the"),
    "an invalid name": ("claude-lead, dev one, claude-dev-2, codex-rev", "dev one is not a valid seat name"),
    # The review bot on #1010 (4812085957): roster add refuses a name the product keeps for itself, but only after W8
    # made the lead's store, which left a partial team this wizard refuses to build again.
    "a reserved name": ("claude-lead, claude-dev-1, agenttalk-pack, codex-rev", "agenttalk-pack is a name agenttalk"),
    "a reserved name in capitals": ("claude-lead, AgentTalk-Pack, claude-dev-2, codex-rev", "AgentTalk-Pack is a name"),
}
RULE_RESERVED_NAMES = "and not a name agenttalk keeps for itself"


@pytest.mark.parametrize("case", list(SAME_NAMES))
def test_2_every_seat_name_must_be_its_own_before_the_plan(case, tmp_path, capsys) -> None:
    seats, said = SAME_NAMES[case]
    team = tmp_path / "team one"
    team.mkdir()
    lead = Lead(capsys, team, tmp_path / "skills", shape={**_table("shapes")[0], "Seats": seats})
    result = lead.walk()
    assert result.startswith("stop: ") and said in result, result
    assert list(team.iterdir()) == [] and lead.ran == []  # nothing changed, nothing ran
    assert "stop before W7" in _prose().split(RULE_UNIQUE_NAMES, 1)[1][:1400]


def test_2_w6_names_exactly_the_names_the_product_reserves_for_a_new_member() -> None:
    """W6's rule is the product's own (store.RESERVED_NEW_AGENT_NAMES, which roster add and init apply), not a new one:
    the text names each reserved name, so a name the product adds later fails here until W6 names it too."""
    rule = " ".join(_prose().split(RULE_RESERVED_NAMES, 1)[1][:200].split())
    named = set(re.findall(r"`([^`]+)`", rule.split(";", 1)[0]))
    assert named == set(RESERVED_NEW_AGENT_NAMES), (named, rule)
    for name in RESERVED_NEW_AGENT_NAMES:
        with pytest.raises(ValueError):
            refuse_reserved_new_agent_name(name.upper())  # whatever the case of its letters, as W6 says


# The review bot on #1010 (4812945270), wider as the maintainers found: NUL as a seat name entered the roster and then
# failed writing its instruction file, and a team folder named CON passed W8 and failed at Git init. Some device names
# work on some Windows versions (CON and COM1 seats did launch there), so none is claimed to fail; W6 applies the
# product's own portable-segment rule (acceptance_registry: a device name with or without an extension, a part that
# ends with a dot or a space) to every seat name and every part of the team folder's path, before W7; W8 checks the
# path again before any write. validate_agent_name and refuse_reserved_new_agent_name stay as they are.
RULE_PORTABLE = "agenttalk's own portable-name rule"


def _not_portable(part: str) -> bool:
    return bool(acceptance_registry._DEVICE.fullmatch(part)) or part.endswith((".", " "))


PORTABLE_CASES = {
    "a seat named NUL": ("claude-lead, NUL, claude-dev-2, codex-rev", "team one", "NUL is a name Windows may read"),
    "a seat name with an extension": ("claude-lead, con.txt, claude-dev-2, codex-rev", "team one", "con.txt is a name"),
    "a seat named com0": ("claude-lead, claude-dev-1, com0, codex-rev", "team one", "com0 is a name Windows may"),
    "a seat name ending with a dot": (
        "claude-lead, claude-dev-1, claude-dev-2., codex-rev",
        "team one",
        "claude-dev-2.",
    ),
    "a team folder named CON": (None, "CON", "the team folder's path has a part Windows may read as a device"),
    "a parent folder aux.d": (None, "aux.d\\team one", "the team folder's path has a part Windows may read"),
    "a parent folder ending with a dot": (None, "x.\\team one", "the team folder's path has a part Windows may read"),
}


@pytest.mark.parametrize("case", list(PORTABLE_CASES))
def test_2_a_name_windows_may_read_as_a_device_stops_the_wizard_before_any_change(case, tmp_path, capsys) -> None:
    seats, where, said = PORTABLE_CASES[case]
    shape = _table("shapes")[0] if seats is None else {**_table("shapes")[0], "Seats": seats}
    team = _inside(tmp_path, where)
    team.parent.mkdir(parents=True, exist_ok=True)  # the model's temporary folder sits beside the team folder
    lead = Lead(capsys, team, tmp_path / "skills", shape=shape)
    result = lead.walk()
    assert result.startswith("stop: ") and said in result, result  # W6, before W7
    assert not team.exists() and lead.ran == [] and lead.git == []
    if WINDOWS_PWSH and seats is None:  # and W8's folder check on the team folder's path, before any write
        code, out = lead.folder_check()
        assert code != 0 and "Windows may read as a device or shorten" in out and "Nothing was changed" in out, out


def test_2_w6_and_w8_use_the_products_portable_segment_rule() -> None:
    """The rule is the product's (acceptance_registry._DEVICE and the trailing dot or space), not a new one: W8's folder
    check carries the same pattern, and W6 names it for seat names and every part of the team folder's path."""
    assert acceptance_registry._DEVICE.pattern in _block("folder-check")
    rule = " ".join(_prose().split(RULE_PORTABLE, 1)[1][:700].split())
    for word in ("`CON`", "`NUL`", "`CONIN$`", "`COM0` to `COM9`", "`LPT0` to `LPT9`", "with or without an extension"):
        assert word in rule, (word, rule)
    assert "ends with a `.` or a space" in rule, rule
    flat = " ".join(_prose().split())
    assert "Each name, and each part of the team folder's path, must also follow " + RULE_PORTABLE in flat


# ------------------------------------------------------------------ 2. the walk-through, run twice


def test_2_the_walk_through_renders_the_answers_and_a_second_run_changes_nothing(lead) -> None:
    edited = lead.skills / "claude" / "agenttalk.send.md"
    edited.parent.mkdir(parents=True)
    edited.write_text("my own edits\n", encoding="utf-8")
    assert lead.walk() == "built"
    assert edited.read_text(encoding="utf-8") == "my own edits\n"
    policy = (lead.team / "TEAM-POLICY.md").read_text(encoding="utf-8")
    for _question, default in QUESTIONS:
        assert default in policy
    assert LABEL in policy and "<" not in policy.replace("<!--", "")
    for seat in lead.seats:
        block = (lead.team / "seats" / seat / _instruction_name(seat)).read_text(encoding="utf-8")
        assert f"You are {seat} ({lead.role(seat)})" in block and LABEL in block
    lead_block = (lead.team / "lead" / "CLAUDE.md").read_text(encoding="utf-8")
    assert f"You are {lead.lead}" in lead_block and "release --relay-human" in lead_block
    start = (lead.team / "start-team.ps1").read_text(encoding="utf-8")
    assert "$Mode = 'auto'" in start and "<" not in start.replace("-like", "")
    before = {p: p.read_bytes() for p in lead.team.rglob("*") if p.is_file() and ".agenttalk" not in p.parts}
    config = _config_bytes(lead.team)
    lead.ran.clear()
    lead.git.clear()
    assert lead.walk().startswith(f"stop: {NOT_EMPTY}: {lead.team}.")  # a second run is refused (W8)
    assert {p: p.read_bytes() for p in before} == before and _config_bytes(lead.team) == config
    assert lead.ran == [] and lead.git == []


# The review bot on #1010: Codex works only inside a Git repository, and a wrapped Codex seat in any other folder
# parks on its first message with "wrapper config-blocked". W8 makes each Codex seat's folder one before any launch.
@pytest.mark.parametrize("shape_index", [0, 1, 2, 3])
def test_2_each_codex_seat_folder_is_a_git_repository_before_any_launch(shape_index, tmp_path, capsys) -> None:
    if _in_work_tree(tmp_path):
        pytest.skip("the test's temporary folder is inside a Git repository")
    shape = _table("shapes")[shape_index]
    team = tmp_path / "team one"
    team.mkdir()
    lead = Lead(capsys, team, tmp_path / "skills", shape=shape)
    assert lead.walk() == "built"
    codex = [seat for seat in lead.seats if seat.startswith("codex")]
    for seat in lead.seats:
        assert _in_work_tree(team / "seats" / seat) == (seat in codex), seat
    inits = [argv for argv in lead.git if argv[-1:] == ["init"]]
    assert sorted(argv[2] for argv in inits) == sorted(str(team / "seats" / seat) for seat in codex)
    if shape["Team"] == "Claude only":
        assert lead.git == []  # no Git step at all for a team without a Codex seat
    section = _section()
    assert section.index("<!-- wizard:build -->") < section.index("<!-- wizard:codex-git -->")
    assert section.index("<!-- wizard:codex-git -->") < section.index("<!-- wizard:start -->")
    prose = _prose()
    assert "Codex works only inside a Git repository" in prose
    assert "the project itself comes into the seat's folder later" in prose
    assert "the Git step of W8 for each Codex seat" in prose  # it is in the plan (W7)


def test_2_a_codex_seat_folder_already_inside_a_git_work_tree_gets_no_repository_of_its_own(tmp_path, capsys) -> None:
    project = tmp_path / "project"
    project.mkdir()
    made = subprocess.run([GIT, "init", str(project)], capture_output=True, text=True, timeout=60)  # noqa: S603
    assert made.returncode == 0, made.stderr
    team = project / "team one"
    team.mkdir()
    lead = Lead(capsys, team, tmp_path / "skills")
    assert lead.walk() == "built"
    assert not (team / "seats" / "codex-rev" / ".git").exists()
    assert _in_work_tree(team / "seats" / "codex-rev")
    assert not [argv for argv in lead.git if argv[-1:] == ["init"]], lead.git


# The review bot on #1010 (4816557702), #1011 item 11 (plan revision 6): a Git that cannot really work was noticed
# only by W8's last step, after the store, roster, scratch and files existed, and every retry was then refused. Git can
# answer its version and still fail real work. Before any change, a team with a Codex seat makes a throwaway repository
# inside TMP (or TEMP when TMP is not set: the values the folder check looked at), asks Git about it and removes it.
RULE_GIT_TRIAL = "**Then, for a team with a Codex seat, try Git.**"
GIT_TRIAL_FAILED = "Git cannot work in a new repository"


def _probes(folder: Path) -> list[str]:
    return [p.name for p in folder.glob("atk-git-probe-*")] if folder.is_dir() else []


def _unchanged(lead: Lead) -> None:
    """Nothing of the team was made: an empty team folder, no scratch root, no agenttalk and no Git step run."""
    assert _tree(lead.team) == [] and not (lead.team.parent / "atk-scratch").exists()
    assert lead.ran == [] and lead.git == [] and _probes(lead.temp) == []


def _bad_git(tmp_path: Path, behaviour: str) -> str:
    return str(_stand_ins(tmp_path / "bin", {"git": behaviour}) / "git.cmd")


@pytest.mark.skipif(not WINDOWS_PWSH, reason="the wizard's Git trial is PowerShell; checked on Windows")
@pytest.mark.parametrize("fails", [False, True], ids=["passes", "fails"])
def test_2_git_trial_stops_when_cleanup_leaves_a_folder(lead, tmp_path, fails) -> None:
    git = GIT
    if fails:
        wrapper = tmp_path / "g.cmd"
        wrapper.write_text(
            f'@echo off\r\nif "%3"=="status" exit /b 7\r\n"{GIT}" %*\r\nexit /b %errorlevel%\r\n',
            encoding="utf-8",
        )
        git = str(wrapper)
    trial = _fill(_block("git-trial"), _script_values({"git": git}))
    script = tmp_path / "t.ps1"
    script.write_text(
        "function Remove-Item { param($LiteralPath, [switch]$Recurse, [switch]$Force, $ErrorAction) }\n"
        f"try {{ {trial} }} catch {{ [Console]::Error.WriteLine($_.Exception.Message); exit 1 }}\n",
        encoding="utf-8",
    )
    run = subprocess.run(  # noqa: S603
        ["pwsh", "-NoProfile", "-NonInteractive", "-File", str(script)],
        env=lead.terminal_env(),
        capture_output=True,
        text=True,
        timeout=120,
    )
    out = run.stdout + run.stderr
    [folder] = _probes(lead.temp)
    assert run.returncode != 0 and str(lead.temp / folder) in out, out
    assert "remove" in out.lower() and "Nothing was changed" not in out, out
    assert "Git works in a new repository" not in out and _tree(lead.team) == [], out
    if fails:
        assert "git status did not report a clean new repository (exit 7)" in out, out
    assert "or the folder cannot be removed" in " ".join(_prose().split())


BAD_GITS = {
    "a Git that answers its version but fails a repository command": "answers",
    "a Git whose version check fails": "fails",
    "a Git that is missing": "missing",
    "a real Git with a malformed setting (GIT_CONFIG_COUNT)": "malformed",
}


@pytest.mark.skipif(not WINDOWS_PWSH, reason="the wizard's Git trial is PowerShell; checked on Windows")
@pytest.mark.parametrize("case", list(BAD_GITS))
def test_2_a_git_that_cannot_work_stops_a_codex_team_before_any_change(lead, tmp_path, case) -> None:
    behaviour = BAD_GITS[case]
    if behaviour in ("answers", "fails"):
        lead.git_path = _bad_git(tmp_path, behaviour)
    elif behaviour == "missing":
        lead.git_path = str(tmp_path / "no-git" / "git.exe")
    else:
        lead.env_changes = {"GIT_CONFIG_COUNT": "x"}  # --version still answers; every repository command fails
    result = lead.walk()
    assert result.startswith(f"stop: {GIT_TRIAL_FAILED}") and "Nothing was changed" in result, result
    assert lead.trials == 1
    _unchanged(lead)


@pytest.mark.skipif(not WINDOWS_PWSH, reason="the wizard's Git trial is PowerShell; checked on Windows")
def test_2_the_git_trial_runs_in_tmp_or_else_temp_and_its_folder_is_removed(lead, tmp_path) -> None:
    lead.git_path = _bad_git(tmp_path, "answers")  # it records the folder it was asked to make
    calls = tmp_path / "bin" / "calls.log"
    temp = tmp_path / "only-temp"
    temp.mkdir()
    lead.env_changes = {"TMP": None, "TEMP": str(temp)}
    assert lead.walk().startswith(f"stop: {GIT_TRIAL_FAILED}")
    [made] = [json.loads(line) for line in calls.read_text(encoding="utf-8").splitlines() if '"init"' in line]
    assert Path(made[-1]).parent == temp and Path(made[-1]).name.startswith("atk-git-probe-"), made
    assert _probes(temp) == [] and not Path(made[-1]).exists()
    _unchanged(lead)


@pytest.mark.skipif(not WINDOWS_PWSH, reason="the wizard's Git trial is PowerShell; checked on Windows")
def test_2_without_tmp_and_temp_the_git_trial_stops_before_it_makes_anything(lead, tmp_path) -> None:
    """Revision 6's case: with neither set, Windows' own temporary folder follows USERPROFILE, which the folder check
    never looked at (it can be the team folder itself). The trial uses only TMP or TEMP, so it stops before Git runs.
    USERPROFILE is a separate empty folder here: PowerShell itself writes its startup data there, so as the team folder
    the folder check would refuse it as not empty before the trial."""
    home = tmp_path / "home"
    home.mkdir()
    lead.git_path = _bad_git(tmp_path, "answers")  # it records every call
    lead.env_changes = {"TMP": None, "TEMP": None, "USERPROFILE": str(home)}
    result = lead.walk()
    assert result.startswith("stop: Neither TMP nor TEMP is set") and "Nothing was changed" in result, result
    assert not (tmp_path / "bin" / "calls.log").exists() and _probes(home) == []  # Git never ran
    _unchanged(lead)


@pytest.mark.skipif(not WINDOWS_PWSH, reason="the wizard's Git trial is PowerShell; checked on Windows")
def test_2_with_the_empty_team_as_profile_and_no_tmp_or_temp_the_git_trial_stops_before_git_runs(
    lead, tmp_path
) -> None:
    """Revision 6's exact case (the Codex reviewer on #1011 slice 1, P2): TMP and TEMP cleared, and USERPROFILE at the
    empty team folder, where Windows' own temporary folder then falls back. Both are set inside the PowerShell that
    runs the real folder check and then the trial, after it started: PowerShell writes its startup data into the
    profile it starts with, so the team folder could not be that profile from the start."""
    git = _bad_git(tmp_path, "answers")  # it records every call
    team = str(lead.team).replace("'", "''")
    fallback = (
        f"[Environment]::SetEnvironmentVariable('USERPROFILE', '{team}'); "
        "[Environment]::SetEnvironmentVariable('TMP', $null); [Environment]::SetEnvironmentVariable('TEMP', $null)"
    )
    trial = _fill(_block("git-trial"), _script_values({"git": git}))
    folders = {seat: str(lead.folder(seat)) for seat in lead.seats}
    code, out = _folder_check(lead.team, folders, fallback, lead.terminal_env(), lead=lead.lead, after=trial)
    assert code != 0 and "The folders do not overlap" in out, out  # the real folder check ran, and passed
    assert "Neither TMP nor TEMP is set" in out and "Nothing was changed" in out, out
    assert not (tmp_path / "bin" / "calls.log").exists()  # Git never ran
    assert _tree(lead.team) == [] and not (lead.team.parent / "atk-scratch").exists()


@pytest.mark.skipif(not WINDOWS_PWSH, reason="the wizard's folder check is PowerShell; checked on Windows")
def test_2_a_tmp_inside_the_team_stops_the_folder_check_before_the_git_trial(lead, tmp_path) -> None:
    lead.git_path = _bad_git(tmp_path, "answers")
    (lead.team / "tmp").mkdir()  # the person's TMP (PowerShell would make it anyway when it starts)
    lead.env_changes = {"TMP": str(lead.team / "tmp")}
    result = lead.walk()
    assert result.startswith("stop: The temporary folder TMP") and "is, holds or sits inside" in result, result
    assert lead.trials == 0 and not (tmp_path / "bin" / "calls.log").exists()  # the trial never ran
    assert _tree(lead.team) == ["tmp"] and lead.ran == [] and lead.git == []


@pytest.mark.skipif(not WINDOWS_PWSH, reason="the wizard's Git trial is PowerShell; checked on Windows")
@pytest.mark.parametrize("shape_index, git", [(0, "a working Git"), (2, "a broken Git")])
def test_2_a_working_git_builds_a_codex_team_and_a_claude_only_team_needs_no_trial(
    shape_index, git, tmp_path, capsys
) -> None:
    (tmp_path / "team one").mkdir()
    lead = Lead(capsys, tmp_path / "team one", tmp_path / "skills", shape=_table("shapes")[shape_index])
    if git == "a broken Git":
        lead.git_path = _bad_git(tmp_path, "answers")
    assert lead.walk() == "built"
    assert lead.trials == (1 if shape_index == 0 else 0) and _probes(lead.temp) == []  # removed after it passed


# The Codex reviewer on #1011 slice 1 (P1): the trial took `true` from git rev-parse without its exit status, so a Git
# that prints true and exits 1 passed; W8's later check skipped init the same way, and the Codex seat had no repository
# while the team folder, no longer empty, refused every retry. Each Git command must exit 0 and print what is expected.
RULE_SEAT_GIT_EXIT = "and its exit status (`$LASTEXITCODE`) is 0**"


def _true_but_failing_rev_parse(tmp_path: Path) -> str:
    """A Git wrapper that hands every command to the real Git, except rev-parse: it prints true and exits 1."""
    fake = tmp_path / "faulty-git.cmd"
    lines = ["@echo off", 'if "%3"=="rev-parse" goto bad', f'"{GIT}" %*', "exit /b %errorlevel%", ":bad", "echo true"]
    fake.write_text("\r\n".join([*lines, "exit /b 1", ""]), encoding="utf-8")
    return str(fake)


@pytest.mark.skipif(not WINDOWS_PWSH, reason="the wizard's Git trial is PowerShell; checked on Windows")
def test_2_a_git_that_prints_true_but_fails_stops_the_git_trial_before_any_change(lead, tmp_path) -> None:
    lead.git_path = _true_but_failing_rev_parse(tmp_path)
    result = lead.walk()
    assert result.startswith(f"stop: {GIT_TRIAL_FAILED}: git rev-parse did not confirm the new repository"), result
    _unchanged(lead)


@pytest.mark.skipif(not WINDOWS_PWSH, reason="the wizard's Git trial is PowerShell; checked on Windows")
def test_2_w8s_codex_git_step_counts_only_true_with_exit_status_0_and_checks_again_after_init(lead, tmp_path) -> None:
    """The later check on its own (the trial passed, then Git broke): W8's last step, on the seat's new folder."""
    (lead.team / "seats" / "codex-rev").mkdir(parents=True)  # as W8 made it before its last step
    lead.git_path = _true_but_failing_rev_parse(tmp_path)
    assert lead.codex_folders() == "stop: Git could not make codex-rev's repository"
    assert [argv[-1] for argv in lead.git] == ["--is-inside-work-tree", "init", "--is-inside-work-tree"], lead.git


# The Codex reviewer on #1011 slice 1 (round 2, P1): W8's Codex step accepted the check after init without asking
# whether init itself succeeded. A failed init can leave a repository that rev-parse accepts (true, exit 0) while
# git status fails on its corrupt index, so the wizard reported the team built with an unusable Codex seat.
RULE_SEAT_INIT_EXIT = "which **must itself exit 0**"


@pytest.mark.skipif(not WINDOWS_PWSH, reason="the wizard's Git trial is PowerShell; checked on Windows")
def test_2_a_failed_git_init_in_a_codex_seat_folder_stops_w8_even_when_the_check_then_passes(lead, tmp_path) -> None:
    fake = tmp_path / "faulty-init.cmd"  # the reviewer's wrapper: real Git, but the seat's init corrupts and fails
    lines = ["@echo off", 'if "%3"=="init" goto bad', f'"{GIT}" %*', "exit /b %errorlevel%", ":bad", f'"{GIT}" %*']
    fake.write_text("\r\n".join([*lines, 'echo corrupt>"%~2\\.git\\index"', "exit /b 1", ""]), encoding="utf-8")
    lead.git_path = str(fake)  # the trial's own init (git init --quiet <folder>) goes to the real Git and passes
    assert lead.walk() == "stop: git init failed for codex-rev's folder (exit 1)"
    assert lead.trials == 1 and lead.git[-1][-1] == "init"  # stopped at once: no check after the failed init
    seat = lead.team / "seats" / "codex-rev"
    accepted = subprocess.run([GIT, "-C", str(seat), "rev-parse", "--is-inside-work-tree"], capture_output=True)  # noqa: S603
    assert accepted.returncode == 0 and accepted.stdout.strip() == b"true"  # what the check alone would have taken
    assert subprocess.run([GIT, "-C", str(seat), "status"], capture_output=True).returncode != 0  # noqa: S603


def _folder_check(
    team: Path,
    folders: dict,
    before: str = "",
    env: dict | None = None,
    *,
    long_ok: bool = False,
    lead: str = "claude-lead",
    after: str = "",
) -> tuple[int, str]:
    """W8's folder-check block, filled (one line per seat) and run by the real PowerShell, after `before` (stand-ins)
    and followed by `after` in the same process (W8's next block). Returns (exit, output). Unless `long_ok`, a team past
    the computed length rule never runs it (see _too_long)."""
    if not long_ok:
        _room_for(team, list(folders), lead)
    lines = []
    for line in _lines("folder-check"):
        if "<seat>" in line:
            lines += [_fill(line, _script_values({"seat": seat, "seat folder": str(f)})) for seat, f in folders.items()]
        else:
            lines.append(_fill(line, _script_values({"team": str(team), "lead": lead})))
    script = "\n".join([*lines, after])
    command = f"{before}; try {{ {script} }} catch {{ [Console]::Error.WriteLine($_.Exception.Message); exit 1 }}"
    run = subprocess.run(
        ["pwsh", "-NoProfile", "-NonInteractive", "-Command", command],  # noqa: S603
        capture_output=True,
        text=True,
        timeout=120,
        env=env,
    )
    return run.returncode, run.stdout + run.stderr


# The Codex reviewer on #1010: a folder the person chose may also CONTAIN another seat's folder (or the lead's, or the
# team folder), and then that seat inherits its instructions. W8 compares every pair, both ways, before any change.
OVERLAPS = {
    "a seat folder that is the parent of a later seat's folder": ({"claude-dev-1": "{team}\\seats"}, "claude-dev-1"),
    "a later seat's folder that is the parent of an earlier one": ({"codex-rev": "{team}\\seats"}, "codex-rev"),
    "equal folders": ({"claude-dev-1": "{tmp}\\same", "claude-dev-2": "{tmp}\\same"}, "the same folder as"),
    "a seat folder that is the team folder": ({"claude-dev-2": "{team}"}, "the team folder"),
    "a seat folder that contains the team and lead folders": ({"claude-dev-2": "{tmp}"}, "your folder"),
    "a seat folder inside the lead's folder": ({"codex-rev": "{team}\\lead\\rev"}, "your folder"),
    "mixed case and a trailing slash": ({"claude-dev-1": "{TEAM}\\SEATS\\CLAUDE-DEV-2\\"}, "the same folder as"),
    "a dot-dot path to the same folder": ({"claude-dev-1": "{team}\\seats\\x\\..\\claude-dev-2"}, "the same folder as"),
}


def _layout(raw: dict, team: Path, tmp: Path) -> dict:
    fill = {"{team}": str(team), "{TEAM}": str(team).upper(), "{tmp}": str(tmp)}
    out = {}
    for seat, value in raw.items():
        for key, real in fill.items():
            value = value.replace(key, real)
        out[seat] = value
    return out


# The sweep on #1010 (path types): a file the wizard writes that exists as a folder passed W8, which then changed the
# roster before the file step failed. W8's folder check now refuses it first.
WRITES_REFUSAL = "A file the wizard writes is a folder"
AS_FOLDER = {
    "the team policy": "TEAM-POLICY.md",
    "the start script": "start-team.ps1",
    "the check script": "check-team.ps1",
    "the lead's instruction file": "lead\\CLAUDE.md",
    "a Codex seat's instruction file": "seats\\codex-rev\\AGENTS.md",
}


@pytest.mark.skipif(not WINDOWS_PWSH, reason="the wizard's folder check is PowerShell; checked on Windows")
@pytest.mark.parametrize("where", list(AS_FOLDER))
def test_2_a_folder_where_the_wizard_writes_a_file_stops_it_before_any_change(lead, where) -> None:
    path = lead.team / AS_FOLDER[where]
    path.mkdir(parents=True)
    result = lead.walk()
    assert result.startswith(f"stop: {WRITES_REFUSAL}: {path}.") and "Nothing was changed" in result, result
    assert lead.ran == [] and lead.git == [] and path.is_dir() and not (lead.team / ".agenttalk").exists()


@pytest.mark.skipif(not WINDOWS_PWSH, reason="the wizard's folder check is PowerShell; checked on Windows")
@pytest.mark.parametrize("case", list(OVERLAPS))
def test_2_the_folder_check_refuses_overlapping_folders(case, tmp_path) -> None:
    """W8's check itself, with every seat's folder: it still guards the default folders, so it is kept, and these
    layouts (which the wizard no longer offers) show it compares both ways."""
    team = tmp_path / "team one"
    team.mkdir()
    raw, named = OVERLAPS[case]
    folders = _layout(raw, team, tmp_path)
    everyone = {seat: str(team / "seats" / seat) for seat in SEATS} | folders
    code, out = _folder_check(team, everyone, env=_script_env(tmp_path))
    assert code != 0 and "The folders overlap" in out, out
    assert named in out, out
    for seat, folder in folders.items():
        assert seat in out and folder in out, (seat, out)  # the refusal names the folders
    assert list(team.iterdir()) == []  # the check changes nothing


# The Codex reviewer on #1010: a junction makes two different-looking folders one (C:\x\alias\child is C:\x\real\child),
# which no comparison of written paths can see. A folder of the team that is a link to another place is refused, named,
# and never followed, removed or changed: before any change (W8) and again before any launch (the start script).
LINKED = {"a seat folder": "seats/claude-dev-1", "the seats folder": "seats", "the lead's folder": "lead"}


def _is_link(path: Path) -> bool:
    """A junction or a symbolic link (a Windows reparse point), read without following it. The standard
    junction test came only in Python 3.12, and the project supports 3.10."""
    if not os.path.lexists(path):
        return False
    return bool(getattr(os.lstat(path), "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT)


def _junction(link: Path, target: Path) -> None:
    """A junction made inside the test's own temporary folder; skips with the reason if the machine refuses."""
    target.mkdir(parents=True, exist_ok=True)
    make = f"New-Item -ItemType Junction -Path {_quoted(str(link))} -Target {_quoted(str(target))} | Out-Null"
    run = subprocess.run(
        ["pwsh", "-NoProfile", "-NonInteractive", "-Command", make],  # noqa: S603
        capture_output=True,
        text=True,
        timeout=60,
    )
    if run.returncode != 0 or not _is_link(link):
        pytest.skip(f"this machine refused to make a junction: {run.stdout + run.stderr}")


@pytest.mark.skipif(not WINDOWS_PWSH, reason="the wizard's folder check is PowerShell; checked on Windows")
@pytest.mark.parametrize("where", list(LINKED))
def test_2_a_folder_that_is_a_link_stops_the_wizard_before_any_change(where, lead, tmp_path) -> None:
    link = lead.team / LINKED[where]
    link.parent.mkdir(parents=True, exist_ok=True)
    target = tmp_path / "elsewhere"
    _junction(link, target)
    result = lead.walk()
    assert result.startswith("stop: A folder is a link to another place"), result
    assert str(link) in result and "Nothing was changed" in result, result
    assert not (lead.team / ".agenttalk").exists() and lead.ran == [] and lead.git == []
    assert _is_link(link) and list(target.iterdir()) == []  # not followed, removed or changed


# The review bot on #1010: the folders the script writes through or grants (logs, pids, the store, the scratch root
# and its seat folders) may not be links either: each is checked, parents first, before anything is made or written.
RUNTIME = {
    "logs": "logs",
    "pids": "pids",
    "the store": ".agenttalk",
    "the scratch root": "../atk-scratch",
    "a seat's scratch folder": "../atk-scratch/claude-dev-1",
}


def _make_link(folder: Path, tmp_path: Path) -> Path:
    """Puts a junction at `folder` (its contents, if any, move to the junction's target). Returns the target."""
    target = tmp_path / f"target-{folder.name}"
    if folder.exists():
        shutil.move(str(folder), str(target))
    folder.parent.mkdir(parents=True, exist_ok=True)
    _junction(folder, target)
    return target


@pytest.mark.skipif(not WINDOWS_PWSH, reason="the wizard's folder check is PowerShell; checked on Windows")
@pytest.mark.parametrize("where", list(RUNTIME))
def test_2_a_runtime_folder_that_is_a_link_stops_the_wizard_before_any_change(where, lead, tmp_path) -> None:
    folder = (lead.team / RUNTIME[where]).resolve(strict=False)
    target = _make_link(folder, tmp_path)
    result = lead.walk()
    assert result.startswith("stop: A folder is a link to another place") and str(folder) in result, result
    assert lead.ran == [] and lead.git == [] and not (lead.team / "seats").exists()
    assert _is_link(folder) and list(target.iterdir()) == []  # not followed, nothing written through it


@pytest.mark.skipif(not WINDOWS_PWSH, reason="the start script is for Windows with PowerShell 7")
@pytest.mark.parametrize("where", list(RUNTIME))
def test_5_a_runtime_folder_that_is_a_link_stops_the_start_script_before_anything(where, lead, tmp_path) -> None:
    script, status = _lock_script(lead, tmp_path)
    folder = (lead.team / RUNTIME[where]).resolve(strict=False)
    target = _make_link(folder, tmp_path)
    before = sorted(p.name for p in target.iterdir())
    code, out = _run(script, f"{status}; {START_STAND_IN}", _script_env(tmp_path))
    assert code != 0 and "A folder is a link to another place" in out and str(folder) in out, out
    assert "Nothing was started" in out and "STAND-IN START" not in out, out
    assert _is_link(folder) and sorted(p.name for p in target.iterdir()) == before
    for made in ("logs", "pids"):  # nothing was made before the check
        assert not (lead.team / made).exists() or _is_link(lead.team / made), made


# The Codex reviewer on #1010: looking up <team>\seats\<seat> when <team>\seats is a link already reads through the
# link. A spy around Get-Item records every lookup: once a parent is a link, nothing below it is looked up.
LOOKUP_SPY = (
    "function global:Get-Item { [CmdletBinding()] param([string]$LiteralPath, [switch]$Force) "
    "[System.IO.File]::AppendAllText($env:LOOKUP_LOG, $LiteralPath + [Environment]::NewLine); "
    "Microsoft.PowerShell.Management\\Get-Item -LiteralPath $LiteralPath -Force:$Force }"
)


def _lookups(log: Path) -> list[str]:
    return log.read_text(encoding="utf-8").splitlines() if log.exists() else []


# #1011 item 5 (the review bot on #1010, 4799524963; the maintainers' read 7443947344): Claude Code reads instruction
# files in every folder above the one it starts in, so a file above the team folder reached every Claude seat and the
# lead, and nothing said so. W3 now lists them, read only, from the drive down, following no link; a link or a place it
# could not read is listed as not checked, never as "none found"; W7's plan carries both lines and the person decides.
DENY_SPY = (
    "function global:Get-Item { [CmdletBinding()] param([string]$LiteralPath, [switch]$Force) "
    "[System.IO.File]::AppendAllText($env:LOOKUP_LOG, $LiteralPath + [Environment]::NewLine); "
    "if ($LiteralPath -eq $env:DENY_PATH) { $PSCmdlet.WriteError([System.Management.Automation.ErrorRecord]::new("
    "[System.UnauthorizedAccessException]::new('Access is denied.'), 'Denied', 'PermissionDenied', $LiteralPath)); "
    "return } Microsoft.PowerShell.Management\\Get-Item -LiteralPath $LiteralPath -Force:$Force }"
)


def _files_above(team: Path, tmp_path: Path, deny: Path | None = None) -> tuple[dict, list[str]]:
    """W3's files-above block, filled with `team` and run by the real PowerShell under a lookup spy that refuses
    `deny` as unreadable. Returns its two lists (only what lies in `tmp_path`) and every path it looked up."""
    log = tmp_path / "lookups.log"
    env = {**_script_env(tmp_path), "LOOKUP_LOG": str(log), "DENY_PATH": str(deny or "")}
    script = _fill(_block("files-above"), _script_values({"team": str(team)}))
    run = subprocess.run(  # noqa: S603
        ["pwsh", "-NoProfile", "-NonInteractive", "-Command", f"{DENY_SPY}; {script}"],
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert run.returncode == 0, run.stdout + run.stderr
    lines = dict(line.split(": ", 1) for line in run.stdout.splitlines() if ": " in line)
    found = lines[f"Instruction files above {team}"].split("; ")  # the first line names the team folder
    unchecked = lines["Not checked"].split("; ")
    mine = {"found": [p for p in found if p.startswith(str(tmp_path))]}
    mine["unchecked"] = [p for p in unchecked if p.startswith(str(tmp_path))]
    return mine, _lookups(log)


def _bytes(folder: Path) -> dict:
    return {str(p): (p.read_bytes() if p.is_file() else None) for p in sorted(folder.rglob("*"))}


# The Codex reviewer on #1011 slice 2 (P2): the block looked things up before the team folder's path had been checked,
# so a network path (a real lookup can contact a remote share), a relative path or another unsupported one was looked
# at. It now checks the path first, as W8 does, and refuses such a path before its first lookup.
REFUSED_TEAMS = {
    "a network path": "\\\\example.invalid\\share\\team",
    "a relative path": "team",
    "a drive without a root": "C:team",
    "a path from the current drive's root": "\\team",
    "a .. part": "C:\\a\\..\\team",
    "a short 8.3 name": "C:\\PROGRA~1\\team",
    "a trailing backslash": "C:\\a\\team\\",
}
LOOKUP_STOP = (
    "function global:Get-Item { [CmdletBinding()] param([string]$LiteralPath, [switch]$Force) "
    "Write-Host 'LOOKUP_INVOKED'; throw 'stopped before any lookup' }"
)


@pytest.mark.skipif(not WINDOWS_PWSH, reason="the files-above block is PowerShell; checked on Windows")
@pytest.mark.parametrize("case", list(REFUSED_TEAMS))
def test_2_the_files_above_block_refuses_an_unsupported_team_path_before_any_lookup(case, tmp_path) -> None:
    team = REFUSED_TEAMS[case]
    script = _fill(_block("files-above"), _script_values({"team": team}))
    command = f"{LOOKUP_STOP}; try {{ {script} }} catch {{ [Console]::Error.WriteLine($_.Exception.Message); exit 1 }}"
    run = subprocess.run(  # noqa: S603
        ["pwsh", "-NoProfile", "-NonInteractive", "-Command", command],
        env=_script_env(tmp_path),
        capture_output=True,
        text=True,
        timeout=120,
    )
    out = run.stdout + run.stderr
    assert run.returncode != 0 and "LOOKUP_INVOKED" not in out, out  # nothing was looked up
    assert f"The team folder {team} cannot be used" in out and "Nothing was looked up" in out, out


# The maintainers' read of #1011 slice 2 (P2): the block took a drive Windows did not report (Get-PSDrive gave
# nothing) as safe and looked it up; W8 refuses that drive. The block now needs the drive's kind before any lookup.
DRIVE_STUBS = {
    "Get-PSDrive gives nothing": "function global:Get-PSDrive { param($Name, $PSProvider, $ErrorAction) }",
    "Get-PSDrive fails": "function global:Get-PSDrive { param($Name, $PSProvider, $ErrorAction) throw 'query failed' }",
}


@pytest.mark.skipif(not WINDOWS_PWSH, reason="the files-above block is PowerShell; checked on Windows")
@pytest.mark.parametrize("case", list(DRIVE_STUBS))
def test_2_the_files_above_block_refuses_a_drive_whose_kind_it_cannot_check_before_any_lookup(case, tmp_path) -> None:
    script = _fill(_block("files-above"), _script_values({"team": "Z:\\team"}))
    stubs = f"{DRIVE_STUBS[case]}; {LOOKUP_STOP}"
    command = f"{stubs}; try {{ {script} }} catch {{ [Console]::Error.WriteLine($_.Exception.Message); exit 1 }}"
    run = subprocess.run(  # noqa: S603
        ["pwsh", "-NoProfile", "-NonInteractive", "-Command", command],
        env=_script_env(tmp_path),
        capture_output=True,
        text=True,
        timeout=120,
    )
    out = run.stdout + run.stderr
    assert run.returncode != 0 and "LOOKUP_INVOKED" not in out, out  # nothing was looked up
    assert "The team folder Z:\\team cannot be used: the kind of its drive could not be checked" in out, out
    assert "Nothing was looked up" in out, out


@pytest.mark.skipif(not WINDOWS_PWSH, reason="the files-above block is PowerShell; checked on Windows")
def test_2_instruction_files_above_the_team_folder_are_listed_and_nothing_changes(tmp_path) -> None:
    a, b = tmp_path / "a", tmp_path / "a" / "b"
    for rel in ("a\\CLAUDE.md", "a\\AGENTS.md", "a\\b\\CLAUDE.local.md", "a\\b\\.claude\\CLAUDE.md"):
        path = _inside(tmp_path, rel)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("someone's own rules\n", encoding="utf-8")
    (b / ".claude" / "rules").mkdir()
    (b / ".claude" / "rules" / "x.md").write_text("a rule\n", encoding="utf-8")
    before = _bytes(a)
    result, _ = _files_above(b / "team", tmp_path)
    names = ["CLAUDE.md", "AGENTS.md", "b\\CLAUDE.local.md", "b\\.claude\\CLAUDE.md", "b\\.claude\\rules"]
    assert result == {"found": [str(_inside(a, name)) for name in names], "unchecked": []}, result  # drive down
    assert _bytes(a) == before and not (b / "team").exists()  # only looked: no file opened, moved or made
    plan = _block("plan")
    assert "Instruction files above the team folder: <files above>" in plan  # W7 carries both lines
    assert "and that your human decides: move it themselves, choose another team folder, or go on" in _prose()
    empty, _ = _files_above(tmp_path / "x" / "team", tmp_path)  # control: nothing above (in this test's folder)
    assert empty == {"found": [], "unchecked": []}, empty


# The Codex reviewer on #1011 slice 2 (P2): W6 chooses the team folder after W3, and W7 offers another one after the
# list, but nothing ran W3 again, so the plan could carry the list of another folder. The lead now scans again
# whenever the team folder changes before the yes, and the plan carries the list of the folder chosen last.
RULE_RESCAN = "**Whenever the team folder changes before the yes, run W3's files-above block again**"


def _plan_files_above(chosen: list[Path], tmp_path: Path) -> dict:
    """The plan's <files above> as the lead fills it after the team folder was, in turn, each of `chosen`: W3 scanned
    the first; under the rescan rule the lead scans each new one again and keeps the last list."""
    return _files_above(chosen[-1] if RULE_RESCAN in _prose() else chosen[0], tmp_path)[0]


@pytest.mark.skipif(not WINDOWS_PWSH, reason="the files-above block is PowerShell; checked on Windows")
def test_7_the_plan_carries_the_files_above_list_of_the_team_folder_chosen_last(tmp_path) -> None:
    first, second = tmp_path / "first", tmp_path / "second"
    first.mkdir()
    second.mkdir()
    (second / "CLAUDE.md").write_text("someone's own rules\n", encoding="utf-8")
    assert _files_above(first / "team", tmp_path)[0] == {"found": [], "unchecked": []}  # what W3 showed first
    chosen = [first / "team", second / "team"]  # then the person chose a team folder in the second parent
    assert _plan_files_above(chosen, tmp_path) == {"found": [str(second / "CLAUDE.md")], "unchecked": []}


@pytest.mark.skipif(not WINDOWS_PWSH, reason="the files-above block is PowerShell; checked on Windows")
@pytest.mark.parametrize("where", ["a folder above the team folder", "a .claude folder above it"])
def test_2_a_link_above_the_team_folder_is_listed_as_not_checked_and_never_followed(where, tmp_path) -> None:
    a = tmp_path / "a"
    if where == "a folder above the team folder":
        (tmp_path / "real" / "b").mkdir(parents=True)
        (tmp_path / "real" / "CLAUDE.md").write_text("rules\n", encoding="utf-8")
        _junction(a, tmp_path / "real")
        result, looked = _files_above(a / "b" / "team", tmp_path)
        assert result == {"found": [], "unchecked": [f"{a} (a link, not followed, and nothing below it was looked at)"]}
    else:
        (a / "CLAUDE.md").parent.mkdir(parents=True)
        (a / "CLAUDE.md").write_text("rules\n", encoding="utf-8")
        (tmp_path / "real-claude" / "CLAUDE.md").parent.mkdir(parents=True)
        (tmp_path / "real-claude" / "CLAUDE.md").write_text("rules\n", encoding="utf-8")
        _junction(a / ".claude", tmp_path / "real-claude")
        result, looked = _files_above(a / "team", tmp_path)
        assert result == {"found": [str(a / "CLAUDE.md")], "unchecked": [f"{a / '.claude'} (a link, not followed)"]}
    link = a if where == "a folder above the team folder" else a / ".claude"
    assert not [path for path in looked if path.startswith(f"{link}\\")], looked  # nothing below the link


@pytest.mark.skipif(not WINDOWS_PWSH, reason="the files-above block is PowerShell; checked on Windows")
@pytest.mark.parametrize("where", ["a folder above the team folder", "a file above it"])
def test_2_a_place_above_the_team_folder_that_cannot_be_read_is_not_checked_not_none(where, tmp_path) -> None:
    a = tmp_path / "a"
    (a / "b").mkdir(parents=True)
    (a / "CLAUDE.md").write_text("rules\n", encoding="utf-8")
    (a / "b" / "AGENTS.md").write_text("rules\n", encoding="utf-8")
    if where == "a folder above the team folder":
        result, _ = _files_above(a / "b" / "team", tmp_path, deny=a)
        assert result == {"found": [], "unchecked": [f"{a} (it could not be read, and nothing below it was looked at)"]}
    else:
        result, _ = _files_above(a / "b" / "team", tmp_path, deny=a / "CLAUDE.md")
        found, unchecked = [str(a / "b" / "AGENTS.md")], [f"{a / 'CLAUDE.md'} (it could not be read)"]
        assert result == {"found": found, "unchecked": unchecked}, result


# The review bot on #1010: the check started at <team>\seats and never looked at <team> itself, so a team folder that
# is a link was followed. Both checks now look at the team folder first. The Codex reviewer on #1010: W8 then still
# looked for the instruction files inside the team folder before that check; the folder check now comes first in W8.
def _team_as_link(team: Path, tmp_path: Path) -> Path:
    """Moves the team folder's contents out and puts a junction to them in its place. Returns the target."""
    real = tmp_path / "real-team"
    shutil.move(str(team), str(real))
    _junction(team, real)
    return real


# The maintainers' short look on #1010: a junction ABOVE the team folder also passed W8. The checks now look at every
# folder above the team folder first, from the drive down, and stop at the first link.
def _link_at(where: str, lead: Lead, tmp_path: Path) -> tuple[Path, Path]:
    """A junction at the team folder, or at its parent (the team folder then reached through it; `lead.team` follows).
    Returns (the junction, its target)."""
    if where == "the team folder":
        return lead.team, _team_as_link(lead.team, tmp_path)
    real = tmp_path / "real-parent"
    real.mkdir()
    shutil.move(str(lead.team), str(real / lead.team.name))
    link = tmp_path / "link"  # short: the team behind it stays well inside the length rule (#1010)
    _junction(link, real)
    lead.team = link / lead.team.name
    return link, real


def _above(path: Path) -> list[str]:
    """Every folder above `path`, from the drive down, as the checks look them up."""
    return [str(p) for p in reversed(path.parents)]


def _tree(folder: Path) -> list[str]:
    return sorted(str(p.relative_to(folder)) for p in folder.rglob("*"))


@pytest.mark.skipif(not WINDOWS_PWSH, reason="the wizard's folder check is PowerShell; checked on Windows")
@pytest.mark.parametrize("in_target", [None, "CLAUDE.md"])
@pytest.mark.parametrize("where", ["the team folder", "its parent"])
def test_2_a_team_folder_that_is_a_link_stops_the_wizard_before_any_change(lead, tmp_path, where, in_target) -> None:
    """The whole of W8, with the spy on its folder check and the lead's own lookups recorded: the folders above the
    link and the link itself are the only things looked up, even with an instruction file in the team folder behind
    the link."""
    link, real = _link_at(where, lead, tmp_path)
    if in_target:
        (real if link == lead.team else real / lead.team.name).joinpath(in_target).write_text("rules\n", "utf-8")
    before = _tree(real)
    lead.spy_env = {**_script_env(tmp_path), "LOOKUP_LOG": str(tmp_path / "lookups.log")}
    result = lead.walk()
    assert result.startswith("stop: A folder is a link to another place") and f"{link}." in result, result
    assert lead.looked == [*_above(link), str(link)], lead.looked  # the link, and nothing inside it
    assert lead.ran == [] and lead.git == [] and _tree(real) == before


@pytest.mark.skipif(not WINDOWS_PWSH, reason="the start script is for Windows with PowerShell 7")
@pytest.mark.parametrize("where", ["the team folder", "its parent"])
def test_5_a_team_folder_that_is_a_link_stops_the_start_script_before_anything(lead, tmp_path, where) -> None:
    _script, status = _lock_script(lead, tmp_path)
    link, real = _link_at(where, lead, tmp_path)
    _write_start_script(lead, tmp_path, lead.team)  # the full path written in is the one reached through the link
    before = _tree(real)
    log = tmp_path / "lookups.log"
    env = {**_script_env(tmp_path), "LOOKUP_LOG": str(log)}
    code, out = _run(lead.team / "start-team.ps1", f"{status}; {START_STAND_IN}; {LOOKUP_SPY}", env)
    assert code != 0 and "A folder is a link to another place" in out and f"{link}." in out, out
    assert "Nothing was started" in out and "STAND-IN START" not in out, out
    looked = _lookups(log)
    temp = tmp_path / "temp"  # TEMP and TMP (the same folder here) are first looked at for a link on the way
    temps = [*_above(temp), str(temp)] * 2
    assert looked == [*temps, *_above(link), str(link)], looked  # then the link, and nothing below it
    assert _is_link(link) and _tree(real) == before


# Our Codex reviewer on #1010: with a relative team folder the list of folders above it is empty, so a linked current
# folder or parent was never checked, and the scripts resolved it against another working folder. The team folder must
# be a full path; W8 and the scripts refuse any other value before they look at anything.
FULL_PATH_REFUSAL = "The team folder must be a full path"
NOT_FULL = ["team one", "..\\team one", "C:team one", "\\team one", "C:\\x\\..\\team one", "\\\\?\\C:\\team one"]


@pytest.mark.skipif(not WINDOWS_PWSH, reason="the wizard's folder check is PowerShell; checked on Windows")
@pytest.mark.parametrize("value", NOT_FULL)
def test_2_a_team_folder_that_is_not_a_full_path_stops_the_folder_check_before_any_lookup(
    tmp_path, monkeypatch, value
) -> None:
    monkeypatch.chdir(tmp_path)  # a relative value can only ever reach the test's own folder
    log = tmp_path / "lookups.log"
    folders = {seat: f"{value}\\seats\\{seat}" for seat in SEATS}
    env = {**_script_env(tmp_path), "LOOKUP_LOG": str(log)}
    code, out = _folder_check(Path(value), folders, LOOKUP_SPY, env)
    assert code != 0 and FULL_PATH_REFUSAL in out and f": {value}. Nothing was changed." in out, out
    assert _lookups(log) == [], _lookups(log)


@pytest.mark.skipif(not WINDOWS_PWSH, reason="the wizard's folder check is PowerShell; checked on Windows")
def test_2_a_relative_team_folder_stops_the_wizard_before_any_lookup(lead, tmp_path, monkeypatch) -> None:
    """The whole of W8 with a relative team folder (the test's own team folder, named from its parent)."""
    monkeypatch.chdir(tmp_path)
    real = lead.team
    before = _tree(real)
    lead.team = Path(real.name)
    lead.spy_env = {**_script_env(tmp_path), "LOOKUP_LOG": str(tmp_path / "lookups.log")}
    result = lead.walk()
    assert result.startswith(f"stop: {FULL_PATH_REFUSAL}"), result
    assert lead.looked == [] and lead.ran == [] and lead.git == [], (lead.looked, lead.ran)
    assert _tree(real) == before


# The maintainers' sweep on #1010 (round 13): a valid 240-character team folder name (a 359-character full path)
# passed W8; init, the roster and the files were made, then Git failed "Filename too long" for the Codex seat and the
# store stayed. W6 states a conservative limit and W8's Get-PathProblem applies it, before any write, to every folder
# of the team with room for what is built inside it: Git's own files in a seat's folder (up to about 66 characters)
# and the store's files in the team folder (up to about 61 plus a seat's name), so 70 plus the longest seat name.
RULE_PATH_LENGTH = "**Not too long:**"
PATH_ROOM = 70
# The maintainers' guard on #1010: a test may skip for a too-long temporary folder only off Windows. On Windows, where
# the guide runs, it must run, so there a temporary folder that takes its team past the length rule fails the test.
SKIP_WHEN_TOO_LONG = sys.platform != "win32"


def _past_length_rule(team, workers, lead: str = "") -> bool:
    """W8's length rule for the team folder, computed from the test's own path and seat names before anything runs:
    the path, its deepest real folder (\\seats\\ and the longest worker name, or \\lead) and room for what is built in
    it (70 and the longest name, the lead's included) within 259 (#1011 item 12)."""
    worker = max((len(seat) for seat in workers), default=0)
    longest = max(worker, len(lead))
    return len(str(team)) + PATH_ROOM + longest + max(len("\\seats\\") + worker, len("\\lead")) > 259


def _too_long(folder) -> None:
    """W6 and W8 apply the length rule before the bracket rule, the overlap, temporary-folder and new-or-empty checks
    and the build. Where the computed length of the test's own team folder is past it, the test's temporary folder
    and not the test would decide the outcome (macOS gives pytest about 140 characters): the test skips off Windows
    and fails on Windows, never passed on the length stop. Only the length rule's own test (`Lead.long_ok`) expects
    the stop. Never decided from a refusal's text: a wrong length refusal on a path that fits fails its test."""
    reason = f"the test's temporary folder is too long for the team folder's length rule: {folder}"
    if not SKIP_WHEN_TOO_LONG:
        pytest.fail(f"{reason} (on Windows this test must run: give pytest a shorter --basetemp)")
    pytest.skip(reason)


def _room_for(team, workers, lead: str = "") -> None:
    if _past_length_rule(team, workers, lead):
        _too_long(team)


@pytest.mark.parametrize("windows", [True, False], ids=["on Windows", "off Windows"])
def test_0_a_team_past_the_length_rule_fails_on_windows_and_skips_only_elsewhere(windows, monkeypatch) -> None:
    monkeypatch.setattr(sys.modules[__name__], "SKIP_WHEN_TOO_LONG", not windows)
    seats = ["claude-dev-1", "codex-rev"]
    at_limit = "C:\\" + "t" * 155
    assert len(at_limit) == 158  # the guide's limit for these seats
    _room_for(at_limit, seats)  # fits: no skip and no failure, on either platform
    _room_for(at_limit + "tt", seats[1:])  # two characters longer, but with the shorter seat name alone it fits
    with pytest.raises(pytest.fail.Exception if windows else pytest.skip.Exception, match="too long") as stopped:
        _room_for(at_limit + "t", seats)
    assert at_limit + "t" in str(stopped.value)


# #1011 item 12: with a lead longer than every worker, W8 counted the lead's name twice (as if a seat's folder had it),
# so it refused a team folder the plan (W6) had accepted. W8 measures the deepest real folder (\seats\ and the longest
# worker name, or \lead) plus room for the longest name, the lead's included; the tests' own precheck does the same.
LENGTH_CASES = {
    "a lead longer than the workers": ("l" * 20, ["a1", "b12"]),
    "a lead as long as the longest worker": ("l" * 12, ["w" * 12, "b"]),
    "a lead shorter than the workers": ("ll", ["w" * 12, "b"]),
}


@pytest.mark.parametrize("over", [0, 1], ids=["259 in all", "260 in all"])
@pytest.mark.parametrize("case", list(LENGTH_CASES))
def test_2_the_length_rule_takes_the_deepest_real_folder_and_the_longest_name_the_leads_included(
    case, over, tmp_path
) -> None:
    lead, workers = LENGTH_CASES[case]
    worker = max(len(name) for name in workers)
    limit = 259 - PATH_ROOM - max(worker, len(lead)) - len("\\seats\\") - worker  # the deepest folder is a worker's
    name = limit - len(str(tmp_path)) - 1
    if name < 1:
        _too_long(tmp_path)  # no team folder of `limit` characters fits below it
    team = tmp_path / ("t" * (name + over))
    assert len(str(team)) == limit + over
    assert _past_length_rule(team, workers, lead) == bool(over)  # the tests' own precheck: 259 fits, 260 does not
    if WINDOWS_PWSH:  # and W8's own block, as written
        folders = {seat: str(team / "seats" / seat) for seat in workers}
        code, out = _folder_check(team, folders, env=_script_env(tmp_path), long_ok=True, lead=lead)
        assert ("cannot be used: it is too long" in out) == bool(over) and (code != 0) == bool(over), out


@pytest.mark.parametrize("over", [0, 1], ids=["at the limit", "one character over"])
def test_2_a_team_folder_too_long_for_what_the_team_builds_stops_the_wizard_before_any_change(
    over, tmp_path, capsys
) -> None:
    seats = [name.strip() for name in _table("shapes")[0]["Seats"].split(",")][1:]
    longest = max(len(seat) for seat in seats)
    limit = 259 - PATH_ROOM - longest - len("\\seats\\") - longest  # the longest folder is a seat's
    name = limit - len(str(tmp_path)) - 1
    if name < 1:
        _too_long(tmp_path)  # no team folder of `limit` characters fits below it
    team = tmp_path / ("t" * (name + over))
    assert len(str(team)) == limit + over
    lead = Lead(capsys, team, tmp_path / "skills")
    lead.long_ok = True
    result = lead.walk()
    if not over:
        assert result == "built", result  # at the limit W8 builds the team, Git and the store included
        return
    assert result == f"stop: the folder {team / 'seats' / seats[0]} is too long for what the team builds in it", result
    assert not team.exists() and lead.ran == [] and lead.git == []
    assert limit == 158 and "allows a team folder of up to 158 characters" in " ".join(_prose().split())
    if WINDOWS_PWSH:  # and W8's Get-PathProblem, before any write
        code, out = lead.folder_check()
        assert code != 0 and "too long" in out and "Nothing was changed" in out, out
        assert not team.exists()


# The review bot on #1010 (4816019949): W8 took the longest name over the workers only, so a custom roster whose lead
# has the longest name passed near the limit; init then failed writing .agenttalk\state\<lead>.cursor after it had
# made the store, and the folder was no longer empty for a second try. The maximum now covers every seat, the lead too.
def test_2_a_long_lead_name_counts_in_the_length_rule_before_any_change(tmp_path, capsys) -> None:
    lead_name, workers = "l" * 64, ["a", "b"]  # the longest name the product allows, and the shortest
    shape = {**_table("shapes")[0], "Seats": ", ".join([lead_name, *workers]), "Reviewer": "b"}
    limit = 259 - PATH_ROOM - 1 - len("\\seats\\") - 1  # what the workers' names alone would allow: 180
    name = limit - len(str(tmp_path)) - 1
    if name < 1:
        _too_long(tmp_path)  # no team folder of `limit` characters fits below it
    team = tmp_path / ("t" * name)
    assert len(str(team)) == limit and not _past_length_rule(team, workers), team
    lead = Lead(capsys, team, tmp_path / "skills", shape=shape)
    lead.long_ok = True
    assert lead.walk() == f"stop: the folder {team} is too long for what the team builds in it"  # W6, before W7
    assert not team.exists() and lead.ran == [] and lead.git == []
    assert "adds 70 characters and the longest seat name, yours included," in " ".join(_prose().split())
    if WINDOWS_PWSH:  # and W8's folder check, before any change
        code, out = lead.folder_check()
        assert code != 0 and f"The team folder {team} cannot be used: it is too long" in out, out
        assert "Nothing was changed" in out and not team.exists(), out


@pytest.mark.skipif(not WINDOWS_PWSH, reason="the start script is for Windows with PowerShell 7")
def test_5_a_start_script_with_a_relative_team_folder_stops_before_anything(lead, tmp_path, monkeypatch) -> None:
    _script, status = _lock_script(lead, tmp_path)
    value = lead.team.name
    script = _write_start_script(lead, tmp_path, Path(value))
    monkeypatch.chdir(tmp_path)  # a relative value can only ever reach the test's own folder
    before = _tree(lead.team)
    log = tmp_path / "lookups.log"
    env = {**_script_env(tmp_path), "LOOKUP_LOG": str(log)}
    code, out = _run(script, f"{status}; {START_STAND_IN}; {LOOKUP_SPY}", env)
    assert code != 0 and FULL_PATH_REFUSAL in out and f": {value}. Nothing was started." in out, out
    assert "STAND-IN START" not in out and _lookups(log) == [], out
    assert _tree(lead.team) == before


@pytest.mark.skipif(not WINDOWS_PWSH, reason="the check script is for Windows with PowerShell 7")
def test_5_a_check_script_with_a_relative_team_folder_stops_before_status(tmp_path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    called = tmp_path / "called.log"
    stand_in = tmp_path / "py.cmd"
    stand_in.write_text(f'@echo called> "{called}"\n', encoding="utf-8")
    script = tmp_path / "check-team.ps1"
    values = _script_values({"agenttalk python": str(stand_in), "team": "team one"})
    script.write_text(_fill(_block("check-script"), values) + "\n", encoding="utf-8")
    code, out = _run(script, "", _script_env(tmp_path))  # the message printed whole, as the other script tests do
    assert code != 0 and FULL_PATH_REFUSAL in out and ": team one. Nothing was checked." in out, out
    assert not called.exists(), "status ran"


# The review bot on #1010 (4809591208): a custom size without a reviewer (a lead and one builder) passed W4, but W7's
# plan, W8's roles and the policy's done rule all need one reviewer. The wizard keeps one reviewer and one builder.
@pytest.mark.parametrize(
    "seats, reviewer", [("claude-lead, claude-dev-1", "none"), ("claude-lead, claude-rev", "claude-rev")]
)
def test_4_a_team_without_a_reviewer_or_a_builder_stops_before_any_change(capsys, tmp_path, seats, reviewer) -> None:
    shape = {**_table("shapes")[2], "Seats": seats, "Reviewer": reviewer}
    team = tmp_path / "team one"
    team.mkdir()
    lead = Lead(capsys, team, tmp_path / "skills", shape=shape)
    assert lead.walk() == "stop: the wizard builds a team with exactly one reviewer and at least one builder"
    assert lead.ran == [] and not (team / ".agenttalk").exists()
    assert "the manual route (step 3) supports other shapes" in _prose()


def test_6_the_team_folder_is_asked_for_as_a_full_path() -> None:
    prose = _prose()
    assert "the team folder, as a full path that starts with a drive letter" in prose
    assert "The wizard refuses any other value" in prose


# The review bot on #1010 (4805171004): with a team folder named atk-scratch (in any case), the scratch root next to it
# IS the team folder, and every Codex seat would be granted the whole team. W8 and the start script refuse it first.
SCRATCH_REFUSAL = "The scratch root"


@pytest.mark.skipif(not WINDOWS_PWSH, reason="the wizard's folder check is PowerShell; checked on Windows")
@pytest.mark.parametrize("lead", ["atk-scratch", "ATK-Scratch"], indirect=True)
def test_2_a_scratch_root_that_is_the_team_folder_stops_the_wizard_before_any_change(lead) -> None:
    before = _tree(lead.team)
    result = lead.walk()
    scratch = lead.team.parent / "atk-scratch"  # the scratch root next to the team folder: the team folder itself
    assert result.startswith(f"stop: {SCRATCH_REFUSAL} ({scratch})") and "Nothing was changed" in result, result
    assert "the team folder" in result and lead.ran == [] and lead.git == [] and _tree(lead.team) == before


@pytest.mark.skipif(not WINDOWS_PWSH, reason="the start script is for Windows with PowerShell 7")
def test_5_a_start_script_whose_scratch_root_is_the_team_folder_stops_before_anything(lead, tmp_path) -> None:
    _script, status = _lock_script(lead, tmp_path)
    team = tmp_path / "ATK-Scratch"  # the full path written in; its scratch root is itself
    script = _write_start_script(lead, tmp_path, team)
    log = tmp_path / "lookups.log"
    env = {**_script_env(tmp_path), "LOOKUP_LOG": str(log)}
    code, out = _run(script, f"{status}; {START_STAND_IN}; {LOOKUP_SPY}", env)
    scratch = tmp_path / "atk-scratch"
    assert code != 0 and f"{SCRATCH_REFUSAL} ({scratch})" in out and "Nothing was started" in out, out
    assert "STAND-IN START" not in out and _lookups(log) == [], out
    assert not (team / "logs").exists() and not (team / "pids").exists()  # the build made atk-scratch; nothing in it


# The sweep on #1010 (write grants): the Codex sandbox lets every Codex seat write in the computer's temporary folders.
# A team folder inside one, or one inside the team or a seat's folder, would let a seat write the team or another seat.
TEMP_REFUSAL = "The temporary folder"
TEMPS = {
    "the team folder inside TEMP": ("TEMP", "{base}"),
    "TMP is the team folder": ("TMP", "{team}"),
    "TEMP inside a seat's folder": ("TEMP", "{team}\\seats\\claude-dev-1\\tmp"),
}


@pytest.mark.skipif(not WINDOWS_PWSH, reason="the wizard's folder check is PowerShell; checked on Windows")
@pytest.mark.parametrize("case", list(TEMPS))
def test_2_a_temporary_folder_around_or_inside_the_team_stops_the_wizard_before_any_change(
    lead, tmp_path, case
) -> None:
    name, value = TEMPS[case]
    value = value.format(base=tmp_path, team=lead.team)
    lead.spy_env = {**_script_env(tmp_path), "LOOKUP_LOG": str(tmp_path / "lookups.log"), name: value}
    result = lead.walk()
    assert result.startswith(f"stop: {TEMP_REFUSAL} {name} ({value}) is, holds or sits inside"), result
    assert "Nothing was changed" in result and lead.ran == [] and lead.git == [], result
    assert not (lead.team / ".agenttalk").exists()


@pytest.mark.skipif(not WINDOWS_PWSH, reason="the start script is for Windows with PowerShell 7")
def test_5_a_start_script_inside_the_temporary_folder_stops_before_anything(lead, tmp_path) -> None:
    script, status = _lock_script(lead, tmp_path)
    log = tmp_path / "lookups.log"
    env = {**_script_env(tmp_path), "LOOKUP_LOG": str(log), "TEMP": str(tmp_path)}  # the team folder is inside it
    code, out = _run(script, f"{status}; {START_STAND_IN}; {LOOKUP_SPY}", env)
    assert code != 0 and f"{TEMP_REFUSAL} TEMP ({tmp_path}) is, holds or sits inside {lead.team}." in out, out
    assert "Nothing was started" in out and "STAND-IN START" not in out, out
    # only TEMP's own folders were looked at (for a link on the way), nothing of the team
    assert not [p for p in _lookups(log) if p.lower().startswith(str(lead.team).lower())], _lookups(log)
    assert not (lead.team / "logs").exists() and not (lead.team / "pids").exists()


@pytest.mark.skipif(not WINDOWS_PWSH, reason="the wizard's folder check is PowerShell; checked on Windows")
def test_2_the_folder_check_looks_at_nothing_below_a_parent_that_is_a_link(lead, tmp_path) -> None:
    seats = lead.team / "seats"
    _junction(seats, tmp_path / "elsewhere")
    (tmp_path / "elsewhere" / "claude-dev-1").mkdir()
    log = tmp_path / "lookups.log"
    folders = {seat: str(seats / seat) for seat in SEATS}
    code, out = _folder_check(lead.team, folders, LOOKUP_SPY, {**_script_env(tmp_path), "LOOKUP_LOG": str(log)})
    assert code != 0 and "A folder is a link to another place" in out and str(seats) in out, out
    looked = _lookups(log)
    assert str(seats) in looked, looked  # the spy saw the lookups
    assert not [p for p in looked if p.lower().startswith(str(seats).lower() + "\\")], looked


@pytest.mark.skipif(not WINDOWS_PWSH, reason="the start script is for Windows with PowerShell 7")
def test_5_the_start_script_looks_at_nothing_below_a_parent_that_is_a_link(lead, tmp_path) -> None:
    script, status = _lock_script(lead, tmp_path)
    seats = lead.team / "seats"
    moved = tmp_path / "moved"
    shutil.move(str(seats), str(moved))
    _junction(seats, moved)
    log = tmp_path / "lookups.log"
    env = {**_script_env(tmp_path), "LOOKUP_LOG": str(log)}
    code, out = _run(script, f"{status}; {START_STAND_IN}; {LOOKUP_SPY}", env)
    assert code != 0 and "A folder is a link to another place" in out and "Nothing was started" in out, out
    looked = _lookups(log)
    assert str(seats) in looked, looked
    assert not [p for p in looked if p.lower().startswith(str(seats).lower() + "\\")], looked


# The review bot on #1010 (4805171016): a path the team needs as a folder that is an ordinary file passed the checks,
# so W8 changed the roster before `scratch root` failed, or the start script failed to make its folders.
FILE_REFUSAL = "A folder is an ordinary file, not a folder"
AS_FILE = {
    "the logs folder": "{team}\\logs",
    "a seat's folder": "{team}\\seats\\claude-dev-1",
    "the scratch root": "{team}\\..\\atk-scratch",
    "a seat's scratch folder": "{team}\\..\\atk-scratch\\claude-dev-1",
}


def _as_file(team: Path, where: str) -> Path:
    path = Path(os.path.normpath(AS_FILE[where].format(team=team)))
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.is_dir():
        path.rmdir()  # an empty folder the build made
    path.write_bytes(b"an ordinary file\r\n")
    return path


@pytest.mark.skipif(not WINDOWS_PWSH, reason="the wizard's folder check is PowerShell; checked on Windows")
@pytest.mark.parametrize("where", list(AS_FILE))
def test_2_a_file_where_a_folder_belongs_stops_the_wizard_before_any_change(lead, where) -> None:
    path = _as_file(lead.team, where)
    result = lead.walk()
    assert result.startswith(f"stop: {FILE_REFUSAL}: {path}.") and "Nothing was changed" in result, result
    assert lead.ran == [] and lead.git == [] and path.read_bytes() == b"an ordinary file\r\n"
    assert not (lead.team / ".agenttalk").exists()


@pytest.mark.skipif(not WINDOWS_PWSH, reason="the start script is for Windows with PowerShell 7")
@pytest.mark.parametrize("where", ["the logs folder", "a seat's scratch folder"])
def test_5_a_file_where_a_folder_belongs_stops_the_start_script_before_anything(lead, tmp_path, where) -> None:
    script, status = _lock_script(lead, tmp_path)
    path = _as_file(lead.team, where)
    code, out = _run(script, f"{status}; {START_STAND_IN}", _script_env(tmp_path))
    assert code != 0 and f"{FILE_REFUSAL}: {path}." in out and "Nothing was started" in out, out
    assert "STAND-IN START" not in out and path.read_bytes() == b"an ordinary file\r\n"
    assert not (lead.team / "pids").exists()


@pytest.mark.skipif(not WINDOWS_PWSH, reason="the start script is for Windows with PowerShell 7")
@pytest.mark.parametrize("where", list(LINKED))
def test_5_a_folder_that_is_a_link_stops_the_start_script_before_any_launch(where, lead, tmp_path) -> None:
    script, status = _lock_script(lead, tmp_path)
    link = lead.team / LINKED[where]
    moved = tmp_path / "moved"  # the folder's contents move out, and a junction to them takes its place
    shutil.move(str(link), str(moved))
    _junction(link, moved)
    before = sorted(p.name for p in moved.iterdir())
    code, out = _run(script, f"{status}; {START_STAND_IN}", _script_env(tmp_path))
    assert code != 0 and "A folder is a link to another place" in out and str(link) in out, out
    assert "Nothing was started" in out and "STAND-IN START" not in out and " started (pid " not in out, out
    assert not (lead.team / "pids").exists()  # stopped before any runtime folder was made
    assert _is_link(link) and sorted(p.name for p in moved.iterdir()) == before


@pytest.mark.skipif(not WINDOWS_PWSH, reason="the wizard's folder check is PowerShell; checked on Windows")
def test_2_folders_of_their_own_pass_the_folder_check(tmp_path) -> None:
    team = tmp_path / "team one"
    folders = {
        "claude-dev-1": str(tmp_path / "work" / "dev-1"),
        "claude-dev-2": str(tmp_path / "work" / "dev-10"),  # a name that merely starts like another is no overlap
        "codex-rev": str(team / "seats" / "codex-rev"),
    }
    code, out = _folder_check(team, folders, env=_script_env(tmp_path))
    assert code == 0 and "The folders do not overlap" in out, out


# The review bot's third look on #1010: Claude Code reads every CLAUDE.md above its working folder, so a file the
# wizard wrote for the lead in the team folder was read by every seat below it as well. Checked with the default
# folders, also when the person asked for others: the wizard keeps the defaults and points to the manual route.
@pytest.mark.parametrize("layout", ["default", "asked for others"])
@pytest.mark.parametrize("shape_index", [0, 1, 2, 3])
def test_2_no_seat_reads_an_instruction_file_written_for_someone_else(layout, shape_index, tmp_path, capsys) -> None:
    shape = _table("shapes")[shape_index]
    team = tmp_path / "team one"
    team.mkdir()
    seats = [name.strip() for name in shape["Seats"].split(",")][1:]
    folders = {}
    if layout == "asked for others":  # the first seat elsewhere, the last in a sibling of the seats folder
        folders = {seats[0]: tmp_path / "work" / seats[0], seats[-1]: team / "other" / seats[-1]}
    lead = Lead(capsys, team, tmp_path / "skills", shape=shape, folders=folders)
    assert lead.walk() == "built"
    for seat in seats:
        assert (team / "seats" / seat / _instruction_name(seat)).is_file(), seat
    for folder in folders.values():
        assert not Path(folder).exists(), folder  # the wizard offers no other folders
    if folders:
        assert lead.answers == ["each seat keeps <team>\\seats\\<seat>; the manual route (step 3d) supports others"]
        assert RULE_DEFAULT_FOLDERS in _prose() and "the manual route supports it (step 3d)" in _prose()
    written = [path for path in lead.files() if path.name in INSTRUCTION_FILES]
    assert len(written) == len(lead.seats) + 1  # one for each seat and one for the lead
    for path in written:
        for folder in path.parent.parents:
            above = [str(_inside(folder, name)) for name in INSTRUCTION_FILES if _inside(folder, name).exists()]
            assert not above, (path, above)
            if folder == team.parent:
                break
    assert not [name for name in INSTRUCTION_FILES if _inside(team, name).exists()]
    assert (team / "lead" / _instruction_name(lead.lead)).is_file()
    guide = _block("guide")
    assert "<team>\\lead" in guide and "Start me again" in guide


# The lead's decision on #1010 (round 10): slice 1 builds only in a new or empty team folder. Any other is refused
# before any change, with the manual route as the way forward: the reused-folder class (a store, an override such as
# AGENTS.override.md, a rules file, a stale file) goes with one rule. ".claude\rules\x.md" is the maintainers' sweep
# miss: Claude Code reads .claude\rules\ in a seat folder.
NOT_EMPTY_CONTENTS = {
    "an existing store": None,
    **{f"{name} in the team folder": name for name in INSTRUCTION_FILES},
    "AGENTS.override.md in a seat folder": "seats\\codex-rev\\AGENTS.override.md",
    "CLAUDE.local.md in a seat folder": "seats\\claude-dev-1\\CLAUDE.local.md",
    ".claude\\CLAUDE.md in a seat folder": "seats\\claude-dev-1\\.claude\\CLAUDE.md",
    ".claude\\rules\\x.md in a seat folder": "seats\\claude-dev-1\\.claude\\rules\\x.md",
    "an empty seats folder": "seats\\",
    "any other file": "notes.txt",
    # #1011 items 1 and 2 (control case): a start script an earlier wizard run left behind is refused like any file.
    "an old wizard's start script": "start-team.ps1",
}


@pytest.mark.parametrize("content", list(NOT_EMPTY_CONTENTS))
def test_2_a_team_folder_that_is_not_empty_stops_the_wizard_before_any_change(lead, content) -> None:
    rel = NOT_EMPTY_CONTENTS[content]
    if rel is None:
        _existing(lead)
    elif rel.endswith("\\"):
        _inside(lead.team, rel.rstrip("\\")).mkdir(parents=True)
    else:
        path = _inside(lead.team, rel)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"# someone's own rules\r\n")
    before = {p: (p.read_bytes() if p.is_file() else None) for p in lead.team.rglob("*")}
    result = lead.walk()
    assert result.startswith(f"stop: {NOT_EMPTY}: {lead.team}.") and "Nothing was changed" in result, result
    assert "manual route (step 3)" in result, result  # the way forward is named in the refusal itself
    assert lead.ran == [] and lead.git == []
    assert {p: (p.read_bytes() if p.is_file() else None) for p in lead.team.rglob("*")} == before


# The review bot on #1010 (4812945265): a team folder with [ or ] in its path passed W8, which built the store, the
# roster and the files; only the start script (W9) then refused it, because Start-Process cannot launch a seat whose
# folder or logs are in such a path, and the folder, no longer empty, could not be used by the wizard again. W6 states
# the start script's bracket rule and W8's shared folder check applies it, for the whole path, before any change.
NO_BRACKETS = (
    "cannot be started there: Start-Process cannot launch a seat whose folder or logs are in a path with [ or ]"
)
RULE_NO_BRACKETS = "no `[` or `]` anywhere in its path"


# Short on purpose: W6's length rule comes first, and macOS gives pytest a temporary folder of about 140 characters
# (CI run 47588926752 stopped "a [1] folder\team one" on the length rule there). A longer one skips (_too_long).
@pytest.mark.parametrize("where", ["crash [blue]", "a [1]\\team one"])
def test_2_a_team_folder_with_a_bracket_in_its_path_stops_the_wizard_before_any_change(where, tmp_path, capsys) -> None:
    team = _inside(tmp_path, where)
    team.parent.mkdir(parents=True, exist_ok=True)  # the model's temporary folder sits beside the team folder
    lead = Lead(capsys, team, tmp_path / "skills")
    result = lead.walk()
    assert result == f"stop: the team folder's path has a [ or ]: {team}", result  # W6, before W7
    assert not team.exists() and lead.ran == [] and lead.git == []
    if WINDOWS_PWSH:  # and W8's shared folder check, before any change
        code, out = lead.folder_check()
        assert code != 0 and NO_BRACKETS in out and "Nothing was changed" in out, out
        assert not team.exists()


# The maintainers' decision on #1010 (round 13, fix 4, option d): two wizard teams in one parent folder share the
# scratch root beside them (atk-scratch), so their seats of one name share one scratch folder and one team could
# overwrite the other's work. No agenttalk command sets a team's scratch root, so the new-or-empty rule now covers the
# derived scratch root too, with the same link and kind checks: one wizard team per parent folder.
SCRATCH_NOT_EMPTY = "The scratch root beside the team folder is not empty"


def _holds_anything(folder: Path) -> bool:
    return folder.is_dir() and any(folder.iterdir())


RULE_ONE_TEAM = "**One wizard team per parent folder:**"


def test_2_a_second_wizard_team_in_the_same_parent_folder_is_refused_before_any_change(tmp_path, capsys) -> None:
    (tmp_path / "team one").mkdir()
    first = Lead(capsys, tmp_path / "team one", tmp_path / "skills")
    assert first.walk() == "built"
    scratch = tmp_path / "atk-scratch"
    assert any(scratch.iterdir()), "the first team's build made its seats' scratch folders"
    before = _tree(scratch)
    second = tmp_path / "team two"
    lead = Lead(capsys, second, tmp_path / "skills-two")
    result = lead.walk()
    assert result.startswith(f"stop: {SCRATCH_NOT_EMPTY}: {scratch}"), result  # W8, before any change
    assert RULE_ONE_TEAM in _prose()  # W6 states it, so the lead knows it before W7
    assert not second.exists() and lead.ran == [] and lead.git == []
    assert _tree(scratch) == before
    if WINDOWS_PWSH:  # and W8's folder check, before any change
        code, out = lead.folder_check()
        assert code != 0 and f"{SCRATCH_NOT_EMPTY}: {scratch}." in out and "Nothing was changed" in out, out
        assert "manual route (step 3)" in out and not second.exists()
    limits = " ".join(_prose().split("**Limits.**", 1)[1].split("**The check script**", 1)[0].split())
    assert (
        "One wizard team per parent folder; for a second team choose another parent folder or use the manual route"
        in limits
    )


def test_2_the_limits_and_the_hand_over_say_a_second_run_is_not_supported() -> None:
    limits = _prose().split("**Limits.**", 1)[1].split("**The check script**", 1)[0]
    assert "Re-running the wizard on an existing team is not supported in this version" in limits, limits
    assert "running the set-up again on this team is not supported" in _block("guide")
    assert RULE_NEW_FOLDER in _prose()


@pytest.mark.parametrize("system", [PurePosixPath, PureWindowsPath])
def test_2_an_instruction_file_name_is_joined_as_its_folder_and_file_on_every_system(system) -> None:
    """CI on Linux (#1010): a backslash is no separator there, so ".claude\\CLAUDE.md" joined whole named one oddly
    named file, and the complete-team match never looked into the real .claude folder."""
    assert _inside(system("seat"), ".claude\\CLAUDE.md").parts == ("seat", ".claude", "CLAUDE.md")
    assert _inside(system("seat"), "AGENTS.override.md").parts == ("seat", "AGENTS.override.md")


# ------------------------------------------------------------------ 3. an existing store (refused by W8)


def _existing(lead: Lead, *setup: list[str]) -> bytes:
    rc, out = _cli(lead.capsys, ["init", "--path", str(lead.team), "--agents", "someone", "--no-packs"])
    assert rc == 0, out
    for argv in setup:
        rc, out = _cli(lead.capsys, ["--root", str(lead.team), *argv])
        assert rc == 0, out
    return _config_bytes(lead.team)


# The maintainers' short look on #1010 (P2): the cut of other seat folders (W6) is repeated where the person and the
# lead read the limits: in W13's Limits and in W14's guide.
def test_3_the_limits_and_the_hand_over_say_there_are_no_other_seat_folders() -> None:
    limits = _prose().split("**Limits.**", 1)[1].split("**The check script**", 1)[0]
    assert "The wizard offers no other seat folder" in limits and "manual route (step 3d)" in limits, limits
    guide = _block("guide")
    assert "offers no other folder for a seat" in guide and "step 3d" in guide, guide


# ------------------------------------------------------------------ 4. an existing store, in the folder and above it


def test_4_a_store_above_the_team_folder_is_found_offered_and_never_moved(lead, monkeypatch) -> None:
    parent = lead.team.parent
    rc, out = _cli(lead.capsys, ["init", "--path", str(parent), "--agents", "someone", "--no-packs"])
    assert rc == 0, out
    config = _config_bytes(parent)
    facts = _lines("facts")
    where = next(line for line in facts if line.startswith("Set-Location"))
    monkeypatch.chdir(_location(where, lead.team))
    rc, out = lead.run(next(line for line in facts if line.endswith("whoami")))
    assert re.search(rf"^root:\s+{re.escape(str(parent))}$", out, re.M), out
    prose = _prose()
    assert "choose a new or empty team folder that is not inside that store" in prose
    assert "Never move or delete a store, and never use `init --force`" in prose
    init = next(line for line in _lines("build") if " init " in line)
    rc, out = lead.run(init)
    assert rc == 2 and "--force" not in init, out
    assert _config_bytes(parent) == config and not (lead.team / ".agenttalk").exists()
    fenced = "\n".join(re.findall(r"```[a-z]*\n(.*?)\n```", _section(), re.S))
    assert "--force" not in fenced


# ------------------------------------------------------------------ 5. the launch lines


def _seat_lines(script: str) -> dict[str, str]:
    return {m.group(1): m.group(0) for m in re.finditer(r"^(?:Start|Add)-Seat '([^']+)' .*$", script, re.M)}


@pytest.mark.parametrize("shape_index", [0, 1, 2, 3])
def test_5_every_launch_line_carries_its_full_path_and_claude_lines_the_chosen_mode(shape_index, tmp_path) -> None:
    shape = _table("shapes")[shape_index]
    files = _render_files(tmp_path / "t", shape, "auto")
    script = files[tmp_path / "t" / "start-team.ps1"]
    lines = _seat_lines(script)
    names = [name.strip() for name in shape["Seats"].split(",")][1:]
    assert sorted(lines) == sorted(names)
    assert "$Claude = 'C:\\tools\\claude.exe'" in script and "$Codex = 'C:\\tools\\codex.exe'" in script
    for name, line in lines.items():
        if name.startswith("codex"):
            assert "(Q $Codex)" in line and "'--permission-mode'" not in line
            folder = tmp_path / "t" / "seats" / name
            assert line.startswith(f"Add-Seat '{name}' 'codex' '{folder}' ") and f"'-C', (Q '{folder}')" in line
            assert "'--add-dir', (Q \"$Team\\.agenttalk\")" in line and "'--add-dir', (Q $Scratch)" in line
            assert "'-s', 'workspace-write'" in line
        else:
            assert "@((Q $Claude), '--permission-mode', $Mode)" in line
    assert "$Mode = 'auto'" in script


# ------------------------------------------------------------- the real start script and the real wrapper (Windows)

RECORDER = r"""
import json, os, runpy, sys
with open(os.environ["STANDIN_LOG"], "a", encoding="utf-8") as log:
    log.write(json.dumps(sys.argv[1:]) + "\n")
sys.argv = [sys.argv[0], *sys.argv[1:]]
runpy.run_path(os.environ["STANDIN_STUB"], run_name="__main__")
"""


def _wait(predicate, timeout: float = 90.0, what: str = "the condition") -> None:
    deadline = time.time() + timeout
    while not predicate():
        if time.time() > deadline:
            raise AssertionError(f"timed out waiting for {what}")
        time.sleep(0.2)


# --- stopping the test's own processes: bounded, and never silent -------------------------------------------------

DENIED = ("access is denied", "access denied")


def _refused(text: str, what: str) -> None:
    """The system refused to stop a process this test started: skip outside CI, fail in CI, where the real stop must
    work (a refusal seen in a restricted seat proves nothing about the real stop)."""
    message = f"the system refused to stop {what}: {text}"
    if os.environ.get("CI"):
        pytest.fail(message)
    pytest.skip(message)


def _taskkill(pid: int) -> str:
    """Stops a process and its children with taskkill /T, and says exactly what taskkill answered."""
    try:
        run = subprocess.run(  # noqa: S603
            ["taskkill", "/T", "/F", "/PID", str(pid)], capture_output=True, text=True, timeout=60
        )
    except subprocess.TimeoutExpired as exc:
        return f"taskkill did not return within 60s (stdout {exc.stdout!r}, stderr {exc.stderr!r})"
    return f"taskkill exit {run.returncode}, stdout {run.stdout.strip()!r}, stderr {run.stderr.strip()!r}"


def _process_alive(pid: int) -> bool:
    handle = ctypes.windll.kernel32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not handle:
        return False
    code = ctypes.c_ulong()
    ctypes.windll.kernel32.GetExitCodeProcess(handle, ctypes.byref(code))
    ctypes.windll.kernel32.CloseHandle(handle)
    return code.value == 259  # STILL_ACTIVE


def _end_own(proc: subprocess.Popen, what: str, *, children: bool = False, timeout: float = 30.0) -> None:
    """Stops a process this test started itself. Its own handle stops it (Popen.kill, which the system allows for a
    process one started); taskkill /T runs first only for a process that has children of its own (a wrapper and its
    stand-in assistant). Every wait is bounded, and a failure says what taskkill and the process did."""
    if proc.poll() is not None:
        return
    seen = _taskkill(proc.pid) if children else "taskkill not used (the process has no children)"
    try:
        proc.kill()
    except PermissionError as exc:
        _refused(f"{exc}; {seen}", f"{what} (pid {proc.pid})")
    except OSError:
        pass  # it ended in the meantime
    try:
        proc.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        if any(word in seen.lower() for word in DENIED):
            _refused(seen, f"{what} (pid {proc.pid})")
        pytest.fail(f"{what} (pid {proc.pid}) did not end within {timeout}s after it was stopped; {seen}")


def _reply_from(team: Path, seat: str, rid: str) -> list:
    return [
        m
        for m in Store(team).messages_for("claude-lead")
        if m.sender == seat and (m.meta or {}).get("request_id") == rid
    ]


def _pwsh(script: Path, env: dict) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["pwsh", "-NoProfile", "-NonInteractive", "-File", str(script)],
        env=env,  # noqa: S603
        capture_output=True,
        text=True,
        timeout=180,
    )


def _cli_command(line: str, values: dict) -> list[str]:
    """The program and flags a Start-Seat line passes after `--`, as the script builds them."""
    items = re.search(r"@\(\((Q \$\w+)\)(.*?)\)\s*(?:@\(|$)", line).groups()
    argv = [values[items[0].split("$")[1]]]
    for item in re.findall(r"'[^']*'|\(Q [^)]*\)|\$\w+", items[1]):
        argv.append(item.strip("'") if item.startswith("'") else values.get(item.lstrip("$"), item))
    return argv


@pytest.mark.xdist_group("first-team-wizard-wrappers")
def test_5_a_claude_launch_line_hands_exactly_the_chosen_mode_to_the_assistant_through_the_real_wrap(
    lead, tmp_path
) -> None:
    assert lead.walk() == "built"
    script = _start_script(lead.seats, team=lead.team, python="unused", claude="claude", codex="codex", mode="auto")
    line = _seat_lines(script)["claude-dev-1"]
    recorder = tmp_path / "recorder.py"
    recorder.write_text(RECORDER, encoding="utf-8")
    command = _cli_command(line, {"Claude": "claude", "Mode": "auto"})
    assert command == ["claude", "--permission-mode", "auto"]
    log = tmp_path / "calls.log"
    env = {k: v for k, v in os.environ.items() if not k.startswith("AGENTTALK_")}
    env.update(
        AGENTTALK_ROOT=str(lead.team),
        AGENTTALK_PY=sys.executable,
        STANDIN_LOG=str(log),
        STANDIN_STUB=str(STUB_CLI),
        AGENTTALK_STORE_FENCE=os.environ.get("AGENTTALK_STORE_FENCE", str(tmp_path)),
    )
    seat = subprocess.Popen(  # noqa: S603 - the real wrapper; the stand-in takes the program's place
        [
            sys.executable,
            "-m",
            "agenttalk",
            "--root",
            str(lead.team),
            "wrap",
            "--for",
            "claude-dev-1",
            "--cli",
            "claude",
            "--loop",
            "--",
            sys.executable,
            str(recorder),
            *command[1:],
        ],
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        cwd=str(lead.team),
    )
    try:
        Store(lead.team).send(
            sender=lead.lead, recipient="claude-dev-1", kind="question", body="ping", meta={"request_id": "q-mode"}
        )
        _wait(lambda: _reply_from(lead.team, "claude-dev-1", "q-mode"), what="the reply")
        calls = [json.loads(call) for call in log.read_text(encoding="utf-8").splitlines()]
        assert calls and all(call.count("--permission-mode") == 1 for call in calls), calls
        assert all(call[call.index("--permission-mode") + 1] == "auto" for call in calls), calls
    finally:
        [release] = _lines("release")
        lead.run(release, seat="claude-dev-1", reason="end of the test")
        try:
            seat.wait(timeout=60)
        except subprocess.TimeoutExpired:
            _end_own(seat, "the claude-dev-1 wrapper", children=True)


@pytest.mark.skipif(not WINDOWS_PWSH, reason="the start script is for Windows with PowerShell 7")
def test_5_the_start_script_asks_status_first_and_starts_no_seat_that_status_shows_alive(
    agenttalk_env, lead, tmp_path
) -> None:
    assert lead.walk() == "built"
    script = lead.team / "start-team.ps1"
    script.write_text(
        _start_script(
            lead.seats,
            team=lead.team,
            python=str(agenttalk_env / "Scripts" / "python.exe"),
            claude="claude",
            codex="codex",
            mode="auto",
        ),
        encoding="utf-8",
    )
    for seat in lead.seats:  # a live wait, as agenttalk writes it (no heartbeat: status judges it by its deadline)
        Store(lead.team).write_waiting(seat, _waiting(seat) | {"deadline_epoch": time.time() + 600})
    env = _script_env(tmp_path)
    run = _pwsh(script, env)
    assert run.returncode == 0, run.stdout + run.stderr
    for seat in lead.seats:
        assert f"{seat} is already running (status shows it alive)" in run.stdout
    assert not list((lead.team / "pids").glob("*.pid"))


# The review bot on #1010 (4809591207): a seat's log that is a symbolic link to a file (or a junction) passed the start
# script's check of the files it writes, which only refused folders; Start-Process would then write through the link.
@pytest.mark.skipif(not WINDOWS_PWSH, reason="the start script is for Windows with PowerShell 7")
@pytest.mark.parametrize(
    "kind, written",
    [
        ("a symbolic link to a file", "logs\\claude-dev-1.out.log"),
        ("a junction", "logs\\claude-dev-1.out.log"),
        ("a hard link to a file", "logs\\claude-dev-1.out.log"),
        ("a hard link to a file", "pids\\codex-rev.pid.new"),
    ],
)
def test_5_a_linked_file_the_start_script_writes_stops_it_before_any_launch(lead, tmp_path, kind, written) -> None:
    """The round-10 look on #1010: a HARD-linked log wrote through to a file outside the team (a hard link is no reparse
    point), and Write-Record's staging path <seat>.pid.new was not checked at all."""
    script, status = _lock_script(lead, tmp_path)
    outside = tmp_path / "outside"
    outside.mkdir()
    log = _inside(lead.team, written)
    log.parent.mkdir(exist_ok=True)
    if kind == "a junction":
        _junction(log, outside)
    elif kind == "a hard link to a file":
        (outside / "elsewhere.log").write_text("outside the team", encoding="utf-8")
        os.link(outside / "elsewhere.log", log)  # no privilege needed
    else:
        (outside / "elsewhere.log").write_text("", encoding="utf-8")
        try:
            os.symlink(outside / "elsewhere.log", log)
        except OSError as exc:
            pytest.skip(f"this machine refused to make a file symbolic link: {exc}")
    before = sorted(p.name for p in outside.iterdir())
    code, out = _run(script, f"{status}; {START_STAND_IN}", _script_env(tmp_path))
    assert code != 0 and f"A file this script writes is a link to another place: {log}." in out, out
    assert "Nothing was started" in out and "STAND-IN START" not in out, out
    assert sorted(p.name for p in outside.iterdir()) == before
    if kind == "a hard link to a file":
        assert (outside / "elsewhere.log").read_text(encoding="utf-8") == "outside the team"
    else:
        assert _is_link(log)


# Stand-ins for the process query of the start script. A function wins over the cmdlet of the same name, so the real
# script, dot-sourced after it, asks the stand-in: the answer no longer depends on what the account running the test may
# read from the process list (the reviewer's run under another account got no answer and started every seat).
QUERY_ERROR = (
    "function Get-CimInstance { [CmdletBinding()] param([Parameter(Position = 0)] $ClassName, $Filter) "
    "Write-Error 'Access denied (test stand-in)' }"
)
QUERY_NO_COMMAND_LINE = (
    "function Get-CimInstance { [CmdletBinding()] param([Parameter(Position = 0)] $ClassName, $Filter) "
    "[pscustomobject]@{ ProcessId = 4242; CommandLine = $null } }"
)
QUERY_LOOK_ALIKE = (
    "function Get-CimInstance { [CmdletBinding()] param([Parameter(Position = 0)] $ClassName, $Filter) "
    "[pscustomobject]@{ ProcessId = 4242; CommandLine = 'python.exe -m agenttalk wrap --for claude-dev-2 --x' } }"
)


def _script_env(tmp_path: Path) -> dict:
    temp = tmp_path / "temp"  # beside the team folder: a temporary folder around it would be refused (W8)
    temp.mkdir(exist_ok=True)
    return {
        "SystemRoot": os.environ["SystemRoot"],
        "PATH": os.pathsep.join(
            [str(Path(shutil.which("pwsh")).parent), os.path.join(os.environ["SystemRoot"], "System32")]
        ),
        "PATHEXT": ".COM;.EXE;.BAT;.CMD",
        "USERPROFILE": str(tmp_path),
        "TEMP": str(temp),
        "TMP": str(temp),
        "AGENTTALK_STORE_FENCE": os.environ.get("AGENTTALK_STORE_FENCE", str(tmp_path)),
    }


def _run_with_query(script: Path, query: str, env: dict, script_args: str = "") -> subprocess.CompletedProcess:
    # The script's own error message, printed whole: PowerShell's error view would wrap it at the console width.
    path = str(script).replace(chr(39), chr(39) * 2)
    command = (
        f"{query}; try {{ . '{path}' {script_args} }} "
        "catch { [Console]::Error.WriteLine($_.Exception.Message); exit 1 }"
    )
    return subprocess.run(
        ["pwsh", "-NoProfile", "-NonInteractive", "-Command", command],  # noqa: S603
        env=env,
        capture_output=True,
        text=True,
        timeout=180,
    )


def _stop_started(team: Path, planted: set[str]) -> None:
    """Stops every process the script recorded as started (never the planted record, never anything else). These are
    not the test's own children (the script started them), so taskkill /T stops them; a process that still runs
    afterwards fails the test with taskkill's answer, or skips it when the system refused (outside CI)."""
    problems = []
    for pid_file in (team / "pids").glob("*.pid"):
        if pid_file.name in planted:
            continue
        text = pid_file.read_text(encoding="utf-8").strip()
        if not text.isdigit() or not _process_alive(int(text)):
            continue
        seen = _taskkill(int(text))
        deadline = time.time() + 10
        while _process_alive(int(text)) and time.time() < deadline:
            time.sleep(0.2)
        if _process_alive(int(text)):
            if any(word in seen.lower() for word in DENIED):
                _refused(seen, f"the recorded process {text} ({pid_file.name})")
            problems.append(f"{pid_file.name} pid {text}: {seen}")
    if problems:
        pytest.fail("could not stop the processes the script started: " + "; ".join(problems))


def _script_with_a_record(lead: Lead, seat: str, agenttalk_env: Path) -> Path:
    assert lead.walk() == "built"
    script = lead.team / "start-team.ps1"
    script.write_text(
        _start_script(
            lead.seats,
            team=lead.team,
            python=str(agenttalk_env / "Scripts" / "python.exe"),
            claude="claude",
            codex="codex",
            mode="auto",
        ),
        encoding="utf-8",
    )
    (lead.team / "pids").mkdir(exist_ok=True)
    (lead.team / "pids" / f"{seat}.pid").write_text("4242", encoding="utf-8")
    return script


@pytest.mark.skipif(not WINDOWS_PWSH, reason="the start script is for Windows with PowerShell 7")
@pytest.mark.parametrize(
    "query, cannot",
    [
        (QUERY_ERROR, "the process list could not be read"),
        (QUERY_NO_COMMAND_LINE, "its command line could not be read"),
    ],
    ids=["query-error", "no-command-line"],
)
def test_5_a_recorded_process_that_cannot_be_checked_stops_the_script_and_starts_nothing(
    agenttalk_env, lead, tmp_path, query, cannot
) -> None:
    script = _script_with_a_record(
        lead, "claude-dev-2", agenttalk_env
    )  # the second seat: the first must not start either
    try:
        run = _run_with_query(script, query, _script_env(tmp_path))
        out = run.stdout + run.stderr
        assert run.returncode != 0, out
        assert "claude-dev-2 has a recorded process" in out and "that could not be checked" in out, out
        assert cannot in out and "Nothing was started" in out, out
        assert sorted(p.name for p in (lead.team / "pids").glob("*.pid")) == ["claude-dev-2.pid"]
        assert " started (pid " not in out
    finally:
        _stop_started(lead.team, {"claude-dev-2.pid"})


# Stand-ins that only say they were called: no process list is read and nothing real is started.
QUERY_NO_ROW_AND_NO_START = (
    "function Get-CimInstance { Write-Host 'STAND-IN QUERY' }; "
    "function Start-Process { Write-Host 'STAND-IN START'; [pscustomobject]@{ Id = 999999 } }"
)
BAD_PIDS = {
    "empty": "",
    "whitespace": " \r\n\t ",
    "zero": "0",
    "negative": "-5",
    "fraction": "12.5",
    "word": "abc",
    "exponent": "1e3",
    "out-of-range": "99999999999",
}


@pytest.mark.skipif(not WINDOWS_PWSH, reason="the start script is for Windows with PowerShell 7")
@pytest.mark.parametrize("value", list(BAD_PIDS.values()), ids=list(BAD_PIDS))
def test_5_a_recorded_pid_that_is_not_a_valid_process_number_stops_the_script_before_any_query(
    agenttalk_env, lead, tmp_path, value
) -> None:
    script = _script_with_a_record(
        lead, "claude-dev-2", agenttalk_env
    )  # the second seat: the first must not start either
    (lead.team / "pids" / "claude-dev-2.pid").write_text(value, encoding="utf-8", newline="")
    run = _run_with_query(script, QUERY_NO_ROW_AND_NO_START, _script_env(tmp_path))
    out = run.stdout + run.stderr
    assert run.returncode != 0, out
    assert "claude-dev-2 has a recorded process" in out and "that could not be checked" in out, out
    assert "the file holds no valid process number" in out and "Nothing was started" in out, out
    assert "STAND-IN QUERY" not in out and "STAND-IN START" not in out, out
    assert sorted(p.name for p in (lead.team / "pids").glob("*.pid")) == ["claude-dev-2.pid"]


# What the stand-in `agenttalk status --json` prints, and its exit code. The script calls it as `& $Py ...`; an alias
# named by that full path wins over the program, so the real script asks the stand-in and nothing real runs.
STATUS_ANSWERS = {
    "non-zero-exit": ("'{\"agents\": []}'", 2),
    "empty": ("", 0),
    "not-json": ("'not json'", 0),
    "no-agents": ('\'{"session_id": "s"}\'', 0),
    "agents-not-a-list": ('\'{"agents": "claude-dev-1"}\'', 0),
    "rows-without-names": ('\'{"agents": [{"role": "builder"}]}\'', 0),
}


@pytest.mark.skipif(not WINDOWS_PWSH, reason="the start script is for Windows with PowerShell 7")
@pytest.mark.parametrize("case", list(STATUS_ANSWERS))
def test_5_a_status_call_that_cannot_answer_stops_the_script_before_any_launch(lead, tmp_path, case) -> None:
    assert lead.walk() == "built"
    env_dir = tmp_path / "stand-in-env"
    script = lead.team / "start-team.ps1"
    script.write_text(
        _start_script(
            lead.seats,
            team=lead.team,
            python=str(env_dir / "Scripts" / "python.exe"),
            claude="claude",
            codex="codex",
            mode="auto",
        ),
        encoding="utf-8",
    )
    output, code = STATUS_ANSWERS[case]
    py = str(env_dir / "Scripts" / "python.exe").replace("'", "''")
    stand_ins = (
        f"function global:Fake-Status {{ Write-Host 'STAND-IN STATUS'; {output}; $global:LASTEXITCODE = {code} }}; "
        f"Set-Alias -Name '{py}' -Value Fake-Status -Scope Global; "
        "function Start-Process { Write-Host 'STAND-IN START'; [pscustomobject]@{ Id = 999999 } }"
    )
    run = _run_with_query(script, stand_ins, _script_env(tmp_path))
    out = run.stdout + run.stderr
    assert "STAND-IN STATUS" in out, out  # the stand-in, not a real program, answered
    assert run.returncode != 0, out
    assert "could not ask agenttalk which seats are running" in out and "Nothing was started" in out, out
    assert "STAND-IN START" not in out, out
    assert not list((lead.team / "pids").glob("*.pid"))


# One status row per seat, with the liveness fields as `agenttalk status --json` gives them (checked on master in a
# throwaway store): registered but never started, alive (a fresh heartbeat and a live waiting marker), and stale (its
# heartbeat older than the 60-second stale limit, no live waiting marker). Stale is not proof that the seat stopped.
NEVER_STARTED = {"heartbeat": None, "last_seen_seconds": None, "stale": None, "waiting": None, "waiting_stale": None}


def _waiting(seat: str) -> dict:
    """A waiting record as agenttalk writes it (checked in a throwaway store): the seat, its process and since when."""
    return {"agent": seat, "pid": 4242, "since": "2026-12-03T14:43:08.1Z", "cursor_at_start": "", "wait_token": "w-1"}


def _alive(seat: str) -> dict:
    return {
        "heartbeat": "2026-12-03T14:43:08Z",
        "last_seen_seconds": 1.5,
        "stale": False,
        "waiting": _waiting(seat),
        "waiting_stale": False,
    }


STALE = {
    "heartbeat": "2026-12-03T10:00:00Z",
    "last_seen_seconds": 4000.2,
    "stale": True,
    "waiting": None,
    "waiting_stale": None,
}
QUERY_GONE = "function Get-CimInstance { [CmdletBinding()] param([Parameter(Position = 0)] $ClassName, $Filter) }"
SEATS = ["claude-dev-1", "claude-dev-2", "codex-rev"]
# A stand-in that only says what it would start: nothing real starts.
START_STAND_IN = (
    "function Start-Process { Write-Host ('STAND-IN START ' + (@($args | ForEach-Object { $_ }) -join ' ')); "
    "[pscustomobject]@{ Id = 999999 } }"
)


# The review bot on #1010 (4809591203): wrap reads AGENTTALK_CODEX before the Codex path on a seat's own line, so an
# inherited value from the person's shell could start another Codex than the planned one. The start script removes it.
CODEX_ENV_STAND_IN = (
    "function Start-Process { Write-Host ('STAND-IN START codex-env=[' + $env:AGENTTALK_CODEX + '] ' + "
    "(@($args | ForEach-Object { $_ }) -join ' ')); [pscustomobject]@{ Id = 999999 } }"
)


@pytest.mark.skipif(not WINDOWS_PWSH, reason="the start script is for Windows with PowerShell 7")
def test_5_an_inherited_agenttalk_codex_never_reaches_a_seat(lead, tmp_path) -> None:
    script, status = _lock_script(lead, tmp_path)
    env = {**_script_env(tmp_path), "AGENTTALK_CODEX": "C:\\stale\\codex.exe"}
    code, out = _run(script, f"{status}; {CODEX_ENV_STAND_IN}", env)
    starts = [line for line in out.splitlines() if line.startswith("STAND-IN START")]
    assert code == 0 and len(starts) == len(lead.seats), out
    assert all("codex-env=[]" in line for line in starts), starts


# #1003: with a portable Git the script's own checks used its full path, but a seat looks for `git` by name.
GIT_FOLDER_STAND_IN = (
    "function Start-Process { Write-Host ('STAND-IN START first-on-path=[' + ($env:PATH -split ';')[0] + ']'); "
    "[pscustomobject]@{ Id = 999999 } }"
)


@pytest.mark.skipif(not WINDOWS_PWSH, reason="the start script is for Windows with PowerShell 7")
def test_5_every_seat_finds_the_git_the_script_was_given(lead, tmp_path) -> None:
    script, status = _lock_script(lead, tmp_path)
    [git] = re.findall(r"^\$Git = '(.*)'$", script.read_text(encoding="utf-8"), re.M)
    code, out = _run(script, f"{status}; {GIT_FOLDER_STAND_IN}", _script_env(tmp_path))
    starts = [line for line in out.splitlines() if line.startswith("STAND-IN START")]
    assert code == 0 and len(starts) == len(lead.seats), out
    assert all(f"first-on-path=[{Path(git).parent}]" in line for line in starts), starts


# #1003: Git's folder goes first on PATH, so it must be Git's own: a `;` splits it in two, and any other program
# beside git.exe would take the place of the one the person checked.
BY_NAME_STAND_IN = (
    "function Start-Process { $found = foreach ($n in 'git', 'claude', 'codex') "
    "{ $n + '=' + (Get-Command $n -CommandType Application -ErrorAction SilentlyContinue | "
    "Select-Object -First 1).Source }; Write-Host ('STAND-IN START ' + ($found -join '|')); "
    "[pscustomobject]@{ Id = 999999 } }"
)


@pytest.mark.skipif(not WINDOWS_PWSH, reason="the start script is for Windows with PowerShell 7")
@pytest.mark.parametrize(
    "folder, beside",
    [("Portable;Git", None), ("tools", "codex.cmd"), ("tools", "claude.exe"), ("tools", "node.exe")],
)
def test_5_a_git_folder_that_would_break_or_swap_a_program_starts_nothing(folder, beside, lead, tmp_path) -> None:
    script, status = _lock_script(lead, tmp_path)
    git = tmp_path / folder / "git.exe"
    git.parent.mkdir()
    git.write_bytes(b"")
    if beside:
        (git.parent / beside).write_bytes(b"")
    text = script.read_text(encoding="utf-8")
    filled = re.sub(r"^\$Git = '.*'$", lambda _: f"$Git = '{git}'", text, flags=re.M)
    script.write_text(filled, encoding="utf-8")
    code, out = _run(script, f"{status}; {BY_NAME_STAND_IN}", _script_env(tmp_path))
    assert code != 0 and "STAND-IN START" not in out and "a folder of its own" in out, out


@pytest.mark.skipif(not WINDOWS_PWSH, reason="the start script is for Windows with PowerShell 7")
def test_5_by_name_a_seat_gets_the_given_git_and_the_same_assistants(lead, tmp_path) -> None:
    script, status = _lock_script(lead, tmp_path)
    [git] = re.findall(r"^\$Git = '(.*)'$", script.read_text(encoding="utf-8"), re.M)
    tools = _stand_ins(tmp_path / "assistants", dict.fromkeys(("claude", "codex"), "answers"))
    env = _script_env(tmp_path)
    env["PATH"] = os.pathsep.join([str(tools), env["PATH"]])
    code, out = _run(script, f"{status}; {BY_NAME_STAND_IN}", env)
    starts = [line.lower() for line in out.splitlines() if line.startswith("STAND-IN START")]
    assert code == 0 and len(starts) == len(lead.seats), out
    for line in starts:
        assert f"git={git}".lower() in line, line
        assert f"claude={tools}\\claude.cmd".lower() in line and f"codex={tools}\\codex.cmd".lower() in line, line


# The review bot on #1010 (4814267616), #1011 item 9: a Git repository setting in the person's terminal (GIT_DIR or
# another of agenttalk's own list) sends Git to another repository, so W8's "is this folder a repository?" said yes for
# an empty seat folder and the seat worked in that other project. W8 and the start script both refuse it, even empty,
# and name the setting, never its value. Both written lists are the product's own.
GIT_SETTINGS = [(name, "set") for name in GIT_REPOSITORY_OVERRIDES] + [("GIT_DIR", "empty")]


def _override_names(block: str) -> tuple[str, ...]:
    [names] = re.findall(r"foreach \(\$Name in ((?:'GIT_\w+'(?:, )?)+)\)", block)
    return tuple(re.findall(r"'(GIT_\w+)'", names))


def _other_repository(tmp_path: Path) -> tuple[Path, dict]:
    other = tmp_path / "other"
    made = subprocess.run([GIT, "init", "--quiet", str(other)], capture_output=True, text=True, timeout=60)  # noqa: S603
    assert made.returncode == 0, made.stderr
    return other, {p: p.read_bytes() for p in other.rglob("*") if p.is_file()}


def test_2_w8_and_the_start_script_refuse_exactly_agenttalks_git_repository_settings() -> None:
    assert _override_names(_block("folder-check")) == GIT_REPOSITORY_OVERRIDES
    assert _override_names(_block("start-script")) == GIT_REPOSITORY_OVERRIDES


@pytest.mark.skipif(not WINDOWS_PWSH, reason="the wizard's folder check is PowerShell; checked on Windows")
@pytest.mark.parametrize("name, how", GIT_SETTINGS, ids=[f"{name} {how}" for name, how in GIT_SETTINGS])
def test_2_a_git_repository_setting_stops_w8_before_any_change(lead, tmp_path, monkeypatch, name, how) -> None:
    other, before = _other_repository(tmp_path)
    value = str(other / ".git") if how == "set" else ""  # Windows hands an empty value on to the check (it says "set")
    monkeypatch.setenv(name, value)
    result = lead.walk()
    assert result.startswith(f"stop: {name} is set, so Git would work on the repository it names"), result
    assert "Nothing was changed" in result and (not value or value not in result), result  # the name, never the value
    assert lead.ran == [] and lead.git == [] and _tree(lead.team) == []
    assert {p: p.read_bytes() for p in other.rglob("*") if p.is_file()} == before
    monkeypatch.delenv(name)
    assert lead.walk() == "built"  # once it is cleared, a retry builds


@pytest.mark.skipif(not WINDOWS_PWSH, reason="the start script is for Windows with PowerShell 7")
@pytest.mark.parametrize("name, how", GIT_SETTINGS, ids=[f"{name} {how}" for name, how in GIT_SETTINGS])
def test_5_a_git_repository_setting_stops_the_start_script_before_any_git_command_or_launch(
    lead, tmp_path, name, how
) -> None:
    script, status = _lock_script(lead, tmp_path)
    other, before = _other_repository(tmp_path)
    value = str(other / ".git") if how == "set" else ""
    code, out = _run(script, f"{status}; {START_STAND_IN}", {**_script_env(tmp_path), name: value})
    assert code != 0 and f"{name} is set, so Git would work on the repository it names" in out, out
    assert "Nothing was started" in out and "STAND-IN START" not in out and (not value or value not in out), out
    assert not (lead.team / "logs").exists() and not (lead.team / "pids").exists()  # before its lock, status and Git
    assert {p: p.read_bytes() for p in other.rglob("*") if p.is_file()} == before
    code, out = _run(script, f"{status}; {START_STAND_IN}", _script_env(tmp_path))
    assert code == 0 and out.count("STAND-IN START") == len(lead.seats), out  # once it is cleared, every seat starts


# The review bot on #1010 (4812945258), as the maintainers decided: the Codex sandbox runs Git as another Windows
# account, so Git refuses the seat's repository ("detected dubious ownership"). Each Codex seat gets the manual route's
# GIT_CONFIG_COUNT/KEY/VALUE entries (step 5a), after the entries it already has, trusting the repository's real top
# level as Git reports it: a seat folder inside a larger repository is trusted through that repository, since trusting
# the nested folder still fails. No wildcard, nothing machine-wide, nothing for another seat.
GIT_ENV_STAND_IN = (
    "function Start-Process { $n = 0; "
    "if (\"$env:GIT_CONFIG_COUNT\" -match '^[0-9]+$') { $n = [int]$env:GIT_CONFIG_COUNT }; "
    "$pairs = @(for ($i = 0; $i -lt $n; $i++) { [Environment]::GetEnvironmentVariable('GIT_CONFIG_KEY_' + $i) + '=' + "
    "[Environment]::GetEnvironmentVariable('GIT_CONFIG_VALUE_' + $i) }); "
    "Write-Host ('STAND-IN START git=[' + ($pairs -join ';') + '] ' + (@($args | ForEach-Object { $_ }) -join ' ')); "
    "[pscustomobject]@{ Id = 999999 } }"
)


@pytest.mark.skipif(not WINDOWS_PWSH, reason="the start script is for Windows with PowerShell 7")
@pytest.mark.parametrize("where", ["its own repository", "inside a larger repository"])
def test_5_a_codex_seat_trusts_its_repositorys_real_top_level_after_the_entries_it_has(where, tmp_path, capsys) -> None:
    if _in_work_tree(tmp_path):
        pytest.skip("the test's temporary folder is inside a Git repository")
    team = tmp_path / "team one"
    if where == "inside a larger repository":  # W8 leaves a folder already inside a work tree as it is
        team = tmp_path / "outer" / "team one"
        subprocess.run([GIT, "init", "-q", str(team.parent)], check=True, timeout=60)  # noqa: S603
    team.mkdir(parents=True)
    lead = Lead(capsys, team, tmp_path / "skills")
    script, status = _lock_script(lead, tmp_path)
    order = ["codex-rev", "claude-dev-1", "claude-dev-2"]  # the Codex seat first: what it gets must not stay behind
    python = str(tmp_path / "stand-in-env" / "Scripts" / "python.exe")
    script.write_text(
        _start_script(order, team=team, python=python, claude="claude", codex="codex", mode="auto"), encoding="utf-8"
    )
    env = {**_script_env(tmp_path), "GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": "user.name", "GIT_CONFIG_VALUE_0": "x"}
    code, out = _run(script, f"{status}; {GIT_ENV_STAND_IN}", env)
    lines = [line for line in out.splitlines() if "STAND-IN START" in line]
    starts = {line.split("--for ", 1)[1].split(" ", 1)[0]: line for line in lines}
    assert code == 0 and sorted(starts) == sorted(order), out
    top = subprocess.run(  # noqa: S603 - Git's own answer, as the start script asks it
        [GIT, "-C", str(team / "seats" / "codex-rev"), "rev-parse", "--show-toplevel"],
        capture_output=True,
        text=True,
        check=True,
        timeout=60,
    ).stdout.strip()
    expected = str(team.parent if where == "inside a larger repository" else team / "seats" / "codex-rev")
    assert Path(top) == Path(expected), (top, expected)
    assert f"git=[user.name=x;safe.directory={top}]" in starts["codex-rev"], starts["codex-rev"]
    for seat in ("claude-dev-1", "claude-dev-2"):  # the person's own entries, untouched
        assert "git=[user.name=x]" in starts[seat], starts[seat]
    assert "*" not in starts["codex-rev"].split("] ", 1)[0], starts["codex-rev"]  # never every folder


def _rows(**per_seat) -> str:
    rows = [{"name": name, **fields} for name, fields in per_seat.items()]
    return "'" + json.dumps({"agents": rows}).replace("'", "''") + "'"


def _run_with_status(
    lead: Lead,
    tmp_path: Path,
    output: str,
    code: int = 0,
    *,
    pids: dict | None = None,
    query: str = "",
    script_args: str = "",
    asks_status: bool = True,
) -> str:
    assert lead.walk() == "built"
    env_dir = tmp_path / "stand-in-env"
    script = lead.team / "start-team.ps1"
    script.write_text(
        _start_script(
            lead.seats,
            team=lead.team,
            python=str(env_dir / "Scripts" / "python.exe"),
            claude="claude",
            codex="codex",
            mode="auto",
        ),
        encoding="utf-8",
    )
    for seat, value in (pids or {}).items():
        (lead.team / "pids").mkdir(exist_ok=True)
        (lead.team / "pids" / f"{seat}.pid").write_text(value, encoding="utf-8")
    py = str(env_dir / "Scripts" / "python.exe").replace("'", "''")
    stand_ins = (
        f"function global:Fake-Status {{ Write-Host 'STAND-IN STATUS'; {output}; $global:LASTEXITCODE = {code} }}; "
        f"Set-Alias -Name '{py}' -Value Fake-Status -Scope Global; " + START_STAND_IN + (f"; {query}" if query else "")
    )
    run = _run_with_query(script, stand_ins, _script_env(tmp_path), script_args)
    out = run.stdout + run.stderr
    if asks_status:
        assert "STAND-IN STATUS" in out, out  # the stand-in, not a real program, answered
    return out if run.returncode == 0 else f"exit {run.returncode}\n{out}"


UNCHECKABLE_ROWS = {
    "empty-agents-list": ("{}", "claude-dev-1", "agenttalk status shows no row for it"),
    "a-row-for-only-some-seats": (
        {"claude-dev-1": NEVER_STARTED},
        "claude-dev-2",
        "agenttalk status shows no row for it",
    ),
    "a-row-without-liveness-fields": (
        {name: {} for name in SEATS},
        "claude-dev-1",
        "its row in agenttalk status does not say whether it runs",
    ),
    "an-unknown-value": (
        {**dict.fromkeys(SEATS, NEVER_STARTED), "claude-dev-2": {**STALE, "stale": "maybe"}},
        "claude-dev-2",
        "its row in agenttalk status does not say whether it runs",
    ),
    "a-heartbeat-without-a-stale-answer": (
        {**dict.fromkeys(SEATS, NEVER_STARTED), "codex-rev": {**STALE, "stale": None}},
        "codex-rev",
        "its row in agenttalk status does not say whether it runs",
    ),
    # The maintainers' read: incomplete liveness state is no proof that a seat runs, and stops every seat's start.
    "a-fresh-stale-answer-without-a-heartbeat": (
        {**dict.fromkeys(SEATS, NEVER_STARTED), "claude-dev-1": {**NEVER_STARTED, "stale": False}},
        "claude-dev-1",
        "a liveness answer without its record",
    ),
    "an-empty-waiting-record": (
        {
            **dict.fromkeys(SEATS, NEVER_STARTED),
            "claude-dev-1": {**NEVER_STARTED, "waiting": {}, "waiting_stale": False},
        },
        "claude-dev-1",
        "its waiting record is incomplete",
    ),
    "a-waiting-record-without-a-process-number": (
        {
            **dict.fromkeys(SEATS, NEVER_STARTED),
            "claude-dev-1": {**_alive("claude-dev-1"), "waiting": {**_waiting("claude-dev-1"), "pid": None}},
        },
        "claude-dev-1",
        "its waiting record is incomplete",
    ),
    "a-waiting-record-without-its-start": (
        {
            **dict.fromkeys(SEATS, NEVER_STARTED),
            "claude-dev-2": {**_alive("claude-dev-2"), "waiting": {**_waiting("claude-dev-2"), "since": ""}},
        },
        "claude-dev-2",
        "its waiting record is incomplete",
    ),
    "a-waiting-record-of-another-seat": (
        {
            **dict.fromkeys(SEATS, NEVER_STARTED),
            "codex-rev": {**NEVER_STARTED, "waiting": _waiting("claude-dev-1"), "waiting_stale": False},
        },
        "codex-rev",
        "its waiting record is incomplete",
    ),
    "a-waiting-answer-without-its-record": (
        {**dict.fromkeys(SEATS, NEVER_STARTED), "claude-dev-2": {**NEVER_STARTED, "waiting_stale": False}},
        "claude-dev-2",
        "a liveness answer without its record",
    ),
}


@pytest.mark.skipif(not WINDOWS_PWSH, reason="the start script is for Windows with PowerShell 7")
@pytest.mark.parametrize("case", list(UNCHECKABLE_ROWS))
def test_5_a_seat_whose_status_row_does_not_confirm_it_stopped_stops_the_script_before_any_launch(
    lead, tmp_path, case
) -> None:
    rows, seat, reason = UNCHECKABLE_ROWS[case]
    output = "'{\"agents\": []}'" if rows == "{}" else _rows(**rows)
    out = _run_with_status(lead, tmp_path, output)
    assert out.startswith("exit "), out
    assert f"{seat} could not be checked" in out and reason in out and "Nothing was started" in out, out
    assert "STAND-IN START" not in out, out
    assert not list((lead.team / "pids").glob("*.pid"))


# A seat starts only when its absence is proven: never started with no pid record, or stale with a pid record whose
# process is gone, or stale and named by the person in -ConfirmStopped after checking. Each case: the status rows,
# planted pid records, the process-query stand-in, the script's arguments, and what must happen.
_WITH_DEV2 = {"claude-dev-1": NEVER_STARTED, "codex-rev": NEVER_STARTED}
STALE_CASES = {
    "stale-without-a-pid-record": (
        {**_WITH_DEV2, "claude-dev-2": STALE},
        {},
        "",
        "",
        ("stop", "claude-dev-2", "could not confirm it stopped"),
    ),
    "stale-with-a-pid-record-whose-process-is-gone": (
        {**_WITH_DEV2, "claude-dev-2": STALE},
        {"claude-dev-2": "4242"},
        QUERY_GONE,
        "",
        ("start", SEATS, []),
    ),
    "stale-with-a-pid-record-whose-process-still-runs": (
        {**_WITH_DEV2, "claude-dev-2": STALE},
        {"claude-dev-2": "4242"},
        QUERY_LOOK_ALIKE,
        "",
        ("stop", "claude-dev-2", "could not confirm it stopped"),
    ),
    "stale-without-a-pid-record-confirmed-by-the-person": (
        {**_WITH_DEV2, "claude-dev-2": STALE},
        {},
        "",
        "-ConfirmStopped claude-dev-2",
        ("start", SEATS, []),
    ),
    "confirmed-for-one-of-two-stale-seats": (
        {"claude-dev-1": STALE, "claude-dev-2": STALE, "codex-rev": NEVER_STARTED},
        {},
        "",
        "-ConfirmStopped claude-dev-2",
        ("stop", "claude-dev-1", "could not confirm it stopped"),
    ),
    "confirmed-for-another-seat": (
        {**_WITH_DEV2, "claude-dev-2": STALE},
        {},
        "",
        "-ConfirmStopped claude-dev-1",
        ("stop", "claude-dev-2", "could not confirm it stopped"),
    ),
    "never-started-with-a-pid-record": (
        dict.fromkeys(SEATS, NEVER_STARTED),
        {"claude-dev-2": "4242"},
        QUERY_GONE,
        "",
        ("stop", "claude-dev-2", "could not be checked"),
    ),
    "confirm-names-no-seat-of-this-script": (
        {**_WITH_DEV2, "claude-dev-2": STALE},
        {},
        "",
        "-ConfirmStopped all",
        ("stop", "all", "not a seat"),
    ),
    "alive-is-not-started": (
        {**_WITH_DEV2, "claude-dev-2": _alive("claude-dev-2")},
        {},
        "",
        "",
        ("start", ["claude-dev-1", "codex-rev"], ["claude-dev-2"]),
    ),
}


# A team folder whose name has [ or ] (the maintainers' read): PowerShell reads such a path as a pattern unless it is
# given as -LiteralPath, so the record checks would miss a record that is there. Windows allows no * or ? in a file
# name, and agenttalk none of [ ] * ? in a seat name (tested below), so [ and ] are the characters to test. A seat
# whose folder or logs are in such a path cannot be launched at all, so there a run that would start a seat stops
# before its first launch instead.
TEAM_FOLDERS = ["team one", "crash [blue]"]
CANNOT_LAUNCH = "Start-Process cannot launch a seat whose folder or logs are in a path with [ or ]"


@pytest.mark.skipif(not WINDOWS_PWSH, reason="the start script is for Windows with PowerShell 7")
@pytest.mark.parametrize("lead", TEAM_FOLDERS, indirect=True)
@pytest.mark.parametrize("case", list(STALE_CASES))
def test_5_a_seat_starts_only_when_its_absence_is_proven(lead, tmp_path, case) -> None:
    rows, pids, query, script_args, expect = STALE_CASES[case]
    if expect[0] == "start" and "[" in lead.team.name:  # the checks pass; the launch check then stops the run
        expect = ("stop", expect[1][0], CANNOT_LAUNCH)
    asks_status = case != "confirm-names-no-seat-of-this-script"  # a name that is no seat is refused before status
    out = _run_with_status(
        lead, tmp_path, _rows(**rows), pids=pids, query=query, script_args=script_args, asks_status=asks_status
    )
    if expect[0] == "stop":
        _, seat, reason = expect
        assert out.startswith("exit "), out
        assert seat in out and reason in out and "Nothing was started" in out, out
        if reason == "could not confirm it stopped":
            assert "last heard from it 4000 seconds ago" in out, out  # how long ago it last reported
        assert "STAND-IN START" not in out, out
        assert sorted(p.name for p in (lead.team / "pids").glob("*.pid")) == sorted(f"{s}.pid" for s in pids)
    else:
        _, started, not_started = expect
        assert not out.startswith("exit "), out
        for seat in started:
            assert f"--for {seat} " in out, out
        for seat in not_started:
            assert f"--for {seat} " not in out and f"{seat} is already running" in out, out


# --- one start at a time: the team-wide start lock -------------------------------------------------------------------

LOCK_MESSAGE = "another start-team run is in progress (or did not finish); wait for it, then run again"
# A launch stand-in that marks it was reached (by this PowerShell process) and then waits at a barrier, so a test can
# hold a run at the moment it would start a seat. Nothing real starts.
BARRIER_START = (
    "function Start-Process { "
    "New-Item -ItemType File -Force -Path (Join-Path $env:BARRIER_DIR ('reached-' + $PID)) | Out-Null; "
    "$deadline = (Get-Date).AddSeconds(90); "
    "while (-not (Test-Path (Join-Path $env:BARRIER_DIR 'go')) -and (Get-Date) -lt $deadline) "
    "{ Start-Sleep -Milliseconds 50 }; "
    "Write-Host ('STAND-IN START ' + (@($args | ForEach-Object { $_ }) -join ' ')); "
    "[pscustomobject]@{ Id = 999999 } }"
)


def _write_start_script(
    lead: Lead, tmp_path: Path, team: Path | str, folders: dict | None = None, mode: str = "auto"
) -> Path:
    """The start script in the lead's team folder, filled with `team` as the team folder (as W13 writes it in)."""
    script = lead.team / "start-team.ps1"
    python = str(tmp_path / "stand-in-env" / "Scripts" / "python.exe")
    script.write_text(
        _start_script(lead.seats, team=team, python=python, claude="claude", codex="codex", mode=mode, folders=folders),
        encoding="utf-8",
    )
    return script


def _lock_script(lead: Lead, tmp_path: Path, folders: dict | None = None, mode: str = "auto") -> tuple[Path, str]:
    """The start script, and the stand-ins for status (every seat never started) and the process query."""
    assert lead.walk() == "built"
    script = _write_start_script(lead, tmp_path, lead.team, folders, mode)
    py = str(tmp_path / "stand-in-env" / "Scripts" / "python.exe").replace("'", "''")
    rows = _rows(**dict.fromkeys(SEATS, NEVER_STARTED))
    status = (
        f"function global:Fake-Status {{ {rows}; $global:LASTEXITCODE = 0 }}; "
        f"Set-Alias -Name '{py}' -Value Fake-Status -Scope Global; {QUERY_GONE}"
    )
    return script, status


def _command(script: Path, stand_ins: str, script_args: str = "") -> list[str]:
    path = str(script).replace(chr(39), chr(39) * 2)
    command = (
        f"{stand_ins}; try {{ . '{path}' {script_args} }} "
        "catch { [Console]::Error.WriteLine($_.Exception.Message); exit 1 }"
    )
    return ["pwsh", "-NoProfile", "-NonInteractive", "-Command", command]


def _barrier_env(tmp_path: Path) -> tuple[dict, Path]:
    barrier = tmp_path / "barrier"
    barrier.mkdir(exist_ok=True)
    return {**_script_env(tmp_path), "BARRIER_DIR": str(barrier)}, barrier


def _stop_runs(runs: list[subprocess.Popen], barrier: Path) -> None:
    (barrier / "go").write_text("go", encoding="utf-8")
    for run in runs:
        try:
            run.wait(timeout=60)
        except subprocess.TimeoutExpired:
            _end_own(run, "a start-team run")


@pytest.mark.skipif(not WINDOWS_PWSH, reason="the start script is for Windows with PowerShell 7")
def test_5_two_start_runs_at_once_start_each_seat_only_once(lead, tmp_path) -> None:
    script, status = _lock_script(lead, tmp_path)
    env, barrier = _barrier_env(tmp_path)
    runs: list[subprocess.Popen] = []
    try:
        first = subprocess.Popen(  # noqa: S603 - the real script with stand-ins; nothing real starts
            _command(script, f"{status}; {BARRIER_START}"),
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        runs.append(first)
        _wait(lambda: (barrier / f"reached-{first.pid}").exists(), what="the first run at its launch")
        second = subprocess.Popen(  # noqa: S603
            _command(script, f"{status}; {BARRIER_START}"),
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        runs.append(second)
        # the second run either stops (the lock) or reaches the launch too (no lock)
        _wait(lambda: second.poll() is not None or (barrier / f"reached-{second.pid}").exists(), what="the second run")
        reached_second = (barrier / f"reached-{second.pid}").exists()
        _stop_runs(runs, barrier)
        out_first = first.stdout.read() + first.stderr.read()
        out_second = second.stdout.read() + second.stderr.read()
        assert not reached_second, out_second
        assert second.returncode != 0 and LOCK_MESSAGE in out_second and "Nothing was started" in out_second
        assert "STAND-IN START" not in out_second, out_second
        assert first.returncode == 0, out_first
        for seat in SEATS:
            assert out_first.count(f"--for {seat} ") == 1, out_first
    finally:
        _stop_runs(runs, barrier)


@pytest.mark.skipif(not WINDOWS_PWSH, reason="the start script is for Windows with PowerShell 7")
def test_5_a_start_lock_held_by_another_process_stops_the_run_and_starts_nothing(lead, tmp_path) -> None:
    script, status = _lock_script(lead, tmp_path)
    lock = lead.team / ".agenttalk" / "start-team.lock"
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateFileW.restype = ctypes.c_void_p
    # GENERIC_READ | GENERIC_WRITE, no sharing, OPEN_ALWAYS: this process holds the lock the way a run would
    handle = kernel32.CreateFileW(str(lock), 0xC0000000, 0, None, 4, 0x80, None)
    assert handle not in (None, ctypes.c_void_p(-1).value), ctypes.get_last_error()
    try:
        run = subprocess.run(
            _command(script, f"{status}; {START_STAND_IN}"),
            env=_script_env(tmp_path),
            capture_output=True,
            text=True,
            timeout=120,
        )
        out = run.stdout + run.stderr
        assert run.returncode != 0 and LOCK_MESSAGE in out and "Nothing was started" in out, out
        assert "STAND-IN START" not in out, out
        assert not list((lead.team / "pids").glob("*.pid"))
    finally:
        kernel32.CloseHandle(ctypes.c_void_p(handle))
    assert lock.exists()  # the run neither deleted nor replaced it


@pytest.mark.skipif(not WINDOWS_PWSH, reason="the start script is for Windows with PowerShell 7")
def test_5_the_start_lock_is_free_again_after_a_run_that_threw_ended_or_was_killed(lead, tmp_path) -> None:
    script, status = _lock_script(lead, tmp_path)
    env, barrier = _barrier_env(tmp_path)
    # a run that throws while it holds the lock (a stale seat it cannot confirm stopped)
    stale = _rows(**{**dict.fromkeys(SEATS, NEVER_STARTED), "claude-dev-2": STALE})
    threw = subprocess.run(
        _command(script, status.replace(_rows(**dict.fromkeys(SEATS, NEVER_STARTED)), stale) + f"; {START_STAND_IN}"),
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert threw.returncode != 0 and "could not confirm it stopped" in threw.stdout + threw.stderr
    # the next run takes the lock and starts every seat
    ran = subprocess.run(
        _command(script, f"{status}; {START_STAND_IN}"), env=env, capture_output=True, text=True, timeout=120
    )
    out = ran.stdout + ran.stderr
    assert ran.returncode == 0 and LOCK_MESSAGE not in out, out
    assert all(f"--for {seat} " in out for seat in SEATS), out
    # a run killed while it holds the lock: the system releases it, and the next run works
    for pid_file in (lead.team / "pids").glob("*.pid"):
        pid_file.unlink()
    killed = subprocess.Popen(  # noqa: S603
        _command(script, f"{status}; {BARRIER_START}"), env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL
    )
    try:
        reached = barrier / f"reached-{killed.pid}"
        _wait(lambda: reached.exists() or killed.poll() is not None, what="the run at its launch")
        assert reached.exists(), f"the run ended before its launch (exit {killed.returncode})"
        # kill it while it holds the lock: its own handle stops it (it has no children: the launch is a stand-in)
        _end_own(killed, "the run held at its launch")
        assert killed.returncode is not None
    finally:
        _end_own(killed, "the run held at its launch")
    for pid_file in (lead.team / "pids").glob("*.pid"):
        pid_file.unlink()
    after = subprocess.run(
        _command(script, f"{status}; {START_STAND_IN}"), env=env, capture_output=True, text=True, timeout=120
    )
    out = after.stdout + after.stderr
    assert after.returncode == 0 and LOCK_MESSAGE not in out, out
    assert all(f"--for {seat} " in out for seat in SEATS), out


# --- the seat's record is written before its launch -------------------------------------------------------------

# A launch stand-in that "launches" and then ends the whole run at once, as a kill or a crash would, before the
# script can write the seat's process number. Nothing real starts.
LAUNCH_THEN_DIE = (
    "function Start-Process { Write-Host ('STAND-IN START ' + (@($args | ForEach-Object { $_ }) -join ' ')); "
    "[Environment]::Exit(9) }"
)
LAUNCH_THROWS = "function Start-Process { throw 'the launch failed (test stand-in)' }"
EARLIER_START = "an earlier start may have launched it"


def _run(script: Path, stand_ins: str, env: dict, script_args: str = "") -> tuple[int, str]:
    run = subprocess.run(_command(script, stand_ins, script_args), env=env, capture_output=True, text=True, timeout=120)
    return run.returncode, run.stdout + run.stderr


# The sweep on #1010 (path types): a file the start script writes that exists as a folder, or a seat's folder that is
# an ordinary file, stopped it only at that seat's launch, after other seats had started. It now refuses them first.
SCRIPT_WRITES_REFUSAL = "A file this script writes is a folder"
SCRIPT_PATHS = {
    "a seat's log": ("logs\\claude-dev-1.out.log", "folder"),
    "a seat's pid record": ("pids\\codex-rev.pid", "folder"),
    "the run lock": (".agenttalk\\start-team.lock", "folder"),
    "a seat's staging pid record (Write-Record's .new)": ("pids\\codex-rev.pid.new", "folder"),
    "a seat's folder": ("seats\\claude-dev-2", "file"),
}


@pytest.mark.skipif(not WINDOWS_PWSH, reason="the start script is for Windows with PowerShell 7")
@pytest.mark.parametrize("where", list(SCRIPT_PATHS))
def test_5_a_wrong_kind_of_path_stops_the_start_script_before_any_launch(lead, tmp_path, where) -> None:
    script, status = _lock_script(lead, tmp_path)
    rel, kind = SCRIPT_PATHS[where]
    path = lead.team / rel
    if kind == "folder":
        path.mkdir(parents=True)
        message = f"{SCRIPT_WRITES_REFUSAL}: {path}."
    else:
        shutil.rmtree(path)
        path.write_bytes(b"an ordinary file\r\n")
        message = f"A folder is an ordinary file, not a folder: {path}."
    code, out = _run(script, f"{status}; {START_STAND_IN}", _script_env(tmp_path))
    assert code != 0 and message in out and "Nothing was started" in out, out
    assert "STAND-IN START" not in out, out


@pytest.mark.skipif(not WINDOWS_PWSH, reason="the start script is for Windows with PowerShell 7")
def test_5_a_run_that_dies_right_after_a_launch_leaves_a_record_that_stops_the_next_run(lead, tmp_path) -> None:
    script, status = _lock_script(lead, tmp_path)
    env = _script_env(tmp_path)
    code, out = _run(script, f"{status}; {LAUNCH_THEN_DIE}", env)
    assert code == 9 and out.count("STAND-IN START") == 1 and "--for claude-dev-1 " in out, out
    # the next run, with status still showing every seat never started, launches nothing
    code, out = _run(script, f"{status}; {START_STAND_IN}", env)
    assert code != 0, out
    assert "claude-dev-1" in out and EARLIER_START in out and "Nothing was started" in out, out
    assert "-ConfirmStopped claude-dev-1" in out, out  # what the person runs after checking
    assert "STAND-IN START" not in out, out
    record = (lead.team / "pids" / "claude-dev-1.pid").read_text(encoding="utf-8")
    assert record.startswith("starting "), record
    assert record.split(" ", 1)[1] in out, out  # when that start began


# The sweep on #1010 (path types): the check script read status for a team folder that is not a folder.
@pytest.mark.skipif(not WINDOWS_PWSH, reason="the check script is for Windows with PowerShell 7")
@pytest.mark.parametrize("kind", ["an ordinary file", "missing"])
def test_5_a_check_script_whose_team_folder_is_not_a_folder_stops_before_status(tmp_path, kind) -> None:
    team = tmp_path / "team one"
    if kind == "an ordinary file":
        team.write_bytes(b"an ordinary file\r\n")
    called = tmp_path / "called.log"
    stand_in = tmp_path / "py.cmd"
    stand_in.write_text(f'@echo called> "{called}"\n', encoding="utf-8")
    script = tmp_path / "check-team.ps1"
    values = _script_values({"agenttalk python": str(stand_in), "team": str(team)})
    script.write_text(_fill(_block("check-script"), values) + "\n", encoding="utf-8")
    code, out = _run(script, "", _script_env(tmp_path))  # the message printed whole, as the other script tests do
    assert code != 0 and f"The team folder is not a folder: {team}. Nothing was checked." in out, out
    assert not called.exists(), "status ran"


# The maintainers' CI question on #1010: AGENTTALK_PY is the full path of the Python that has agenttalk, which can be a
# plain install (python.exe in its own folder), an environment (python.exe in Scripts) or another layout. The scripts
# take exactly that path; none is ever built from a folder.
def test_5_no_wizard_script_builds_the_python_path_from_a_folder() -> None:
    section = _section()
    assert "<env>" not in section, "the wizard builds a Python path from an environment folder"
    for name in ("start-script", "check-script"):
        assert "$Py = '<agenttalk python>'" in _block(name).splitlines(), name


def _plain_python() -> Path:
    """The plain install under the Python that runs the tests: python.exe in its own folder, no Scripts\\python.exe."""
    python = Path(sys.base_prefix) / "python.exe"
    if not python.is_file() or (python.parent / "Scripts" / "python.exe").exists():
        pytest.skip(f"no plain Python install layout here ({python})")
    probe = subprocess.run([str(python), "-I", "-c", "import agenttalk"], capture_output=True, text=True, timeout=120)
    if probe.returncode != 0:
        pytest.skip(f"the plain Python here has no agenttalk: {probe.stderr.strip()[-200:]}")
    return python


@pytest.mark.skipif(not WINDOWS_PWSH, reason="the start script is for Windows with PowerShell 7")
@pytest.mark.parametrize("layout", ["plain install", "environment"])
def test_5_the_scripts_run_with_the_python_the_wizard_confirmed(layout, agenttalk_env, lead, tmp_path) -> None:
    python = _plain_python() if layout == "plain install" else agenttalk_env / "Scripts" / "python.exe"
    assert lead.walk() == "built"
    files = _render_files(lead.team, lead.shape, "auto", python=str(python))
    for name in ("start-team.ps1", "check-team.ps1"):
        (lead.team / name).write_text(files[lead.team / name], encoding="utf-8")
    check = _pwsh(lead.team / "check-team.ps1", _script_env(tmp_path))
    assert check.returncode == 0, check.stdout + check.stderr
    for seat in lead.seats:
        assert _seat_line(check.stdout, seat)
    run = _run_with_query(lead.team / "start-team.ps1", START_STAND_IN, _script_env(tmp_path))
    out = run.stdout + run.stderr
    assert run.returncode == 0, out
    for seat in lead.seats:
        assert f"--for {seat} " in out and f"-FilePath {python} " in out, out


# --- PowerShell 7 only (the review bot on #1010): run in Windows PowerShell 5.1, the script's record write fails ----

REQUIRES = "#Requires -Version 7"
RUN_WITH_PWSH = "pwsh -NoProfile -File '<team>\\{name}'"


def test_5_both_scripts_require_powershell_7_and_the_guide_runs_them_only_with_pwsh() -> None:
    for name in ("start-script", "check-script"):
        assert _block(name).splitlines()[0] == REQUIRES, name
    assert _lines("start") == [RUN_WITH_PWSH.format(name="start-team.ps1")]
    brief = BRIEF.read_text(encoding="utf-8")
    in_this_host = re.findall(r"&\s*['\"][^'\"\n]*(?:start|check)-team\.ps1[^\n]*", brief)
    assert not in_this_host, in_this_host
    prose = _prose()
    assert f"`{RUN_WITH_PWSH.format(name='start-team.ps1')} -ConfirmStopped claude-dev-1`" in prose
    guide = _block("guide")
    for name in ("start-team.ps1", "check-team.ps1"):
        assert RUN_WITH_PWSH.format(name=name) in guide, name
    assert "PowerShell 7 (`pwsh`) is required" in prose and "Windows PowerShell 5.1" in prose


WINDOWS_POWERSHELL = (
    Path(os.environ.get("SystemRoot", "C:\\Windows")) / "System32/WindowsPowerShell/v1.0/powershell.exe"
)


POLICY_REFUSAL = ("UnauthorizedAccess", "running scripts is disabled")
# Windows PowerShell 5.1 reads each script with its own parser and says which PowerShell the script requires. A
# -Command string is no script file, so no execution policy applies to it, and no script runs.
PARSE_REQUIREMENTS = r"""
foreach ($path in $env:WIZARD_SCRIPTS -split '\|') {
    $errors = $null
    $ast = [System.Management.Automation.Language.Parser]::ParseFile($path, [ref]$null, [ref]$errors)
    $required = if ($ast.ScriptRequirements) { "$($ast.ScriptRequirements.RequiredPSVersion)" } else { '' }
    Write-Output ('{0}|{1}|{2}' -f (Split-Path $path -Leaf), $required, @($errors).Count)
}
"""


def _policy_refusal(out: str) -> bool:
    return "ScriptRequiresUnmatchedPSVersion" not in out and any(word in out for word in POLICY_REFUSAL)


def _first_line(out: str) -> str:
    return next((line.strip() for line in out.splitlines() if line.strip()), "")


@pytest.mark.skipif(not WINDOWS_PWSH, reason="the start script is for Windows with PowerShell 7")
@pytest.mark.skipif(not WINDOWS_POWERSHELL.is_file(), reason="Windows PowerShell 5.1 (powershell.exe) is not here")
def test_5_windows_powershell_5_1_reads_that_both_scripts_require_powershell_7(lead, tmp_path) -> None:
    """The main check, with no script run and no execution-policy flag: 5.1 parses both generated scripts and finds
    that each requires PowerShell 7.0 or higher, which is why it refuses to run them."""
    assert lead.walk() == "built"
    scripts = [lead.team / "start-team.ps1", lead.team / "check-team.ps1"]
    run = subprocess.run(
        [str(WINDOWS_POWERSHELL), "-NoProfile", "-NonInteractive", "-Command", PARSE_REQUIREMENTS],
        env={**_script_env(tmp_path), "WIZARD_SCRIPTS": "|".join(str(p) for p in scripts)},  # noqa: S603
        capture_output=True,
        text=True,
        timeout=120,
    )
    out = run.stdout + run.stderr
    if _policy_refusal(out):
        pytest.skip(f"Windows PowerShell 5.1 refused even a command string here (a policy): {_first_line(out)}")
    assert run.returncode == 0, out
    found = {}
    for line in run.stdout.splitlines():
        name, required, errors = line.strip().split("|")
        found[name] = (required, int(errors))
    assert sorted(found) == ["check-team.ps1", "start-team.ps1"], out
    for name, (required, errors) in found.items():
        assert errors == 0, (name, out)
        assert required and tuple(int(part) for part in required.split(".")[:2]) >= (7, 0), (name, required)


@pytest.mark.skipif(not WINDOWS_PWSH, reason="the start script is for Windows with PowerShell 7")
@pytest.mark.skipif(not WINDOWS_POWERSHELL.is_file(), reason="Windows PowerShell 5.1 (powershell.exe) is not here")
def test_5_windows_powershell_5_1_refuses_the_start_script_before_any_line_runs(lead, tmp_path) -> None:
    """The runtime check, as far as this computer allows: 5.1 runs the start script normally (no policy flag). The
    version refusal leaves nothing behind; an execution policy that refuses scripts skips this check, naming it; any
    other outcome fails."""
    assert lead.walk() == "built"
    run = subprocess.run(
        [str(WINDOWS_POWERSHELL), "-NoProfile", "-NonInteractive", "-File", str(lead.team / "start-team.ps1")],
        env=_script_env(tmp_path),  # noqa: S603
        capture_output=True,
        text=True,
        timeout=120,
    )
    out = run.stdout + run.stderr
    for left in ("pids", "logs", ".agenttalk/start-team.lock"):  # its first lines would have made these
        assert not (lead.team / left).exists(), (left, out)
    if _policy_refusal(out):
        pytest.skip(f"Windows PowerShell 5.1's execution policy refuses scripts here: {_first_line(out)}")
    assert run.returncode != 0 and "ScriptRequiresUnmatchedPSVersion" in out, out


@pytest.mark.skipif(not WINDOWS_PWSH, reason="the start script is for Windows with PowerShell 7")
def test_5_confirm_stopped_names_several_seats_in_one_argument_as_pwsh_file_passes_them(lead, tmp_path) -> None:
    """`pwsh -File ... -ConfirmStopped a,b` hands the script one string 'a,b' (checked), not two names."""
    rows = {"claude-dev-1": STALE, "claude-dev-2": STALE, "codex-rev": NEVER_STARTED}
    out = _run_with_status(lead, tmp_path, _rows(**rows), script_args="-ConfirmStopped 'claude-dev-1,claude-dev-2'")
    assert not out.startswith("exit "), out
    for seat in SEATS:
        assert f"--for {seat} " in out, out


# Our Codex reviewer on #1010: the start script checked a seat's folder for an ordinary file only after it had made
# its runtime folders. Every seat's folder (the last one too) is now checked in its first folder check.
@pytest.mark.skipif(not WINDOWS_PWSH, reason="the start script is for Windows with PowerShell 7")
def test_5_a_file_at_the_last_seats_folder_stops_the_start_script_before_any_folder_or_launch(lead, tmp_path) -> None:
    script, status = _lock_script(lead, tmp_path)
    last = lead.team / "seats" / lead.seats[-1]
    shutil.rmtree(last)
    last.write_bytes(b"an ordinary file\r\n")
    code, out = _run(script, f"{status}; {START_STAND_IN}", _script_env(tmp_path))
    assert code != 0 and f"A folder is an ordinary file, not a folder: {last}." in out, out
    assert "Nothing was started" in out and "STAND-IN START" not in out, out
    assert not (lead.team / "logs").exists() and not (lead.team / "pids").exists()  # no runtime folder made
    assert last.read_bytes() == b"an ordinary file\r\n"


# The review bot on #1010 (4810988146): a seat's folder that was moved or deleted passed every check (a missing path
# is no link and no file), so the seats before it started and the run failed at that seat's own launch. W8 makes every
# seat's folder, so the start script now requires each one to exist as a folder before anything is made or launched.
@pytest.mark.skipif(not WINDOWS_PWSH, reason="the start script is for Windows with PowerShell 7")
@pytest.mark.parametrize("which", [0, -1])
def test_5_a_missing_seat_folder_stops_the_start_script_before_any_folder_or_launch(lead, tmp_path, which) -> None:
    script, status = _lock_script(lead, tmp_path)
    missing = lead.team / "seats" / lead.seats[which]
    shutil.rmtree(missing)
    code, out = _run(script, f"{status}; {START_STAND_IN}", _script_env(tmp_path))
    assert code != 0 and f"A seat's folder is missing: {missing}." in out, out
    assert "Nothing was started" in out and "STAND-IN START" not in out, out
    assert not (lead.team / "logs").exists() and not (lead.team / "pids").exists()  # no runtime folder made
    assert not missing.exists()  # the script does not make it: an empty folder would lack the seat's instructions


@pytest.mark.skipif(not WINDOWS_PWSH, reason="the start script is for Windows with PowerShell 7")
@pytest.mark.parametrize("lead", ["crash [blue]"], indirect=True)
def test_5_a_starting_record_in_a_folder_with_brackets_stops_the_next_run(lead, tmp_path) -> None:
    """The record an interrupted start leaves (written here as the script writes it) is found in a bracket folder
    too: the run names the earlier start, not the launch check. Confirmed, it reaches the launch check, which starts
    nothing and keeps the record."""
    script, status = _lock_script(lead, tmp_path)
    (lead.team / "pids").mkdir(exist_ok=True)
    record = lead.team / "pids" / "claude-dev-1.pid"
    record.write_text("starting 2026-12-04T01:02:03.0000000Z", encoding="utf-8", newline="")
    env = _script_env(tmp_path)
    code, out = _run(script, f"{status}; {START_STAND_IN}", env)
    assert code != 0 and EARLIER_START in out and "2026-12-04T01:02:03.0000000Z" in out, out
    assert CANNOT_LAUNCH not in out and "STAND-IN START" not in out, out
    code, out = _run(script, f"{status}; {START_STAND_IN}", env, "-ConfirmStopped claude-dev-1")
    assert code != 0 and CANNOT_LAUNCH in out and "Nothing was started" in out and "STAND-IN START" not in out, out
    assert record.read_text(encoding="utf-8") == "starting 2026-12-04T01:02:03.0000000Z"
    assert sorted(p.name for p in (lead.team / "pids").iterdir()) == ["claude-dev-1.pid"]


@pytest.mark.skipif(not WINDOWS_PWSH, reason="the start script is for Windows with PowerShell 7")
def test_5_a_bracket_only_in_the_last_seats_folder_stops_the_run_before_its_first_launch(lead, tmp_path) -> None:
    """The maintainers' final read: a seat folder the person chose ([ in it) for the last seat only; every seat's
    folder and logs are checked before the first launch, so no seat starts and no record is written."""
    custom = tmp_path / "custom [x]" / "codex-rev"
    custom.mkdir(parents=True)
    script, status = _lock_script(lead, tmp_path, folders={"codex-rev": custom})
    code, out = _run(script, f"{status}; {START_STAND_IN}", _script_env(tmp_path))
    assert code != 0, out
    assert "codex-rev cannot be started" in out and CANNOT_LAUNCH in out and str(custom) in out, out
    assert "Nothing was started" in out and "STAND-IN START" not in out and " started (pid " not in out, out
    assert not list((lead.team / "pids").iterdir())


# The review bot on #1010: a seat nobody watches works only in a mode that never waits for a person and lets it write
# its reply. The wizard offers an allow-list (auto: the mode this project's own Claude seats run in; bypassPermissions:
# wrap's default, in which the guide's checks ran); every other mode is refused, in W6 and by the start script.
OFFERED = ["auto", "bypassPermissions", "AUTO"]
REFUSED = ["manual", "plan", "Plan", "dontAsk", "acceptEdits", "default", "whatever"]


def test_5_the_wizard_offers_exactly_the_modes_a_hidden_seat_can_work_in() -> None:
    assert _offered_modes() == ["auto", "bypassPermissions"]
    assert "the manual route" in _prose().split(RULE_MODES, 1)[1][:900]


@pytest.mark.parametrize("mode", OFFERED)
def test_5_an_offered_mode_builds_the_team(mode, tmp_path, capsys) -> None:
    team = tmp_path / "team one"
    team.mkdir()
    assert Lead(capsys, team, tmp_path / "skills", mode=mode).walk() == "built"


@pytest.mark.parametrize("mode", REFUSED)
def test_5_any_other_mode_is_refused_before_any_change(mode, tmp_path, capsys) -> None:
    team = tmp_path / "team one"
    team.mkdir()
    lead = Lead(capsys, team, tmp_path / "skills", mode=mode)
    assert lead.walk() == "stop: the wizard offers only auto, bypassPermissions"
    assert list(team.iterdir()) == [] and lead.ran == [] and lead.git == []


@pytest.mark.skipif(not WINDOWS_PWSH, reason="the start script is for Windows with PowerShell 7")
@pytest.mark.parametrize("mode", OFFERED)
def test_5_the_start_script_starts_claude_seats_in_an_offered_mode(mode, lead, tmp_path) -> None:
    script, status = _lock_script(lead, tmp_path, mode=mode)
    code, out = _run(script, f"{status}; {START_STAND_IN}", _script_env(tmp_path))
    assert code == 0 and f"--permission-mode {mode}" in out, out
    assert all(f"--for {seat} " in out for seat in SEATS), out


@pytest.mark.skipif(not WINDOWS_PWSH, reason="the start script is for Windows with PowerShell 7")
@pytest.mark.parametrize("mode", ["manual", "plan", "dontAsk", "whatever"])
def test_5_the_start_script_refuses_any_other_mode_before_any_folder_or_launch(mode, lead, tmp_path) -> None:
    script, status = _lock_script(lead, tmp_path, mode=mode)
    code, out = _run(script, f"{status}; {START_STAND_IN}", _script_env(tmp_path))
    assert code != 0 and f"The {mode} mode" in out and "Nothing was started" in out, out
    assert "STAND-IN START" not in out, out
    for left in ("pids", "logs", ".agenttalk/start-team.lock"):
        assert not (lead.team / left).exists(), left


@pytest.mark.skipif(not WINDOWS_PWSH, reason="the start script is for Windows with PowerShell 7")
@pytest.mark.parametrize("folder", ["{team}\\seats", "{team}\\lead\\rev", "{team}"])
def test_5_the_start_script_repeats_the_folder_check_before_any_launch(folder, lead, tmp_path) -> None:
    """A folder that overlaps another seat's, the lead's or the team folder stops the run before its first launch."""
    chosen = folder.replace("{team}", str(lead.team))
    script, status = _lock_script(lead, tmp_path, folders={"codex-rev": chosen})
    Path(chosen).mkdir(parents=True, exist_ok=True)  # W8 makes each seat's folder
    code, out = _run(script, f"{status}; {START_STAND_IN}", _script_env(tmp_path))
    assert code != 0 and "The folders overlap" in out and "codex-rev" in out and chosen in out, out
    assert "Nothing was started" in out and "STAND-IN START" not in out and " started (pid " not in out, out
    assert not list((lead.team / "pids").iterdir())


@pytest.mark.skipif(not WINDOWS_PWSH, reason="the start script is for Windows with PowerShell 7")
def test_5_the_start_script_refuses_two_seats_of_one_name_before_any_launch(lead, tmp_path) -> None:
    script, status = _lock_script(lead, tmp_path)
    script.write_text(
        _start_script(
            ["claude-dev-1", "Claude-Dev-1", "codex-rev"],
            team=lead.team,
            python=str(tmp_path / "stand-in-env" / "Scripts" / "python.exe"),
            claude="claude",
            codex="codex",
            mode="auto",
        ),
        encoding="utf-8",
    )
    code, out = _run(script, f"{status}; {START_STAND_IN}", _script_env(tmp_path))
    assert code != 0 and "Two seats are named" in out and "Claude-Dev-1" in out and "Nothing was started" in out, out
    assert "STAND-IN START" not in out and " started (pid " not in out, out
    assert not (lead.team / "pids").exists() or not list((lead.team / "pids").iterdir())


@pytest.mark.skipif(not WINDOWS_PWSH, reason="the start script is for Windows with PowerShell 7")
def test_5_after_the_person_confirms_the_seat_stopped_the_next_run_starts_it(lead, tmp_path) -> None:
    script, status = _lock_script(lead, tmp_path)
    env = _script_env(tmp_path)
    code, out = _run(script, f"{status}; {LAUNCH_THEN_DIE}", env)
    assert code == 9, out
    code, out = _run(script, f"{status}; {START_STAND_IN}", env, "-ConfirmStopped claude-dev-1")
    assert code == 0, out
    assert all(f"--for {seat} " in out for seat in SEATS), out
    assert (lead.team / "pids" / "claude-dev-1.pid").read_text(encoding="utf-8").strip() == "999999"


@pytest.mark.skipif(not WINDOWS_PWSH, reason="the start script is for Windows with PowerShell 7")
def test_5_a_launch_that_fails_removes_its_own_record_and_the_next_run_starts_normally(lead, tmp_path) -> None:
    script, status = _lock_script(lead, tmp_path)
    env = _script_env(tmp_path)
    code, out = _run(script, f"{status}; {LAUNCH_THROWS}", env)
    assert code != 0 and "the launch failed (test stand-in)" in out, out
    assert not list((lead.team / "pids").glob("*.pid")), "the failed launch left its record"
    code, out = _run(script, f"{status}; {START_STAND_IN}", env)
    assert code == 0 and all(f"--for {seat} " in out for seat in SEATS), out


@pytest.mark.skipif(not WINDOWS_PWSH, reason="the start script is for Windows with PowerShell 7")
def test_5_a_normal_start_leaves_the_real_process_number_in_each_record(lead, tmp_path) -> None:
    script, status = _lock_script(lead, tmp_path)
    code, out = _run(script, f"{status}; {START_STAND_IN}", _script_env(tmp_path))
    assert code == 0, out
    for seat in SEATS:
        assert (lead.team / "pids" / f"{seat}.pid").read_text(encoding="utf-8").strip() == "999999"
    assert not [p.name for p in (lead.team / "pids").iterdir() if not p.name.endswith(".pid")]


@pytest.mark.skipif(not WINDOWS_PWSH, reason="the start script is for Windows with PowerShell 7")
def test_5_on_first_setup_the_real_status_shows_every_seat_never_started_and_the_script_starts_them(
    agenttalk_env, lead, tmp_path
) -> None:
    """The wizard's build order adds every seat to the roster (W8) before the start script runs (W9), so the real
    status has a never-started row for each; a seat that was never added has no row and could not be checked."""
    assert lead.walk() == "built"
    script = lead.team / "start-team.ps1"
    script.write_text(
        _start_script(
            lead.seats,
            team=lead.team,
            python=str(agenttalk_env / "Scripts" / "python.exe"),
            claude="claude",
            codex="codex",
            mode="auto",
        ),
        encoding="utf-8",
    )
    rc, out = _cli(lead.capsys, ["--root", str(lead.team), "status", "--json"])
    rows = {row["name"]: row for row in json.loads(out)["agents"]}
    for seat in lead.seats:
        assert {key: rows[seat][key] for key in NEVER_STARTED} == NEVER_STARTED, rows[seat]
    stand_in = START_STAND_IN
    run = _run_with_query(script, stand_in, _script_env(tmp_path))
    out = run.stdout + run.stderr
    assert run.returncode == 0, out
    for seat in lead.seats:
        assert f"--for {seat} " in out, out


@pytest.mark.skipif(not WINDOWS_PWSH, reason="the start script is for Windows with PowerShell 7")
def test_5_an_empty_waiting_record_in_the_real_status_is_no_running_seat_and_nothing_starts(
    agenttalk_env, lead, tmp_path
) -> None:
    """The maintainers' read: a waiting file that holds only {} makes the real status show waiting={}, not stale, and
    no heartbeat. That proves nothing about the seat: the script names it and starts no seat at all."""
    assert lead.walk() == "built"
    script = lead.team / "start-team.ps1"
    script.write_text(
        _start_script(
            lead.seats,
            team=lead.team,
            python=str(agenttalk_env / "Scripts" / "python.exe"),
            claude="claude",
            codex="codex",
            mode="auto",
        ),
        encoding="utf-8",
    )
    Store(lead.team).write_waiting("claude-dev-1", {})
    rc, out = _cli(lead.capsys, ["--root", str(lead.team), "status", "--json"])
    row = next(row for row in json.loads(out)["agents"] if row["name"] == "claude-dev-1")
    assert (row["waiting"], row["waiting_stale"], row["heartbeat"], row["stale"]) == ({}, False, None, None), row
    run = _run_with_query(script, START_STAND_IN, _script_env(tmp_path))
    out = run.stdout + run.stderr
    assert run.returncode != 0, out
    assert "claude-dev-1 could not be checked" in out and "its waiting record is incomplete" in out, out
    assert "Nothing was started" in out and "STAND-IN START" not in out and "already running" not in out, out


@pytest.mark.skipif(not WINDOWS_PWSH, reason="the start script is for Windows with PowerShell 7")
def test_5_a_recorded_look_alike_process_that_status_does_not_show_alive_stops_the_script(
    agenttalk_env, lead, tmp_path
) -> None:
    script = _script_with_a_record(lead, "claude-dev-2", agenttalk_env)
    try:
        run = _run_with_query(script, QUERY_LOOK_ALIKE, _script_env(tmp_path))
        out = run.stdout + run.stderr
        assert run.returncode != 0, out
        assert "claude-dev-2 has a recorded process that looks like it, but status does not show it alive" in out
        assert sorted(p.name for p in (lead.team / "pids").glob("*.pid")) == ["claude-dev-2.pid"]
        assert (lead.team / "pids" / "claude-dev-2.pid").read_text(encoding="utf-8") == "4242"
    finally:
        _stop_started(lead.team, {"claude-dev-2.pid"})


PATH_CMDLETS = (
    "Test-Path|Get-Content|Set-Content|Add-Content|Remove-Item|Get-Item|Get-ChildItem|Set-Location|Copy-Item|"
    "Move-Item|Rename-Item|Out-File|Resolve-Path"
)


def test_5_every_path_in_the_scripts_and_the_commands_is_read_as_itself() -> None:
    """A path PowerShell would read as a pattern is no path: every file command of the wizard's PowerShell takes its
    path as -LiteralPath, and New-Item (which has no such form) is not used."""
    text = "\n".join(re.findall(r"<!-- wizard:[a-z-]+ -->\n```powershell\n(.*?)\n```", _section(), re.S))
    loose = [m.group(0) for m in re.finditer(rf"\b(?:{PATH_CMDLETS})\b(?! -LiteralPath\b)[^\n]*", text)]
    assert not loose, loose
    assert "New-Item" not in text and "-Resolve" not in text


@pytest.mark.parametrize("name", ["dev[1]", "dev]", "dev*", "dev?", "dev`1", "dev$x", "dev'1"])
def test_5_a_seat_name_holds_no_pattern_or_quote_character(lead, name) -> None:
    """The script puts seat names into file names and a -like pattern: agenttalk refuses the characters that would
    change either."""
    rc, out = _cli(lead.capsys, ["init", "--path", str(lead.team), "--agents", "claude-lead", "--no-packs"])
    assert rc == 0, out
    rc, out = _cli(lead.capsys, ["--root", str(lead.team), "roster", "add", name, "--role", "builder"])
    assert rc != 0 and name not in _roster(lead.team)["agents"], out


# The script's own launch, run for real: its two functions taken out of the rendered script by the PowerShell parser,
# with a harmless Windows program (whoami, which refuses the wrapper's arguments and ends) as the program it launches.
# Start-Process cannot write both logs into a folder whose path has [ or ] (checked: no escaping helps): that is why
# the script checks every seat's paths before its first launch; should a launch fail anyway, it removes its record.
LAUNCH_ONLY = r"""
$ErrorActionPreference = 'Stop'
$ast = [System.Management.Automation.Language.Parser]::ParseFile($args[0], [ref]$null, [ref]$null)
$wanted = { param($n) $n -is [System.Management.Automation.Language.FunctionDefinitionAst] -and
    $n.Name -in 'Write-Record', 'Start-Seat' }
foreach ($f in $ast.FindAll($wanted, $true)) { . ([scriptblock]::Create($f.Extent.Text)) }
$Team = $args[1]
$Py = $args[2]
try {
    Start-Seat @{ Name = 'claude-dev-1'; Cli = 'claude'; Cwd = (Join-Path $Team 'seats\claude-dev-1');
        CliCommand = @('x'); WrapFlags = @() }
} catch { [Console]::Error.WriteLine($_.Exception.Message); exit 1 }
"""


@pytest.mark.skipif(not WINDOWS_PWSH, reason="the start script is for Windows with PowerShell 7")
@pytest.mark.parametrize("lead", TEAM_FOLDERS, indirect=True)
def test_5_the_real_launch_starts_the_seat_or_in_a_folder_with_brackets_fails_and_leaves_no_record(
    lead, tmp_path
) -> None:
    assert lead.walk() == "built"
    script = lead.team / "start-team.ps1"
    for folder in ("logs", "pids"):
        (lead.team / folder).mkdir(exist_ok=True)
    launcher = tmp_path / "launch-only.ps1"
    launcher.write_text(LAUNCH_ONLY, encoding="utf-8")
    program = os.path.join(os.environ["SystemRoot"], "System32", "whoami.exe")
    run = subprocess.run(
        ["pwsh", "-NoProfile", "-NonInteractive", "-File", str(launcher), str(script), str(lead.team), program],
        env=_script_env(tmp_path),  # noqa: S603
        capture_output=True,
        text=True,
        timeout=120,
    )
    out = run.stdout + run.stderr
    if "[" in lead.team.name:
        assert run.returncode != 0 and "Unable to find the specified file" in out, out
        assert not list((lead.team / "pids").iterdir()), "the failed launch left its record"
        return
    assert run.returncode == 0, out
    started = re.search(r"claude-dev-1 started \(pid (\d+)\)", out)
    assert started, out
    _wait(lambda: not _process_alive(int(started.group(1))), timeout=30, what="the launched program to end")
    assert (lead.team / "pids" / "claude-dev-1.pid").read_text(encoding="utf-8") == started.group(1)
    assert (lead.team / "logs" / "claude-dev-1.out.log").is_file()
    assert (lead.team / "logs" / "claude-dev-1.err.log").is_file()


# Our Codex reviewer on #1010: TEMP and TMP were compared by their spelling, so a TEMP that is a junction to the team
# folder, or a short (8.3) name of it, passed. A spelling that may name another folder is now refused before comparing.
TEMP_ALIAS = "cannot be compared with the team folder"
ALIASES = [
    "TEMP a junction to the team folder",
    "TMP a junction to a seat's folder",
    "TEMP under a linked parent",
    "a short-name TEMP",
    "a relative TEMP",
]
ALIAS_LINKS = ("temp-link", "tmp-link", "linked")


def _alias(case: str, team: Path, tmp_path: Path) -> tuple[str, str, str]:
    """Makes the case's junctions in the test's own folder. Returns (variable, value, the reason the refusal names)."""
    if case == "TEMP a junction to the team folder":
        link = tmp_path / "temp-link"
        _junction(link, team)
        return "TEMP", str(link), f"it is or passes through a link ({link})"
    if case == "TMP a junction to a seat's folder":
        link = tmp_path / "tmp-link"
        _junction(link, team / "seats" / "claude-dev-1")
        return "TMP", str(link), f"it is or passes through a link ({link})"
    if case == "TEMP under a linked parent":
        link = tmp_path / "linked"
        _junction(link, tmp_path / "real")
        (tmp_path / "real" / "temp").mkdir()
        return "TEMP", str(link / "temp"), f"it is or passes through a link ({link})"
    if case == "a short-name TEMP":
        return "TEMP", str(tmp_path / "TEMPFO~1"), "it is a short (8.3) name"
    return "TEMP", "temp", "it is not a full path"


def _inside_a_link(looked: list[str], tmp_path: Path) -> list[str]:
    links = [str(tmp_path / name).lower() + "\\" for name in ALIAS_LINKS]
    return [path for path in looked if any(path.lower().startswith(link) for link in links)]


@pytest.mark.skipif(not WINDOWS_PWSH, reason="the wizard's folder check is PowerShell; checked on Windows")
@pytest.mark.parametrize("case", ALIASES)
def test_2_a_temporary_folder_that_may_name_another_folder_stops_the_wizard_before_any_change(
    lead, tmp_path, case
) -> None:
    name, value, why = _alias(case, lead.team, tmp_path)
    lead.spy_env = {**_script_env(tmp_path), "LOOKUP_LOG": str(tmp_path / "lookups.log"), name: value}
    result = lead.walk()
    assert result.startswith(f"stop: The temporary folder {name} ({value}) {TEMP_ALIAS}: {why}."), result
    assert "Nothing was changed" in result and lead.ran == [] and lead.git == [], result
    assert not (lead.team / ".agenttalk").exists() and _inside_a_link(lead.looked, tmp_path) == [], lead.looked


@pytest.mark.skipif(not WINDOWS_PWSH, reason="the start script is for Windows with PowerShell 7")
@pytest.mark.parametrize("case", ALIASES)
def test_5_a_temporary_folder_that_may_name_another_folder_stops_the_start_script_before_anything(
    lead, tmp_path, case
) -> None:
    script, status = _lock_script(lead, tmp_path)
    name, value, why = _alias(case, lead.team, tmp_path)
    log = tmp_path / "lookups.log"
    env = {**_script_env(tmp_path), "LOOKUP_LOG": str(log), name: value}
    code, out = _run(script, f"{status}; {START_STAND_IN}; {LOOKUP_SPY}", env)
    assert code != 0 and f"The temporary folder {name} ({value}) {TEMP_ALIAS}: {why}." in out, out
    assert "Nothing was started" in out and "STAND-IN START" not in out, out
    assert not (lead.team / "logs").exists() and not (lead.team / "pids").exists()
    assert _inside_a_link(_lookups(log), tmp_path) == [], _lookups(log)


# Our Codex reviewer on #1010: a full TEMP spelled with a ".." part (a sibling, "..", the team's name) named the team
# folder without a link or a short name. Every spelling that may name another folder is now refused before comparing:
# "." and ".." parts, a spelling Windows would write differently, a network path, a subst or a network drive. The drive
# kinds are checked with stand-ins here (a stubbed subst list and drive): a real subst letter or mapped drive would be
# visible to the whole logon session, outside the test's own folder.
SUBST_EXE = os.path.join(os.environ.get("SystemRoot", "C:\\Windows"), "System32", "subst.exe")


def _subst_lists(letter: str) -> str:
    return (
        f"function global:Fake-Subst {{ '{letter}:\\: => D:\\elsewhere'; $global:LASTEXITCODE = 0 }}; "
        f"Set-Alias -Name {_quoted(SUBST_EXE)} -Value Fake-Subst -Scope Global"
    )


SUBST_FAILS = (
    f"function global:Fake-Subst {{ $global:LASTEXITCODE = 1 }}; "
    f"Set-Alias -Name {_quoted(SUBST_EXE)} -Value Fake-Subst -Scope Global"
)
NETWORK_DRIVE = (
    r"function global:Get-PSDrive { [CmdletBinding()] param([string]$Name, [string]$PSProvider) "
    r"[pscustomobject]@{ Name = $Name; DisplayRoot = '\\server\share' } }"
)
# The TEMP drive cases put TEMP on a letter of its own (Q:), so the team folder's drive (checked first, the same way)
# stays an ordinary local drive.
ANY_DRIVE = (
    r"function global:Get-PSDrive { [CmdletBinding()] param([string]$Name, [string]$PSProvider) "
    r"[pscustomobject]@{ Name = $Name; DisplayRoot = '' } }"
)
NETWORK_Q = (
    r"function global:Get-PSDrive { [CmdletBinding()] param([string]$Name, [string]$PSProvider) "
    r"[pscustomobject]@{ Name = $Name; DisplayRoot = $(if ($Name -eq 'Q') { '\\server\share' } else { '' }) } }"
)
UNKNOWN_Q = (
    r"function global:Get-PSDrive { [CmdletBinding()] param([string]$Name, [string]$PSProvider) "
    r"if ($Name -ne 'Q') { [pscustomobject]@{ Name = $Name; DisplayRoot = '' } } }"
)
SPELLINGS = {
    "a dot-dot TEMP that names the team folder": ("TEMP", "{base}\\temp\\..\\{team}", "it has a . or .. part", ""),
    "a dot part in TMP": ("TMP", "{base}\\.\\temp", "it has a . or .. part", ""),
    "a forward-slash TEMP": ("TEMP", "{slashed}/temp", "it is not written the way Windows writes a full path", ""),
    "a trailing separator on TMP": (
        "TMP",
        "{base}\\temp\\",
        "it is not written the way Windows writes a full path",
        "",
    ),
    "a UNC TEMP": ("TEMP", "\\\\localhost\\no-such-share\\temp", "it is a network path", ""),
    "a TEMP on a subst drive (stubbed list)": ("TEMP", "Q:\\temp", "it is on a subst drive", "subst-q"),
    "a TEMP on a network drive (stubbed drive)": ("TEMP", "Q:\\temp", "it is on a network drive", NETWORK_Q),
    "a TEMP whose drive cannot be checked (stubbed)": (
        "TEMP",
        "Q:\\temp",
        "the kind of its drive could not be checked",
        UNKNOWN_Q,
    ),
}


def _spelling(case: str, team: Path, tmp_path: Path) -> tuple[str, str, str, str]:
    name, value, why, stub = SPELLINGS[case]
    value = value.format(base=tmp_path, team=team.name, slashed=str(tmp_path).replace("\\", "/"))
    return name, value, why, f"{_subst_lists('Q')}; {ANY_DRIVE}" if stub == "subst-q" else stub


@pytest.mark.skipif(not WINDOWS_PWSH, reason="the wizard's folder check is PowerShell; checked on Windows")
@pytest.mark.parametrize("case", list(SPELLINGS))
def test_2_a_temporary_folder_spelled_another_way_stops_the_wizard_before_any_change(lead, tmp_path, case) -> None:
    name, value, why, stub = _spelling(case, lead.team, tmp_path)
    lead.spy_env = {**_script_env(tmp_path), "LOOKUP_LOG": str(tmp_path / "lookups.log"), name: value}
    lead.check_stand_ins = stub
    result = lead.walk()
    assert result.startswith(f"stop: The temporary folder {name} ({value}) {TEMP_ALIAS}: {why}."), result
    assert "Nothing was changed" in result and "on a local drive" in result, result
    assert lead.ran == [] and lead.git == [] and not (lead.team / ".agenttalk").exists()


@pytest.mark.skipif(not WINDOWS_PWSH, reason="the start script is for Windows with PowerShell 7")
@pytest.mark.parametrize("case", list(SPELLINGS))
def test_5_a_temporary_folder_spelled_another_way_stops_the_start_script_before_anything(lead, tmp_path, case) -> None:
    script, status = _lock_script(lead, tmp_path)
    name, value, why, stub = _spelling(case, lead.team, tmp_path)
    env = {**_script_env(tmp_path), name: value}
    code, out = _run(script, "; ".join(part for part in (status, START_STAND_IN, stub) if part), env)
    assert code != 0 and f"The temporary folder {name} ({value}) {TEMP_ALIAS}: {why}." in out, out
    assert "Nothing was started" in out and "STAND-IN START" not in out, out
    assert not (lead.team / "logs").exists() and not (lead.team / "pids").exists()


# Our Codex reviewer on #1010: the team folder was a full path but not put through the plain-local-drive rule, so with
# X: a subst of C:\Temp, a team X:\team and TEMP C:\Temp compared as different and every Codex seat's temporary folder
# held the whole team. The team folder (and the scratch root beside it) now go through the same rule as TEMP and TMP.
TEAM_ALIAS = "may name another folder than it spells"
TEAM_SPELLINGS = {
    "a team folder on a subst drive (stubbed list)": ("{team}", "it is on a subst drive", "subst"),
    "a team folder on a network drive (stubbed drive)": ("{team}", "it is on a network drive", NETWORK_DRIVE),
    "a forward-slash team folder": ("{slashed}", "it is not written the way Windows writes a full path", ""),
    "a team folder with a trailing separator": ("{team}\\", "it is not written the way Windows writes a full path", ""),
    "a UNC team folder": ("\\\\localhost\\no-such-share\\team", "it is a network path", ""),
    "a short-name team folder": ("{base}\\TEAMON~1", "it is a short (8.3) name", ""),
}


def _team_spelling(case: str, team: Path, tmp_path: Path) -> tuple[str, str, str]:
    value, why, stub = TEAM_SPELLINGS[case]
    value = value.format(team=team, base=tmp_path, slashed=str(team).replace("\\", "/"))
    return value, why, _subst_lists(str(tmp_path)[0]) if stub == "subst" else stub


@pytest.mark.skipif(not WINDOWS_PWSH, reason="the wizard's folder check is PowerShell; checked on Windows")
@pytest.mark.parametrize("case", list(TEAM_SPELLINGS))
def test_2_a_team_folder_spelled_another_way_stops_the_folder_check_before_any_lookup(lead, tmp_path, case) -> None:
    value, why, stub = _team_spelling(case, lead.team, tmp_path)
    log = tmp_path / "lookups.log"
    folders = {seat: f"{value}\\seats\\{seat}" for seat in SEATS}
    env = {**_script_env(tmp_path), "LOOKUP_LOG": str(log)}
    code, out = _folder_check(value, folders, "; ".join(part for part in (LOOKUP_SPY, stub) if part), env)
    assert code != 0 and f"The folder {value} {TEAM_ALIAS}: {why}. Nothing was changed" in out, out
    assert _lookups(log) == [], _lookups(log)


@pytest.mark.skipif(not WINDOWS_PWSH, reason="the wizard's folder check is PowerShell; checked on Windows")
def test_2_a_team_folder_on_a_subst_drive_stops_the_wizard_before_any_change(lead, tmp_path) -> None:
    """The reviewer's example, through the whole walk-through: X: a subst drive, the team folder on it."""
    lead.spy_env = {**_script_env(tmp_path), "LOOKUP_LOG": str(tmp_path / "lookups.log")}
    lead.check_stand_ins = _subst_lists(str(tmp_path)[0])
    result = lead.walk()
    assert result.startswith(f"stop: The folder {lead.team} {TEAM_ALIAS}: it is on a subst drive."), result
    assert lead.ran == [] and lead.git == [] and lead.looked == [] and not (lead.team / ".agenttalk").exists()


@pytest.mark.skipif(not WINDOWS_PWSH, reason="the start script is for Windows with PowerShell 7")
@pytest.mark.parametrize("case", list(TEAM_SPELLINGS))
def test_5_a_start_script_whose_team_folder_is_spelled_another_way_stops_before_anything(lead, tmp_path, case) -> None:
    _script, status = _lock_script(lead, tmp_path)
    value, why, stub = _team_spelling(case, lead.team, tmp_path)
    script = _write_start_script(lead, tmp_path, value)
    log = tmp_path / "lookups.log"
    env = {**_script_env(tmp_path), "LOOKUP_LOG": str(log)}
    code, out = _run(script, "; ".join(part for part in (status, START_STAND_IN, LOOKUP_SPY, stub) if part), env)
    assert code != 0 and f"The folder {value} {TEAM_ALIAS}: {why}. Nothing was started" in out, out
    assert "STAND-IN START" not in out and _lookups(log) == [], out
    assert not (lead.team / "logs").exists() and not (lead.team / "pids").exists()


@pytest.mark.skipif(not WINDOWS_PWSH, reason="the check script is for Windows with PowerShell 7")
def test_5_a_check_script_whose_team_folder_is_on_a_subst_drive_stops_before_status(tmp_path) -> None:
    team = tmp_path / "team one"
    team.mkdir()
    called = tmp_path / "called.log"
    stand_in = tmp_path / "py.cmd"
    stand_in.write_text(f'@echo called> "{called}"\n', encoding="utf-8")
    script = tmp_path / "check-team.ps1"
    values = _script_values({"agenttalk python": str(stand_in), "team": str(team)})
    script.write_text(_fill(_block("check-script"), values) + "\n", encoding="utf-8")
    code, out = _run(script, _subst_lists(str(tmp_path)[0]), _script_env(tmp_path))
    assert code != 0 and f"The folder {team} {TEAM_ALIAS}: it is on a subst drive. Nothing was checked" in out, out
    assert not called.exists(), "status ran"


PARSE = r"""
$errors = $null
$ast = [System.Management.Automation.Language.Parser]::ParseFile($args[0], [ref]$null, [ref]$errors)
$values = @{}
$assignment = [System.Management.Automation.Language.AssignmentStatementAst]
foreach ($a in $ast.FindAll({ param($n) $n -is $assignment }, $false)) {
    $name = $a.Left.VariablePath.UserPath
    if ($name -in 'Py', 'Claude', 'Codex', 'Mode', 'Team') { $values[$name] = $a.Right.Expression.Value }
}
@{ errors = @($errors | ForEach-Object { $_.Message }); values = $values } | ConvertTo-Json -Compress
"""


@pytest.mark.skipif(not WINDOWS_PWSH, reason="the start script is for Windows with PowerShell 7")
def test_5_an_apostrophe_in_any_supplied_path_is_rendered_safely_and_the_scripts_run(
    agenttalk_env, tmp_path, capsys
) -> None:
    import _winapi

    team = tmp_path / "O'Brien team"
    team.mkdir()
    lead = Lead(capsys, team, tmp_path / "skills")
    assert lead.walk() == "built"
    venv = agenttalk_env
    env_link = tmp_path / "O'Brien env"  # a junction to the test's own environment, so its Python really runs
    _winapi.CreateJunction(str(venv), str(env_link))
    try:
        values = {
            "python": str(env_link / "Scripts" / "python.exe"),
            "claude": r"C:\Users\O'Brien\.local\bin\claude.exe",
            "codex": r"C:\Users\O'Brien\AppData\codex.exe",
        }
        files = _render_files(team, lead.shape, "auto", **values)
        for name in ("start-team.ps1", "check-team.ps1"):
            (team / name).write_text(files[team / name], encoding="utf-8")
        parse = tmp_path / "parse.ps1"
        parse.write_text(PARSE, encoding="utf-8")
        env = _script_env(tmp_path)
        expected = {
            "Py": str(env_link) + r"\Scripts\python.exe",
            "Claude": values["claude"],
            "Codex": values["codex"],
            "Mode": "auto",
            "Team": str(team),
        }
        for name, want in (("start-team.ps1", expected), ("check-team.ps1", {"Py": expected["Py"], "Team": str(team)})):
            out = subprocess.run(
                ["pwsh", "-NoProfile", "-NonInteractive", "-File", str(parse), str(team / name)],  # noqa: S603
                env=env,
                capture_output=True,
                text=True,
                timeout=120,
            )
            parsed = json.loads(out.stdout)
            assert parsed["errors"] == [], (name, parsed["errors"])
            assert parsed["values"] == want, (name, parsed["values"])
        check = _pwsh(team / "check-team.ps1", env)
        assert check.returncode == 0, check.stdout + check.stderr
        for seat in lead.seats:
            assert _seat_line(check.stdout, seat)
    finally:
        os.rmdir(env_link)  # removes the junction only, never the environment it points to


def _status(lead: Lead) -> str:
    [status] = _lines("status")
    return lead.run(status)[1]


# ------------------------------------------------------------------ 6. stop, report, hand over (the real wrapper)

BUSY = r"""
import os, runpy, sys, time
open(os.environ["BUSY_READY"], "w").close()
deadline = time.time() + 120
while not os.path.exists(os.environ["BUSY_GO"]) and time.time() < deadline:
    time.sleep(0.05)
runpy.run_path(os.environ["STANDIN_STUB"], run_name="__main__")
"""


class Seat:
    """A real `agenttalk wrap --loop` for seat beta, with a stand-in assistant."""

    def __init__(self, team: Path, tmp: Path, *, busy: bool = False) -> None:
        program = tmp / "busy.py"
        program.write_text(BUSY, encoding="utf-8")
        self.ready, self.go = tmp / f"{team.name}.ready", tmp / f"{team.name}.go"
        env = {k: v for k, v in os.environ.items() if not k.startswith("AGENTTALK_")}
        env.update(
            AGENTTALK_ROOT=str(team),
            AGENTTALK_PY=sys.executable,
            PYTHONDONTWRITEBYTECODE="1",
            STANDIN_STUB=str(STUB_CLI),
            BUSY_READY=str(self.ready),
            BUSY_GO=str(self.go),
            AGENTTALK_STORE_FENCE=os.environ.get("AGENTTALK_STORE_FENCE", str(tmp)),
        )
        stand_in = [sys.executable, str(program)] if busy else [sys.executable, str(STUB_CLI)]
        self.proc = subprocess.Popen(  # noqa: S603 - test-only, fixed argv
            [
                sys.executable,
                "-m",
                "agenttalk",
                "--root",
                str(team),
                "wrap",
                "--for",
                "beta",
                "--cli",
                "claude",
                "--loop",
                "--",
                *stand_in,
            ],
            env=env,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            cwd=str(team),
        )

    def end(self, timeout: float = 90.0) -> int | None:
        try:
            return self.proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            return None


@pytest.fixture
def two_teams(tmp_path, capsys):
    teams = []
    for name in ("team a", "team b"):
        team = tmp_path / name
        team.mkdir()
        rc, out = _cli(capsys, ["init", "--path", str(team), "--agents", "claude-lead,beta", "--no-packs"])
        assert rc == 0, out
        _cli(capsys, ["--root", str(team), "roster", "set-role", "claude-lead", "lead"])
        _cli(capsys, ["--root", str(team), "roster", "set-operator-facing", "claude-lead"])
        teams.append(team)
    seats: list[Seat] = []
    yield teams, seats
    for seat in seats:
        if seat.proc.poll() is None:
            seat.go.write_text("go", encoding="utf-8")
            for team in teams:
                _cli(
                    capsys,
                    [
                        "--root",
                        str(team),
                        "release",
                        "--from",
                        "claude-lead",
                        "--to",
                        "beta",
                        "--relay-human",
                        "-m",
                        "end of the test",
                    ],
                )
            if seat.end(60) is None:
                _end_own(seat.proc, "beta's wrapper", children=True)


def _meanings() -> dict[str, str]:
    part = _section().split("- `<meanings>`:", 1)[1].split("Never say", 1)[0]
    joined = re.sub(r"\s+", " ", part)
    return dict(re.findall(r"- ([^:]+): \"([^\"]+)\"", joined))


def _report(status: str, *, team: Path, reason: str) -> str:
    line = _seat_line(status, "beta")
    waiting = bool(re.search(r"\bwaiting\b(?!\(stale\))", line))
    unread = int(re.search(r"unread=(\d+)", line).group(1))
    seen = re.search(r"last_seen=(\S+)", line)
    stand_down = "stand_down=honoured(" in line
    meanings = _meanings()
    chosen = []
    if not waiting:
        chosen.append(meanings["No waiting marker"])
    if unread:
        chosen.append(meanings["Unread above zero"])
    if stand_down:
        chosen.append(meanings["The stand-down note"])
    if not seen or not re.fullmatch(r"\d+(\.\d+)?s", seen.group(1)):
        chosen.append(meanings["An old `last_seen`"])
    if "health=" in line:
        chosen.append(meanings["Any `health=` word"])
    return _fill(
        _block("release-report"),
        {
            "seat": "beta",
            "team": str(team),
            "reason": reason,
            "waiting": "waiting marker shown" if waiting else "no readable waiting marker",
            "unread": str(unread),
            "last_seen": f"last_seen={seen.group(1)}" if seen else "no heartbeat",
            "stand_down": ", stand_down=honoured(release unread behind a held message)" if stand_down else "",
            "meanings": "\n".join(chosen),
        },
    )


CLAIMS = [
    r"(?i)\b(has|have|is|was) stopped\b",
    r"(?i)\bstopped\b",
    r"(?i)\brestart",
    r"start-team",
    r"(?i)\bI will start\b",
    r"(?i)\bI (have )?started\b",
    r"(?i)\bkill",
    r"Stop-Process",
    r"taskkill",
]


def _check_report(report: str, status: str) -> None:
    line = _seat_line(status, "beta")
    unread = re.search(r"unread=(\d+)", line).group(1)
    assert f"unread={unread}" in report
    assert "agenttalk cannot yet confirm that the program of beta has ended" in report
    for claim in CLAIMS:
        assert not re.search(claim, report), (claim, report)


def _release(lead: Lead, team: Path, reason: str) -> str:
    [release] = _lines("release")
    rc, out = _cli(
        lead.capsys, _argv(release, {"team": str(team), "lead": "claude-lead", "seat": "beta", "reason": reason})
    )
    assert rc == 0, out
    return out


def _status_of(capsys, team: Path) -> str:
    [status] = _lines("status")
    return _cli(capsys, _argv(status, {"team": str(team)}))[1]


@pytest.mark.xdist_group("first-team-wizard-wrappers")
def test_6_stop_report_and_hand_over_idle_busy_held_and_after_the_restart(two_teams, tmp_path, capsys) -> None:
    (team_a, team_b), seats = two_teams
    lead = Lead(capsys, team_a, tmp_path / "skills")
    for team in (team_a, team_b):
        seats.append(Seat(team, tmp_path))
    _wait(
        lambda: all("waiting" in _seat_line(_status_of(capsys, t), "beta") for t in (team_a, team_b)),
        what="both seats waiting",
    )

    # an idle seat
    _release(lead, team_a, "the person wants it paused")
    assert seats[0].end() == 0
    status = _status_of(capsys, team_a)
    report = _report(status, team=team_a, reason="the person wants it paused")
    _check_report(report, status)
    assert "no readable waiting marker" in report
    other = _status_of(capsys, team_b)
    assert re.search(r"\bwaiting\b", _seat_line(other, "beta")) and seats[1].proc.poll() is None
    assert not [m for m in Store(team_b).messages_for("beta") if m.kind == "release"]

    # after the person decides to start it again: a fresh request, answered under its name, in its own store only
    again = Seat(team_a, tmp_path)
    seats.append(again)
    Store(team_a).send(
        sender="claude-lead", recipient="beta", kind="question", body="are you there?", meta={"request_id": "q-again"}
    )
    _wait(lambda: _reply_from(team_a, "beta", "q-again"), what="the fresh reply")
    assert not _reply_from(team_b, "beta", "q-again")
    assert seats[1].proc.poll() is None
    _release(lead, team_a, "the person wants it paused again")
    assert again.end() == 0

    # a busy seat: its turn is open, the release stays unread
    busy = Seat(team_a, tmp_path, busy=True)
    seats.append(busy)
    _wait(lambda: "waiting" in _seat_line(_status_of(capsys, team_a), "beta"), what="the busy seat waiting")
    Store(team_a).send(
        sender="claude-lead", recipient="beta", kind="question", body="long work", meta={"request_id": "q-busy"}
    )
    _wait(busy.ready.exists, what="the turn to open")
    _release(lead, team_a, "the person needs the machine")
    status = _status_of(capsys, team_a)
    assert int(re.search(r"unread=(\d+)", _seat_line(status, "beta")).group(1)) >= 1
    report = _report(status, team=team_a, reason="the person needs the machine")
    _check_report(report, status)
    assert busy.proc.poll() is None
    busy.go.write_text("go", encoding="utf-8")
    assert busy.end() == 0
    assert _reply_from(team_a, "beta", "q-busy")

    # a seat held behind a parked message: it stands down without reading it or the release
    from agenttalk.wrapper import loop

    store = Store(team_a)
    head = store.send(sender="claude-lead", recipient="beta", kind="message", body="held work", meta={})
    store.record_attempt_start("beta", {"id": head.id}, attempt_id="a0a0a0a0a0a0", at="2026-12-03T00:00:00Z")
    store.record_attempt_result(
        "beta", head.id, failure_class=loop.CLASS_CONFIG_BLOCKED, summary="held", at="2026-12-03T00:00:00Z"
    )
    cursor = store.cursor("beta")
    _release(lead, team_a, "the person stops it for today")  # behind the held message, before the wrapper starts
    held = Seat(team_a, tmp_path)
    seats.append(held)
    assert held.end() == 0
    status = _status_of(capsys, team_a)
    assert "stand_down=honoured(release unread behind a held message)" in _seat_line(status, "beta")
    report = _report(status, team=team_a, reason="the person stops it for today")
    _check_report(report, status)
    assert "stand_down=honoured(release unread behind a held message)" in report
    assert Store(team_a).cursor("beta") == cursor
    unread = [m.id for m in Store(team_a).unread_for("beta")]
    assert head.id in unread and any(m.kind == "release" for m in Store(team_a).unread_for("beta"))
    assert seats[1].proc.poll() is None  # the other team's beta is still running


def test_6_the_release_section_asks_nothing_that_would_read_or_drain_held_work() -> None:
    lines = _lines("release") + _lines("status")
    for word in (" recv", " drain", " ack", " sync", " threads", "--emergency"):
        assert not [line for line in lines if word in line], word
    assert not re.search(r"unread\s*=\s*0", _section())


# ------------------------------------------------------------------ 7. the documentation


def test_7_manual_route_uses_relay_and_keeps_dashboard_in_its_own_window() -> None:
    guide = BRIEF.read_text(encoding="utf-8")
    flat = " ".join(guide.split())
    for obsolete in ("stop-seat.ps1", "stop-seat.sh", "stop it by PID", "Stop each by PID"):
        assert obsolete not in guide
    for required in (
        "release --relay-human",
        "the seat exits on its own",
        "status alone never proves an exit",
        "your human confirms it ended",
        "A hung seat has no supplied tool",
        "your human ends it by hand",
        "closing that window stops the dashboard",
    ):
        assert required in flat, required
    for heading in ("## Step 5.", "## Step 6.", "## Step 12."):
        section = " ".join(guide.split(heading, 1)[1].split("\n## ", 1)[0].split())
        assert "W11" in section, heading
        assert "your human confirms it ended" in section, heading
    manual = guide.split("## Step 5.", 1)[1].split("\n## ", 1)[0]
    assert "If an exit cannot be established, do not restart the seat" in " ".join(manual.split())
    assert "Start-Hidden 'dashboard'" not in manual
    assert "start_hidden dashboard" not in manual
    step_12 = guide.split("## Step 12.", 1)[1].split("\n## ", 1)[0]
    bullets = step_12.split("\n- ")
    frozen = " ".join(next(b for b in bullets if "A frozen assistant can look busy forever" in b).split())
    updated = " ".join(next(b for b in bullets if "After a Claude Code or Codex update" in b).split())
    assert "your human confirms it ended" in frozen
    assert "cannot be established" in frozen
    assert "W11" in frozen
    assert "your human confirms it ended" in updated


def test_7_the_ten_questions_and_their_defaults_are_the_owners() -> None:
    rows = _table("questions")
    assert [(row["Question"], row["Proposed default"]) for row in rows[:9]] == QUESTIONS
    assert len(rows) == 10 and rows[9]["Question"] == ASSISTANTS_QUESTION
    assert '"unknown" is never the default' in rows[9]["Proposed default"]
    prose = _prose()
    assert '"Accept all defaults"** covers these ten questions and the work sizes (W5)' in prose
    assert "It never confirms an assistant's signed-in use (W1a)" in prose


def test_7_the_stop_if_text_and_the_labels_are_there() -> None:
    assert STOP_IF in _section().splitlines()
    for name in ("team-policy", "lead-block", "seat-block", "single-vendor-block"):
        assert LABEL in _block(name), name


def test_7_the_wizard_has_no_project_wide_codex_enable_no_copy_or_append_no_pid_stop_and_no_emergency() -> None:
    section = _section()
    for text in (
        "codex-config --enable",
        "--emergency",
        "stop-seat",
        "Stop-Process",
        "taskkill",
        "Add-Content",
        "Copy-Item",
        "-Append",
        ">>",
        "Out-File",
    ):
        assert text not in section, text
    assert "Never write into, append to or copy over an instruction file that exists" in _prose()


# The agreed work sizes, word for word from the plan (revision 9 on #866, section 1.4, "the owner's table, unchanged";
# the triggers and one medium fix round as the owner answered in comment 7373579150). A fresh seat is told that
# TEAM-POLICY.md is authoritative, so the rules themselves must be there, not only their names.
WORK_SIZES = [
    "| Small | a fix with a failing test, a typo, docs only, tests only, a small clean-up in one area | no worth-doing "
    "check, no design; build with a failing test first; one review by the other tool",
    "the affected tests; CI; merge |",
    "| Medium | a behaviour change or small feature inside one area | a short plan instead of a design; a worth-doing "
    "check only if it adds a command, a setting or a file format; one review, **one fix round**, a final look |",
    "| Full | a new feature, a format change, anything across several parts | the full process: worth-doing check, "
    "design read by the other tool",
    "build, review, fix rounds, final review, all tests |",
    "**Risk beats size.** Security, credentials and private data, money, deletion, releases, gate settings and public "
    "file formats always get the full process.",
    '**Work that outgrows its size is re-sized:** a written "narrow, stop or move up" decision.',
    "rough review limits, not targets",
    "**small:** about 150 changed lines, or a second fix round;",
    "**medium:** about 600 changed lines, or a second fix round.",
    "**Medium keeps one fix round,**",
    "**The size is written into the work order:** `agenttalk send ... --meta size=small`",
]


@pytest.mark.parametrize("shape_index", [0, 1, 2, 3])
def test_7_the_team_policy_keeps_the_agreed_work_sizes_triggers_and_risk_list(shape_index, tmp_path) -> None:
    shape = _table("shapes")[shape_index]
    policy = _render_files(tmp_path / "t", shape, "auto")[tmp_path / "t" / "TEAM-POLICY.md"]
    flat = re.sub(r"[ \t]*\n[ \t]*(?![|\-#\n])", " ", policy)  # wrapped lines joined; table rows and bullets kept
    missing = [rule for rule in WORK_SIZES if rule not in flat]
    assert not missing, missing
    assert flat.index("Risk beats size") < flat.index(LABEL)  # the label covers the work-size rules too
    assert "W5" not in policy and "W12" not in policy  # the policy names no step of the wizard a seat never sees


# #1011 item 6 (the review bot on #1010, 4799524984): each seat's block carried the default "ask first before ..."
# wording even when the person gave a stricter W4 answer, so a seat held two rules and could follow the looser one. The
# block now carries the person's own answer, the same as the policy's "Without asking" line.
STRICTER = "Ask first before any change outside your own folder, and before deleting any file"


@pytest.mark.parametrize("answer", ["the default", "a stricter answer"])
@pytest.mark.parametrize("shape_index", [0, 1, 2, 3])
def test_7_the_agreed_freedom_answer_reaches_every_seat_block(answer, shape_index, tmp_path) -> None:
    shape = _table("shapes")[shape_index]
    default = _defaults()["freedom"]
    freedom = default if answer == "the default" else STRICTER
    files = _render_files(tmp_path / "t", shape, "auto", answers={"freedom": freedom})
    assert f"- Without asking: {freedom}" in files[tmp_path / "t" / "TEAM-POLICY.md"]
    for seat in [name.strip() for name in shape["Seats"].split(",")][1:]:
        block = " ".join(files[tmp_path / "t" / "seats" / seat / _instruction_name(seat)].split())
        assert f"Without asking, as the team agreed: {freedom}." in block, block
        if answer != "the default":  # the default's permission wording does not survive beside the stricter answer
            assert default not in block and "ask first before installs" not in block.lower(), block


# The review bot on #1010: Codex's workspace-write sandbox also lets a seat write in the computer's temporary folders
# (step 10 records it), so neither the policy nor the plan may say a Codex seat writes only in its own folders.
TEMP_FOLDERS = "the computer's temporary folders"


@pytest.mark.parametrize("shape_index", [0, 1, 2, 3])
def test_7_no_text_claims_a_codex_seat_writes_only_in_its_own_folders(shape_index, tmp_path) -> None:
    shape = _table("shapes")[shape_index]
    policy = _render_files(tmp_path / "t", shape, "auto")[tmp_path / "t" / "TEAM-POLICY.md"]
    flat = " ".join(policy.split())
    assert TEMP_FOLDERS in flat and "Leave nothing sensitive in a temporary folder." in flat, flat
    guide = " ".join(BRIEF.read_text(encoding="utf-8").split())  # #1011 item 7: the whole guide, the manual route too
    for claim in ("write only inside", "writes only inside", "write only in their", "writes only in its"):
        assert claim not in guide, claim
    flags = guide.split("**Codex seat flags.**", 1)[1][:400]  # the manual route names all three places
    assert "in its own folder, in each folder added with `--add-dir` and in the computer's temporary folders" in flags
    prose = _prose()
    assert f"a Codex seat can also write in {TEMP_FOLDERS}" in prose  # W7: the plan says it
    assert TEMP_FOLDERS in prose.split("What the launch lines allow", 1)[1][:400]  # W13


# Plain-language advice to end a process, not only the command names above (the maintainers' read: "stop it if it
# runs" slipped through). Stopping a seat by relaying the person's release (W11) names a seat, not a process.
PROCESS_ENDING = re.compile(
    r"(?i)\b(?:stop|stops|stopped|end|ends|ended|kill|kills|killed|terminate|terminates|close|closes|shut down)\s+"
    r"(?:it|them|that|this|the process|that process|this process|its process|the program|that program|the copy|"
    r"that copy|it down)\b"
)


def test_7_no_text_of_the_wizard_tells_anyone_to_end_a_process() -> None:
    section = _section()
    found = [section[max(0, m.start() - 40) : m.end()] for m in PROCESS_ENDING.finditer(section)]
    assert not found, found
    prose = _prose()
    assert "Give no instruction to end processes." in prose
    assert "this wizard gives no instruction to end a process" in prose  # the -ConfirmStopped hand-over
    script = _block("start-script")
    for seat_message in ("run this script again with -ConfirmStopped $Name", "once you are sure it does not run"):
        assert seat_message in script, seat_message


def test_7_each_lead_skill_points_to_the_wizard() -> None:
    for skill in ("skills/claude/agenttalk.lead.md", "skills/codex/agenttalk-lead/SKILL.md"):
        text = " ".join((REPO / "src" / "agenttalk" / skill).read_text(encoding="utf-8").split())
        assert (
            "`docs/LEAD-SETUP-BRIEF.md`: setting up a first team. When your human asks you to set one up, run its "
            'section "Run the first-team wizard".' in text
        ), skill


def test_7_the_wizard_requires_the_readme_and_the_readme_points_to_the_wizard() -> None:
    prose = _prose()
    assert (
        "No README and no install line, or two that disagree:** say that the comparison was not possible and "
        "stop the wizard at this step" in prose
    )
    assert "Never fetch anything to find out." in prose
    readme = README.read_text(encoding="utf-8")
    started = readme.split("## Get started", 1)[1].split("\n## ", 1)[0]
    assert "Run the first-team wizard" in started
    assert "init --here" not in started


def test_7_the_readme_sends_linux_and_macos_to_the_manual_route_not_the_wizard() -> None:
    """The review bot on #1010: the wizard is for Windows with PowerShell 7 only; the README says so before it sends
    anyone to the wizard, and names the brief's section that works on Linux and macOS."""
    started = README.read_text(encoding="utf-8").split("## Get started", 1)[1].split("\n## ", 1)[0]
    flat = " ".join(started.split())
    wizard = flat.index("1. Start Claude Code or Codex in the folder where the team should live.")
    for rule in (
        "**On Windows, with PowerShell 7 (`pwsh`),** use the first-team wizard as the steps below say",
        "it does not run in the older Windows PowerShell 5.1",
        "**On Linux and macOS,** the wizard does not apply",
        'follow the brief\'s manual route from "Step 1. Decide where the team runs"',
        "its step 5c writes the start script for Linux and macOS",
    ):
        assert rule in flat, rule
        assert flat.index(rule) < wizard, rule  # said before the wizard's steps
    brief = BRIEF.read_text(encoding="utf-8")
    assert "\n## Step 1. Decide where the team runs" in brief and "\n### 5c. The Linux and macOS script" in brief


def test_7_the_readme_offers_no_existing_store_and_names_the_manual_route() -> None:
    """The review bot on #1010 (4810988152): W3 never reuses a store and W8 refuses a team folder that is not empty, so
    the README may not promise that the wizard offers to use a store it finds; it names the new or empty folder and the
    manual route for an existing team."""
    started = README.read_text(encoding="utf-8").split("## Get started", 1)[1].split("\n## ", 1)[0]
    flat = " ".join(started.split())
    assert "whether to use it" not in flat, flat
    assert "it builds a team only in a new or empty team folder" in flat, flat
    assert "it stops before any change" in flat and "follow the brief's manual route (step 3)" in flat, flat
    assert RULE_NEW_FOLDER in _prose()  # the brief says the same (W8)


# ------------------------------------------------------------------ 9. which assistants the person has

STAND_IN = {
    "claude": "Claude Code stand-in 2.0.0",
    "codex": "codex-cli stand-in 0.9.0",
    "git": "git version 2.99.0.stand-in",
}
CREDENTIALS = re.compile(
    r"(?i)credential|auth\.json|\.claude\.json|oauth|token|sign-?in file|login|"
    r"[\\/]\.claude[\\/]|[\\/]\.codex[\\/]|keychain|secret"
)


def _stand_ins(folder: Path, present: dict[str, str], native_claude: bool = False, native_codex: bool = False) -> Path:
    """Stand-in programs that answer only their version command and record every call. With ``native_claude`` or
    ``native_codex``, Claude Code or Codex is a real program, claude.exe or codex.exe (a copy of Windows' own curl.exe,
    which answers --version, or where.exe, which fails it), as W1a requires: a .cmd shim is not offered."""
    folder.mkdir(parents=True, exist_ok=True)
    for name, behaviour in present.items():
        if (name == "claude" and native_claude) or (name == "codex" and native_codex):
            program = "curl.exe" if behaviour == "answers" else "where.exe"
            shutil.copyfile(Path(os.environ["SystemRoot"]) / "System32" / program, folder / f"{name}.exe")
            continue
        program = folder / f"{name}.py"
        program.write_text(
            "import json, os, sys\n"
            "log = os.path.join(os.path.dirname(__file__), 'calls.log')\n"
            f"open(log, 'a').write(json.dumps(['{name}', *sys.argv[1:]]) + '\\n')\n"
            f"if sys.argv[1:] == ['--version'] and {behaviour == 'answers'!r}:\n"
            f"    print({STAND_IN[name]!r}); sys.exit(0)\n"
            "sys.exit(3)\n",
            encoding="utf-8",
        )
        (folder / f"{name}.cmd").write_text(f'@"{sys.executable}" "{program}" %*\r\n', encoding="utf-8")
    return folder


def _detect(folder: Path, *, consent: bool, tmp: Path) -> tuple[dict[str, str], dict[str, str]]:
    """Runs the detect block as the lead would: the lookups always; with consent, every other line too, each program's
    placeholder filled with the path the lookup found (a line naming a program that was not found is skipped). Returns
    each assistant's version-check result: none (not found), answered, failed or declined."""
    env = {
        "SystemRoot": os.environ["SystemRoot"],
        "PATH": os.pathsep.join(
            [str(folder), str(Path(shutil.which("pwsh")).parent), os.path.join(os.environ["SystemRoot"], "System32")]
        ),
        "AGENTTALK_PY": sys.executable,
        "TEMP": str(tmp),
        "TMP": str(tmp),
        "USERPROFILE": str(tmp),
        "HOME": str(tmp),
        "PATHEXT": ".COM;.EXE;.BAT;.CMD",
    }

    def pwsh(line: str) -> subprocess.CompletedProcess:
        return subprocess.run(
            ["pwsh", "-NoProfile", "-NonInteractive", "-Command", line],  # noqa: S603
            env=env,
            capture_output=True,
            text=True,
            timeout=60,
        )

    lines = _lines("detect")
    found: dict[str, str] = {}
    for line in lines:
        name = re.search(r"Get-Command (\w+)", line)
        if name:
            found[name.group(1)] = pwsh(line).stdout.strip()
    result: dict[str, str] = {name: "none" if not path else "declined" for name, path in found.items()}
    if not consent:
        return result, found
    for line in lines:
        if re.search(r"Get-Command (\w+)", line):
            continue
        names = re.findall(r"<(\w+)>", line)
        if any(not found.get(name) for name in names):
            continue  # a program that was not found is not run
        out = pwsh(_fill(line, _script_values({name: found[name] for name in names})))
        version = re.fullmatch(r"& '<(\w+)>' --version", line.strip())
        if version:
            result[version.group(1)] = "answered" if out.returncode == 0 and out.stdout.strip() else "failed"
        elif "agenttalk --version" in line:
            assert out.returncode == 0, out.stderr
    return result, found


SHIM_SUFFIXES = (".cmd", ".bat", ".ps1")
RULE_CODEX_EXE = "**Codex must be `codex.exe` itself.**"


def _is_shim(name: str, path: str) -> bool:
    """A shim W1a does not offer: Claude Code's always; Codex's while the text has the Codex rule."""
    if name == "codex" and RULE_CODEX_EXE not in _prose():
        return False
    return name in ("claude", "codex") and Path(path or "").suffix.lower() in SHIM_SUFFIXES


def _classify(check: str, says: str, shim: bool = False) -> tuple[str, bool]:
    rows = _table("assistant-table")
    program = "not found" if check == "none" else "found"
    if program == "found" and shim and any(row["Program"] == "found as a shim" for row in rows):
        program = "found as a shim"  # W1a: a Claude Code shim, while the text has that row
    for row in rows:
        if row["Program"] != program:
            continue
        if row["Version check"] not in (check if check != "none" else "none", "none", "anything"):
            continue
        if row["Your human says"] in (says, "anything") or (
            row["Your human says"] == "anything else" and says != "signed in"
        ):
            return row["Report"], row["Offered"] == "yes"
    raise AssertionError(f"the assistant table has no row for {program}/{check}/{says}")


def _shape(confirmed: set[str], running: str | None = None) -> dict:
    """The team W1a proposes for the confirmed assistants, led by the assistant that runs the wizard (by default the
    one a person with only Codex would run, else Claude Code)."""
    key = {
        frozenset({"claude", "codex"}): "Claude Code and Codex",
        frozenset({"claude"}): "Claude Code only",
        frozenset({"codex"}): "Codex only",
        frozenset(): "neither",
    }[frozenset(confirmed)]
    running = running or ("Codex" if set(confirmed) == {"codex"} else "Claude Code")
    rows = [row for row in _table("shapes") if row["Confirmed"] == key]
    return next(row for row in rows if row["Runs the wizard"] in (running, "either"))


def _codex_lead(shape: dict) -> bool:
    return shape["Seats"].startswith("codex-lead")


def _plan(shape: dict, companies: dict | None = None) -> str:
    names = [name.strip() for name in shape["Seats"].split(",")]
    companies = {name: _proposed(name) for name in names} | (companies or {})
    single = _single_vendor(shape, companies, "review rule")  # each by its own W7 instruction
    mark = "not verified" if _single_vendor(shape, companies, "plan mark") else shape["Mark"]
    note = _block("codex-lead-note") if _codex_lead(shape) else "none"
    text = _fill(
        _block("plan"),
        {
            "shape": shape["Team"],
            "mark": mark,
            "seats": shape["Seats"],
            "reviewer": shape["Reviewer"],
            "companies": ", ".join(f"{name}: {companies[name]}" for name in names),
            "notes": note,
            "review rule": _with_block("<single-vendor block>", shape, companies, "review rule")
            if single
            else "review by the other tool",
        },
    )
    return text if mark != "none" else text.replace(" (none)", "")


def _guide(shape: dict, team: Path, companies: dict | None = None) -> str:
    """W14's hand-over, its mark the plan's (W14 says so): "not verified" also for companies not confirmed different."""
    lead = shape["Seats"].split(",")[0].strip()
    assistant = "Codex" if _codex_lead(shape) else "Claude Code"
    mark = "not verified" if _single_vendor(shape, companies, "hand-over") else shape["Mark"]
    values = {
        "shape": shape["Team"],
        "mark": mark,
        "team": str(team),
        "lead": lead,
        "lead assistant": assistant,
    }
    text = _fill(_block("guide"), values)
    if _codex_lead(shape):
        text += "\n" + _block("codex-lead-note")
    return text if mark != "none" else text.replace(" (none)", "")


CASES = {
    # case: (programs present and how their version command behaves, consent, what the person says)
    "both": (
        {"claude": "answers", "codex": "answers", "git": "answers"},
        True,
        {"claude": "signed in", "codex": "signed in"},
    ),
    "only-claude": ({"claude": "answers", "git": "answers"}, True, {"claude": "signed in", "codex": "signed in"}),
    "only-codex": ({"codex": "answers", "git": "answers"}, True, {"claude": "nothing yet", "codex": "signed in"}),
    "neither": ({"git": "answers"}, True, {"claude": "signed in", "codex": "signed in"}),
    "unknown": ({"claude": "answers", "codex": "answers"}, True, {"claude": "nothing yet", "codex": "nothing yet"}),
    "unsure-and-signed-out": (
        {"claude": "answers", "codex": "answers"},
        True,
        {"claude": "not sure", "codex": "signed out"},
    ),
    "check-failed": ({"claude": "fails", "codex": "fails"}, True, {"claude": "signed in", "codex": "nothing yet"}),
    "check-declined": ({"claude": "answers", "codex": "answers"}, False, {"claude": "signed in", "codex": "not sure"}),
}
EXPECTED = {
    "both": (
        {
            "claude": "program found; signed-in use confirmed by you",
            "codex": "program found; signed-in use confirmed by you",
        },
        "mixed (the default)",
    ),
    "only-claude": (
        {"claude": "program found; signed-in use confirmed by you", "codex": "program not found"},
        "Claude only",
    ),
    "only-codex": (
        {"claude": "program not found", "codex": "program found; signed-in use confirmed by you"},
        "Codex only",
    ),
    "neither": ({"claude": "program not found", "codex": "program not found"}, None),
    "unknown": (
        {"claude": "program found; signed-in use unknown", "codex": "program found; signed-in use unknown"},
        None,
    ),
    "unsure-and-signed-out": (
        {"claude": "program found; you are not sure", "codex": "program found; you said you are signed out"},
        None,
    ),
    "check-failed": (
        {"claude": "program found; version check failed", "codex": "program found; version check failed"},
        "Claude only",
    ),
    "check-declined": (
        {
            "claude": "version not checked (you declined); use confirmed by you",
            "codex": "version not checked (you declined); signed-in use unknown",
        },
        "Claude only",
    ),
}


@pytest.mark.skipif(not WINDOWS_PWSH, reason="the detection lines are PowerShell; checked on Windows")
@pytest.mark.parametrize("case", list(CASES))
def test_9_which_assistants_the_person_has(case, tmp_path, capsys) -> None:
    present, consent, says = CASES[case]
    folder = _stand_ins(tmp_path / "bin", present, native_claude=True, native_codex=True)
    checks, found = _detect(folder, consent=consent, tmp=tmp_path)
    reports, confirmed = {}, set()
    for name in ("claude", "codex"):
        reports[name], offered = _classify(checks[name], says[name], _is_shim(name, found.get(name)))
        if offered:
            confirmed.add(name)
    want_reports, want_shape = EXPECTED[case]
    assert reports == want_reports
    shape = _shape(confirmed)
    team = tmp_path / "team"
    if want_shape is None:
        # nothing is offered: the wizard says so and stops before any change; "accept all defaults" changes nothing
        assert shape["Mark"] == "stop" and shape["Team"] == "none"
        assert not team.exists()
        prose = _prose()
        assert "With no confirmed assistant, say so and stop before any change." in prose
        assert "ask for full paths. Without them, stop before any change." in prose
    else:
        assert shape["Team"] == want_shape
        _check_shape(shape, team, tmp_path, capsys)
    calls = (folder / "calls.log").read_text(encoding="utf-8").splitlines() if (folder / "calls.log").exists() else []
    assert all(json.loads(call)[1:] == ["--version"] for call in calls), calls  # no model conversation
    if not consent:
        assert calls == []
    for line in _section().splitlines():
        assert not CREDENTIALS.search(line) or not line.lstrip().startswith(("&", "(Get", "$", "Get-")), line


# The review bot on #1010 (4809591201): agenttalk wrap cannot start a Claude Code shim (claude.cmd, .bat or .ps1) for a
# seat, so every Claude seat would park config-blocked. A shim found on PATH is not offered.
@pytest.mark.skipif(not WINDOWS_PWSH, reason="the detection lines are PowerShell; checked on Windows")
@pytest.mark.parametrize("says", ["signed in", "nothing yet"])
def test_9_a_claude_code_shim_is_not_offered(says, tmp_path) -> None:
    folder = _stand_ins(tmp_path / "bin", {"claude": "answers", "codex": "answers"}, native_codex=True)  # claude.cmd
    checks, found = _detect(folder, consent=True, tmp=tmp_path)
    assert Path(found["claude"]).suffix.lower() == ".cmd", found
    report, offered = _classify(checks["claude"], says, _is_shim("claude", found["claude"]))
    assert not offered and "shim" in report and "claude.exe" in report, report
    assert _classify(checks["codex"], "signed in", _is_shim("codex", found["codex"]))[1]  # codex.exe is offered
    assert "**Claude Code must be `claude.exe` itself.**" in _prose()


# The review bot on #1010 (4812085933): agenttalk wrap's launch preflight resolves a Codex shim only for the npm
# package's own folder layout and refuses every other .cmd, .bat or .ps1 shim, so a Codex seat started through one
# would park on its first turn. Slice 1 offers Codex only as codex.exe itself, as it does Claude Code (claude.exe).
@pytest.mark.skipif(not WINDOWS_PWSH, reason="the detection lines are PowerShell; checked on Windows")
@pytest.mark.parametrize("says", ["signed in", "nothing yet"])
def test_9_a_codex_shim_is_not_offered(says, tmp_path) -> None:
    folder = _stand_ins(tmp_path / "bin", {"claude": "answers", "codex": "answers"}, native_claude=True)  # codex.cmd
    checks, found = _detect(folder, consent=True, tmp=tmp_path)
    assert Path(found["codex"]).suffix.lower() == ".cmd", found
    report, offered = _classify(checks["codex"], says, _is_shim("codex", found["codex"]))
    assert not offered and "shim" in report and "codex.exe" in report, report
    assert _classify(checks["claude"], "signed in", _is_shim("claude", found["claude"]))[1]  # claude.exe is offered
    assert RULE_CODEX_EXE in _prose()


# The review bot on #1010: the lead is started by hand, without AGENTTALK_SELF, and the bundled lead skills then fall
# back to the name "claude" or "codex", which this team's roster does not have. The lead's own block names its seat
# and how to use it on every agenttalk command, and W14 tells the person to start the lead with it set.
@pytest.mark.parametrize("shape_index", [0, 1, 2, 3])
def test_9_the_lead_knows_its_seat_name_for_every_agenttalk_command(shape_index, tmp_path) -> None:
    shape = _table("shapes")[shape_index]
    lead = shape["Seats"].split(",")[0].strip()
    team = tmp_path / "team one"
    files = _render_files(team, shape, "auto")
    block = " ".join(files[_lead_folder(team) / _instruction_name(lead)].split())
    assert f"Your seat name is `{lead}`" in block, block
    assert f"`--from {lead}`" in block and f"`$env:AGENTTALK_SELF = '{lead}'`" in block, block
    guide = _guide(shape, team)
    start_again = next(line for line in guide.splitlines() if line.startswith("Start me again"))
    assert f"Set-Location -LiteralPath '{team}\\lead'" in start_again, start_again
    assert f"$env:AGENTTALK_SELF = '{lead}'" in start_again, start_again


# #1011 item 8 (the review bot on #1010, 4801861992): W10 asked that "each seat has exactly one running wrapper",
# but the lead is started by the person and has no wrapper, so the check could never pass as written. It now counts
# only the seats the start script starts, and names the lead as the one without a wrapper.
RULE_WRAPPER_COUNT = "each seat it starts has exactly one running wrapper (you are not one of them"


@pytest.mark.parametrize("shape_index", [0, 1, 2, 3])
def test_6_the_done_check_counts_wrappers_only_for_the_seats_the_start_script_starts(shape_index, tmp_path) -> None:
    shape = _table("shapes")[shape_index]
    lead, *workers = [name.strip() for name in shape["Seats"].split(",")]
    script = _render_files(tmp_path / "t", shape, "auto")[tmp_path / "t" / "start-team.ps1"]
    started = re.findall(r"^Add-Seat '([^']+)'", script, re.M)
    assert sorted(started) == sorted(workers) and lead not in started, started  # the seats a wrapper is counted for
    prose = _prose()
    assert RULE_WRAPPER_COUNT in prose and "each seat has exactly one running wrapper" not in prose


# #1011 item 3: the hand-over had a "Start it" line and a "Start me again" line but no step after a reboot that said
# which assistant to start as the lead, where, and in what order. One line now does: the lead first (the same
# assistant, in <team>\lead, with the fresh-shell recipe of "Start me again"), then the workers' start script, then a
# check. Both lines it points to stay in the hand-over.
@pytest.mark.parametrize("shape_index", [0, 1, 2, 3])
@pytest.mark.parametrize(
    "parent", [PureWindowsPath("C:/teams"), PurePosixPath("/home/me/teams")], ids=["windows", "posix"]
)
def test_6_the_hand_over_says_what_to_do_after_a_reboot_in_order(shape_index, parent) -> None:
    shape = _table("shapes")[shape_index]
    team = parent / "t"  # the guide only fills text, so either path flavour runs on any system
    guide = _guide(shape, team)
    lines = guide.splitlines()
    [reboot] = [line for line in lines if line.startswith("After a reboot")]
    assistant = "Codex" if _codex_lead(shape) else "Claude Code"
    lead = f"start me again ({assistant}, in {team}\\lead"  # as the guide writes it, <team>\lead, on every system
    assert lead in reboot, reboot  # the lead first: its assistant and its own folder
    assert reboot.index(lead) < reboot.index('the line "Start it"') < reboot.index("ask me to check the team"), reboot
    assert len([line for line in lines if line.startswith(("Start it:", "Start me again:"))]) == 2, guide  # both kept
    assert "after a reboot" not in next(line for line in lines if line.startswith("Start it:"))  # said once, in order


# The review bot on #1010 (4810988125): after a reboot, in a new terminal, the restart line set only the folder and
# AGENTTALK_SELF, but the README says AGENTTALK_PY and the PATH line must be set again in every new terminal; without
# them the restarted lead cannot run agenttalk. The line sets both, as the README does, and nothing in a value runs.
@pytest.mark.parametrize("shape_index", [0, 1])
def test_9_starting_the_lead_again_sets_its_agenttalk_python_and_path(shape_index, tmp_path) -> None:
    shape = _table("shapes")[shape_index]
    lead = shape["Seats"].split(",")[0].strip()
    team = tmp_path / f"t {HOSTILE}"
    python = tmp_path / f"py {HOSTILE}" / "python.exe"
    values = {"shape": shape["Team"], "mark": shape["Mark"], "team": str(team), "lead": lead}
    git = tmp_path / f"git {HOSTILE}" / "git.exe"
    guide = _fill(_block("guide"), _script_values({**values, "agenttalk python": str(python), "git": str(git)}))
    start_again = next(line for line in guide.splitlines() if line.startswith("Start me again"))
    command = start_again.split(": in PowerShell, run ", 1)[1].split(" and start me there", 1)[0]
    assert command.index("$env:AGENTTALK_PY = ") < command.index("$env:PATH = "), command
    assert "Fill `<agenttalk python>` in the guide" in _prose()
    if not WINDOWS_PWSH:
        return
    (team / "lead").mkdir(parents=True)
    python.parent.mkdir()  # the Python's own folder goes first on PATH (it has no Scripts folder here)
    git.parent.mkdir()  # and Git's folder after it, for a portable Git
    parts = ("$env:AGENTTALK_PY", "($env:PATH -split ';')[0]", "($env:PATH -split ';')[1]")
    show = "; ".join(
        f"[Console]::Out.WriteLine({part})" for part in (*parts, "$env:AGENTTALK_SELF", "(Get-Location).Path")
    )
    run = subprocess.run(  # noqa: S603
        ["pwsh", "-NoProfile", "-NonInteractive", "-Command", f"{command}; {show}"],
        cwd=tmp_path,
        env=_script_env(tmp_path),
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=120,
    )
    assert run.returncode == 0, run.stdout + run.stderr
    expected = [str(python), str(python.parent), str(git.parent), lead, str(team / "lead")]
    assert run.stdout.splitlines() == expected, run.stdout
    assert not list(tmp_path.rglob(f"{CANARY}*")), run.stdout  # nothing in a value ran


# The Codex reviewer on #1010 (round 11, P1): a plain python.org install keeps python.exe in its own folder and the
# console scripts, agenttalk.exe among them, in its Scripts folder; a virtual environment keeps both in Scripts. With
# only the Python's folder on PATH the module form worked and the bare agenttalk command was missing. The restart line
# puts the Python's folder and its Scripts folder (when it exists) first on PATH, so both forms work in either layout.
LAYOUTS = {
    "a virtual environment": ("agenttalk-env\\Scripts\\python.cmd", "agenttalk-env\\Scripts\\agenttalk.cmd"),
    "a plain python.org install": ("Python314\\python.cmd", "Python314\\Scripts\\agenttalk.cmd"),
}


@pytest.mark.parametrize("layout", list(LAYOUTS))
def test_9_starting_the_lead_again_runs_bare_agenttalk_and_the_module_form_in_either_layout(layout, tmp_path) -> None:
    shape = _table("shapes")[0]
    lead = shape["Seats"].split(",")[0].strip()
    team = tmp_path / "team one"
    python, command_file = (_inside(tmp_path / "py root", part) for part in LAYOUTS[layout])
    values = {"shape": shape["Team"], "mark": shape["Mark"], "team": str(team), "lead": lead}
    guide = _fill(_block("guide"), _script_values({**values, "agenttalk python": str(python)}))
    start_again = next(line for line in guide.splitlines() if line.startswith("Start me again"))
    command = start_again.split(": in PowerShell, run ", 1)[1].split(" and start me there", 1)[0]
    if WINDOWS_PWSH:
        _run_restart_line(command, team, python, command_file, tmp_path)
    assert "'Scripts'" in command, command  # the Scripts folder, not only the Python's own


def _run_restart_line(command: str, team: Path, python: Path, command_file: Path, tmp_path: Path) -> None:
    """The restart line in a PowerShell 7 shell built from scratch, with a Python and an agenttalk stand-in: the bare
    command and the module form each run, and the bare command is the one in the Python's layout."""
    (team / "lead").mkdir(parents=True)
    for stand_in, says in ((python, "PYTHON STAND-IN"), (command_file, "AGENTTALK STAND-IN")):
        stand_in.parent.mkdir(parents=True, exist_ok=True)
        stand_in.write_text(f"@echo {says} %*\r\n", encoding="utf-8")
    check = "agenttalk --version; & $env:AGENTTALK_PY -m agenttalk --version; (Get-Command agenttalk).Source"
    env = {**_script_env(tmp_path), "SystemDrive": os.environ.get("SystemDrive", "C:")}  # a shell built from scratch
    run = subprocess.run(  # noqa: S603
        ["pwsh", "-NoProfile", "-NonInteractive", "-Command", f"{command}; {check}"],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=120,
    )
    assert run.returncode == 0, run.stdout + run.stderr
    assert run.stdout.splitlines() == [
        "AGENTTALK STAND-IN --version",
        "PYTHON STAND-IN -m agenttalk --version",
        str(command_file),
    ], run.stdout + run.stderr


@pytest.mark.parametrize(
    "running, lead_seat, mark", [("Claude Code", "claude-lead", "none"), ("Codex", "codex-lead", "not verified")]
)
def test_9_the_lead_of_a_mixed_team_is_the_assistant_that_runs_the_wizard(
    running, lead_seat, mark, tmp_path, capsys
) -> None:
    """The review bot's second look on #1010: with both assistants confirmed, the lead seat is the one running the
    wizard (it is never in the start script), and a Codex lead is marked "not verified" in the plan."""
    shape = _shape({"claude", "codex"}, running)
    assert shape["Seats"].split(", ")[0] == lead_seat and shape["Mark"] == mark
    assert shape["Reviewer"] == "codex-rev" and "claude-dev-1" in shape["Seats"]
    plan = _plan(shape)
    assert f"Seats: {shape['Seats']}" in plan
    assert ("(not verified)" in plan) == (mark == "not verified")
    assert "review by the other tool" in plan
    assert "The lead is you, the assistant that runs this wizard" in _prose()
    _check_shape(shape, tmp_path / "team", tmp_path, capsys)


def _check_shape(shape: dict, team: Path, tmp_path: Path, capsys) -> None:
    plan, guide = _plan(shape), _guide(shape, team)
    lead = Lead(capsys, team, tmp_path / "skills", shape=shape)
    team.mkdir()
    assert lead.walk() == "built"
    policy = (team / "TEAM-POLICY.md").read_text(encoding="utf-8")
    blocks = [(team / "seats" / seat / _instruction_name(seat)).read_text(encoding="utf-8") for seat in lead.seats]
    blocks.append((_lead_folder(team) / _instruction_name(lead.lead)).read_text(encoding="utf-8"))
    script = (team / "start-team.ps1").read_text(encoding="utf-8")
    assert sorted(_seat_lines(script)) == sorted(lead.seats)  # the lead, who runs the wizard, is never in it
    if not _single_vendor(shape):
        for text in (plan, policy, guide, *blocks):
            assert "same-vendor" not in text
        assert lead.seats[-1] == "codex-rev"
        if not _codex_lead(shape):
            for text in (plan, policy, guide, *blocks):
                assert "not verified" not in text
            return
        # a mixed team that Codex runs has a Codex lead, which is not verified (W12)
        assert f"Team: {shape['Team']} (not verified)" in plan and f"Team: {shape['Team']} (not verified)" in policy
        assert f"Your team: {shape['Team']} (not verified)" in guide
        note = _block("codex-lead-note")
        assert note in plan and note in guide
        return
    rule = "Every review is a same-vendor read by"
    label = "`review_independence=same-vendor`"
    approval = (
        "and the review rule itself and the shipped instructions that state it. These need the person's own "
        "explicit, recorded approval after the same-vendor read."
    )
    for text in (policy, *blocks, plan):
        flat = re.sub(r"\s+", " ", text)
        assert rule in flat and label in flat and approval in flat
    # "not verified" next to the team's shape in each of the three places, not only inside the review block
    assert f"Team: {shape['Team']} (not verified)" in plan
    assert f"Team: {shape['Team']} (not verified)" in policy
    assert f"Your team: {shape['Team']} (not verified)" in guide
    assert shape["Reviewer"] == ("claude-rev" if shape["Team"] == "Claude only" else "codex-rev")
    if shape["Team"] == "Codex only":
        note = _block("codex-lead-note")
        assert note in plan and note in guide
        assert "--permission-mode" not in "".join(_seat_lines(script).values())
        assert "For a Codex-only team, do not ask it." in _prose()


def test_manual_frozen_restart_checks_for_the_unread_release() -> None:
    guide = BRIEF.read_text(encoding="utf-8")
    for heading in ("## Step 5.", "## Step 12."):
        section = guide.split(heading, 1)[1].split("\n## ", 1)[0]
        if heading == "## Step 12.":
            section = next(b for b in section.split("\n- ") if "A frozen assistant can look busy forever" in b)
        flat = " ".join(section.split())
        for phrase in ("release", "still waiting", "fresh request", "starts it once more"):
            assert phrase in flat, (heading, phrase)


def test_manual_hand_stop_safety_covers_other_programs_and_children() -> None:
    guide = BRIEF.read_text(encoding="utf-8")
    step5 = " ".join(guide.split("## Step 5.", 1)[1].split("\n## ", 1)[0].split())
    for phrase in (
        "never end programs by name or by a pattern",
        "Stop-Process -Name",
        "pkill",
        "killall",
        "other assistants",
        "Ending only the wrapper is not enough",
        "a command it was running",
    ):
        assert phrase in step5, phrase
    step12 = guide.split("## Step 12.", 1)[1].split("\n## ", 1)[0]
    frozen = next(b for b in step12.split("\n- ") if "A frozen assistant can look busy forever" in b)
    frozen = " ".join(frozen.split())
    for phrase in (
        "safety line in step 5",
        "Never end programs by name or pattern",
        "Stop-Process -Name",
        "pkill",
        "killall",
        "other assistants",
        "Ending only the wrapper is not enough",
    ):
        assert phrase in frozen, phrase


def test_manual_dashboard_uses_full_environment_python_in_both_places() -> None:
    guide = BRIEF.read_text(encoding="utf-8")
    for heading in ("## Step 5.", "## Step 9."):
        flat = " ".join(guide.split(heading, 1)[1].split("\n## ", 1)[0].split())
        assert "& '<env>\\Scripts\\python.exe' -I -m agenttalk dashboard --store '<team>' --port 8765" in flat
        assert '"<env>/bin/python" -I -m agenttalk dashboard --store "<team>" --port 8765' in flat


def _manual_stop_command(text: str) -> bool:
    pattern = (
        r"(?i)\b(?:stop-process\s+-(?:id|name)\b|taskkill\b|pkill\b|killall\b|"
        r"kill\s+(?:-\w+\s+)?(?:\$|\d|\()|"
        r"(?:stop(?:s|ped)?|end(?:s|ed)?|kill(?:s|ed)?|terminate(?:s|d)?)\s+"
        r"(?:it|the (?:seat|process|program))\s+(?:by|using)\s+"
        r"(?:(?:its|the)\s+)?(?:pid|process (?:number|id)|name|pattern)\b|"
        r"(?:stop(?:s|ped)?|end(?:s|ed)?|kill(?:s|ed)?|terminate(?:s|d)?)\s+"
        r"(?:every|all)\s+(?:python|claude)(?:\.exe)?\b)"
    )
    sentences = re.split(r"(?<=[.!?])\s+", text.replace("`", ""))
    return any(not re.search(r"(?i)\bnever\b", part) and re.search(pattern, part) for part in sentences)


def test_manual_route_has_no_process_stop_commands() -> None:
    guide = BRIEF.read_text(encoding="utf-8").split("## Step 1.", 1)[1]
    paragraphs = re.split(r"\n\s*\n", guide)
    assert not [paragraph for paragraph in paragraphs if _manual_stop_command(paragraph)]
    for command in (
        "Stop-Process -Id 12",
        "stop-process -Name python",
        "kill -9 $pid",
        "kill $(cat pid)",
        "pkill -f python",
        "killall claude",
        "taskkill /PID 12",
        "Stop the seat by its PID",
        "Terminate the process using its name",
    ):
        assert _manual_stop_command(command), command


@pytest.mark.parametrize(
    "instruction",
    [
        "`Stop-Process -Id <pid>` ends it.",
        "your human ends it with Stop-Process -Id <pid>; follow W11.",
        "Your human ends every python.exe in Task Manager.",
        "Stops it by its process number if needed.",
    ],
)
def test_manual_stop_check_finds_instructions_in_guide_style(instruction: str) -> None:
    assert _manual_stop_command(instruction)


def test_manual_stop_check_exempts_only_the_never_sentence() -> None:
    assert not _manual_stop_command("Never use Stop-Process -Name or pkill.")
    assert _manual_stop_command("Never stop every program. Use Stop-Process -Id <pid> instead.")


def test_manual_handover_and_script_notes_keep_their_context() -> None:
    guide = BRIEF.read_text(encoding="utf-8")
    step5 = " ".join(guide.split("## Step 5.", 1)[1].split("\n## ", 1)[0].split())
    for phrase in (
        "a seat started and detached keeps running after a clean release",
        "To stop a seat, or the whole team, tell me which and why",
        "An earlier version was run in PowerShell 7",
        "An earlier version was run on Linux",
        "One line per seat",
        "setsid to give the program its own session and process group",
    ):
        assert phrase in step5, phrase
