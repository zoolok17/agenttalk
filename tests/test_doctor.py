"""Tests for `agenttalk doctor` health checks."""

from __future__ import annotations

import contextlib
import inspect
import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest

from agenttalk import cli, doctor, install_skills as iskl, janitor, ovh_gateway_service, signing
from agenttalk import supervisor as sup
from agenttalk.store import Store
from agenttalk.wrapper.obligations import POLICY_ENV


def _all_planner_states() -> list[str]:
    """Every literal state string `supervisor._plan_one` can emit, extracted
    directly from the LIVE source (never hand-copied into this test).

    round-2 review: the #105 verdict mapping hand-enumerated 3 of the 20+
    states the planner actually emits, so 6 more "gone" states (plus every
    unrelated action/hold state) fell through and rendered healthy - a
    hand-copied list in THIS test would carry the identical staleness risk.
    Scanning the source instead means a state the planner grows tomorrow is
    automatically exercised here, with no list to remember to update.

    round-3 review minor: a bare ``len(states) >= 20`` floor could silently
    tolerate coverage SHRINKING by several states (a broken regex still
    clears 20). Assert the healthy allowlist is a SUBSET of what was
    extracted instead - a rename/typo that drops an allowlisted state out of
    the extraction fails this positively, not just quietly under-counts.
    """
    src = inspect.getsource(sup._plan_one)
    states = set(re.findall(r'state\s*=\s*"([A-Z][A-Z0-9_]+)"', src))
    states.update(re.findall(r'_healthy\(\s*"([A-Z][A-Z0-9_]+)"', src))
    assert sup.CLI_CHILD_HEALTHY_STATES <= states, (
        f"extraction missed a known-healthy state: "
        f"{sup.CLI_CHILD_HEALTHY_STATES - states} not found in {sorted(states)}")
    return sorted(states)


def test_doctor_on_uninitialized_project_reports_error(tmp_path: Path) -> None:
    """If `.agenttalk/` is missing, the first check should fail with
    an `error` and the overall status should be `error`."""
    report = doctor.run(tmp_path)
    assert report.overall == "error"
    init_check = report.checks[0]
    assert init_check.name == "store.initialized"
    assert init_check.status == "error"
    assert "agenttalk init" in init_check.fix


@pytest.mark.parametrize("json_output", [False, True])
def test_doctor_leaves_empty_folders_unset_up(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys,
    json_output: bool,
) -> None:
    parent = tmp_path / "parent"
    child = parent / "child"
    child.mkdir(parents=True)
    monkeypatch.delenv("AGENTTALK_ROOT", raising=False)
    for folder in (parent, child):
        monkeypatch.chdir(folder)
        assert cli.main(["doctor", *(["--json"] if json_output else [])]) == 2
        output = capsys.readouterr().out
        if json_output:
            report = json.loads(output)
            assert report["project_root"] == str(folder.resolve())
            assert report["overall"] == "error"
            checks = {c["name"]: c for c in report["checks"]}
            assert checks["store.initialized"]["status"] == "error"
            assert checks["multi_store"]["data"]["stores"] == []
        else:
            assert f"root: {folder.resolve()}" in output
            assert f".agenttalk/config.json not found at {folder.resolve()}" in output
        assert not (folder / ".agenttalk").exists()
        assert sorted(parent.rglob("*")) == [child]


@pytest.mark.parametrize("initialized", [False, True])
def test_doctor_powershell_check_keeps_result_and_locks_only_set_up_project(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    initialized: bool,
) -> None:
    store = Store(tmp_path)
    if initialized:
        store.init(["alpha"])
    lock_entries = []
    real_lock = store._powershell_selection_lock

    @contextlib.contextmanager
    def tracked_lock():
        with real_lock():
            lock_entries.append(True)
            yield

    monkeypatch.setattr(store, "_powershell_selection_lock", tracked_lock)
    monkeypatch.setattr(doctor.sys, "platform", "win32")
    # This test is about locking, not about where PowerShell is installed: no host found.
    monkeypatch.setattr(doctor.psh, "program_files_candidates", lambda *a, **k: ())
    monkeypatch.setattr(doctor.psh, "path_candidate_sources", lambda *a, **k: ())
    # a supervisor was set up (so the missing host is an error, as it always was)
    store.dir.mkdir(parents=True, exist_ok=True)
    (store.dir / "supervisor.json").write_text("{}", encoding="utf-8")
    check = doctor._check_powershell_host(store)
    assert check == doctor.Check(
        name="powershell_host",
        status="error",
        details=(
            "A Codex agent that hangs is not stopped automatically because no PowerShell host is selected; "
            f"{doctor.psh.INSTALL_REMEDIATION}. Task status UNKNOWN"
        ),
        fix=doctor.psh.INSTALL_REMEDIATION,
        data={"status": "error", "task_status": "unknown"},
    )
    assert len(lock_entries) == int(initialized)


def _a_supervisor_was_set_up(store: Store) -> Store:
    """A supervisor setup file is there. A missing host is only an error when something needs one: with no setup file
    and no continuous Codex wrapper marker the check says N/A (see the item 3b tests at the end of this file)."""
    store.dir.mkdir(parents=True, exist_ok=True)
    (store.dir / "supervisor.json").write_text("{}", encoding="utf-8")
    return store


def _windows_without_selection(monkeypatch: pytest.MonkeyPatch, program_files, on_path=()):
    """Windows branch forced (the check returns early on other platforms); the two candidate
    searches `supervise --select-pwsh` uses are replaced by what the test wants them to find.
    ``on_path=None`` keeps the REAL PATH search (the test sets PATH itself); a path in ``on_path`` is found on the
    PATH, a ``(path, variable name)`` pair under that Program Files variable."""
    monkeypatch.setattr(doctor.sys, "platform", "win32")
    monkeypatch.setattr(doctor.psh, "program_files_candidates", lambda *a, **k: tuple(program_files))
    if on_path is not None:
        found = tuple(item if isinstance(item, tuple) else (item, "PATH") for item in on_path)
        monkeypatch.setattr(doctor.psh, "path_candidate_sources", lambda *a, **k: found)


@pytest.mark.parametrize("content", [b"", b"not a real program"], ids=["zero-byte", "not-a-program"])
def test_doctor_powershell_check_says_found_not_verified_when_pwsh_is_present_but_not_selected(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, content: bytes
) -> None:
    pwsh = tmp_path / "pf" / "PowerShell" / "7" / "pwsh.exe"
    pwsh.parent.mkdir(parents=True)
    pwsh.write_bytes(content)  # only its existence is tested; nothing is run, so it cannot be vouched for
    _windows_without_selection(monkeypatch, [str(pwsh)])
    check = doctor._check_powershell_host(_a_supervisor_was_set_up(Store(tmp_path / "project")))
    assert (check.name, check.status, check.data) == (
        "powershell_host", "error", {"status": "error", "task_status": "unknown"},
    )
    assert f"found at {pwsh}" in check.fix
    assert "`agenttalk supervise --select-pwsh` to check and select it" in check.fix
    # finding a file is not proof of a working install, and doctor never runs it to find out
    assert "installed" not in check.fix
    assert "install PowerShell" not in check.fix and "aka.ms" not in check.fix
    # the message no longer tells the reader to install what is there
    assert "no PowerShell host is selected" in check.details
    assert "aka.ms" not in check.details
    assert check.details.endswith(". Task status UNKNOWN")


_SPELLINGS = {"plain": "{}", "quoted": '"{}"', "quoted-and-padded": ' "{}" '}  # how an environment value may be written


def _pwsh_only_on_a_temp_path(monkeypatch: pytest.MonkeyPatch, folder: Path, spelling: str = "plain") -> Path:
    """A real pwsh.exe file in ``folder``, which is the whole PATH (written as ``spelling``), and no Program Files
    variable."""
    folder.mkdir(parents=True)
    pwsh = folder / "pwsh.exe"
    pwsh.write_bytes(b"")
    monkeypatch.setenv("PATH", _SPELLINGS[spelling].format(folder))
    for name in ("ProgramW6432", "ProgramFiles", "ProgramFiles(Arm)", "ProgramFiles(x86)"):
        monkeypatch.delenv(name, raising=False)
    return pwsh


@pytest.mark.parametrize("folder_name", ["tools", "tools dir"], ids=["no-space", "with-space"])
def test_doctor_powershell_check_names_the_found_path_for_a_path_only_install(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, folder_name: str
) -> None:
    # The REAL search runs on a real temp PATH. A real absolute path is never a plain token, so what it prints is
    # not a ready command: doctor shows the path for reading and the command with a placeholder, and never asks
    # the reader to paste the raw path.
    pwsh = _pwsh_only_on_a_temp_path(monkeypatch, tmp_path / folder_name)
    _windows_without_selection(monkeypatch, [], on_path=None)
    check = doctor._check_powershell_host(_a_supervisor_was_set_up(Store(tmp_path / "project")))
    assert check.status == "error"
    assert f"found at {pwsh};" in check.fix
    assert "`agenttalk supervise --select-pwsh --pwsh <path>`" in check.fix
    assert "not ready to paste" in check.fix
    assert "Type the path yourself" in check.fix
    assert "<p>" not in check.fix
    assert "installed" not in check.fix
    assert "aka.ms" not in check.fix
    # an ordinary path is shown as it is, so there is nothing to explain
    assert "unusual character" not in check.fix


# Paths with shell metacharacters. A command line that holds one of them unquoted runs another command in cmd.exe
# (& | ^), or is expanded (% $ ` and $(...) in PowerShell), and no quoting is right in every shell. So doctor must
# never put the raw path in a command: it appears exactly once, in the "found at" echo, and never after --pwsh.
_ODD_PATHS = {
    "ampersands": "C:\\tools\\host&ver&tail\\pwsh.exe",
    "pipe": "C:\\tools\\a|b\\pwsh.exe",
    "caret": "C:\\tools\\a^b\\pwsh.exe",
    "percent": "C:\\tools\\%PATH%\\pwsh.exe",
    "semicolon": "C:\\tools\\a;b\\pwsh.exe",
    "parentheses": "C:\\tools\\a(b)c\\pwsh.exe",
    "dollar-subexpression": "C:\\tools\\$(calc)\\pwsh.exe",
    "backtick": "C:\\tools\\a`b\\pwsh.exe",
    "space-and-ampersand": "C:\\tools dir\\a & b\\pwsh.exe",
}


@pytest.mark.parametrize("path", list(_ODD_PATHS.values()), ids=list(_ODD_PATHS))
def test_doctor_powershell_check_never_puts_a_found_path_in_a_command(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, path: str
) -> None:
    _windows_without_selection(monkeypatch, [], on_path=[path])
    check = doctor._check_powershell_host(Store(tmp_path / "project"))
    assert f"found at {path};" in check.fix
    assert check.fix.count(path) == 1  # only the echo: it is in no command and nowhere else
    assert "--pwsh <path>`" in check.fix and "--pwsh " + path not in check.fix
    assert '--pwsh "' not in check.fix and "--pwsh '" not in check.fix
    assert "not ready to paste" in check.fix and "Type the path yourself" in check.fix


def test_doctor_powershell_check_never_puts_a_real_path_with_ampersands_in_a_command(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # the codex-rev case: a real folder and the real search
    pwsh = _pwsh_only_on_a_temp_path(monkeypatch, tmp_path / "host&ver&tail")
    _windows_without_selection(monkeypatch, [], on_path=None)
    check = doctor._check_powershell_host(Store(tmp_path / "project"))
    assert f"found at {pwsh};" in check.fix
    assert check.fix.count(str(pwsh)) == 1 and "--pwsh " + str(pwsh) not in check.fix


def test_doctor_powershell_check_says_when_the_shown_path_is_not_the_exact_file_name(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # U+202E (right-to-left override) is shown as a code, not as the character: the display is safe on one line,
    # but it is not the real name, and the text says so and says where the real path is listed. The REAL search
    # runs on a real folder whose name holds the character.
    pwsh = _pwsh_only_on_a_temp_path(monkeypatch, tmp_path / "a\u202eb")
    _windows_without_selection(monkeypatch, [], on_path=None)
    check = doctor._check_powershell_host(Store(tmp_path / "project"))
    assert "\u202e" not in check.fix
    assert f"found at {str(pwsh).replace(chr(0x202E), chr(92) + 'u202e')};" in check.fix
    assert "writes an unusual character as a \\uXXXX code, so it is not the exact file name" in check.fix
    assert f"the real path is printed in full, one per line, by `{doctor.PATH_LOOKUP}`" in check.fix
    assert "environment variable" not in check.fix
    assert "Get-ChildItem" not in check.fix


def _pwsh_only_under_a_program_files_variable(
    monkeypatch: pytest.MonkeyPatch, root: Path, variable: str, spelling: str = "plain"
) -> Path:
    """A real PowerShell\\7\\pwsh.exe under ``root``, named only by the environment variable ``variable`` (its value
    written as ``spelling``). The PATH is a folder with no pwsh.exe in it, so the file is NOT on the PATH and the PATH
    lookup does not list it."""
    pwsh = root / "PowerShell" / "7" / "pwsh.exe"
    pwsh.parent.mkdir(parents=True)
    pwsh.write_bytes(b"")
    empty = root.parent / "empty-path-folder"
    empty.mkdir()
    monkeypatch.setenv("PATH", str(empty))
    for name in ("ProgramW6432", "ProgramFiles", "ProgramFiles(Arm)", "ProgramFiles(x86)"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv(variable, _SPELLINGS[spelling].format(root))
    return pwsh


@pytest.mark.parametrize("variable", ["ProgramW6432", "ProgramFiles", "ProgramFiles(x86)"])
def test_doctor_powershell_check_says_where_an_escaped_program_files_hit_came_from(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, variable: str
) -> None:
    # A file under a Program Files variable is not on the PATH, so "Get-Command pwsh -All" would not list it. For this
    # source the text names the variable and the fixed place inside its folder, without the raw character.
    pwsh = _pwsh_only_under_a_program_files_variable(monkeypatch, tmp_path / "pf\u202e", variable)
    _windows_without_selection(monkeypatch, [], on_path=None)
    check = doctor._check_powershell_host(Store(tmp_path / "project"))
    assert "\u202e" not in check.fix
    assert f"found at {str(pwsh).replace(chr(0x202E), chr(92) + 'u202e')};" in check.fix
    assert f"it was found under the folder named by the environment variable {variable}, as " in check.fix
    lookup = doctor.env_root_lookup(variable)
    assert f"as PowerShell\\7\\pwsh.exe inside that folder; this prints the full path: `{lookup}`" in check.fix
    assert "Get-Command" not in check.fix  # the PATH advice would be untrue for this file
    assert "Get-ChildItem" not in check.fix  # and an environment listing shows every variable, credentials included


def test_doctor_powershell_check_has_no_lookup_sentence_for_an_ordinary_program_files_hit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _pwsh_only_under_a_program_files_variable(monkeypatch, tmp_path / "pf", "ProgramFiles")
    _windows_without_selection(monkeypatch, [], on_path=None)
    check = doctor._check_powershell_host(Store(tmp_path / "project"))
    assert "unusual character" not in check.fix and "environment variable" not in check.fix
    assert "it is checked and selected by" in check.fix


_REAL_PWSH = next(
    (c for c in (shutil.which("pwsh"), "C:\\Program Files\\PowerShell\\7\\pwsh.exe") if c and os.path.isfile(c)), None
)
_needs_real_pwsh = pytest.mark.skipif(os.name != "nt" or _REAL_PWSH is None, reason="runs the printed lookup in pwsh")
_SYNTHETIC_SECRET = "synthetic-not-real-123"


def _the_printed_lookup(fix: str, marker: tuple[str, ...]) -> str:
    """The one backticked PowerShell expression in the hint that starts with one of ``marker``."""
    found = [text for text in re.findall(r"`([^`]+)`", fix) if text.startswith(marker)]
    assert len(found) == 1, (marker, found)
    return found[0]


_LANGUAGE_MODES = ["FullLanguage", "ConstrainedLanguage"]  # the printed lookups must behave the same in both
_HOST_MODE: list[str] = []  # the language mode a fresh pwsh starts in on this machine, read once


def _host_language_mode(env: dict[str, str]) -> str:
    """The mode a new pwsh starts in here. A machine (or a sandbox) can enforce Constrained Language mode; there a
    session cannot set its own mode at all, not even to the mode it already has, so the helper must not try."""
    if not _HOST_MODE:
        done = subprocess.run(
            [_REAL_PWSH, "-NoProfile", "-NonInteractive", "-Command", "$ExecutionContext.SessionState.LanguageMode"],
            env=env,
            capture_output=True,
            timeout=120,
        )
        assert done.returncode == 0, done.stderr.decode("utf-8", "replace")
        _HOST_MODE.append(done.stdout.decode("ascii").strip())
    return _HOST_MODE[0]


def _render_in_a_minimal_environment(expression: str, extra: dict[str, str], mode: str = "FullLanguage") -> list[str]:
    """Run ``expression`` in a real pwsh in the given language mode and return the lines it prints, as text.

    The environment is built from scratch (never the seat's own, which holds credentials): SystemRoot, PATHEXT, what the
    test needs, and a synthetic secret in an unrelated variable, so a lookup that prints more than it should shows it.
    Nothing here is refused by Constrained Language mode: from Full Language mode the mode is switched with one
    assignment on the session state; a host that already enforces Constrained Language mode is used as it is (it
    refuses any such assignment), and there the Full Language case is skipped. The output is read back as hex code
    units of each printed line, so no console encoding has to be set (an assignment to [Console]::OutputEncoding is
    refused there). stderr must be empty: a method call refused in Constrained Language mode prints its error and
    leaves the output empty."""
    env = {
        "SystemRoot": os.environ["SystemRoot"],
        "PATHEXT": ".COM;.EXE",
        "ATK_TEST_UNRELATED_SECRET": _SYNTHETIC_SECRET,
        **extra,
    }
    hex_of_each_line = "ForEach-Object { ($_.ToCharArray() | ForEach-Object { '{0:X4}' -f [int]$_ }) -join ' ' }"
    host = _host_language_mode(env)
    if host == "ConstrainedLanguage" and mode == "FullLanguage":
        pytest.skip("this machine enforces Constrained Language mode, so Full Language mode cannot be tested here")
    # switch only when the host starts in Full Language mode; an enforced Constrained Language host is already there
    switch = f"$ExecutionContext.SessionState.LanguageMode = '{mode}'; " if mode != host else ""
    script = f"{switch}$ExecutionContext.SessionState.LanguageMode; {expression} | {hex_of_each_line}"
    done = subprocess.run(
        [_REAL_PWSH, "-NoProfile", "-NonInteractive", "-Command", script], env=env, capture_output=True, timeout=120
    )
    assert done.stderr.decode("utf-8", "replace").strip() == "", done.stderr.decode("utf-8", "replace")
    assert done.returncode == 0
    first, *rest = done.stdout.decode("ascii").splitlines()
    assert first == mode, (first, mode)  # it really ran in the mode asked for
    return ["".join(chr(int(unit, 16)) for unit in line.split()) for line in rest]


def _without_the_host(lines: list[str]) -> list[str]:
    """pwsh puts its own folder first on the PATH it runs with, so the lookup also lists the pwsh that runs it."""
    return [line for line in lines if line.lower() != str(Path(_REAL_PWSH)).lower()]


def _a_long_folder(tmp_path: Path) -> Path:
    # over 150 characters in all (the temp root makes up the rest), yet short enough for Windows' 260-character limit
    # even under a long CI temp root; U+202E is in the last folder name
    return tmp_path / ("d" * 40) / ("e" * 30 + "\u202e" + "f" * 20)


@_needs_real_pwsh
@pytest.mark.parametrize("mode", _LANGUAGE_MODES)
@pytest.mark.parametrize("spelling", list(_SPELLINGS))
def test_the_printed_path_lookup_prints_the_exact_long_path_and_no_secret(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, spelling: str, mode: str
) -> None:
    # The same PATH the search reads is given to the printed lookup, so a quoted or padded entry (which the search
    # accepts) must be found by the lookup too, in Full and in Constrained Language mode.
    folder = _a_long_folder(tmp_path)
    pwsh = _pwsh_only_on_a_temp_path(monkeypatch, folder, spelling)
    assert len(str(pwsh)) > 150
    _windows_without_selection(monkeypatch, [], on_path=None)
    check = doctor._check_powershell_host(Store(tmp_path / "project"))
    expression = _the_printed_lookup(check.fix, ("$env:PATH", "(Get-Command", "Get-Command"))
    lines = _render_in_a_minimal_environment(expression, {"PATH": _SPELLINGS[spelling].format(folder)}, mode)
    assert _SYNTHETIC_SECRET not in "\n".join(lines)  # first: a listing of the environment shows it
    assert _without_the_host(lines) == [str(pwsh)]  # the whole path, on a line of its own, and nothing else
    assert not any("\u2026" in line or "..." in line for line in lines)  # no ellipsis


@_needs_real_pwsh
@pytest.mark.parametrize("mode", _LANGUAGE_MODES)
def test_the_printed_path_lookup_reads_the_path_the_way_the_search_does(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    # Several entries at once: quoted, padded, empty, relative, a network share and one with no pwsh.exe; only the
    # real file is printed.
    folder = _a_long_folder(tmp_path)
    pwsh = _pwsh_only_on_a_temp_path(monkeypatch, folder)
    other = tmp_path / "no-pwsh-here"
    other.mkdir()
    entries = [f' "{other}" ', "", "relative\\folder", "\\\\server\\share", f'"{folder}"', f"{folder}"]
    path_value = ";".join(entries)
    monkeypatch.setenv("PATH", path_value)
    _windows_without_selection(monkeypatch, [], on_path=None)
    check = doctor._check_powershell_host(Store(tmp_path / "project"))
    lines = _render_in_a_minimal_environment(_the_printed_lookup(check.fix, ("$env:PATH",)), {"PATH": path_value}, mode)
    # the folder is on the PATH twice, spelled two ways; nothing else is printed
    assert _without_the_host(lines) == [str(pwsh), str(pwsh)]
    assert _SYNTHETIC_SECRET not in "\n".join(lines)


# How a PATH entry or a Program Files value may be padded, and whether the search accepts it. The search trims an
# explicit set (space and tab) and the printed lookups trim the same set, so the two must always agree; U+001C and the
# no-break space are whitespace to Python's str.strip() but not to PowerShell's Trim(), so neither side takes them.
_PADDINGS = {
    "plain": ("{}", True),
    "quoted": ('"{}"', True),
    "quoted-and-padded": (' "{}" ', True),
    "tab-padded": ("\t{}\t", True),
    "unit-separator-padded": ("\x1c{}\x1c", False),
    "no-break-space-padded": ("\u00a0{}\u00a0", False),
}


@_needs_real_pwsh
@pytest.mark.parametrize("mode", _LANGUAGE_MODES)
@pytest.mark.parametrize("padding", list(_PADDINGS))
def test_the_path_search_and_its_printed_lookup_trim_the_same_characters(
    tmp_path: Path, padding: str, mode: str
) -> None:
    template, accepted = _PADDINGS[padding]
    folder = _a_long_folder(tmp_path)
    folder.mkdir(parents=True)
    pwsh = folder / "pwsh.exe"
    pwsh.write_bytes(b"")
    value = template.format(folder)
    found = list(doctor.psh.path_candidates({"PATH": value}))
    assert (found == [str(pwsh)]) if accepted else (found == []), (padding, found)  # the search's own verdict
    lines = _render_in_a_minimal_environment(doctor.PATH_LOOKUP, {"PATH": value}, mode)
    assert _SYNTHETIC_SECRET not in "\n".join(lines)
    assert _without_the_host(lines) == found  # the lookup prints exactly what the search found: no more, no less


@_needs_real_pwsh
@pytest.mark.parametrize("mode", _LANGUAGE_MODES)
@pytest.mark.parametrize("padding", list(_PADDINGS))
@pytest.mark.parametrize("variable", ["ProgramFiles", "ProgramFiles(x86)"])
def test_the_program_files_search_and_its_printed_lookup_trim_the_same_characters(
    tmp_path: Path, variable: str, padding: str, mode: str
) -> None:
    template, accepted = _PADDINGS[padding]
    root = _a_long_folder(tmp_path)
    pwsh = root / "PowerShell" / "7" / "pwsh.exe"
    pwsh.parent.mkdir(parents=True)
    pwsh.write_bytes(b"")
    value = template.format(root)
    found = doctor.psh.path_candidate_sources({variable: value})
    assert (found == ((str(pwsh), variable),)) if accepted else (found == ()), (padding, found)
    if accepted:  # a hint (and so a lookup) exists only for what the search found
        lines = _render_in_a_minimal_environment(doctor.env_root_lookup(variable), {variable: value}, mode)
        assert _SYNTHETIC_SECRET not in "\n".join(lines)
        assert lines == [str(pwsh)]


@_needs_real_pwsh
@pytest.mark.parametrize("mode", _LANGUAGE_MODES)
@pytest.mark.parametrize("spelling", list(_SPELLINGS))
@pytest.mark.parametrize("variable", ["ProgramFiles", "ProgramFiles(x86)"])
def test_the_printed_program_files_lookup_prints_the_exact_long_path_and_no_secret(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, variable: str, spelling: str, mode: str
) -> None:
    root = _a_long_folder(tmp_path)
    pwsh = _pwsh_only_under_a_program_files_variable(monkeypatch, root, variable, spelling)
    assert len(str(pwsh)) > 150
    _windows_without_selection(monkeypatch, [], on_path=None)
    check = doctor._check_powershell_host(Store(tmp_path / "project"))
    expression = _the_printed_lookup(check.fix, ("Join-Path", "Get-ChildItem"))
    empty = root.parent / "empty-path-folder"
    extra = {"PATH": str(empty), variable: _SPELLINGS[spelling].format(root)}  # the value as the search read it
    lines = _render_in_a_minimal_environment(expression, extra, mode)
    assert _SYNTHETIC_SECRET not in "\n".join(lines)  # first: a listing of the environment shows it
    assert lines == [str(pwsh)]
    assert not any("\u2026" in line or "..." in line for line in lines)


def test_the_hint_never_recommends_a_listing_that_shows_more_than_the_one_thing_it_names() -> None:
    # `Get-ChildItem Env:` prints every environment variable, credentials included; a table cuts long values.
    for expression in (doctor.PATH_LOOKUP, *(doctor.env_root_lookup(v) for v in _PROGRAM_FILES_VARIABLES)):
        assert "Get-ChildItem" not in expression and "-Format" not in expression and "Get-Command" not in expression
        # Constrained Language mode refuses a call to a static .NET method (it exits 0 and prints nothing)
        assert "[IO." not in expression and "[System." not in expression and "::" not in expression
    assert doctor.PATH_LOOKUP.startswith("$env:PATH -split ';'")  # reads the PATH and nothing else
    assert "${env:" not in doctor.PATH_LOOKUP
    for variable in _PROGRAM_FILES_VARIABLES:
        expression = doctor.env_root_lookup(variable)
        assert expression == f"Join-Path (${{env:{variable}}}.Trim(' ', [char]9).Trim('\"')) 'PowerShell\\7\\pwsh.exe'"
        assert expression.count("${env:") == 1 and "$env:PATH" not in expression  # only that one variable is read


_PROGRAM_FILES_VARIABLES = ("ProgramW6432", "ProgramFiles", "ProgramFiles(Arm)", "ProgramFiles(x86)")


def test_doctor_powershell_check_runs_the_path_command_only_when_it_really_is_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A plain token is the one case where the command is ready; no real path is one, so the search is replaced here.
    _windows_without_selection(monkeypatch, [], on_path=["pwsh.exe"])
    check = doctor._check_powershell_host(Store(tmp_path))
    assert "found at pwsh.exe;" in check.fix
    assert "run `agenttalk supervise --select-pwsh --pwsh pwsh.exe` to check and select it" in check.fix
    assert "not ready to paste" not in check.fix


def test_doctor_powershell_check_echoes_a_found_path_safely(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # The path came from the machine: it goes through the echo rule, so it cannot start a line of its own.
    odd = "C:\\pf\\Power\nShell\\7\\pwsh.exe"
    _windows_without_selection(monkeypatch, [odd])
    monkeypatch.setattr(doctor.os.path, "isfile", lambda path: path == odd)
    check = doctor._check_powershell_host(Store(tmp_path / "project"))
    assert "\n" not in check.fix
    assert "found at C:\\pf\\Power\\u000aShell\\7\\pwsh.exe;" in check.fix


def test_doctor_powershell_check_echoes_a_path_only_hit_safely(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    odd = "C:\\tools\\pw\nsh\\pwsh.exe"
    _windows_without_selection(monkeypatch, [], on_path=[odd])
    check = doctor._check_powershell_host(Store(tmp_path / "project"))
    assert "\n" not in check.fix
    assert "found at C:\\tools\\pw\\u000ash\\pwsh.exe;" in check.fix


@pytest.mark.parametrize("where", ["program-files", "path-plain-token", "path-real-path"])
def test_doctor_powershell_check_names_everything_that_uses_the_selected_host(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, where: str
) -> None:
    # The Windows turn watchdog of a continuous Codex wrapper reads the selected host too, so "only the supervisor
    # needs this" would be untrue in all three texts.
    if where == "program-files":
        pwsh = tmp_path / "pf" / "PowerShell" / "7" / "pwsh.exe"
        pwsh.parent.mkdir(parents=True)
        pwsh.write_bytes(b"")
        _windows_without_selection(monkeypatch, [str(pwsh)])
    else:
        found = "pwsh.exe" if where == "path-plain-token" else "C:\\t\\pwsh.exe"
        _windows_without_selection(monkeypatch, [], on_path=[found])
    check = doctor._check_powershell_host(Store(tmp_path / "project"))
    assert "the supervisor and the hang watchdog of a continuous Codex wrapper use the selected host" in check.fix
    assert "only the supervisor" not in check.fix.lower()


def test_doctor_powershell_check_keeps_install_advice_when_no_pwsh_exists(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    missing = tmp_path / "pf" / "PowerShell" / "7" / "pwsh.exe"  # never created
    _windows_without_selection(monkeypatch, [str(missing)])
    check = doctor._check_powershell_host(_a_supervisor_was_set_up(Store(tmp_path / "project")))
    assert check.status == "error"
    assert check.fix == doctor.psh.INSTALL_REMEDIATION
    assert doctor.psh.INSTALL_REMEDIATION in check.details


def test_doctor_powershell_check_never_runs_the_pwsh_it_finds(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pwsh = tmp_path / "pwsh.exe"
    pwsh.write_bytes(b"")
    _windows_without_selection(monkeypatch, [str(pwsh)])

    def boom(*args, **kwargs):
        raise AssertionError("doctor must only test that the file exists")

    monkeypatch.setattr(doctor.psh, "probe_candidate", boom)
    monkeypatch.setattr(doctor.psh, "resolve_candidate", boom)
    monkeypatch.setattr(doctor.psh.subprocess, "run", boom)
    monkeypatch.setattr(doctor.psh.subprocess, "Popen", boom)
    assert doctor._check_powershell_host(_a_supervisor_was_set_up(Store(tmp_path / "project"))).status == "error"


def test_doctor_powershell_install_advice_constant_is_unchanged() -> None:
    # supervisor_lifecycle and `supervise --select-pwsh` share this text; doctor must not edit it.
    assert doctor.psh.INSTALL_REMEDIATION == (
        "install PowerShell Core 7+ (pwsh) from https://aka.ms/powershell, then run "
        "`agenttalk supervise --select-pwsh`"
    )


def test_doctor_not_set_up_check_says_not_set_up_yet(tmp_path: Path) -> None:
    check = doctor._check_init(Store(tmp_path))
    assert (check.name, check.status) == ("store.initialized", "error")
    assert check.details == f"not set up yet: .agenttalk/config.json not found at {tmp_path}"
    assert "`agenttalk init --here --agents claude-dev,codex-rev`" in check.fix
    assert "with your own agent names in place of claude-dev,codex-rev" in check.fix
    assert "claude,codex" not in check.fix
    # a backticked command is one a reader may paste: it must hold no placeholder, no shell syntax, no space in a value
    for command in re.findall(r"`([^`]+)`", check.fix):
        assert not set("<>|&;") & set(command), command


def test_doctor_inside_an_existing_team_folder_names_it_instead_of_advising_init(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """init refuses to start a team folder inside another one, so doctor must not advise it there."""
    Store(tmp_path).init(["claude-dev", "codex-rev"])
    child = tmp_path / "sub"
    child.mkdir()
    check = doctor._check_init(Store(child))
    assert (check.name, check.status) == ("store.initialized", "error")
    assert f"a team folder already exists above it, at {tmp_path}" in check.details
    assert "give agenttalk that folder as its root: the --root option, or the AGENTTALK_ROOT setting" in check.fix
    # find_root: --root wins over AGENTTALK_ROOT, which wins over the folder the command runs from
    assert "--root wins over AGENTTALK_ROOT, and both win over the folder you run from" in check.fix
    assert "init --here" not in check.fix and "--force" not in check.fix
    # the premise: the init the plain advice would print is refused in that folder
    for name in ("AGENTTALK_ROOT", "AGENTTALK_SELF", "AGENTTALK_PEER"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.chdir(child)
    assert cli.main(["init", "--here", "--agents", "claude-dev,codex-rev"]) == 2
    assert not (child / ".agenttalk").exists()


def test_doctor_below_a_folder_that_is_not_set_up_either_does_not_call_it_a_team(tmp_path: Path) -> None:
    """The init guard sees any .agenttalk folder above, set up or not; doctor must not call a bare one a team."""
    (tmp_path / ".agenttalk").mkdir()
    child = tmp_path / "sub"
    child.mkdir()
    assert not Store(tmp_path).initialized()
    check = doctor._check_init(Store(child))
    assert (check.name, check.status) == ("store.initialized", "error")
    assert f"a .agenttalk folder exists above it, at {tmp_path}, but it is not set up either" in check.details
    assert "team folder already exists" not in check.details
    assert "to use that team" not in check.fix
    assert "look at what it holds before you move it away" in check.fix
    assert "init --here" not in check.fix and "--force" not in check.fix


@pytest.mark.parametrize(
    "config_text",
    ["{not json", '{"agents": ["worker", "worker"]}'],
    ids=["malformed", "duplicate-roster"],
)
def test_doctor_below_a_team_folder_whose_config_cannot_be_read_says_to_check_that_team(
    tmp_path: Path, config_text: str
) -> None:
    """A config.json above that exists but cannot be loaded is not a team anyone can use yet. Its own error is not
    repeated: some errors carry init advice meant for that folder, which would read as advice for this one."""
    (tmp_path / ".agenttalk").mkdir()
    (tmp_path / ".agenttalk" / "config.json").write_text(config_text, encoding="utf-8")
    child = tmp_path / "sub"
    child.mkdir()
    assert Store(tmp_path).initialized()
    check = doctor._check_init(Store(child))
    assert (check.name, check.status) == ("store.initialized", "error")
    assert check.details.endswith(f"a team folder exists above it, at {tmp_path}, but its config.json cannot be "
                                  "read or is not valid")
    assert "that team cannot be used until its config.json is readable and valid: run `agenttalk doctor`" in check.fix
    assert "to use that team, give agenttalk" not in check.fix
    for text in (check.details, check.fix):
        assert "init --here" not in text and "--force" not in text and "re-init" not in text.lower()


def test_doctor_below_a_store_outside_the_store_fence_reports_it_without_opening_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """With AGENTTALK_STORE_FENCE set, opening a store outside it is refused and reported. The team folder above
    lies outside a fence around the project, so doctor names it without opening it, and still prints its report
    (human and --json). A refusal here would also fail this test through the suite's fence report."""
    from agenttalk.store import STORE_FENCE_ENV

    Store(tmp_path).init(["claude-dev", "codex-rev"])  # the team folder above, outside the fence set below
    fenced = tmp_path / "fenced"
    child = fenced / "sub"
    child.mkdir(parents=True)
    for name in ("AGENTTALK_ROOT", "AGENTTALK_SELF", "AGENTTALK_PEER"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv(STORE_FENCE_ENV, str(fenced))

    check = doctor._check_init(Store(child))
    assert (check.name, check.status) == ("store.initialized", "error")
    assert f"a .agenttalk folder exists above it, at {tmp_path}, which the store fence" in check.details
    assert "does not let doctor open safely" in check.details
    assert "so doctor did not look inside it" in check.details
    assert "check that folder from a shell whose store fence includes it" in check.fix
    assert "init --here" not in check.fix and "--force" not in check.fix

    capsys.readouterr()
    assert cli.main(["--root", str(child), "doctor"]) == 2
    human = capsys.readouterr().out
    assert "store.initialized" in human and "does not let doctor open safely" in human
    assert cli.main(["--root", str(child), "doctor", "--json"]) == 2
    report = json.loads(capsys.readouterr().out)
    init = [c for c in report["checks"] if c["name"] == "store.initialized"]
    assert len(init) == 1 and "does not let doctor open safely" in init[0]["details"]


def test_parent_config_stat_permission_error_is_not_mistaken_for_missing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import genericpath
    import os

    Store(tmp_path).init(["claude-dev", "codex-rev"])
    child = tmp_path / "sub"
    child.mkdir()
    parent_config = Store(tmp_path).config_path
    child_store = Store(child)
    real_stat = os.stat
    real_exists = Path.exists
    seen = []

    def stat(path, *args, **kwargs):
        if Path(path) == parent_config:
            seen.append(True)
            raise PermissionError("private system wording")
        return real_stat(path, *args, **kwargs)

    def exists(path, *args, **kwargs):
        if path == parent_config:
            return genericpath.exists(path)
        return real_exists(path, *args, **kwargs)

    monkeypatch.setattr(Path, "stat", stat)
    monkeypatch.setattr(Path, "exists", exists)
    check = doctor._check_init(child_store)

    assert seen
    assert "doctor could not look inside it" in check.details
    assert "has no config.json" not in check.details
    assert "private system wording" not in check.details + check.fix


def test_parent_store_construction_error_does_not_claim_a_config_check(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    Store(tmp_path).init(["claude-dev", "codex-rev"])
    child = tmp_path / "sub"
    child.mkdir()
    child_store = Store(child)

    def refuse_parent(root):
        assert root == tmp_path
        raise OSError("private system wording")

    monkeypatch.setattr(doctor, "Store", refuse_parent)
    check = doctor._check_init(child_store)

    assert "doctor could not look inside it" in check.details
    assert "checked for its config.json" not in check.details
    assert "private system wording" not in check.details + check.fix


def _refuse_parent_config_exists_check(
    monkeypatch: pytest.MonkeyPatch, parent_config: Path, *, from_call: int, error: type[OSError] = PermissionError
) -> list[int]:
    """Refuse the first stat or a later existence check for one config, on every supported Python version."""
    real_exists = Path.exists
    real_stat = Path.stat
    seen: list[int] = []

    def maybe_refuse(self: Path):
        if self == parent_config:
            seen.append(len(seen) + 1)
            if len(seen) >= from_call:
                raise error(13, "refused for the test")

    def stat(self: Path, *args, **kwargs):
        maybe_refuse(self)
        return real_stat(self, *args, **kwargs)

    def exists(self: Path, *args, **kwargs):
        if self == parent_config:
            maybe_refuse(self)
            return real_stat(self, *args, **kwargs) is not None
        return real_exists(self, *args, **kwargs)

    monkeypatch.setattr(Path, "stat", stat)
    monkeypatch.setattr(Path, "exists", exists)
    return seen


@pytest.mark.parametrize(
    ("from_call", "says"),
    [
        (1, "but doctor could not look inside it"),  # the first existence check refuses
        (2, "but its config.json cannot be read or is not valid"),  # the check inside reading the file refuses
        (3, "a team folder already exists above it"),  # a refusal after the file was read changes nothing
    ],
    ids=["first-check", "check-while-reading", "after-reading"],
)
@pytest.mark.parametrize("error", [PermissionError, OSError], ids=["permission", "other-oserror"])
def test_doctor_below_a_team_folder_whose_existence_check_is_refused_still_gives_advice(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, from_call: int, says: str, error: type[OSError]
) -> None:
    """An error while checking that the config.json above exists must give doctor's advice, not escape and hide the
    report. Only what happened is claimed: a refused existence check is not called an invalid file."""
    Store(tmp_path).init(["claude-dev", "codex-rev"])
    child = tmp_path / "sub"
    child.mkdir()
    parent_config = Store(tmp_path).config_path
    seen = _refuse_parent_config_exists_check(monkeypatch, parent_config, from_call=from_call, error=error)

    check = doctor._check_init(Store(child))

    assert seen  # the existence check of that file was reached, so the injection was not bypassed
    assert (check.name, check.status) == ("store.initialized", "error")
    assert says in check.details
    assert f"at {tmp_path}" in check.details
    if from_call == 1:
        assert "cannot be read or is not valid" not in check.details  # the file was never read
        assert "refuses to start a team folder here while that one exists" in check.fix
    for text in (check.details, check.fix):
        assert "init --here" not in text and "--force" not in text and "re-init" not in text.lower()
        assert "refused for the test" not in text  # the system's own words are not repeated


def test_doctor_report_is_still_printed_when_the_team_folder_above_refuses_the_existence_check(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """The permission error hid the whole report (human and --json, exit 2, no report at all)."""
    Store(tmp_path).init(["claude-dev", "codex-rev"])
    child = tmp_path / "sub"
    child.mkdir()
    for name in ("AGENTTALK_ROOT", "AGENTTALK_SELF", "AGENTTALK_PEER"):
        monkeypatch.delenv(name, raising=False)
    seen = _refuse_parent_config_exists_check(monkeypatch, Store(tmp_path).config_path, from_call=1)

    capsys.readouterr()
    assert cli.main(["--root", str(child), "doctor"]) == 2
    human = capsys.readouterr().out
    assert "store.initialized" in human and "but doctor could not look inside it" in human
    assert "overall: ERROR" in human
    assert cli.main(["--root", str(child), "doctor", "--json"]) == 2
    report = json.loads(capsys.readouterr().out)
    init = [c for c in report["checks"] if c["name"] == "store.initialized"]
    assert len(init) == 1 and "but doctor could not look inside it" in init[0]["details"]
    assert report["overall"] == "error"
    assert len(seen) >= 2  # reached by both runs


def test_doctor_partly_set_up_folder_names_the_missing_config_file(tmp_path: Path) -> None:
    """Store.initialized() is true only when .agenttalk/config.json exists, so a folder that has a
    .agenttalk/ but no config.json is still "not set up", and the text must say which file is missing
    rather than claim the whole folder is absent."""
    (tmp_path / ".agenttalk").mkdir()
    check = doctor._check_init(Store(tmp_path))
    assert (check.name, check.status) == ("store.initialized", "error")
    assert check.details == f"not set up yet: .agenttalk/config.json not found at {tmp_path}"
    assert ".agenttalk/ found" not in check.details
    assert "`agenttalk init --here --agents claude-dev,codex-rev`" in check.fix
    assert [p.name for p in (tmp_path / ".agenttalk").iterdir()] == []  # a diagnostic adds nothing


def test_doctor_not_set_up_run_keeps_result_exit_code_and_json_shape(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    monkeypatch.delenv("AGENTTALK_ROOT", raising=False)
    monkeypatch.chdir(tmp_path)
    assert cli.main(["doctor", "--json"]) == 2
    report = json.loads(capsys.readouterr().out)
    check = report["checks"][0]
    assert report["overall"] == "error"
    assert set(check) == {"name", "status", "details", "fix", "data"}  # the same keys as before
    assert check["data"] is None
    assert (check["name"], check["status"]) == ("store.initialized", "error")
    assert check["details"].startswith("not set up yet: .agenttalk/config.json not found at ")
    assert cli.main(["doctor"]) == 2
    text = capsys.readouterr().out
    assert "not set up yet" in text
    assert "overall: ERROR" in text
    # no extra line promises the ERROR goes away after `init`: on Windows powershell_host
    # still fails until `supervise --select-pwsh`
    assert "will clear" not in text and "then run doctor again" not in text
    assert not (tmp_path / ".agenttalk").exists()


def _stub_skill_findings(monkeypatch: pytest.MonkeyPatch, findings) -> None:
    from agenttalk import skill_currency as skc

    monkeypatch.setattr(skc, "check_bundled_skills", lambda *a, **k: list(findings))


def _lag(n: int):
    from agenttalk import skill_currency as skc

    return [
        skc.Finding(f"skills/s{i}.md", 0, "reviewed-against",
                    "reviewed-against 0.92 lags package 0.104 (re-review against current CLI)",
                    level="warn")
        for i in range(n)
    ]


def test_skill_currency_advisory_only_is_a_note_for_the_maintainers(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    findings = _lag(41)
    _stub_skill_findings(monkeypatch, findings)
    check = doctor._check_skill_currency()
    assert check.status == "warn"
    assert check.details.startswith("41 bundled skills were last reviewed against an older agenttalk")
    assert check.fix == "nothing to do: this is a note for the maintainers of the bundled skills"
    assert "re-stamp" not in check.details + check.fix
    # every finding stays in the JSON data
    assert len(check.data["findings"]) == 41
    assert check.data["findings"][0] == {
        "file": "skills/s0.md", "line": 0, "token": "reviewed-against",
        "reason": findings[0].reason, "level": "warn",
    }


def test_skill_currency_with_blocking_findings_also_names_the_maintainers(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from agenttalk import skill_currency as skc

    blocking = skc.Finding("skills/a.md", 3, "agenttalk nope", "unknown CLI command", level="error")
    _stub_skill_findings(monkeypatch, [blocking, *_lag(2)])
    check = doctor._check_skill_currency()
    assert check.status == "warn"
    assert check.details.startswith("1 blocking + 2 advisory skill-currency issue(s): ")
    assert "skills/a.md:3 unknown CLI command" in check.details
    # the maintainer advice is kept, but it now says who it is for and what the reader should do
    assert "maintainers" in check.fix
    assert "report it" in check.fix
    assert "fix blocking drift" in check.fix
    assert "re-stamp reviewed-against" in check.fix
    assert len(check.data["findings"]) == 3


def test_skill_currency_with_no_findings_is_unchanged(monkeypatch: pytest.MonkeyPatch) -> None:
    _stub_skill_findings(monkeypatch, [])
    check = doctor._check_skill_currency()
    assert check.status == "ok" and check.fix == ""
    assert check.details == "bundled skills pass currency lint (frontmatter + stamps + CLI tokens)"


def test_doctor_on_initialized_project_includes_all_check_categories(
    tmp_path: Path,
) -> None:
    """Once init has run, doctor should produce checks for: store
    init, claude_skills, codex_skills, codex_config, and one heartbeat
    check per agent."""
    Store(tmp_path).init(["alpha", "beta"])
    report = doctor.run(tmp_path)
    names = {c.name for c in report.checks}
    assert "store.initialized" in names
    assert "claude_skills" in names
    assert "codex_skills" in names
    assert "codex_config" in names
    assert "heartbeat.alpha" in names
    assert "heartbeat.beta" in names


def test_doctor_warns_when_supervisor_deadman_config_is_ignored(tmp_path: Path) -> None:
    store = Store(tmp_path)
    store.init(["alpha", "beta"])
    (store.dir / "supervisor.json").write_text(
        json.dumps({"deadman": {"mail_age_slo_seconds": 60}}),
        encoding="utf-8",
    )

    report = doctor.run(tmp_path)

    check = next(c for c in report.checks if c.name == "deadman_config_source")
    assert check.status == "warn"
    assert "supervisor.json contains a deadman block that is ignored" in check.details
    assert "config.json" in check.details
    assert ".agenttalk/config.json" in check.fix


def test_doctor_ovh_qwen_gateway_is_allowlisted_and_checks_ambient_keys(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store = Store(tmp_path)
    store.init(["lead", "qwen-dev-1"])
    store.set_role("lead", "lead")
    store.set_operator_facing("lead")
    store.set_trust_class("qwen-dev-1", "external-worker")
    (store.dir / "supervisor.json").write_text(
        json.dumps({
            "schema_version": 2,
            "agents": {
                "qwen-dev-1": {
                    "backend_profile": "ovh-qwen",
                    "trust_class": "external-worker",
                },
            },
        }),
        encoding="utf-8",
    )
    monkeypatch.setattr(
        ovh_gateway_service,
        "gateway_status",
        lambda _root: {
            "ready": True,
            "errors": [],
            "price_policy_hash": "a" * 64,
            "committed_micro_eur": 123,
            "unresolved_count": 0,
            "ledger": {
                "opening_micro_eur": 580_000,
                "opening_evidence": (
                    "OVH AI Endpoints dashboard, observed 2026-07-16 morning"
                ),
                "opening_observed_at": "2026-07-16T08:00:00.000000Z",
                "opening_period": "2026-07",
            },
        },
    )
    monkeypatch.delenv("OVH_KEY", raising=False)
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)

    check = doctor._check_ovh_qwen_gateway(store)

    assert check is not None
    assert check.status == "ok"
    assert set(check.data or {}) == {
        "ready",
        "errors",
        "price_policy_hash",
        "committed_micro_eur",
        "unresolved_count",
        "ledger",
    }
    assert check.data["ledger"]["opening_micro_eur"] == 580_000
    assert "OVH AI Endpoints dashboard" in check.data["ledger"]["opening_evidence"]

    ovh_secret = "must-not-be-reported-ovh-secret"
    anthropic_secret = "must-not-be-reported-anthropic-secret"
    monkeypatch.setenv("OVH_KEY", ovh_secret)
    monkeypatch.setenv("ANTHROPIC_API_KEY", anthropic_secret)
    check = doctor._check_ovh_qwen_gateway(store)
    assert check is not None
    assert check.status == "error"
    assert "supervisor_ambient_provider_key" in check.details
    rendered = json.dumps({
        "details": check.details,
        "fix": check.fix,
        "data": check.data,
    })
    assert ovh_secret not in rendered
    assert anthropic_secret not in rendered
    assert "OVH_KEY" not in rendered
    assert "ANTHROPIC_API_KEY" not in rendered


def _external_worker_commit_gate_check(report: doctor.Report) -> doctor.Check:
    return next(c for c in report.checks if c.name == "external_worker_commit_gate")


def _write_doctor_commit_gate_policy(
    path: Path,
    agents: dict[str, dict],
) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({
        "schema_version": 1,
        "agents": agents,
    }), encoding="utf-8")


def _write_doctor_supervisor(store: Store, agents: dict[str, dict]) -> None:
    (store.dir / "supervisor.json").write_text(
        json.dumps({"agents": agents}),
        encoding="utf-8",
    )


def test_doctor_warns_external_worker_without_commit_gate_policy(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store = Store(tmp_path)
    store.init(["lead", "qwen-dev-1", "remote-dev-2"])
    store.set_trust_class("qwen-dev-1", "external-worker")
    store.set_trust_class("remote-dev-2", "external-worker")
    monkeypatch.delenv(POLICY_ENV, raising=False)

    check = _external_worker_commit_gate_check(doctor.run(tmp_path))

    assert check.status == "warn"
    assert "qwen-dev-1" in check.details
    assert "remote-dev-2" in check.details
    assert check.data["ungated_agents"] == ["qwen-dev-1", "remote-dev-2"]


def test_doctor_gated_supervisor_external_worker_and_normal_agent_do_not_warn(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store = Store(tmp_path)
    store.init(["lead", "qwen-dev-1", "native-dev"])
    policy = tmp_path / "commit-gate-policy.json"
    policy.write_text(json.dumps({
        "schema_version": 1,
        "agents": {"qwen-dev-1": {"grade": "detection", "enabled": True}},
    }), encoding="utf-8")
    (store.dir / "supervisor.json").write_text(json.dumps({
        "agents": {
            "qwen-dev-1": {
                "trust_class": "external-worker",
                "env": {POLICY_ENV: str(policy)},
            },
            "native-dev": {},
        },
    }), encoding="utf-8")
    monkeypatch.delenv(POLICY_ENV, raising=False)

    check = _external_worker_commit_gate_check(doctor.run(tmp_path))

    assert check.status == "ok"
    assert check.data["external_workers"] == ["qwen-dev-1"]
    assert check.data["ungated_agents"] == []
    assert "native-dev" not in check.details


def test_doctor_external_worker_commit_gate_absent_configs_do_not_crash(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    Store(tmp_path).init(["lead", "native-dev"])
    monkeypatch.delenv(POLICY_ENV, raising=False)

    report = doctor.run(tmp_path)

    assert all(c.name != "external_worker_commit_gate" for c in report.checks)


def test_doctor_external_worker_commit_gate_unreadable_supervisor_does_not_crash(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store = Store(tmp_path)
    store.init(["lead", "qwen-dev-1"])
    store.set_trust_class("qwen-dev-1", "external-worker")
    (store.dir / "supervisor.json").write_text("{", encoding="utf-8")
    monkeypatch.delenv(POLICY_ENV, raising=False)

    check = _external_worker_commit_gate_check(doctor.run(tmp_path))

    assert check.status == "warn"
    assert check.data["ungated_agents"] == ["qwen-dev-1"]


def test_doctor_supervisor_only_external_worker_blocked_policy_warns(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store = Store(tmp_path)
    store.init(["lead"])
    policy = tmp_path / "commit-gate-policy.json"
    policy.write_text("{", encoding="utf-8")
    (store.dir / "supervisor.json").write_text(json.dumps({
        "agents": {
            "remote-dev": {
                "trust_class": "external-worker",
                "env": {POLICY_ENV: str(policy)},
            },
        },
    }), encoding="utf-8")
    monkeypatch.delenv(POLICY_ENV, raising=False)

    check = _external_worker_commit_gate_check(doctor.run(tmp_path))

    assert check.status == "warn"
    assert "present but unusable" in check.details
    assert "policy_status=blocked_policy" in check.details
    assert check.data["ungated_agents"] == ["remote-dev"]
    assert check.data["unusable_policy_agents"] == ["remote-dev"]


def test_doctor_malformed_external_worker_policy_path_warns_without_crash(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store = Store(tmp_path)
    store.init(["lead"])
    (store.dir / "supervisor.json").write_text(json.dumps({
        "agents": {
            "remote-dev": {
                "trust_class": "external-worker",
                "env": {POLICY_ENV: "\0"},
            },
        },
    }), encoding="utf-8")
    monkeypatch.delenv(POLICY_ENV, raising=False)
    original_resolve = Path.resolve

    def resolve(path: Path, *args: object, **kwargs: object) -> Path:
        if "\0" in str(path):
            raise OSError("unresolvable policy path")
        return original_resolve(path, *args, **kwargs)

    monkeypatch.setattr(Path, "resolve", resolve)

    report = doctor.run(tmp_path)
    check = _external_worker_commit_gate_check(report)

    assert check.status == "warn"
    assert check.data["ungated_agents"] == ["remote-dev"]
    assert check.data["unusable_policy_agents"] == ["remote-dev"]


def test_doctor_unresolvable_roster_policy_keeps_both_checks_non_green(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store = Store(tmp_path)
    store.init(["lead", "qwen-dev-1"])
    store.set_trust_class("qwen-dev-1", "external-worker")
    policy = tmp_path / "commit-gate-policy.json"
    monkeypatch.setenv(POLICY_ENV, str(policy))
    original_resolve = Path.resolve

    def resolve(path: Path, *args: object, **kwargs: object) -> Path:
        if path == policy:
            raise OSError("unresolvable policy path")
        return original_resolve(path, *args, **kwargs)

    monkeypatch.setattr(Path, "resolve", resolve)

    report = doctor.run(tmp_path)
    wrapped = next(c for c in report.checks if c.name == "wrapped_commit_gate")
    external = _external_worker_commit_gate_check(report)

    assert wrapped.status == "error"
    assert external.status == "warn"
    assert "policy_status=blocked_policy" in external.details
    assert external.data["ungated_agents"] == ["qwen-dev-1"]
    assert external.data["unusable_policy_agents"] == ["qwen-dev-1"]
    assert external.data["stronger_error_agents"] == ["qwen-dev-1"]


def test_doctor_supervisor_relative_policy_uses_each_worker_cwd(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store = Store(tmp_path)
    store.init(["lead"])
    relative_policy = Path("policies") / "commit-gate.json"
    ready_cwd = tmp_path / "ready-worker"
    missing_cwd = tmp_path / "missing-worker"
    _write_doctor_commit_gate_policy(
        ready_cwd / relative_policy,
        {"remote-ready": {"grade": "detection", "enabled": True}},
    )
    _write_doctor_commit_gate_policy(
        tmp_path / relative_policy,
        {"remote-root": {"grade": "detection", "enabled": True}},
    )
    _write_doctor_supervisor(store, {
        "remote-ready": {
            "trust_class": "external-worker",
            "cwd": str(ready_cwd),
            "env": {POLICY_ENV: str(relative_policy)},
        },
        "remote-root": {
            "trust_class": "external-worker",
            "env": {POLICY_ENV: str(relative_policy)},
        },
        "remote-missing": {
            "trust_class": "external-worker",
            "cwd": str(missing_cwd),
            "env": {POLICY_ENV: str(relative_policy)},
        },
    })
    monkeypatch.delenv(POLICY_ENV, raising=False)

    check = _external_worker_commit_gate_check(doctor.run(tmp_path))
    policies = {row["agent"]: row for row in check.data["policies"]}

    assert check.status == "warn"
    assert check.data["ungated_agents"] == ["remote-missing"]
    assert policies["remote-ready"]["policy_status"] == "active"
    assert policies["remote-root"]["policy_status"] == "active"
    assert policies["remote-missing"]["policy_status"] == "blocked_policy"


def test_doctor_supervisor_policy_override_beats_stale_ambient_path(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store = Store(tmp_path)
    store.init(["lead"])
    worker_cwd = tmp_path / "worker"
    relative_policy = Path("config") / "commit-gate.json"
    _write_doctor_commit_gate_policy(
        worker_cwd / relative_policy,
        {"remote-dev": {"grade": "detection", "enabled": True}},
    )
    _write_doctor_supervisor(store, {
        "remote-dev": {
            "trust_class": "external-worker",
            "cwd": str(worker_cwd),
            "env": {POLICY_ENV: str(relative_policy)},
        },
    })
    monkeypatch.setenv(POLICY_ENV, str(tmp_path / "stale-policy.json"))

    check = _external_worker_commit_gate_check(doctor.run(tmp_path))

    assert check.status == "ok"
    assert check.data["ungated_agents"] == []
    assert check.data["policies"][0]["policy_path"] == str(relative_policy)


def test_doctor_lowercase_supervisor_policy_override_disables_ambient_gate(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store = Store(tmp_path)
    store.init(["lead"])
    ambient_policy = tmp_path / "ambient-policy.json"
    _write_doctor_commit_gate_policy(
        ambient_policy,
        {"remote-dev": {"grade": "detection", "enabled": True}},
    )
    _write_doctor_supervisor(store, {
        "remote-dev": {
            "trust_class": "external-worker",
            "env": {POLICY_ENV.lower(): ""},
        },
    })
    monkeypatch.setenv(POLICY_ENV, str(ambient_policy))

    check = _external_worker_commit_gate_check(doctor.run(tmp_path))

    assert check.status == "warn"
    assert check.data["ungated_agents"] == ["remote-dev"]
    assert check.data["policies"][0]["policy_path"] == ""
    assert check.data["policies"][0]["policy_status"] == "not_owed"


def test_doctor_supervisor_missing_override_is_not_masked_by_valid_ambient(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store = Store(tmp_path)
    store.init(["lead"])
    ambient_policy = tmp_path / "ambient-policy.json"
    _write_doctor_commit_gate_policy(
        ambient_policy,
        {"remote-dev": {"grade": "detection", "enabled": True}},
    )
    _write_doctor_supervisor(store, {
        "remote-dev": {
            "trust_class": "external-worker",
            "cwd": str(tmp_path / "worker"),
            "env": {POLICY_ENV: str(Path("config") / "missing-policy.json")},
        },
    })
    monkeypatch.setenv(POLICY_ENV, str(ambient_policy))

    check = _external_worker_commit_gate_check(doctor.run(tmp_path))

    assert check.status == "warn"
    assert check.data["ungated_agents"] == ["remote-dev"]
    assert check.data["unusable_policy_agents"] == ["remote-dev"]


def test_doctor_supervisor_external_worker_blocked_security_policy_warns(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store = Store(tmp_path)
    store.init(["lead"])
    policy = tmp_path / "security-policy.json"
    _write_doctor_commit_gate_policy(
        policy,
        {"remote-dev": {"grade": "security", "enabled": True}},
    )
    _write_doctor_supervisor(store, {
        "remote-dev": {
            "trust_class": "external-worker",
            "env": {POLICY_ENV: str(policy)},
        },
    })
    monkeypatch.delenv(POLICY_ENV, raising=False)

    check = _external_worker_commit_gate_check(doctor.run(tmp_path))
    policy_row = check.data["policies"][0]

    assert check.status == "warn"
    assert "policy_status=blocked" in check.details
    assert check.data["ungated_agents"] == ["remote-dev"]
    assert check.data["unusable_policy_agents"] == ["remote-dev"]
    assert policy_row["policy_status"] == "blocked"


def test_doctor_supervisor_external_worker_disabled_policy_reports_inactive(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store = Store(tmp_path)
    store.init(["lead"])
    policy = tmp_path / "disabled-policy.json"
    _write_doctor_commit_gate_policy(
        policy,
        {"remote-dev": {"grade": "detection", "enabled": False}},
    )
    _write_doctor_supervisor(store, {
        "remote-dev": {
            "trust_class": "external-worker",
            "env": {POLICY_ENV: str(policy)},
        },
    })
    monkeypatch.delenv(POLICY_ENV, raising=False)

    check = _external_worker_commit_gate_check(doctor.run(tmp_path))
    policy_row = check.data["policies"][0]

    assert check.status == "warn"
    assert "policy_status=inactive" in check.details
    assert check.data["ungated_agents"] == ["remote-dev"]
    assert policy_row["policy_status"] == "inactive"


# ----- hmac check status mapping (review C*: doctor must NOT report a
# degenerate/garbage key as enabled-OK; closes doctor.py 456-472) ------

def test_doctor_hmac_reports_error_for_short_key(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    proj = tmp_path / "proj"
    Store(proj).init(["alpha", "beta"])
    badkey = tmp_path / "bad.key"           # OUTSIDE the project dir
    badkey.write_text("00", encoding="utf-8")  # valid hex, 1 byte
    monkeypatch.setenv("AGENTTALK_HMAC_KEY_FILE", str(badkey))
    report = doctor.run(proj)
    hmac = next(c for c in report.checks if c.name == "hmac")
    assert hmac.status == "error"
    assert "16 bytes" in hmac.details


def test_doctor_hmac_reports_error_for_garbage_key(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    proj = tmp_path / "proj"
    Store(proj).init(["alpha", "beta"])
    badkey = tmp_path / "bad.key"
    badkey.write_text("not hex at all", encoding="utf-8")
    monkeypatch.setenv("AGENTTALK_HMAC_KEY_FILE", str(badkey))
    report = doctor.run(proj)
    hmac = next(c for c in report.checks if c.name == "hmac")
    assert hmac.status == "error"
    assert "hex" in hmac.details


def test_doctor_hmac_reports_enabled_ok_for_good_key(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    proj = tmp_path / "proj"
    store = Store(proj)
    store.init(["alpha", "beta"])
    monkeypatch.setenv("AGENTTALK_HMAC_KEY_FILE", str(tmp_path / "good.key"))
    signing.init_key(store.project_id())   # full 32-byte key OUTSIDE project
    report = doctor.run(proj)
    hmac = next(c for c in report.checks if c.name == "hmac")
    assert hmac.status == "ok"
    assert "enabled" in hmac.details


def test_doctor_hmac_flags_key_inside_project_dir(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    proj = tmp_path / "proj"
    store = Store(proj)
    store.init(["alpha", "beta"])
    inside = proj / "inside.key"
    monkeypatch.setenv("AGENTTALK_HMAC_KEY_FILE", str(inside))
    signing.init_key(store.project_id())   # writes a valid key, but in-project
    report = doctor.run(proj)
    hmac = next(c for c in report.checks if c.name == "hmac")
    assert hmac.status == "error"
    assert "INSIDE the project" in hmac.details


def test_doctor_heartbeat_check_distinguishes_fresh_stale_missing(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Three states per agent: ok (fresh), warn (stale > 5min), warn
    (no heartbeat at all)."""
    s = Store(tmp_path)
    s.init(["fresh", "stale", "absent"])
    # fresh: just write a heartbeat now
    s.write_heartbeat("fresh")
    # stale: hand-write a heartbeat with an ancient timestamp
    (tmp_path / ".agenttalk" / "state" / "stale.heartbeat").write_text(
        "2026-05-20T22:00:00Z", encoding="utf-8"
    )
    # absent: don't write a heartbeat
    report = doctor.run(tmp_path)
    hb_by_name = {c.name: c for c in report.checks if c.name.startswith("heartbeat.")}
    assert hb_by_name["heartbeat.fresh"].status == "ok"
    assert hb_by_name["heartbeat.stale"].status == "warn"
    assert "stale" in hb_by_name["heartbeat.stale"].details
    assert hb_by_name["heartbeat.absent"].status == "warn"
    assert "no heartbeat" in hb_by_name["heartbeat.absent"].details


def test_doctor_does_not_say_never_run_for_a_damaged_heartbeat(tmp_path: Path) -> None:
    """#1207, the maintainers' read: a heartbeat file whose bytes are not text reads as no heartbeat. Doctor only knows
    that no heartbeat can be read, so it must not claim the agent never ran."""
    s = Store(tmp_path)
    s.init(["damaged"])
    (tmp_path / ".agenttalk" / "state" / "damaged.heartbeat").write_bytes(b"\xff\xfe\x00")
    details = {c.name: c for c in doctor.run(tmp_path).checks}["heartbeat.damaged"].details
    assert "no heartbeat can be read" in details
    assert "never run" not in details


def test_doctor_heartbeat_check_downgrades_on_strict_cli_child_verdict(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """#105: a fresh heartbeat is the wrapper's OWN self-report - it cannot
    notice its own CLI child dying, so `doctor` would otherwise keep calling
    it "ok". A verdict the CLI-child-or-wrapper-is-GONE predicate recognizes
    (round-2 review: matched by the CLI_CHILD_* family + named terminal set,
    not a hand list) downgrades this to `error`; any OTHER not-confirmed-
    healthy verdict (an operational state the fail-closed allowlist still
    does not call healthy) downgrades to at least `warn`, distinct from a
    genuinely healthy agent. The heartbeat detail is kept as secondary
    context, not dropped."""
    s = Store(tmp_path)
    s.init(["dead", "held", "fine"])
    s.write_heartbeat("dead")
    s.write_heartbeat("held")
    s.write_heartbeat("fine")

    def fake_observation(store, *, now_epoch, state, supervisor_config,
                         snapshot, event_limit, messages=None):
        assert snapshot is None, "#105: must never scan the OS process tree"
        return {"agents": [
            {"name": "dead", "decision": {"state": "STUCK_OR_DEAD", "action": "warn_only"}},
            {"name": "held", "decision": {"state": "CONFIG_BLOCKED", "action": "none"}},
        ]}

    monkeypatch.setattr(doctor.sup, "build_supervisor_observation", fake_observation)
    report = doctor.run(tmp_path)
    hb_by_name = {c.name: c for c in report.checks if c.name.startswith("heartbeat.")}

    assert hb_by_name["heartbeat.dead"].status == "error"
    assert "STUCK_OR_DEAD" in hb_by_name["heartbeat.dead"].details
    assert "last seen" in hb_by_name["heartbeat.dead"].details  # demoted, not dropped

    # CONFIG_BLOCKED is not in the CLI_CHILD_*/terminal "gone" family, but it
    # is ALSO not one of the two confirmed-healthy states - the fail-closed
    # default must still downgrade it, never fall through to "ok".
    assert hb_by_name["heartbeat.held"].status == "warn"
    assert "CONFIG_BLOCKED" in hb_by_name["heartbeat.held"].details

    # An agent with no strict verdict at all (unmanaged) keeps today's
    # heartbeat-only behavior - a fresh heartbeat is still "ok".
    assert hb_by_name["heartbeat.fine"].status == "ok"

    # A confirmed-dead heartbeat check must fail the whole run (exit 2).
    assert report.overall == "error"


@pytest.mark.parametrize("verdict_state", _all_planner_states())
def test_doctor_heartbeat_check_never_reports_ok_for_a_non_healthy_verdict(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    verdict_state: str,
) -> None:
    """#105 round-2/3: drive EVERY planner-emittable state through the
    doctor heartbeat check with an otherwise-perfectly-fresh heartbeat. Only
    the two states that confirm the child healthy (sup.CLI_CHILD_HEALTHY_STATES)
    may leave the check at "ok"; the gone family (minus the CLI_CHILD_STARTING
    display exception - round-3 review: it is the SAME lifecycle moment as
    LAUNCHING, not a sign of trouble) downgrades to "error"; everything else,
    known or not, downgrades to at least "warn". Parametrized over the
    extracted state list so a new state the planner grows is exercised
    automatically, not just the ones this test's author happened to think of."""
    s = Store(tmp_path)
    s.init(["alpha"])
    s.write_heartbeat("alpha")

    def fake_observation(store, *, now_epoch, state, supervisor_config,
                         snapshot, event_limit, messages=None):
        return {"agents": [
            {"name": "alpha", "decision": {"state": verdict_state, "action": "none"}},
        ]}

    monkeypatch.setattr(doctor.sup, "build_supervisor_observation", fake_observation)
    report = doctor.run(tmp_path)
    check = next(c for c in report.checks if c.name == "heartbeat.alpha")

    if sup.cli_child_verdict_is_healthy(verdict_state):
        assert check.status == "ok", (verdict_state, check)
    elif (sup.cli_child_verdict_is_gone(verdict_state)
          and not sup.cli_child_verdict_is_launching(verdict_state)):
        assert check.status == "error", (verdict_state, check)
    else:
        assert check.status == "warn", (verdict_state, check)


def test_doctor_heartbeat_check_treats_cli_child_starting_like_launching(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """round-3 review minor: CLI_CHILD_STARTING and LAUNCHING are the SAME
    lifecycle moment (an agent coming up normally), but CLI_CHILD_STARTING
    used to get "error" (it falls inside the gone family's CLI_CHILD_*
    prefix match, which the planner's own bookkeeping depends on) while
    LAUNCHING got "warn" - display-only misalignment, not a planner change."""
    s = Store(tmp_path)
    s.init(["starting", "launching"])
    s.write_heartbeat("starting")
    s.write_heartbeat("launching")

    def fake_observation(store, *, now_epoch, state, supervisor_config,
                         snapshot, event_limit, messages=None):
        return {"agents": [
            {"name": "starting", "decision": {"state": "CLI_CHILD_STARTING", "action": "none"}},
            {"name": "launching", "decision": {"state": "LAUNCHING", "action": "none"}},
        ]}

    monkeypatch.setattr(doctor.sup, "build_supervisor_observation", fake_observation)
    report = doctor.run(tmp_path)
    hb_by_name = {c.name: c for c in report.checks if c.name.startswith("heartbeat.")}

    assert hb_by_name["heartbeat.starting"].status == "warn"
    assert hb_by_name["heartbeat.launching"].status == "warn"


def test_doctor_skill_check_warns_when_target_differs(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """If a user has edited their installed skill file, doctor should
    warn (not error) and tell them to --force re-install."""
    from agenttalk import install_skills as iskl
    fake_claude = tmp_path / "fake-claude-dir"
    fake_codex = tmp_path / "fake-codex-dir"
    # First, install bundled to the fake dirs so the install is "complete"
    iskl.install(claude_dir=fake_claude, codex_dir=fake_codex)
    # Then, hand-mutate one file to simulate user edits
    (fake_claude / "agenttalk.send.md").write_text("user edits\n", encoding="utf-8")
    # Redirect doctor's default-dir lookups
    monkeypatch.setattr(iskl, "default_claude_dir", lambda: fake_claude)
    monkeypatch.setattr(iskl, "default_codex_dir", lambda: fake_codex)
    # Init so the rest of the checks run too
    Store(tmp_path).init(["alpha", "beta"])
    report = doctor.run(tmp_path)
    by_name = {c.name: c for c in report.checks}
    assert by_name["claude_skills"].status == "warn"
    assert "differ" in by_name["claude_skills"].details
    # v0.7.2: details name the file(s) so the user doesn't have to
    # re-run install-skills just to find out which.
    assert "agenttalk.send.md" in by_name["claude_skills"].details
    # v0.7.2: fix hint leads with --dry-run --force (preview) before
    # the destructive --force step.
    fix = by_name["claude_skills"].fix
    assert "--dry-run" in fix and "--force" in fix
    # v0.7.2: per-file payload available in JSON for scripting/loops.
    data = by_name["claude_skills"].data
    assert data is not None
    assert data["differs"] == ["agenttalk.send.md"]
    assert data["missing"] == []
    # claude side ships challenge, consult, handoff, lead, listen, propose,
    # send; 1 differs (we mutated send), the rest are unchanged. Derive the
    # total from the bundled source so adding a skill doesn't break this.
    from agenttalk.install_skills import SKILLS_ROOT
    bundled_claude = len(list((SKILLS_ROOT / "claude").glob("*.md")))
    assert data["total"] == bundled_claude
    assert by_name["codex_skills"].status == "ok"


def test_doctor_skill_check_errors_when_target_missing(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """If the install dir is empty (skills never installed), error."""
    from agenttalk import install_skills as iskl
    fake_claude = tmp_path / "missing-claude"
    fake_codex = tmp_path / "missing-codex"
    monkeypatch.setattr(iskl, "default_claude_dir", lambda: fake_claude)
    monkeypatch.setattr(iskl, "default_codex_dir", lambda: fake_codex)
    Store(tmp_path).init(["alpha", "beta"])
    report = doctor.run(tmp_path)
    by_name = {c.name: c for c in report.checks}
    assert by_name["claude_skills"].status == "error"
    assert by_name["codex_skills"].status == "error"
    assert "install-skills" in by_name["claude_skills"].fix


def test_doctor_codex_config_warn_when_block_missing(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """If `~/.codex/config.toml` exists but has no per-project block
    for this project, doctor warns + suggests `codex-config --enable`."""
    from agenttalk import codex_config as cxc
    cfg_path = tmp_path / "fake-codex-config.toml"
    cfg_path.write_text("model = \"gpt-5.5\"\n", encoding="utf-8")
    monkeypatch.setattr(cxc, "default_config_path", lambda: cfg_path)
    Store(tmp_path).init(["alpha", "beta"])
    report = doctor.run(tmp_path)
    by_name = {c.name: c for c in report.checks}
    cc = by_name["codex_config"]
    assert cc.status == "warn"
    assert "codex-config --enable" in cc.fix


def test_doctor_to_dict_round_trip_through_json(tmp_path: Path) -> None:
    """The --json output must be a valid serialization of the report
    and round-trip through json.loads cleanly."""
    Store(tmp_path).init(["alpha", "beta"])
    report = doctor.run(tmp_path)
    payload = report.to_dict()
    raw = json.dumps(payload)
    restored = json.loads(raw)
    assert restored["overall"] in ("ok", "warn", "error")
    assert restored["agenttalk_version"] == report.agenttalk_version
    assert len(restored["checks"]) == len(report.checks)


def test_doctor_overall_resolves_to_error_when_any_check_errors(
    tmp_path: Path,
) -> None:
    """Single error check should propagate to overall=error, even if
    other checks pass."""
    report = doctor.run(tmp_path)
    # Uninitialized projects produce exactly one error check + nothing else
    assert report.overall == "error"
    assert any(c.status == "error" for c in report.checks)

# ======================================================================
# 0.14.0 diagnostics (WP03): multi-store detection + liaison checks
# ======================================================================

def _check_by_name(report, name):
    return next(c for c in report.checks if c.name == name)


# ------------------------------------------------------- multi-store (T016)

def test_multi_store_zero_one_two(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    outer = tmp_path / "outer"
    inner = outer / "mid" / "inner"
    inner.mkdir(parents=True)
    # zero stores: quiet ok
    monkeypatch.chdir(inner)
    c = doctor._check_multi_store(inner.resolve())
    assert c.status == "ok"
    assert "no store" in c.details
    # one store: quiet ok naming it
    Store(outer).init(["alpha", "beta"])
    c = doctor._check_multi_store(outer.resolve(), cwd=inner)
    assert c.status == "ok"
    assert str(outer) in c.details
    # two stores: warn naming BOTH in walk order + remediation
    Store(inner).init(["alpha", "beta"])
    c = doctor._check_multi_store(inner.resolve(), cwd=inner)
    assert c.status == "warn"
    assert c.data["stores"] == [str(inner.resolve() / ".agenttalk"),
                                str(outer.resolve() / ".agenttalk")]
    assert "AGENTTALK_ROOT" in c.fix
    assert "deliberate" in c.fix  # fair to init --force nesting


def test_multi_store_pinned_root_note(tmp_path: Path) -> None:
    walk_target = tmp_path / "walkroot"
    pinned = tmp_path / "pinned"
    sub = walk_target / "sub"
    sub.mkdir(parents=True)
    pinned.mkdir()
    Store(walk_target).init(["alpha", "beta"])
    Store(pinned).init(["alpha", "beta"])
    c = doctor._check_multi_store(pinned.resolve(), cwd=sub)
    # one store on the walk, but the resolved root is elsewhere: ok + NOTE
    assert c.status == "ok"
    assert "pinned" in c.details
    assert str(walk_target.resolve()) in c.details


def test_multi_store_runs_even_uninitialized(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    report = doctor.run(tmp_path)
    names = [c.name for c in report.checks]
    assert "multi_store" in names
    # existing contract intact: store.initialized stays the first check
    assert names[0] == "store.initialized"


# -------------------------------------------------- operator_facing (T017)

def test_operator_facing_states(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    s = Store(tmp_path)
    s.init(["lead", "w1"])
    monkeypatch.chdir(tmp_path)

    # not configured, no escalation traffic: ok (INFO)
    c = doctor._check_operator_facing(s)
    assert c.status == "ok"
    assert "not configured" in c.details

    # not configured + escalation traffic exists: warn
    s.send(sender="w1", recipient="lead", kind="question", body="need operator",
           meta={"request_id": "esc-1", "needs_operator": "true"})
    c = doctor._check_operator_facing(s)
    assert c.status == "warn"
    assert "set-operator-facing" in c.fix

    # configured + in roster (fresh heartbeat): ok naming the liaison
    s.set_operator_facing("lead")
    s.write_heartbeat("lead")
    c = doctor._check_operator_facing(s)
    assert c.status == "ok"
    assert "lead" in c.details

    # configured + stale heartbeat: warn
    (tmp_path / ".agenttalk" / "state" / "lead.heartbeat").write_text(
        "2026-01-01T00:00:00Z", encoding="utf-8")
    c = doctor._check_operator_facing(s)
    assert c.status == "warn"
    assert "unread" in c.details

    # configured but NOT in roster: error (the only FAIL state)
    s.remove_agent("lead")
    c = doctor._check_operator_facing(s)
    assert c.status == "error"
    assert "'lead'" in c.details


def test_operator_facing_warns_when_liaison_never_listened(tmp_path: Path) -> None:
    """A configured liaison that has NEVER listened (no heartbeat) is exactly
    the unread-escalations risk this check exists to catch — it must WARN, not
    report OK (review)."""
    s = Store(tmp_path)
    s.init(["lead", "w1"])
    s.set_operator_facing("lead")  # configured, but no heartbeat ever written
    c = doctor._check_operator_facing(s)
    assert c.status == "warn"
    assert "has no readable heartbeat yet" in c.details  # #1005: what is known, not "has never listened"


def _write_stale_heartbeat(store: Store, agent: str = "lead") -> None:
    (store.state_dir / f"{agent}.heartbeat").write_text(
        "2026-01-01T00:00:00Z", encoding="utf-8")


def _write_claude_post_tool_hook(root: Path, command: str) -> None:
    settings = root / ".claude" / "settings.json"
    settings.parent.mkdir(parents=True, exist_ok=True)
    settings.write_text(json.dumps({"hooks": {"PostToolUse": [
        {"matcher": "*", "hooks": [{"type": "command", "command": command}]},
    ]}}), encoding="utf-8")


def test_operator_facing_missing_heartbeat_no_hook_suggests_interactive_install(
    tmp_path: Path,
) -> None:
    s = Store(tmp_path)
    s.init(["lead", "w1"])
    s.set_operator_facing("lead")

    c = doctor._check_operator_facing(s)

    assert c.status == "warn"
    assert "has no readable heartbeat yet" in c.details  # #1005: what is known, not "has never listened"
    assert "interactive-for lead" in c.fix
    assert "wait --for lead" in c.fix


def test_operator_facing_stale_neutral_hook_mentions_agenttalk_self(
    tmp_path: Path,
) -> None:
    s = Store(tmp_path)
    s.init(["lead", "w1"])
    s.set_operator_facing("lead")
    _write_stale_heartbeat(s)
    _write_claude_post_tool_hook(tmp_path, "agenttalk heartbeat --hook")

    c = doctor._check_operator_facing(s)

    assert c.status == "warn"
    assert "neutral" in c.details
    assert "AGENTTALK_SELF" in c.fix
    assert "interactive-for lead" in c.fix


def test_operator_facing_stale_wrong_fallback_warns_wrong_identity(
    tmp_path: Path,
) -> None:
    s = Store(tmp_path)
    s.init(["lead", "w1"])
    s.set_operator_facing("lead")
    _write_stale_heartbeat(s)
    _write_claude_post_tool_hook(tmp_path, "agenttalk heartbeat --hook --fallback-for w1")

    c = doctor._check_operator_facing(s)

    assert c.status == "warn"
    assert "wrong identity" in c.details
    assert "interactive-for lead" in c.fix


def test_operator_facing_stale_matching_fallback_is_soft_reload_hint(
    tmp_path: Path,
) -> None:
    s = Store(tmp_path)
    s.init(["lead", "w1"])
    s.set_operator_facing("lead")
    _write_stale_heartbeat(s)
    _write_claude_post_tool_hook(tmp_path, "agenttalk heartbeat --hook --fallback-for lead")

    c = doctor._check_operator_facing(s)

    assert c.status == "warn"
    assert "fallback hook is installed" in c.details
    assert "reload" in c.fix


def test_operator_facing_fresh_suppresses_interactive_hook_warning(
    tmp_path: Path,
) -> None:
    s = Store(tmp_path)
    s.init(["lead", "w1"])
    s.set_operator_facing("lead")
    s.write_heartbeat("lead")
    _write_claude_post_tool_hook(tmp_path, "agenttalk heartbeat --hook")

    c = doctor._check_operator_facing(s)

    assert c.status == "ok"


def test_operator_facing_managed_or_wrapped_suppresses_interactive_hook_warning(
    tmp_path: Path,
) -> None:
    managed = Store(tmp_path / "managed")
    managed.init(["lead", "w1"])
    managed.set_operator_facing("lead")
    managed.set_managed_lead_loop("lead")
    assert doctor._check_operator_facing(managed).status == "ok"

    wrapped = Store(tmp_path / "wrapped")
    wrapped.init(["lead", "w1"])
    wrapped.set_operator_facing("lead")
    (wrapped.dir / "supervisor.json").write_text(
        json.dumps({"agents": {"lead": {"wrapped": True}}}), encoding="utf-8")
    assert doctor._check_operator_facing(wrapped).status == "ok"


def test_operator_facing_unreadable_hook_settings_warns_without_traceback(
    tmp_path: Path,
) -> None:
    s = Store(tmp_path)
    s.init(["lead", "w1"])
    s.set_operator_facing("lead")
    settings = tmp_path / ".claude" / "settings.json"
    settings.parent.mkdir(parents=True, exist_ok=True)
    settings.write_text("{not json", encoding="utf-8")

    c = doctor._check_operator_facing(s)

    assert c.status == "warn"
    assert "settings.json" in c.details
    assert "Traceback" not in c.details


def test_operator_facing_sole_lead_missing_heartbeat_uses_interactive_hint(
    tmp_path: Path,
) -> None:
    s = Store(tmp_path)
    s.init(["lead", "w1"])
    s.set_role("lead", "lead")

    c = doctor._check_operator_facing(s)

    assert c.status == "warn"
    assert "sole lead" in c.details
    assert "interactive-for lead" in c.fix


# ----- devkit (dev-discipline pack) doctor check -----------------------

def _point_devkit_at(monkeypatch: pytest.MonkeyPatch, cl: Path, cx: Path) -> None:
    monkeypatch.setattr(iskl, "default_claude_skills_dir", lambda: cl)
    monkeypatch.setattr(iskl, "default_codex_skills_dir", lambda: cx)


def test_doctor_devkit_absent_is_ok_with_hint(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Full absence is OK (the pack is opt-out via --no-devkit) but surfaced
    with the install hint — not silently passed."""
    proj = tmp_path / "proj"
    Store(proj).init(["alpha", "beta"])
    _point_devkit_at(monkeypatch, tmp_path / "cl", tmp_path / "cx")
    dk = next(c for c in doctor.run(proj).checks if c.name == "devkit_skills")
    assert dk.status == "ok"
    assert "not installed" in dk.details and "install-skills" in dk.details


def test_doctor_devkit_in_sync_is_ok(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    proj = tmp_path / "proj"
    Store(proj).init(["alpha", "beta"])
    cl, cx = tmp_path / "cl", tmp_path / "cx"
    _point_devkit_at(monkeypatch, cl, cx)
    iskl.install(claude=False, codex=False, devkit=True,
                 claude_skills_dir=cl, codex_skills_dir=cx)
    dk = next(c for c in doctor.run(proj).checks if c.name == "devkit_skills")
    assert dk.status == "ok"
    assert "in sync" in dk.details


def test_doctor_devkit_partial_warns(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    proj = tmp_path / "proj"
    Store(proj).init(["alpha", "beta"])
    cl, cx = tmp_path / "cl", tmp_path / "cx"
    _point_devkit_at(monkeypatch, cl, cx)
    iskl.install(claude=False, codex=False, devkit=True,
                 claude_skills_dir=cl, codex_skills_dir=cx)
    (cl / "craft-code" / "SKILL.md").unlink()  # incomplete: one file gone
    dk = next(c for c in doctor.run(proj).checks if c.name == "devkit_skills")
    assert dk.status == "warn"
    assert "missing" in dk.details
    assert "--devkit-only" in (dk.fix or "")


def test_doctor_devkit_stale_warns(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    proj = tmp_path / "proj"
    Store(proj).init(["alpha", "beta"])
    cl, cx = tmp_path / "cl", tmp_path / "cx"
    _point_devkit_at(monkeypatch, cl, cx)
    iskl.install(claude=False, codex=False, devkit=True,
                 claude_skills_dir=cl, codex_skills_dir=cx)
    (cl / "review-code" / "SKILL.md").write_text("local edit\n", encoding="utf-8")
    dk = next(c for c in doctor.run(proj).checks if c.name == "devkit_skills")
    assert dk.status == "warn"
    assert "differ" in dk.details
    assert "--force" in (dk.fix or "")


def test_operator_facing_no_enforcement_language(tmp_path: Path) -> None:
    # C-007: diagnostics phrase routing/visibility facts, never enforcement.
    s = Store(tmp_path)
    s.init(["lead", "w1"])
    s.set_operator_facing("lead")
    for _ in range(2):  # configured pass, then unset pass
        c = doctor._check_operator_facing(s)
        text = (c.details + " " + c.fix).lower()
        assert "enforce" not in text
        s.set_operator_facing(None)


# ------------------------------------------- root-first contract (T016)

def test_doctor_json_root_is_first_key(tmp_path: Path) -> None:
    Store(tmp_path).init(["alpha", "beta"])
    d = doctor.run(tmp_path).to_dict()
    assert next(iter(d)) == "project_root"


def test_doctor_human_output_first_line_is_root(
    tmp_path: Path, capsys: pytest.CaptureFixture, monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Doctor's EXIT CODE reflects host-environment health (installed
    # skills, codex config), which varies by machine — CI runners have
    # none of it. These tests assert the OUTPUT CONTRACT, so they pin the
    # environment to a deterministic broken-skills state (rc == 2) and
    # assert the root-first shape regardless. (v0.14.0 CI regression: the
    # original assertion `rc == 0` only held on hosts with skills
    # installed.)
    from agenttalk import cli
    from agenttalk import install_skills as iskl
    monkeypatch.setattr(iskl, "default_claude_dir", lambda: tmp_path / "no-claude")
    monkeypatch.setattr(iskl, "default_codex_dir", lambda: tmp_path / "no-codex")
    Store(tmp_path).init(["alpha", "beta"])
    rc = cli.main(["--root", str(tmp_path), "doctor"])
    assert rc == 2  # deterministic: skills missing -> overall error
    first_line = capsys.readouterr().out.splitlines()[0]
    assert first_line == f"root: {tmp_path.resolve()}"


def test_doctor_json_cli_first_key_is_root(
    tmp_path: Path, capsys: pytest.CaptureFixture, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from agenttalk import cli
    from agenttalk import install_skills as iskl
    monkeypatch.setattr(iskl, "default_claude_dir", lambda: tmp_path / "no-claude")
    monkeypatch.setattr(iskl, "default_codex_dir", lambda: tmp_path / "no-codex")
    Store(tmp_path).init(["alpha", "beta"])
    rc = cli.main(["--root", str(tmp_path), "doctor", "--json"])
    assert rc == 2  # deterministic: skills missing -> overall error
    out = capsys.readouterr().out
    # json.dumps preserves insertion order: the first emitted key is the root
    first_key = out.splitlines()[1].strip().split(":")[0].strip('" ')
    assert first_key == "project_root"


# ------------------------------------------- store hygiene (0.15.0, T012)

def test_store_hygiene_states(tmp_path: Path) -> None:
    s = Store(tmp_path)
    s.init(["alpha", "beta"])
    # clean
    c = doctor._check_store_hygiene(s)
    assert c.status == "ok" and c.data == {"invalid": 0, "quarantined": 0, "idless_rescinds": []}
    # invalid present: warn, --dry-run named FIRST in the fix
    (tmp_path / ".agenttalk" / "messages" / "junk.json").write_text(
        "{not json", encoding="utf-8")
    c = doctor._check_store_hygiene(s)
    assert c.status == "warn"
    # #1271: the shared steps
    assert c.fix.index("--dry-run") < c.fix.index("If it worked, run agenttalk prune --invalid")
    assert c.data["invalid"] == 1
    # quarantined only: ok + informational count
    s.quarantine_invalid()
    c = doctor._check_store_hygiene(s)
    assert c.status == "ok"
    assert c.data == {"invalid": 0, "quarantined": 1, "idless_rescinds": []}
    assert "recoverable" in c.details
    # NOTE: no doctor EXIT-CODE assertions on an unpinned host (the
    # 0.14.0 red-matrix CI lesson) - this test pins nothing because it
    # asserts check objects, never process exits.


def test_store_hygiene_wired_into_run(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    Store(tmp_path).init(["alpha", "beta"])
    monkeypatch.chdir(tmp_path)
    names = [c.name for c in doctor.run(tmp_path).checks]
    assert "store_hygiene" in names


def test_store_hygiene_combined_invalid_and_quarantined(tmp_path: Path) -> None:
    # the "both" state from the WP matrix: live invalid AND quarantined
    s = Store(tmp_path)
    s.init(["alpha", "beta"])
    (tmp_path / ".agenttalk" / "messages" / "first.json").write_text(
        "{not json", encoding="utf-8")
    s.quarantine_invalid()
    (tmp_path / ".agenttalk" / "messages" / "second.json").write_text(
        "{also not json", encoding="utf-8")
    c = doctor._check_store_hygiene(s)
    assert c.status == "warn"                      # live invalid dominates
    assert c.data == {"invalid": 1, "quarantined": 1, "idless_rescinds": []}
    assert "already quarantined" in c.details      # both facts surfaced
    assert "--dry-run" in c.fix


# ===================================================== #19 Phase A (WP04/T019)
# Identity registry hygiene check.

def _find(report, name):
    return next(c for c in report.checks if c.name == name)


def test_identity_registry_ok_with_no_retired(tmp_path: Path) -> None:
    Store(tmp_path).init(["alpha", "beta"])
    c = _find(doctor.run(tmp_path), "identity_registry")
    assert c.status == "ok"
    assert c.data == {"active": 2, "retired": 0}


def test_identity_registry_counts_after_retire_and_rename(tmp_path: Path) -> None:
    s = Store(tmp_path)
    s.init(["alpha", "beta", "gamma"])
    s.retire_agent("gamma")                 # tombstone, renamed_to=None
    s.rename_agent("beta", "beta2")         # tombstone beta->beta2 (in roster)
    c = _find(doctor.run(tmp_path), "identity_registry")
    assert c.status == "ok"                 # beta2 IS active -> lineage resolves
    assert c.data["active"] == 2 and c.data["retired"] == 2


def test_identity_registry_warns_on_dangling_lineage(tmp_path: Path) -> None:
    s = Store(tmp_path)
    s.init(["alpha", "beta"])
    s.rename_agent("beta", "beta2")         # beta -> beta2 (active)
    s.remove_agent("beta2")                 # force-remove beta2: lineage dangles
    c = _find(doctor.run(tmp_path), "identity_registry")
    assert c.status == "warn"
    assert "dangling" in c.details and "beta->beta2" in c.details
    assert c.data["dangling"] == ["beta->beta2"]


def test_doctor_does_not_crash_on_active_retired_overlap(tmp_path: Path) -> None:
    # #19 / Codex WP04: a corrupt config (a name in BOTH agents and retired)
    # makes load_config raise. doctor must REPORT it (init check error), not
    # crash — config-dependent checks are gated on the init check.
    import json as _json
    s = Store(tmp_path)
    s.init(["alpha", "beta"])
    cfgp = tmp_path / ".agenttalk" / "config.json"
    cfg = _json.loads(cfgp.read_text(encoding="utf-8"))
    cfg["retired"] = [{"name": "beta", "retired_at": "2026-01-01T00:00:00Z",
                       "renamed_to": None, "reason": None}]  # beta is ALSO active
    cfgp.write_text(_json.dumps(cfg), encoding="utf-8")
    report = doctor.run(tmp_path)                 # must NOT raise
    assert report.overall == "error"
    init = _find(report, "store.initialized")
    assert init.status == "error" and "BOTH" in init.details
    # the config-dependent checks were skipped (no crash)
    assert not any(c.name == "identity_registry" for c in report.checks)


# ===================================== 0.18.0 (WP04): active-waiters advisory

def test_doctor_active_waiters_reports_live_marker(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """FR-009: doctor names an agent with a LIVE `.waiting` marker (PID +
    advisory), never errors, and frames it as the current owner — not a
    complete duplicate check."""
    s = Store(tmp_path)
    s.init(["alpha", "beta"])
    s.write_waiting("alpha", {"agent": "alpha", "pid": 4242,
                              "deadline_epoch": None})
    monkeypatch.setattr("agenttalk.store._process_alive",
                        lambda pid: pid == 4242)
    report = doctor.run(tmp_path)
    aw = next(c for c in report.checks if c.name == "active_waiters")
    assert aw.status == "ok"               # the advisory itself never errors
    assert "alpha (PID 4242)" in aw.details
    assert aw.data["live_waiters"] == [{"agent": "alpha", "pid": 4242}]
    # NOTE: report.overall is environment-dependent (other checks — skills,
    # codex-config — may warn/error on a bare CI checkout). What FR-009 owns
    # is that THIS check is advisory-only (status ok), asserted above.


def test_doctor_active_waiters_absent_when_no_live_marker(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The advisory is ABSENT (no `active_waiters` check at all) when nobody
    is actively waiting — no marker or a dead marker."""
    s = Store(tmp_path)
    s.init(["alpha", "beta"])
    # (a) no marker at all
    report = doctor.run(tmp_path)
    assert all(c.name != "active_waiters" for c in report.checks)
    # (b) a marker whose pid is dead → still absent
    s.write_waiting("alpha", {"agent": "alpha", "pid": 4242,
                              "deadline_epoch": None})
    monkeypatch.setattr("agenttalk.store._process_alive", lambda pid: False)
    report = doctor.run(tmp_path)
    assert all(c.name != "active_waiters" for c in report.checks)


def test_doctor_active_waiters_malformed_marker_no_crash(tmp_path: Path) -> None:
    """A corrupt `.waiting` file reads as no waiter — doctor never crashes and
    omits the advisory."""
    s = Store(tmp_path)
    s.init(["alpha", "beta"])
    (s.state_dir / "alpha.waiting").write_text("{not json", encoding="utf-8")
    report = doctor.run(tmp_path)              # must not raise
    assert all(c.name != "active_waiters" for c in report.checks)


# --- 0.24.0: escalation-target nudge (WP01, FR-009) -----------------------

def _esc_check(report):
    return next((c for c in report.checks if c.name == "escalation_target"), None)


def test_doctor_escalation_target_warns_when_no_liaison_no_lead(tmp_path: Path) -> None:
    Store(tmp_path).init(["alpha", "beta"])
    chk = _esc_check(doctor.run(tmp_path))
    assert chk is not None and chk.status == "warn"
    assert "set-operator-facing" in chk.fix and "set-role" in chk.fix


def test_doctor_escalation_target_absent_with_liaison(tmp_path: Path) -> None:
    s = Store(tmp_path)
    s.init(["alpha", "beta"])
    s.set_operator_facing("alpha")
    assert _esc_check(doctor.run(tmp_path)) is None


def test_doctor_escalation_target_absent_with_lead(tmp_path: Path) -> None:
    s = Store(tmp_path)
    s.init(["alpha", "beta"])
    s.set_role("alpha", "lead")
    assert _esc_check(doctor.run(tmp_path)) is None


def test_doctor_escalation_target_absent_for_solo(tmp_path: Path) -> None:
    Store(tmp_path).init(["alpha"])
    assert _esc_check(doctor.run(tmp_path)) is None


# ============================ #163: task work orders ========================

def _task_avail_check(report):
    return next((c for c in report.checks if c.name == "task_kind_availability"), None)


def _declined_tasks_check(report):
    return next((c for c in report.checks if c.name == "declined_lead_tasks"), None)


def test_doctor_task_kind_availability_warns_with_no_lead_no_liaison(tmp_path: Path) -> None:
    Store(tmp_path).init(["alpha", "beta"])
    chk = _task_avail_check(doctor.run(tmp_path))
    assert chk is not None and chk.status == "warn"
    assert "no agent holds role=lead" in chk.details
    assert "set-role" in chk.fix and "set-operator-facing" in chk.fix


def test_doctor_task_kind_availability_absent_with_lead(tmp_path: Path) -> None:
    s = Store(tmp_path)
    s.init(["alpha", "beta"])
    s.set_role("alpha", "lead")
    assert _task_avail_check(doctor.run(tmp_path)) is None


def test_doctor_task_kind_availability_absent_with_liaison(tmp_path: Path) -> None:
    s = Store(tmp_path)
    s.init(["alpha", "beta"])
    s.set_operator_facing("alpha")
    assert _task_avail_check(doctor.run(tmp_path)) is None


def test_doctor_declined_lead_tasks_absent_with_no_task_threads(tmp_path: Path) -> None:
    Store(tmp_path).init(["alpha", "beta"])
    assert _declined_tasks_check(doctor.run(tmp_path)) is None


def test_doctor_declined_lead_tasks_warns_on_declined_fixture(tmp_path: Path) -> None:
    s = Store(tmp_path)
    s.init(["alpha", "beta"])
    s.set_role("alpha", "lead")
    opener = s.send(sender="alpha", recipient="beta", body="do X", kind="task",
                    subject="", meta={"request_id": "tk-fixture-1"})
    s.send(sender="beta", recipient="alpha", body="not doing this",
          kind="task-response",
          meta={"request_id": opener.meta["request_id"], "status": "declined",
                "reason": "out of scope"})
    chk = _declined_tasks_check(doctor.run(tmp_path))
    assert chk is not None and chk.status == "warn"
    assert "1 task(s) declined" in chk.details
    assert chk.data["declined"][0]["reason"] == "out of scope"
    assert chk.data["stale"] == []


def test_doctor_declined_lead_tasks_errors_on_unanswered_past_staleness(
    tmp_path: Path,
) -> None:
    from datetime import datetime, timedelta, timezone

    s = Store(tmp_path)
    s.init(["alpha", "beta"])
    s.set_role("alpha", "lead")
    s.send(sender="alpha", recipient="beta", body="do X", kind="task",
          meta={"request_id": "tk-fixture-2"})
    # Backdate the opener's own on-disk message ts well past the staleness
    # window instead of monkeypatching time - `derive_threads` computes
    # age off the message's own timestamp. Exactly one message exists at
    # this point (the opener, no response yet).
    path = next(s.messages_dir.glob("*.json"))
    raw = json.loads(path.read_text(encoding="utf-8"))
    old_ts = (datetime.now(timezone.utc) - timedelta(hours=2)).isoformat().replace(
        "+00:00", "Z")
    raw["ts"] = old_ts
    path.write_text(json.dumps(raw), encoding="utf-8")
    chk = _declined_tasks_check(doctor.run(tmp_path))
    assert chk is not None and chk.status == "error"
    assert "unanswered past" in chk.details
    assert chk.data["stale"][0]["request_id"] == "tk-fixture-2"
    assert chk.data["stale"][0]["from"] == "alpha"


# ----- 0.55.1: supervised-codex L4 observability -----------------------

def _write_supervisor(store: Store, agents: dict) -> None:
    (store.dir / "supervisor.json").write_text(
        json.dumps({"agents": agents}), encoding="utf-8")


def _fake_exe(path: Path) -> str:
    path.write_text("fake", encoding="utf-8")
    return str(path)


def _write_agenttalk_cmd(store: Store, py: str) -> None:
    p = store.dir / "bin" / "agenttalk.cmd"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(f'@echo off\r\nif not defined AGENTTALK_PYTHON set "AGENTTALK_PYTHON={py}"\r\n',
                 encoding="utf-8")


def _seed_codex_home(store: Store, agent: str) -> Path:
    p = store.dir / "codex-home" / agent
    p.mkdir(parents=True)
    return p


def test_doctor_supervised_codex_absent_without_supervisor_json(tmp_path: Path) -> None:
    s = Store(tmp_path)
    s.init(["worker"])
    assert doctor._check_supervised_codex(s) is None     # no supervisor.json -> additive absent


@pytest.mark.parametrize("payload", [[1, 2, 3], "not an object"])
def test_doctor_supervised_codex_ignores_non_dict_supervisor_json(tmp_path: Path, payload: object) -> None:
    s = Store(tmp_path)
    s.init(["cdx"])
    (s.dir / "supervisor.json").write_text(json.dumps(payload), encoding="utf-8")

    assert doctor._check_supervised_codex(s) is None
    report = doctor.run(tmp_path)
    assert not any(c.name == "supervised_codex" for c in report.checks)


def test_doctor_supervisor_script_guard_absent_for_new_generated_script(tmp_path: Path) -> None:
    s = Store(tmp_path)
    s.init(["worker"])
    assert cli.main(["--root", str(tmp_path), "supervise", "--init"]) == 0

    assert doctor._check_supervisor_script_guard(s) is None


def test_doctor_supervisor_script_missing_singleton_guard_warns_advisory(
    tmp_path: Path, capsys: pytest.CaptureFixture[str],
) -> None:
    s = Store(tmp_path)
    s.init(["worker"])
    (s.dir / "supervisor.ps1").write_text(
        "# agenttalk supervisor\n"
        "& $AgenttalkCmd --root $Root supervise --plan\n",
        encoding="utf-8",
    )

    chk = doctor._check_supervisor_script_guard(s)
    assert chk is not None
    assert chk.status == "warn"
    assert chk.name == "supervisor_script"
    assert "--claim-instance" in chk.details
    assert "supervise --init --force" in chk.fix

    # The full doctor exit code and overall severity describe the whole host
    # environment. On a clean CI runner, unrelated missing skill installs may
    # make the process exit ERROR; this test only owns the advisory check above.
    cli.main(["--root", str(tmp_path), "doctor"])
    out = capsys.readouterr().out
    assert "supervisor_script" in out


def test_doctor_supervised_codex_ok_requires_full_env_mirror(tmp_path: Path) -> None:
    s = Store(tmp_path)
    s.init(["cdx"])
    codex = _fake_exe(tmp_path / "codex.exe")
    py = _fake_exe(tmp_path / "python.exe")
    cwd = tmp_path / "work"
    cwd.mkdir()
    (tmp_path / "src" / "agenttalk").mkdir(parents=True)
    (tmp_path / "src" / "agenttalk" / "__init__.py").write_text("", encoding="utf-8")
    home = _seed_codex_home(s, "cdx")
    _write_agenttalk_cmd(s, py)
    _write_supervisor(s, {"cdx": {"cli": "codex",
                                  "cwd": str(cwd),
                                  "launch": {"windows_file": codex}}})
    calls: list[dict] = []

    def runner(exe, args, timeout, call_cwd, env):
        assert timeout == 5.0
        calls.append({"exe": exe, "args": args, "cwd": call_cwd, "env": env})
        assert args != ["sandbox", "--help"]
        if args == ["--version"]:
            return (0, "codex-cli 0.142.3\n")
        if args == ["-I", "-m", "agenttalk", "--version"]:
            return (0, "agenttalk 0.55.1\n")
        raise AssertionError(args)

    chk = doctor._check_supervised_codex(s, runner=runner)
    assert chk.status == "ok"
    entry = chk.data["codex"][0]
    assert entry["base_cli"] == codex
    assert entry["version"] == "codex-cli 0.142.3"
    assert entry["agenttalk_py"] == py
    assert entry["agenttalk_py_provenance"] == "agenttalk.cmd"
    assert entry["codex_home_status"] == "existing"
    assert entry["env_mirror"] == "full"
    assert entry["sandbox_probe_status"] == "skipped"
    assert {tuple(c["args"]) for c in calls} == {
        ("--version",), ("-I", "-m", "agenttalk", "--version"),
    }
    for c in calls:
        assert c["cwd"] == cwd
        assert c["env"]["AGENTTALK_ROOT"] == str(tmp_path.resolve())
        assert c["env"]["AGENTTALK_PY"] == py
        assert c["env"]["CODEX_HOME"] == str(home)
        assert str(tmp_path / "src") not in c["env"].get("PYTHONPATH", "").split(os.pathsep)


@pytest.mark.parametrize("env_key", ["AGENTTALK_PY", "agenttalk_py", "Agenttalk_Py"])
def test_doctor_supervised_codex_agent_env_agenttalk_py_override_warns(
    tmp_path: Path, env_key: str,
) -> None:
    s = Store(tmp_path)
    s.init(["cdx"])
    codex = _fake_exe(tmp_path / "codex.exe")
    py = _fake_exe(tmp_path / "python.exe")
    missing_py = str(tmp_path / "missing-python.exe")
    _write_agenttalk_cmd(s, py)
    _seed_codex_home(s, "cdx")
    _write_supervisor(s, {"cdx": {
        "cli": "codex",
        "env": {env_key: missing_py},
        "launch": {"windows_file": codex},
    }})
    agenttalk_probe_exes: list[str] = []

    def runner(exe, args, timeout, cwd, env):
        assert env["AGENTTALK_PY"] == missing_py
        if args == ["--version"]:
            return (0, "codex-cli 0.142.3\n")
        if args == ["-I", "-m", "agenttalk", "--version"]:
            agenttalk_probe_exes.append(exe)
            return (None, "FileNotFoundError")
        raise AssertionError(args)

    chk = doctor._check_supervised_codex(s, runner=runner)
    entry = chk.data["codex"][0]
    assert chk.status == "warn"
    assert entry["agenttalk_py"] == py
    assert entry["agenttalk_probe_status"] == "warn"
    assert entry["env_mirror"] == "partial"
    assert agenttalk_probe_exes == [missing_py]
    assert "AGENTTALK_PY" in chk.details


@pytest.mark.parametrize("env_key", ["CODEX_HOME", "codex_home"])
def test_doctor_supervised_codex_agent_env_codex_home_override_warns(
    tmp_path: Path, env_key: str,
) -> None:
    s = Store(tmp_path)
    s.init(["cdx"])
    codex = _fake_exe(tmp_path / "codex.exe")
    py = _fake_exe(tmp_path / "python.exe")
    expected_home = _seed_codex_home(s, "cdx")
    override_home = tmp_path / "override-codex-home"
    override_home.mkdir()
    _write_agenttalk_cmd(s, py)
    _write_supervisor(s, {"cdx": {
        "cli": "codex",
        "env": {env_key: str(override_home)},
        "launch": {"windows_file": codex},
    }})
    seen_homes: list[str] = []

    def runner(exe, args, timeout, cwd, env):
        seen_homes.append(env["CODEX_HOME"])
        return (0, "codex-cli 0.142.3\n") if args == ["--version"] else (0, "agenttalk 0.55.1\n")

    chk = doctor._check_supervised_codex(s, runner=runner)
    entry = chk.data["codex"][0]
    assert chk.status == "warn"
    assert entry["codex_home_path"] == str(expected_home)
    assert entry["env_mirror"] == "partial"
    assert seen_homes == [str(override_home), str(override_home)]
    assert "CODEX_HOME" in chk.details


def test_doctor_supervised_codex_wrapped_probes_base_tail_and_wrapper_python(tmp_path: Path) -> None:
    s = Store(tmp_path)
    s.init(["wcdx"])
    codex = _fake_exe(tmp_path / "real-codex.exe")
    wrapper_py = _fake_exe(tmp_path / "wrapper-python.exe")
    _seed_codex_home(s, "wcdx")
    _write_supervisor(s, {"wcdx": {
        "cli": "codex", "wrapped": True,
        "launch": {"windows_file": wrapper_py,
                   "windows_args": ["-m", "agenttalk", "wrap", "--for", "wcdx",
                                    "--cli", "codex", "--loop", "--", codex,
                                    "--disable", "hooks"]}}})
    calls: list[tuple[str, tuple[str, ...]]] = []

    def runner(exe, args, timeout, cwd, env):
        calls.append((exe, tuple(args)))
        if args == ["--version"]:
            return (0, "codex-cli 0.142.3\n")
        if args == ["-I", "-m", "agenttalk", "--version"]:
            return (0, "agenttalk 0.55.1\n")
        raise AssertionError(args)

    chk = doctor._check_supervised_codex(s, runner=runner)
    assert chk.status == "ok"
    entry = chk.data["codex"][0]
    assert entry["base_cli"] == codex
    assert entry["wrapper_python"] == wrapper_py
    assert entry["agenttalk_py"] == wrapper_py
    assert entry["agenttalk_py_provenance"] == "launch.windows_file"
    assert (codex, ("--version",)) in calls
    assert (wrapper_py, ("-I", "-m", "agenttalk", "--version")) in calls


def _wrapped_codex_runner(exe, args, timeout, cwd, env):
    if args == ["--version"]:
        return (0, "codex-cli 0.142.3\n")
    if args == ["-I", "-m", "agenttalk", "--version"]:
        return (0, "agenttalk 0.58.1\n")
    raise AssertionError(args)


def _write_wrapped_codex(s: Store, tmp_path: Path) -> None:
    codex = _fake_exe(tmp_path / "real-codex.exe")
    wrapper_py = _fake_exe(tmp_path / "wrapper-python.exe")
    _seed_codex_home(s, "wcdx")
    _write_supervisor(s, {"wcdx": {
        "cli": "codex", "wrapped": True,
        "launch": {"windows_file": wrapper_py,
                   "windows_args": ["-m", "agenttalk", "wrap", "--for", "wcdx",
                                    "--cli", "codex", "--loop", "--", codex]}}})


def test_doctor_supervised_codex_errors_on_runtime_preflight_blocker(tmp_path: Path) -> None:
    """dev-3 sign-off / launch-hardening wiring: a WRAPPED supervised Codex whose
    agenttalk runtime preflight returns a blocker makes supervised_codex an ERROR
    (launch-blocking) — blocker in details + fix + data[agenttalk_runtime], entries kept."""
    s = Store(tmp_path)
    s.init(["wcdx"])
    _write_wrapped_codex(s, tmp_path)
    blocker = "agenttalk import failed: out-of-workspace source checkout"
    seen: dict = {}

    def runtime_checker(root):
        seen["root"] = root
        return blocker

    chk = doctor._check_supervised_codex(
        s, runner=_wrapped_codex_runner, runtime_checker=runtime_checker)
    assert seen["root"] == s.root                       # passed store.root
    assert chk.status == "error"                        # launch-blocking, not warn
    assert "agenttalk-runtime-preflight-FAILED" in chk.details
    assert blocker in chk.details
    assert chk.fix == blocker
    assert chk.data["agenttalk_runtime"] == blocker
    assert chk.data["codex"]                            # entries preserved for observability


def test_doctor_supervised_codex_clean_runtime_preflight_no_error(tmp_path: Path) -> None:
    """A clean runtime preflight (checker returns None) does NOT force an error — the
    check falls through to its usual ok/warn verdict."""
    s = Store(tmp_path)
    s.init(["wcdx"])
    _write_wrapped_codex(s, tmp_path)
    chk = doctor._check_supervised_codex(
        s, runner=_wrapped_codex_runner, runtime_checker=lambda root: None)
    assert chk.status != "error"


def test_doctor_supervised_codex_non_wrapped_skips_runtime_preflight(tmp_path: Path) -> None:
    """The runtime preflight only gates WRAPPED codex agents — a non-wrapped agent is
    never launch-blocked by it, and the checker is not even consulted."""
    s = Store(tmp_path)
    s.init(["cdx"])
    codex = _fake_exe(tmp_path / "codex.exe")
    py = _fake_exe(tmp_path / "python.exe")
    cwd = tmp_path / "work"
    cwd.mkdir()
    (tmp_path / "src" / "agenttalk").mkdir(parents=True)
    (tmp_path / "src" / "agenttalk" / "__init__.py").write_text("", encoding="utf-8")
    _seed_codex_home(s, "cdx")
    _write_agenttalk_cmd(s, py)
    _write_supervisor(s, {"cdx": {"cli": "codex", "cwd": str(cwd),
                                  "launch": {"windows_file": codex}}})
    called = {"n": 0}

    def runtime_checker(root):
        called["n"] += 1
        return "should-not-block-a-non-wrapped-agent"

    chk = doctor._check_supervised_codex(
        s, runner=_wrapped_codex_runner, runtime_checker=runtime_checker)
    assert called["n"] == 0                             # not consulted for a non-wrapped agent
    assert chk.status != "error"


@pytest.mark.parametrize("windows_args, expected", [
    (["-m", "agenttalk", "wrap"], "missing --"),
    (["-m", "agenttalk", "wrap", "--"], "no real CLI tail"),
    (["-m", "agenttalk", "wrap", "--", "REPLACE: codex.exe"], "REPLACE"),
    (["-m", "agenttalk", "wrap", "--", "missing-codex.exe"], "not found"),
])
def test_doctor_supervised_codex_wrapped_bad_tail_warns(
    tmp_path: Path, windows_args: list[str], expected: str,
) -> None:
    s = Store(tmp_path)
    s.init(["wcdx"])
    wrapper_py = _fake_exe(tmp_path / "wrapper-python.exe")
    _seed_codex_home(s, "wcdx")
    _write_supervisor(s, {"wcdx": {
        "cli": "codex", "wrapped": True,
        "launch": {"windows_file": wrapper_py, "windows_args": windows_args}}})

    def runner(exe, args, timeout, cwd, env):
        return (0, "agenttalk 0.55.1\n")

    chk = doctor._check_supervised_codex(s, runner=runner)
    assert chk.status == "warn"
    assert expected in chk.details
    assert chk.data["codex"][0]["base_cli_status"] == "warn"


def test_doctor_supervised_codex_wrapped_shim_tail_warns(tmp_path: Path) -> None:
    s = Store(tmp_path)
    s.init(["wcdx"])
    wrapper_py = _fake_exe(tmp_path / "wrapper-python.exe")
    shim = _fake_exe(tmp_path / "codex.cmd")
    _seed_codex_home(s, "wcdx")
    _write_supervisor(s, {"wcdx": {
        "cli": "codex", "wrapped": True,
        "launch": {"windows_file": wrapper_py,
                   "windows_args": ["-m", "agenttalk", "wrap", "--", shim]}}})

    def runner(exe, args, timeout, cwd, env):
        return (0, "agenttalk 0.55.1\n")

    chk = doctor._check_supervised_codex(s, runner=runner)
    assert chk.status == "warn"
    assert "shim" in chk.details
    assert chk.data["codex"][0]["base_cli_status"] == "warn"


def test_doctor_supervised_codex_missing_codex_home_warns_partial_env(tmp_path: Path) -> None:
    s = Store(tmp_path)
    s.init(["cdx"])
    codex = _fake_exe(tmp_path / "codex.exe")
    py = _fake_exe(tmp_path / "python.exe")
    _write_agenttalk_cmd(s, py)
    _write_supervisor(s, {"cdx": {"cli": "codex", "launch": {"windows_file": codex}}})

    def runner(exe, args, timeout, cwd, env):
        return (0, "codex-cli 0.142.3\n") if args == ["--version"] else (0, "agenttalk 0.55.1\n")

    chk = doctor._check_supervised_codex(s, runner=runner)
    entry = chk.data["codex"][0]
    assert chk.status == "warn"
    assert entry["codex_home_status"] == "missing_expected"
    assert entry["env_mirror"] == "partial"


def test_doctor_supervised_codex_fallback_python_warns_doctor_fallback(tmp_path: Path) -> None:
    s = Store(tmp_path)
    s.init(["cdx"])
    codex = _fake_exe(tmp_path / "codex.exe")
    _write_supervisor(s, {"cdx": {
        "cli": "codex", "codex_home_isolation": False,
        "launch": {"windows_file": codex}}})

    def runner(exe, args, timeout, cwd, env):
        if args == ["-I", "-m", "agenttalk", "--version"]:
            assert env["AGENTTALK_PY"] == exe
        return (0, "codex-cli 0.142.3\n") if args == ["--version"] else (0, "agenttalk 0.55.1\n")

    chk = doctor._check_supervised_codex(s, runner=runner)
    entry = chk.data["codex"][0]
    assert chk.status == "warn"
    assert entry["agenttalk_py_provenance"] == "sys.executable"
    assert entry["env_mirror"] == "doctor_fallback"


@pytest.mark.parametrize("result, expected", [
    ((0, ""), "UNVERSIONED"),
    ((7, "boom"), "failed"),
])
def test_doctor_supervised_codex_runtime_probe_failures_warn_never_error(
    tmp_path: Path, result: tuple[int, str], expected: str,
) -> None:
    s = Store(tmp_path)
    s.init(["cdx"])
    codex = _fake_exe(tmp_path / "codex.exe")
    py = _fake_exe(tmp_path / "python.exe")
    _write_agenttalk_cmd(s, py)
    _seed_codex_home(s, "cdx")
    _write_supervisor(s, {"cdx": {"cli": "codex", "launch": {"windows_file": codex}}})

    def runner(exe, args, timeout, cwd, env):
        if args == ["--version"]:
            return result
        return (0, "agenttalk 0.55.1\n")

    chk = doctor._check_supervised_codex(s, runner=runner)
    assert chk.status == "warn"
    assert "error" not in chk.status
    assert expected in chk.details


def test_doctor_config_blocked_holds_warns_separately_and_ignores_malformed(tmp_path: Path) -> None:
    s = Store(tmp_path)
    s.init(["worker", "other"])
    s.write_config_blocked_hold("worker", summary="missing native codex path")
    bad = s.config_blocked_hold_path("other")
    bad.parent.mkdir(parents=True, exist_ok=True)
    bad.write_text(json.dumps({"agent": "other", "state": "wrong"}), encoding="utf-8")

    chk = doctor._check_config_blocked_holds(s)
    assert chk.status == "warn"
    assert chk.name == "config_blocked_holds"
    assert "worker" in chk.details and "missing native codex path" in chk.details
    assert "request-restart" in chk.fix
    assert [h["agent"] for h in chk.data["holds"]] == ["worker"]
    assert any(c.name == "config_blocked_holds" for c in doctor.run(tmp_path).checks)


def test_check_codex_config_warns_on_duplicate_tables(tmp_path: Path, monkeypatch) -> None:
    """`doctor` must WARN (with a repair hint) when a codex config.toml holds duplicate
    [projects] tables — invalid TOML the codex CLI rejects — instead of returning ok as
    if the per-project block were healthy (codex-reviewer-1 P1, v0.75.3)."""
    from agenttalk import codex_config as cxc
    proj = tmp_path / "proj"
    proj.mkdir()
    cfg = tmp_path / "config.toml"
    cxc.enable_project(cfg, proj)
    block = cfg.read_text(encoding="utf-8-sig")
    cfg.write_text(block.strip("\n") + "\n\n" + block.strip("\n") + "\n", encoding="utf-8")
    monkeypatch.setattr(cxc, "default_config_path", lambda: cfg)
    chk = doctor._check_codex_config(proj)
    assert chk.status == "warn"
    assert "duplicate" in chk.details.lower()
    assert "codex-config --enable" in chk.fix


def test_check_scratch_hygiene_uses_configured_tmp_root_never_the_real_one(tmp_path: Path, monkeypatch) -> None:
    """#148 fix round: the scratch-hygiene check must scan the CONFIGURED
    tmp_root, not silently fall through to the real OS temp directory in a
    project that pins one - proves the check completes correctly and fast
    against a small, controlled tree rather than the real (potentially
    huge, unbounded) system temp root."""
    proj = tmp_path / "proj"
    (proj / ".agenttalk").mkdir(parents=True)
    fake_tmp_root = tmp_path / "fake-tmp"
    fake_tmp_root.mkdir()
    (proj / ".agenttalk" / "config.json").write_text(
        json.dumps({"agents": ["a", "b"], "scratch": {"tmp_root": str(fake_tmp_root)}}),
        encoding="utf-8",
    )
    # A real repository, so that Git's list of checkouts is known: without one it is unknown, and that warns (#901).
    subprocess.run(["git", "init", "-q", str(proj)], check=True, capture_output=True)
    # #1005: under a store fence (this test run has one) doctor does not list the checkouts at all; this is the list.
    monkeypatch.delenv("AGENTTALK_STORE_FENCE", raising=False)
    check = doctor._check_scratch_hygiene(proj)
    assert check is None  # nothing to warn about in an empty, controlled tree


def test_check_scratch_hygiene_warns_and_names_access_errors(tmp_path: Path, monkeypatch) -> None:
    """#148 fix round R2/P5: an unlistable location surfaces through the
    doctor check as a named warning, never silently swallowed (the
    original bug this check exists to prevent) and never a raised
    exception out of doctor.run()."""
    proj = tmp_path / "proj"
    (proj / ".agenttalk").mkdir(parents=True)
    fake_tmp_root = tmp_path / "fake-tmp"
    fake_tmp_root.mkdir()
    (proj / ".agenttalk" / "config.json").write_text(
        json.dumps({"agents": ["a", "b"], "scratch": {"tmp_root": str(fake_tmp_root)}}),
        encoding="utf-8",
    )

    def _raise_iterdir(self):
        raise PermissionError("simulated access denied")

    monkeypatch.setattr(Path, "iterdir", _raise_iterdir)
    result = doctor._check_scratch_hygiene(proj)
    assert result is not None
    assert result.status == "warn"
    assert "could not be listed" in result.details


def _scratch_project(tmp_path: Path) -> tuple[Path, Path, Path]:
    """A repository with an empty temp root and a scratch root holding one long-stale task folder."""
    proj, scratch, tmp_root = tmp_path / "proj", tmp_path / "scratch", tmp_path / "fake-tmp"
    task = scratch / "a" / "task"
    for folder in (proj / ".agenttalk", tmp_root, task / "deep" / "deeper"):
        folder.mkdir(parents=True)
    (proj / ".agenttalk" / "config.json").write_text(
        json.dumps({"agents": ["a"], "scratch": {"root": str(scratch), "tmp_root": str(tmp_root)}}),
        encoding="utf-8",
    )
    for args in (["init", "-q"], ["-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "-q",
                                  "--allow-empty", "-m", "c"]):
        subprocess.run(["git", "-C", str(proj), *args], check=True, capture_output=True)
    old = time.time() - 30 * 86400
    for folder in (task / "deep" / "deeper", task / "deep", task, scratch / "a"):
        os.utime(folder, (old, old))
    return proj, scratch, task


def test_check_scratch_hygiene_opens_a_task_folder_once_and_never_walks_it(tmp_path: Path, monkeypatch) -> None:
    _unfenced_1005(monkeypatch, tmp_path)  # under a store fence doctor does not ask Git for the list (#1005)
    proj, _, task = _scratch_project(tmp_path)
    opened: list[Path] = []
    real = Path.iterdir

    def _record(self):
        opened.append(self)
        return real(self)

    monkeypatch.setattr(Path, "iterdir", _record)
    assert doctor._check_scratch_hygiene(proj) is None
    assert opened.count(task) == 1
    assert [p for p in opened if task in p.parents] == []


def test_check_scratch_hygiene_still_counts_a_checkout_outside_the_scratch_root(tmp_path: Path, monkeypatch) -> None:
    _unfenced_1005(monkeypatch, tmp_path)  # under a store fence doctor does not ask Git for the list (#1005)
    proj, _, _ = _scratch_project(tmp_path)
    subprocess.run(["git", "-C", str(proj), "worktree", "add", "-q", "--detach", str(tmp_path / "outside-wt")],
                   check=True, capture_output=True)
    result = doctor._check_scratch_hygiene(proj)
    assert result is not None and result.data["outside_worktrees"] == 1


def test_check_scratch_hygiene_still_counts_a_leftover_folder_outside(tmp_path: Path) -> None:
    proj, _, _ = _scratch_project(tmp_path)
    (proj / ".review-abc").mkdir()
    result = doctor._check_scratch_hygiene(proj)
    assert result is not None and result.data["outside_candidates"] == 1


@pytest.mark.parametrize("depth", [0, 1, 2], ids=["scratch-root", "agent-folder", "task-folder"])
@pytest.mark.parametrize("recent", [False, True], ids=["old", "recent"])
def test_check_scratch_hygiene_still_names_a_folder_that_cannot_be_opened(
    tmp_path: Path, monkeypatch, depth: int, recent: bool,
) -> None:
    proj, scratch, task = _scratch_project(tmp_path)
    closed = [scratch, scratch / "a", task][depth]
    if recent:
        os.utime(closed)
    real = Path.iterdir

    def _refuse(self):
        if self == closed:
            raise PermissionError("simulated access denied")
        return real(self)

    monkeypatch.setattr(Path, "iterdir", _refuse)
    result = doctor._check_scratch_hygiene(proj)
    assert result is not None and result.status == "warn"
    assert "1 location(s) could not be listed or trusted" in result.details and str(closed) in result.details


# ---------------------------------------------------------------- #716 item 3b: no supervisor footprint, no host error

_NA_DETAILS = (
    "N/A: no PowerShell host is selected, and no supervisor setup files or continuous Codex wrapper markers were "
    "found here. The supervisor and the hang watchdog for a continuous Codex wrapper on Windows need a selected host. "
    "Scheduled-task state was not checked."
)
_NA_FIX = "If you use either feature, install PowerShell 7 if needed, then run `agenttalk supervise --select-pwsh`."
_NA_DATA = {"status": "n/a", "task_status": "unknown"}
_UNKNOWN_FILES = (
    "Cannot check the local supervisor or host-selection files; PowerShell host readiness is unknown.",
    "Check access to the store folder, then run agenttalk doctor again.",
)
_HEALTH_UNKNOWN_PREFIX = "Cannot check wrapper health records; PowerShell host readiness is unknown."
_SETUP_FILES = ["supervisor.json", "supervisor.ps1", "supervisor-task.ps1", "deadman.ps1", "bin/agenttalk.cmd"]


def _windows_with_nothing_found(monkeypatch: pytest.MonkeyPatch) -> None:
    """The Windows branch, no PowerShell 7 file anywhere, and no way for the check to run a host or a task query."""
    _windows_without_selection(monkeypatch, [])

    def never(*args, **kwargs):
        raise AssertionError("the check must not inspect a task or probe a host here")

    monkeypatch.setattr(doctor, "_inspect_selected_task", never)
    monkeypatch.setattr(doctor.supervisor_lifecycle, "select_powershell_host", never)


def _marker(store: Store, agent: str, content) -> None:
    path = store.health_path(agent)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content if isinstance(content, str) else json.dumps(content), encoding="utf-8")


def _the_selection_lock_is_counted(monkeypatch: pytest.MonkeyPatch) -> list[bool]:
    entries: list[bool] = []
    real_lock = Store._powershell_selection_lock

    @contextlib.contextmanager
    def tracked(self, *args, **kwargs):
        with real_lock(self, *args, **kwargs):
            entries.append(True)
            yield

    monkeypatch.setattr(Store, "_powershell_selection_lock", tracked)
    return entries


def test_no_store_at_all_is_na_with_an_unknown_task_and_creates_nothing(tmp_path, monkeypatch):
    _windows_with_nothing_found(monkeypatch)
    entries = _the_selection_lock_is_counted(monkeypatch)
    check = doctor._check_powershell_host(Store(tmp_path / "project"))
    assert check == doctor.Check(
        name="powershell_host", status="ok", details=_NA_DETAILS, fix=_NA_FIX, data=_NA_DATA
    )
    assert entries == [] and list(tmp_path.iterdir()) == []  # no store, no lock


def test_an_initialized_store_without_a_selection_or_a_footprint_is_na_under_the_selection_lock(tmp_path, monkeypatch):
    _windows_with_nothing_found(monkeypatch)
    store = Store(tmp_path)
    store.init(["alpha", "beta"])
    entries = _the_selection_lock_is_counted(monkeypatch)
    check = doctor._check_powershell_host(store)
    assert check == doctor.Check(
        name="powershell_host", status="ok", details=_NA_DETAILS, fix=_NA_FIX, data=_NA_DATA
    )
    assert entries == [True]
    assert check.data["task_status"] == "unknown"  # not "not_configured": nothing was asked of Windows


@pytest.mark.parametrize("selection", ["none", "unreadable-selection"])
def test_the_host_check_takes_the_selection_lock_and_no_other_ordered_lock(tmp_path, monkeypatch, selection):
    """The lock-order review of #716 item 3b, as a test: under the host selection lock (rank 50) the check reads the
    config, the markers, the setup files and the selection, and acquires no other lock of the store's order, so it is
    a leaf there and cannot invert anything."""
    from agenttalk import lock_order
    from agenttalk import powershell_host as psh

    _windows_with_nothing_found(monkeypatch)
    store = Store(tmp_path)
    store.init(["alpha", "beta"])
    _marker(store, "alpha", {"cli": "codex", "mode": "wrapper-loop"})
    if selection == "unreadable-selection":
        (store.dir / psh.SELECTION_FILENAME).write_bytes(b"{not json")
    taken: list[tuple[int, str]] = []
    real_hold = lock_order.hold

    @contextlib.contextmanager
    def recording(root, path):
        taken.append((lock_order.rank(root, path), path.name))
        with real_hold(root, path):
            yield

    monkeypatch.setattr(lock_order, "hold", recording)

    doctor._check_powershell_host(store)

    assert taken == [(50, "powershell-host.lock")]


def test_the_selection_and_the_footprint_are_looked_at_while_the_lock_is_held(tmp_path, monkeypatch):
    """A setup file that appears the moment the lock is taken is seen: the observation is made under the lock, not
    before it. (Setup-file writers are not serialized by this lock: it is a point-in-time diagnostic.)"""
    _windows_with_nothing_found(monkeypatch)
    store = Store(tmp_path)
    store.init(["alpha"])
    real_lock = Store._powershell_selection_lock

    @contextlib.contextmanager
    def lock_then_change(self, *args, **kwargs):
        with real_lock(self, *args, **kwargs):
            (self.dir / "supervisor.json").write_text("{}", encoding="utf-8")
            yield

    monkeypatch.setattr(Store, "_powershell_selection_lock", lock_then_change)
    assert doctor._check_powershell_host(store).status == "error"


@pytest.mark.parametrize("relative", _SETUP_FILES)
@pytest.mark.parametrize("initialized", [True, False], ids=["initialized", "not-initialized"])
@pytest.mark.parametrize("content", ["", "{", "{}"], ids=["empty", "malformed", "object"])
def test_any_supervisor_setup_file_keeps_the_missing_host_error(tmp_path, monkeypatch, relative, initialized, content):
    _windows_with_nothing_found(monkeypatch)
    store = Store(tmp_path)
    if initialized:
        store.init(["alpha"])
    target = store.dir / Path(relative)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(content, encoding="utf-8")
    check = doctor._check_powershell_host(store)
    assert (check.status, check.data) == ("error", {"status": "error", "task_status": "unknown"})
    assert "no PowerShell host is selected" in check.details and check.details.endswith(". Task status UNKNOWN")
    assert check.fix == doctor.psh.INSTALL_REMEDIATION


def test_a_setup_file_that_is_a_folder_or_a_dangling_link_is_still_a_footprint(tmp_path, monkeypatch):
    _windows_with_nothing_found(monkeypatch)
    store = Store(tmp_path)
    store.init(["alpha"])
    (store.dir / "supervisor.ps1").mkdir()  # something is there, whatever it is
    assert doctor._check_powershell_host(store).status == "error"


def test_a_codex_wrapper_loop_marker_keeps_the_error_and_names_every_agent(tmp_path, monkeypatch):
    _windows_with_nothing_found(monkeypatch)
    store = Store(tmp_path)
    store.init(["alpha", "beta", "gamma"])
    _marker(store, "gamma", {"cli": "codex", "mode": "wrapper-loop", "updated_at": "2001-01-01T00:00:00Z"})  # stale
    _marker(store, "alpha", {"cli": "codex", "mode": "wrapper-loop", "state": "stopped"})
    _marker(store, "beta", {"cli": "claude", "mode": "wrapper-loop"})  # a control: not a Codex loop
    check = doctor._check_powershell_host(store)
    assert (check.status, check.data) == ("error", {"status": "error", "task_status": "unknown"})
    sentence = "A continuous Codex wrapper ran here for: alpha, gamma. Its hang watchdog needs a selected host"
    assert sentence in check.details
    assert "beta" not in check.details and "no PowerShell host is selected" in check.details
    assert check.fix == doctor.psh.INSTALL_REMEDIATION and check.details.endswith(". Task status UNKNOWN")


@pytest.mark.parametrize(
    "marker",
    [{"cli": "claude", "mode": "wrapper-loop"}, {"cli": "claude", "mode": "lead-loop"},
     {"cli": "codex", "mode": "wrapper-one-shot"}, {"cli": "claude", "mode": "wrapper-one-shot"},
     {"cli": "codex", "mode": "wrapper"}, {"cli": "claude", "mode": "wrapper"}],
    ids=["claude-loop", "claude-lead-loop", "codex-one-shot", "claude-one-shot", "codex-plain", "claude-plain"],
)
def test_markers_that_do_not_need_the_host_by_default_still_give_na(tmp_path, monkeypatch, marker):
    _windows_with_nothing_found(monkeypatch)
    store = Store(tmp_path)
    store.init(["alpha"])
    _marker(store, "alpha", marker)
    assert doctor._check_powershell_host(store).details == _NA_DETAILS


@pytest.mark.parametrize("mode", ["wrapper-loop", "lead-loop"])
def test_a_codex_marker_of_a_continuous_loop_needs_the_host_the_lead_loop_included(tmp_path, monkeypatch, mode):
    """A managed Codex lead loop is a continuous --loop too: its turn watchdog is on by default for Codex and runs
    through the same wrapper drive, so without a selected host the Windows watchdog fails open."""
    _windows_with_nothing_found(monkeypatch)
    store = Store(tmp_path)
    store.init(["alpha", "beta"])
    _marker(store, "beta", {"cli": "codex", "mode": mode})
    check = doctor._check_powershell_host(store)
    assert (check.status, check.data) == ("error", {"status": "error", "task_status": "unknown"})
    assert "A continuous Codex wrapper ran here for: beta. Its hang watchdog needs a selected host" in check.details
    assert "alpha" not in check.details


@pytest.mark.parametrize(
    "content",
    ["", "{", "[]", '"codex"', "7", "null", "{}", '{"cli": "codex"}', '{"mode": "wrapper-loop"}',
     '{"cli": 7, "mode": "wrapper-loop"}', '{"cli": "codex", "mode": ["wrapper-loop"]}',
     '{"cli": "", "mode": "wrapper-loop"}', "\ufeff{}", "[" * 2000 + "]" * 2000,
     # text, but never a value the wrapper writes (health.safe_token cannot produce a space; the established values
     # are the two wrappable CLIs and the four modes the launcher sets)
     '{"cli": "codex", "mode": "bad mode"}', '{"cli": "codex", "mode": "wrapper-loops"}',
     '{"cli": "codex", "mode": "Wrapper-Loop"}', '{"cli": "gemini", "mode": "wrapper-loop"}',
     '{"cli": "Codex", "mode": "wrapper-loop"}', '{"cli": "codex ", "mode": "wrapper-loop"}'],
    ids=["empty", "truncated", "list", "string", "number", "null", "no-fields", "no-mode", "no-cli",
         "cli-not-text", "mode-not-text", "cli-empty", "bom", "deeply-nested", "mode-with-a-space", "mode-unknown",
         "mode-wrong-case", "cli-unknown", "cli-wrong-case", "cli-padded"],
)
def test_a_marker_that_cannot_be_read_as_a_marker_is_unknown_not_absent(tmp_path, monkeypatch, content):
    _windows_with_nothing_found(monkeypatch)
    store = Store(tmp_path)
    store.init(["alpha"])
    _marker(store, "alpha", content)
    check = doctor._check_powershell_host(store)
    assert (check.status, check.data) == ("error", {"status": "error", "task_status": "unknown"})
    assert check.details.startswith("Cannot check wrapper health records; PowerShell host readiness is unknown.")
    assert "alpha" in check.details
    assert check.fix == "Check the team configuration and wrapper health records, then run agenttalk doctor again."


def test_a_marker_that_cannot_be_opened_is_unknown(tmp_path, monkeypatch):
    _windows_with_nothing_found(monkeypatch)
    store = Store(tmp_path)
    store.init(["alpha"])
    store.health_path("alpha").mkdir(parents=True)  # present, and not readable as a file
    check = doctor._check_powershell_host(store)
    assert check.status == "error" and check.details.startswith("Cannot check wrapper health records")


def test_a_marker_that_exceeds_the_json_decoder_recursion_limit_is_unknown(tmp_path, monkeypatch):
    _windows_with_nothing_found(monkeypatch)
    store = Store(tmp_path)
    store.init(["alpha"])
    content = "[" * 2000 + "]" * 2000
    _marker(store, "alpha", content)
    original_loads = json.loads

    def loads_with_recursion_error(value, *args, **kwargs):
        if value == content:
            raise RecursionError("nested marker")
        return original_loads(value, *args, **kwargs)

    monkeypatch.setattr(json, "loads", loads_with_recursion_error)
    check = doctor._check_powershell_host(store)
    assert check.status == "error" and check.details.startswith(_HEALTH_UNKNOWN_PREFIX)


def test_an_unknown_marker_never_hides_a_codex_loop_marker_next_to_it(tmp_path, monkeypatch):
    _windows_with_nothing_found(monkeypatch)
    store = Store(tmp_path)
    store.init(["alpha", "beta"])
    _marker(store, "alpha", "{")
    _marker(store, "beta", {"cli": "codex", "mode": "wrapper-loop"})
    check = doctor._check_powershell_host(store)
    assert check.status == "error" and "beta" in check.details


@pytest.mark.parametrize("config", ["", "{", "[]", '{"agents": "alpha"}', '{"agents": ["bad name"]}',
                                    "[" * 2000 + "]" * 2000])
def test_a_roster_that_cannot_be_read_is_unknown_not_na(tmp_path, monkeypatch, config):
    _windows_with_nothing_found(monkeypatch)
    store = Store(tmp_path)
    store.init(["alpha"])
    store.config_path.write_text(config, encoding="utf-8")
    check = doctor._check_powershell_host(store)
    assert check.status == "error" and check.details.startswith("Cannot check wrapper health records")


def test_a_roster_that_exceeds_the_json_decoder_recursion_limit_is_unknown(tmp_path, monkeypatch):
    _windows_with_nothing_found(monkeypatch)
    store = Store(tmp_path)
    store.init(["alpha"])
    content = "[" * 2000 + "]" * 2000
    store.config_path.write_text(content, encoding="utf-8")
    original_loads = json.loads

    def loads_with_recursion_error(value, *args, **kwargs):
        if value == content:
            raise RecursionError("nested roster")
        return original_loads(value, *args, **kwargs)

    monkeypatch.setattr(json, "loads", loads_with_recursion_error)
    check = doctor._check_powershell_host(store)
    assert check.status == "error" and check.details.startswith(_HEALTH_UNKNOWN_PREFIX)


def test_a_started_store_without_a_roster_is_unknown_not_na(tmp_path, monkeypatch):
    _windows_with_nothing_found(monkeypatch)
    store = Store(tmp_path)
    store.state_dir.mkdir(parents=True)  # state is there, the config that names the roster is not
    check = doctor._check_powershell_host(store)
    assert check.status == "error" and check.details.startswith("Cannot check wrapper health records")


def test_a_present_but_malformed_selection_is_never_na(tmp_path, monkeypatch):
    _windows_with_nothing_found(monkeypatch)
    store = Store(tmp_path)
    store.init(["alpha"])
    (store.dir / "powershell-host.json").write_text("{", encoding="utf-8")
    check = doctor._check_powershell_host(store)
    assert check.status == "error" and "malformed" in check.details


def _lstat_fails_for(monkeypatch, target: Path, error: BaseException):
    real_lstat = os.lstat

    def lstat(path, *args, **kwargs):
        if os.path.normcase(str(path)) == os.path.normcase(str(target)):
            raise error
        return real_lstat(path, *args, **kwargs)

    monkeypatch.setattr(doctor.os, "lstat", lstat)


@pytest.mark.parametrize("relative", ["powershell-host.json", *_SETUP_FILES, "config.json"])
@pytest.mark.parametrize("error", [PermissionError(13, "Access is denied"), OSError(5, "Input/output error")])
def test_a_file_that_cannot_be_looked_at_is_unknown_never_absent(tmp_path, monkeypatch, relative, error):
    _windows_with_nothing_found(monkeypatch)
    store = Store(tmp_path)
    store.init(["alpha"])
    _lstat_fails_for(monkeypatch, store.dir / Path(relative), error)
    check = doctor._check_powershell_host(store)
    assert (check.status, check.data) == ("error", {"status": "error", "task_status": "unknown"})
    assert (check.details, check.fix) == _UNKNOWN_FILES


@pytest.mark.parametrize("kind", ["file", "dangling-link"])
def test_a_parent_that_is_not_a_plain_folder_makes_a_missing_child_unknown(tmp_path, monkeypatch, kind):
    """`bin` is a file, or a link whose target cannot be followed: the child under it is not reliably absent."""
    _windows_with_nothing_found(monkeypatch)
    store = Store(tmp_path)
    store.init(["alpha"])
    if kind == "file":
        (store.dir / "bin").write_text("x", encoding="utf-8")
    else:
        import stat as _stat
        import types

        real_lstat = os.lstat
        parent = os.path.normcase(str(store.dir / "bin"))

        def lstat(path, *args, **kwargs):
            if os.path.normcase(str(path)) == parent:
                return types.SimpleNamespace(st_mode=_stat.S_IFLNK, st_file_attributes=0)
            if os.path.normcase(str(path)).startswith(parent + os.sep):
                raise FileNotFoundError(2, "the link's target is not there")
            return real_lstat(path, *args, **kwargs)

        monkeypatch.setattr(doctor.os, "lstat", lstat)
    check = doctor._check_powershell_host(store)
    assert (check.details, check.fix) == _UNKNOWN_FILES


def _a_dangling_link_at(monkeypatch, folder: Path) -> None:
    """`folder` is a link whose target cannot be followed: it is there, and everything under it is "not found"."""
    import stat as _stat
    import types

    real_lstat = os.lstat
    link = os.path.normcase(str(folder))

    def lstat(path, *args, **kwargs):
        shown = os.path.normcase(str(path))
        if shown == link:
            return types.SimpleNamespace(st_mode=_stat.S_IFLNK, st_file_attributes=0)
        if shown.startswith(link + os.sep):
            raise FileNotFoundError(2, "the link's target is not there")
        return real_lstat(path, *args, **kwargs)

    monkeypatch.setattr(doctor.os, "lstat", lstat)


def test_a_marker_under_a_dangling_state_folder_is_unknown_not_absent(tmp_path, monkeypatch):
    _windows_with_nothing_found(monkeypatch)
    store = Store(tmp_path)
    store.init(["alpha", "beta"])
    _a_dangling_link_at(monkeypatch, store.state_dir)
    check = doctor._check_powershell_host(store)
    assert (check.status, check.data) == ("error", {"status": "error", "task_status": "unknown"})
    assert check.details == _HEALTH_UNKNOWN_PREFIX + " Affected: alpha, beta."
    assert check.fix == "Check the team configuration and wrapper health records, then run agenttalk doctor again."


def test_a_state_folder_that_is_a_junction_makes_a_missing_marker_unknown(tmp_path, monkeypatch):
    """A Windows junction reports as a folder, with the reparse attribute: a marker "not found" under it is not a
    reliable absence (the junction may be pointing at nothing)."""
    import stat as _stat
    import types

    _windows_with_nothing_found(monkeypatch)
    store = Store(tmp_path)
    store.init(["alpha"])
    real_lstat = os.lstat
    state = os.path.normcase(str(store.state_dir))

    def lstat(path, *args, **kwargs):
        shown = os.path.normcase(str(path))
        if shown == state:
            return types.SimpleNamespace(st_mode=_stat.S_IFDIR, st_file_attributes=0x400)
        if shown.startswith(state + os.sep):
            raise FileNotFoundError(2, "not found")
        return real_lstat(path, *args, **kwargs)

    monkeypatch.setattr(doctor.os, "lstat", lstat)
    check = doctor._check_powershell_host(store)
    assert check.status == "error" and check.details.startswith(_HEALTH_UNKNOWN_PREFIX)


def test_a_state_folder_that_cannot_be_looked_at_makes_the_markers_unknown(tmp_path, monkeypatch):
    _windows_with_nothing_found(monkeypatch)
    store = Store(tmp_path)
    store.init(["alpha"])
    _lstat_fails_for(monkeypatch, store.state_dir, PermissionError(13, "Access is denied"))
    check = doctor._check_powershell_host(store)
    assert check.status == "error" and check.details.startswith(_HEALTH_UNKNOWN_PREFIX)


def test_the_files_under_a_dangling_store_folder_are_unknown_not_absent(tmp_path, monkeypatch):
    """The store folder itself is a link that cannot be followed: no file under it is reliably absent, so the config,
    the selection and the setup files are all unknown (never "not set up, so N/A")."""
    _windows_with_nothing_found(monkeypatch)
    store = Store(tmp_path)
    store.init(["alpha"])
    _a_dangling_link_at(monkeypatch, store.dir)
    check = doctor._check_powershell_host(store)
    assert (check.details, check.fix) == _UNKNOWN_FILES


def test_a_missing_parent_is_a_reliable_absence(tmp_path, monkeypatch):
    _windows_with_nothing_found(monkeypatch)
    store = Store(tmp_path)
    store.init(["alpha"])
    assert not (store.dir / "bin").exists()
    assert doctor._check_powershell_host(store).details == _NA_DETAILS


def test_na_keeps_the_found_file_advice_when_a_powershell_is_found_and_does_not_run_it(tmp_path, monkeypatch):
    found = tmp_path / "pf dir" / "PowerShell" / "7" / "pwsh.exe"
    found.parent.mkdir(parents=True)
    found.write_bytes(b"")
    _windows_without_selection(monkeypatch, [str(found)])
    check = doctor._check_powershell_host(Store(tmp_path / "project"))
    assert (check.status, check.details, check.data) == ("ok", _NA_DETAILS, _NA_DATA)
    assert f"found at {found}" in check.fix
    assert "`agenttalk supervise --select-pwsh` to check and select it" in check.fix
    assert "the supervisor and the hang watchdog of a continuous Codex wrapper use the selected host" in check.fix


def test_the_non_windows_answer_is_unchanged(tmp_path, monkeypatch):
    monkeypatch.setattr(doctor.sys, "platform", "linux")
    check = doctor._check_powershell_host(Store(tmp_path / "project"))
    assert check == doctor.Check(
        name="powershell_host",
        status="ok",
        details="N/A: generated PowerShell supervisor and Scheduled Tasks are Windows-only",
        data={"status": "n/a", "task_status": "n/a"},
    )


def test_the_doctor_command_reports_na_and_still_errors_on_a_root_with_no_store(tmp_path, monkeypatch, capsys):
    host_check = doctor._check_powershell_host

    def check_as_windows(store):
        with monkeypatch.context() as host_patch:
            _windows_with_nothing_found(host_patch)
            return host_check(store)

    monkeypatch.setattr(doctor, "_check_powershell_host", check_as_windows)
    monkeypatch.setattr(iskl, "default_claude_dir", lambda: tmp_path / "no-claude")
    monkeypatch.setattr(iskl, "default_codex_dir", lambda: tmp_path / "no-codex")
    Store(tmp_path / "team").init(["alpha"])
    capsys.readouterr()
    code = cli.main(["--root", str(tmp_path / "team"), "doctor", "--json"])
    report = json.loads(capsys.readouterr().out)
    host = next(item for item in report["checks"] if item["name"] == "powershell_host")
    assert host == {"name": "powershell_host", "status": "ok", "details": _NA_DETAILS, "fix": _NA_FIX,
                    "data": _NA_DATA}
    assert code in (0, 2) and set(report) >= {"project_root", "overall", "checks"}  # other checks are the machine's
    # a root with no store at all: the separate store check still errors, and nothing is created
    empty = tmp_path / "empty-root"
    empty.mkdir()
    capsys.readouterr()
    assert cli.main(["--root", str(empty), "doctor", "--json"]) == 2
    report = json.loads(capsys.readouterr().out)
    assert report["overall"] == "error"
    assert next(i for i in report["checks"] if i["name"] == "powershell_host")["details"] == _NA_DETAILS
    assert list(empty.iterdir()) == []


# ---------------------------------------------------------------------------------------------------------------------
# #847: retiring, renaming or force-removing a seat only edits the configuration. Its wrapper may still run, and its
# marker stays, so the roster alone cannot say that no host is needed.
# ---------------------------------------------------------------------------------------------------------------------


def _store_with_a_departed_seat(tmp_path, how: str) -> tuple[Store, str]:
    store = Store(tmp_path)
    store.init(["alpha", "beta", "gamma"])
    _marker(store, "beta", {"cli": "codex", "mode": "wrapper-loop", "state": "idle_waiting"})
    if how == "retire":
        store.retire_agent("beta", reason="test")
    elif how == "rename":
        store.rename_agent("beta", "beta2", reason="test")
    else:
        store.remove_agent("beta")
    assert "beta" not in store.load_config()["agents"]
    assert store.health_path("beta").exists()  # the marker is still there: nothing removes it
    return store, "beta"


@pytest.mark.parametrize("how", ["retire", "rename", "force-remove"])
def test_a_departed_seats_continuous_codex_marker_keeps_the_host_error(tmp_path, monkeypatch, how):
    _windows_with_nothing_found(monkeypatch)
    store, seat = _store_with_a_departed_seat(tmp_path, how)
    check = doctor._check_powershell_host(store)
    assert (check.status, check.data) == ("error", {"status": "error", "task_status": "unknown"})
    sentence = "A continuous Codex wrapper ran here for: beta (not on the roster). Its hang watchdog needs a selected"
    assert sentence + " host" in check.details
    assert "keeps its marker file after it is retired, renamed or removed, and its wrapper may still be running" \
        in check.details
    assert check.details.endswith(". Task status UNKNOWN") and "no PowerShell host is selected" in check.details
    # How to clear it, and only what is true: a marker is advisory, a running wrapper writes it again.
    assert "If no wrapper runs for that seat any more, remove its marker file, state/<seat>.health.json" in check.fix
    assert "a wrapper that is still running writes it again" in check.fix
    assert "but health writes are best effort and can be delayed" in check.fix  # not a prompt or sure rewrite
    assert check.fix.startswith(doctor.psh.INSTALL_REMEDIATION)


def test_removing_the_departed_seats_marker_clears_the_error(tmp_path, monkeypatch):
    """The advice is true: with the marker gone and no wrapper for it, the check is N/A again."""
    _windows_with_nothing_found(monkeypatch)
    store, seat = _store_with_a_departed_seat(tmp_path, "retire")
    assert doctor._check_powershell_host(store).status == "error"
    store.health_path(seat).unlink()
    assert doctor._check_powershell_host(store).details == _NA_DETAILS


def test_a_departed_seat_and_a_roster_seat_are_both_named_and_only_the_departed_one_is_marked(tmp_path, monkeypatch):
    _windows_with_nothing_found(monkeypatch)
    store, _seat = _store_with_a_departed_seat(tmp_path, "retire")
    _marker(store, "alpha", {"cli": "codex", "mode": "lead-loop"})
    check = doctor._check_powershell_host(store)
    assert "ran here for: alpha, beta (not on the roster). Its hang watchdog" in check.details


@pytest.mark.parametrize(
    "marker",
    [{"cli": "claude", "mode": "wrapper-loop"}, {"cli": "claude", "mode": "lead-loop"},
     {"cli": "codex", "mode": "wrapper-one-shot"}, {"cli": "codex", "mode": "wrapper"}],
    ids=["claude-loop", "claude-lead-loop", "codex-one-shot", "codex-plain"],
)
def test_a_departed_seats_marker_that_needs_no_host_still_gives_na(tmp_path, monkeypatch, marker):
    _windows_with_nothing_found(monkeypatch)
    store, seat = _store_with_a_departed_seat(tmp_path, "retire")
    _marker(store, seat, marker)
    assert doctor._check_powershell_host(store).details == _NA_DETAILS


@pytest.mark.parametrize("content", ["{", "[]", "", '{"cli": "gemini", "mode": "wrapper-loop"}', "\ufeff{}"],
                         ids=["truncated", "list", "empty", "cli-unknown", "bom"])
def test_a_departed_seats_marker_that_cannot_be_read_is_could_not_check_and_names_the_seat(
    tmp_path, monkeypatch, content
):
    _windows_with_nothing_found(monkeypatch)
    store, seat = _store_with_a_departed_seat(tmp_path, "retire")
    _marker(store, seat, content)
    check = doctor._check_powershell_host(store)
    assert (check.status, check.data) == ("error", {"status": "error", "task_status": "unknown"})
    assert check.details.startswith(_HEALTH_UNKNOWN_PREFIX)
    assert "Affected: beta (not on the roster)." in check.details
    assert check.fix == "Check the team configuration and wrapper health records, then run agenttalk doctor again."


def test_a_departed_seats_marker_that_is_a_folder_or_a_link_is_not_followed_and_is_unknown(tmp_path, monkeypatch):
    _windows_with_nothing_found(monkeypatch)
    store, seat = _store_with_a_departed_seat(tmp_path, "retire")
    store.health_path(seat).unlink()
    store.health_path(seat).mkdir()  # not a plain file
    check = doctor._check_powershell_host(store)
    assert check.details.startswith(_HEALTH_UNKNOWN_PREFIX) and "beta (not on the roster)" in check.details
    store.health_path(seat).rmdir()
    target = tmp_path / "elsewhere.json"
    target.write_text(json.dumps({"cli": "claude", "mode": "wrapper-loop"}), encoding="utf-8")  # a harmless target
    try:
        os.symlink(target, store.health_path(seat))
    except (OSError, NotImplementedError):
        pytest.skip("this account cannot make a symbolic link")
    check = doctor._check_powershell_host(store)
    assert check.details.startswith(_HEALTH_UNKNOWN_PREFIX)  # the link is not opened, whatever it points at


def test_files_in_the_state_folder_that_are_not_a_marker_name_are_ignored(tmp_path, monkeypatch):
    _windows_with_nothing_found(monkeypatch)
    store = Store(tmp_path)
    store.init(["alpha"])
    loop = json.dumps({"cli": "codex", "mode": "wrapper-loop"})
    for name in ("ghost.health.json.tmp", ".ghost.health.json", "ghost.health", "ghost.json", "notes.txt",
                 "has space.health.json", "-leading.health.json", ".health.json", "ghost.heartbeat"):
        (store.state_dir / name).write_text(loop, encoding="utf-8")  # a loop's content, but not a marker's name
    (store.state_dir / "alpha.health.json").write_text(
        json.dumps({"cli": "claude", "mode": "wrapper"}), encoding="utf-8")  # a roster marker, read as before
    assert doctor._check_powershell_host(store).details == _NA_DETAILS


def test_a_marker_that_differs_from_a_roster_name_only_in_case_is_the_roster_seats(tmp_path, monkeypatch):
    """On a case-insensitive disk it is the same file the roster scan already read; it is not a departed seat."""
    _windows_with_nothing_found(monkeypatch)
    store = Store(tmp_path)
    store.init(["alpha"])
    (store.state_dir / "Alpha.health.json").write_text(
        json.dumps({"cli": "claude", "mode": "wrapper"}), encoding="utf-8")
    assert "(not on the roster)" not in doctor._check_powershell_host(store).details


def test_more_departed_markers_than_the_limit_is_could_not_check(tmp_path, monkeypatch):
    _windows_with_nothing_found(monkeypatch)
    monkeypatch.setattr(doctor, "_OFF_ROSTER_MARKER_LIMIT", 3)
    store = Store(tmp_path)
    store.init(["alpha"])
    for number in range(4):
        _marker(store, f"gone{number}", {"cli": "claude", "mode": "wrapper"})
    check = doctor._check_powershell_host(store)
    assert check.status == "error" and check.details.startswith(_HEALTH_UNKNOWN_PREFIX)
    monkeypatch.setattr(doctor, "_OFF_ROSTER_MARKER_LIMIT", 4)
    assert doctor._check_powershell_host(store).details == _NA_DETAILS  # at the limit is still read


# ------------------------------------------------------------- #1005: doctor in a new team (scratch_hygiene, liaison)
#
# A new team need not keep its team folder in a Git repository. When Git cannot list the registered checkouts, the
# warning stays (the list is unknown, never "none"), but in words a newcomer can act on: under a store fence, that the
# checkouts could not be checked within it (and Git is not asked to search above the team folder, outside the fence);
# without a fence, the conditional guidance (no "does not apply"); known failures keep their own reason. No path, raw
# Git output or secret is shown. A liaison with no readable heartbeat is told to start listening; the interactive
# Claude hook is offered only as an option. Real problems next to the new wording are still reported.

_FENCED_1005 = "the registered checkouts could not be checked within the current store fence"
_GENERIC_1005 = "Git could not list registered worktrees for this team folder"


def _team_1005(tmp_path: Path, name: str = "team", *, base: Path | None = None, git: bool = False) -> Path:
    """An initialized team store whose scratch and temp roots lie inside the team folder (so a fence at the team
    folder covers them)."""
    proj = (base or tmp_path) / name
    Store(proj).init(["lead", "w1"])
    config_path = proj / ".agenttalk" / "config.json"
    config = json.loads(config_path.read_text(encoding="utf-8"))
    for folder in ("scratch", "temp"):
        (proj / folder).mkdir()
    config["scratch"] = {"root": str(proj / "scratch"), "tmp_root": str(proj / "temp")}
    config_path.write_text(json.dumps(config), encoding="utf-8")
    if git:
        _git_1005(proj, "init", "-q")
    return proj


def _git_1005(where: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-C", str(where), "-c", "user.email=t@example.invalid", "-c", "user.name=t", *args],
        check=True,
        capture_output=True,
    )


def _fence_at_1005(monkeypatch, fence: Path, tmp_path: Path) -> Path:
    report = tmp_path / "fence-report.txt"
    monkeypatch.setenv("AGENTTALK_STORE_FENCE", str(fence))
    monkeypatch.setenv("AGENTTALK_STORE_FENCE_REPORT", str(report))
    return report


def _unfenced_1005(monkeypatch, tmp_path: Path) -> None:
    """No store fence (the test run's own is lifted for this process), and Git's search for a repository stops below
    this test's folder, so whatever lies above it cannot change the answer."""
    monkeypatch.delenv("AGENTTALK_STORE_FENCE", raising=False)
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path))


def _git_lists_1005(monkeypatch) -> list:
    """Records every `git worktree list` janitor's Git runner is asked for."""
    real, asked = janitor._run_git_checked, []

    def run_git(repo, *args, **kwargs):
        if args[:2] == ("worktree", "list"):
            asked.append(Path(repo))
        return real(repo, *args, **kwargs)

    monkeypatch.setattr(janitor, "_run_git_checked", run_git)
    return asked


def _git_answers_1005(monkeypatch, reply) -> None:
    """Git's list of checkouts answers `reply` (rc, stdout bytes, stderr bytes)."""
    real = janitor._run_git_checked

    def run_git(repo, *args, **kwargs):
        if args[:2] == ("worktree", "list"):
            return reply
        return real(repo, *args, **kwargs)

    monkeypatch.setattr(janitor, "_run_git_checked", run_git)


def _doctor_1005(proj: Path, capsys, *, json_output: bool) -> tuple[int, str, dict | None, dict | None]:
    """Full doctor: (exit code, what it printed, the scratch_hygiene check, the operator_facing check) (checks only
    with --json)."""
    rc = cli.main(["--root", str(proj), "doctor", *(["--json"] if json_output else [])])
    out = capsys.readouterr().out
    if not json_output:
        return rc, out, None, None
    report = json.loads(out)
    checks = {c["name"]: c for c in report["checks"]}
    assert rc == (2 if any(c["status"] == "error" for c in report["checks"]) else 0), report
    return rc, out, checks.get("scratch_hygiene"), checks.get("operator_facing")


def _no_leak_1005(text: str, *paths: Path) -> None:
    for path in paths:
        assert str(path) not in text, text
    for raw in ("fatal:", "not a git repository", "made-up-secret"):
        assert raw not in text, text
    assert "does not apply" not in text, text


@pytest.mark.parametrize("json_output", [False, True], ids=["plain", "json"])
def test_1005_a_fenced_fresh_team_is_told_the_check_was_limited_by_the_fence(
    tmp_path, monkeypatch, capsys, json_output
):
    proj = _team_1005(tmp_path)
    report = _fence_at_1005(monkeypatch, proj, tmp_path)
    asked = _git_lists_1005(monkeypatch)

    _rc, out, check, _ = _doctor_1005(proj, capsys, json_output=json_output)

    text = (check["details"] + " " + check["fix"]) if json_output else out
    assert _FENCED_1005 in text and "scratch folders were checked only where safe" in text, text
    assert "widen" not in text and "remove the fence" not in text, text
    if json_output:
        assert check["status"] == "warn" and check["data"]["outside_worktrees"] is None, check
        _no_leak_1005(check["details"] + check["fix"], proj)
    assert asked == [], "Git was asked to search for a repository above the team folder, outside the fence"
    assert not report.exists() or report.read_text(encoding="utf-8") == "", report.read_text(encoding="utf-8")


@pytest.mark.parametrize("layout", ["inside-a-parent-repository", "damaged-local-git-metadata"])
def test_1005_a_fenced_team_whose_git_would_be_searched_above_it_is_not_listed(tmp_path, monkeypatch, layout):
    """A parent repository above the fence, or a local `.git` Git would pass over (so it would search above it): the
    list stays unknown with the fence wording, and Git is not asked."""
    if layout == "inside-a-parent-repository":
        parent = tmp_path / "parent"
        parent.mkdir()
        _git_1005(parent, "init", "-q")
        proj = _team_1005(tmp_path, base=parent)
    else:
        proj = _team_1005(tmp_path)
        (proj / ".git").mkdir()  # empty: not a repository Git would accept
    _fence_at_1005(monkeypatch, proj, tmp_path)
    asked = _git_lists_1005(monkeypatch)

    check = doctor._check_scratch_hygiene(proj)

    assert check is not None and check.status == "warn" and _FENCED_1005 in check.details, check
    assert check.data["outside_worktrees"] is None, check.data
    assert asked == [], "Git was asked to search for a repository above the team folder, outside the fence"


@pytest.mark.parametrize("fenced", [False, True], ids=["unfenced", "fenced"])
def test_1005_a_healthy_repository_with_an_outside_worktree_is_listed_only_without_a_fence(
    tmp_path, monkeypatch, fenced
):
    """Real problem next to the fence rule (fix round 3, the maintainers' decision): without a store fence the
    repository is listed as before and a registered worktree outside the scratch root warns; under one, the listing is
    not made at all, and the warning says the checkouts could not be checked: unknown, never "none"."""
    proj = _team_1005(tmp_path, git=True)
    _git_1005(proj, "commit", "--allow-empty", "-q", "-m", "x")
    _git_1005(proj, "worktree", "add", "-q", str(proj / "side"))
    if fenced:
        _fence_at_1005(monkeypatch, proj, tmp_path)
    else:
        _unfenced_1005(monkeypatch, tmp_path)

    check = doctor._check_scratch_hygiene(proj)

    assert check is not None and check.status == "warn", check
    if fenced:
        assert _FENCED_1005 in check.details and check.data["outside_worktrees"] is None, check
    else:
        assert "1 registered worktree(s) outside the scratch root" in check.details, check.details
        assert check.data["outside_worktrees"] == 1 and _FENCED_1005 not in check.details



def _processes_started_1005(monkeypatch) -> list:
    """Records every process this Python starts, at the start itself: `subprocess.Popen` (which `subprocess.run` and
    janitor's Git runner use) and the `os` functions that start one."""
    started = []
    real_init = subprocess.Popen.__init__

    def popen_init(self, args, *rest, **kwargs):
        started.append(("Popen", args))
        return real_init(self, args, *rest, **kwargs)

    monkeypatch.setattr(subprocess.Popen, "__init__", popen_init)

    def recorder(name, real):
        def start(*args, **kwargs):
            started.append((name, args))
            return real(*args, **kwargs)

        return start

    for name in ("system", "startfile", "spawnv", "spawnve", "spawnvp", "spawnvpe", "posix_spawn", "posix_spawnp"):
        if hasattr(os, name):
            monkeypatch.setattr(os, name, recorder(name, getattr(os, name)))
    return started


def test_1005_r3_under_a_fence_the_scratch_check_starts_no_process(tmp_path, monkeypatch):
    """Fix round 3 (the maintainers' decision): under an active store fence doctor does not start Git for the
    registered-worktree listing at all, not even for a healthy repository inside the fence. Each earlier pin closed
    one pointer file Git reads after doctor's look and left the next; with no Git there is none to follow. The check
    still warns that the checkouts could not be checked (unknown, never "none")."""
    proj = _team_1005(tmp_path, git=True)
    _git_1005(proj, "commit", "--allow-empty", "-q", "-m", "x")
    _git_1005(proj, "worktree", "add", "-q", str(proj / "side"))
    report = _fence_at_1005(monkeypatch, proj, tmp_path)
    started = _processes_started_1005(monkeypatch)

    check = doctor._check_scratch_hygiene(proj)

    assert started == [], f"the scratch check started a process under the fence: {started}"
    assert check is not None and check.status == "warn" and _FENCED_1005 in check.details, check
    assert check.data["outside_worktrees"] is None, check.data
    assert not report.exists() or report.read_text(encoding="utf-8") == "", report.read_text(encoding="utf-8")

@pytest.mark.parametrize("json_output", [False, True], ids=["plain", "json"])
def test_1005_an_unfenced_fresh_team_gets_the_conditional_guidance_not_does_not_apply(
    tmp_path, monkeypatch, capsys, json_output
):
    proj = _team_1005(tmp_path)
    _unfenced_1005(monkeypatch, tmp_path)

    _rc, out, check, _ = _doctor_1005(proj, capsys, json_output=json_output)

    text = (check["details"] + " " + check["fix"]) if json_output else out
    assert _GENERIC_1005 in text, text
    assert "If the folder is not in a Git repository, there may be no team worktrees to list" in text, text
    assert "If it should be in a repository, check that Git can open it" in text, text
    if json_output:
        assert check["status"] == "warn" and check["data"]["outside_worktrees"] is None, check
        _no_leak_1005(check["details"] + check["fix"], proj)
    else:
        assert "fatal:" not in out and "not a git repository" not in out, out


def test_1005_an_unfenced_team_inside_a_parent_repository_uses_its_list(tmp_path, monkeypatch):
    """Real problem next to the new wording: a team folder inside a parent repository goes by that repository's list,
    as before (the parent's own main checkout already counts as one outside the scratch root), and a worktree
    registered outside the scratch root is counted too."""
    parent = tmp_path / "parent"
    parent.mkdir()
    _git_1005(parent, "init", "-q")
    _git_1005(parent, "commit", "--allow-empty", "-q", "-m", "x")
    proj = _team_1005(tmp_path, base=parent)
    _unfenced_1005(monkeypatch, tmp_path)
    before = doctor._check_scratch_hygiene(proj)
    assert before is not None and before.data["outside_worktrees"] == 1, before  # the parent's main checkout

    _git_1005(parent, "worktree", "add", "-q", str(tmp_path / "side"))
    check = doctor._check_scratch_hygiene(proj)

    assert check is not None and check.status == "warn", check
    assert "2 registered worktree(s) outside the scratch root" in check.details, check.details
    assert check.data["outside_worktrees"] == 2 and _GENERIC_1005 not in check.details


def test_1005_unfenced_damaged_local_git_metadata_stays_unknown(tmp_path, monkeypatch):
    proj = _team_1005(tmp_path)
    (proj / ".git").mkdir()  # empty: Git cannot open it
    _unfenced_1005(monkeypatch, tmp_path)

    check = doctor._check_scratch_hygiene(proj)

    assert check is not None and check.status == "warn" and _GENERIC_1005 in check.details, check
    assert check.data["outside_worktrees"] is None
    _no_leak_1005(check.details + check.fix, proj)


def test_1005_git_missing_says_git_could_not_be_run(tmp_path, monkeypatch):
    proj = _team_1005(tmp_path, git=True)
    _unfenced_1005(monkeypatch, tmp_path)  # the listing runs only without a store fence
    real_which = shutil.which
    monkeypatch.setattr(
        janitor.shutil, "which", lambda name, *a, **k: None if name == "git" else real_which(name, *a, **k)
    )

    check = doctor._check_scratch_hygiene(proj)

    assert check is not None and check.status == "warn" and check.data["outside_worktrees"] is None, check
    assert "could not run Git" in check.details and "it was not found" in check.details, check.details
    assert "install Git" in check.fix, check.fix
    assert _GENERIC_1005 not in check.details  # the known reason, not the generic guidance


@pytest.mark.parametrize(
    "stderr,reason,fix",
    [
        (
            b"fatal: detected dubious ownership in repository at 'C:/made-up-secret-place'\n",
            "Git reported dubious ownership of the repository",
            "safe.directory",
        ),
        (
            b"error: could not open 'C:/made-up-secret-place/x': Permission denied\n",
            "Git was denied permission to read the repository",
            "can read the repository",
        ),
    ],
    ids=["dubious-ownership", "permission"],
)
def test_1005_known_git_failures_keep_their_own_reason_without_gits_words(tmp_path, monkeypatch, stderr, reason, fix):
    proj = _team_1005(tmp_path, git=True)
    _unfenced_1005(monkeypatch, tmp_path)  # the listing runs only without a store fence
    _git_answers_1005(monkeypatch, (128, b"", stderr))

    check = doctor._check_scratch_hygiene(proj)

    assert check is not None and check.status == "warn" and check.data["outside_worktrees"] is None, check
    assert reason in check.details and fix in check.fix, check
    assert _GENERIC_1005 not in check.details
    _no_leak_1005(check.details + check.fix, proj)


@pytest.mark.parametrize(
    "reply,reason",
    [((0, b"garbage\0\0", b""), "could not be read reliably"), ((0, b"", b""), "not complete")],
    ids=["malformed", "empty"],
)
def test_1005_an_unreadable_inventory_is_never_shown_as_empty(tmp_path, monkeypatch, reply, reason):
    """Real problem next to the new wording: a listing that could not be read is unknown (null), never "none"."""
    proj = _team_1005(tmp_path, git=True)
    _unfenced_1005(monkeypatch, tmp_path)  # the listing runs only without a store fence
    _git_answers_1005(monkeypatch, reply)

    check = doctor._check_scratch_hygiene(proj)

    assert check is not None and check.status == "warn", check
    assert check.data["outside_worktrees"] is None and reason in check.details, check
    assert "0 registered worktree" not in check.details


def test_1005_a_git_override_in_the_environment_keeps_its_own_reason(tmp_path, monkeypatch):
    proj = _team_1005(tmp_path, git=True)
    _unfenced_1005(monkeypatch, tmp_path)  # the listing runs only without a store fence
    monkeypatch.setenv("GIT_DIR", str(tmp_path / "elsewhere.git"))

    check = doctor._check_scratch_hygiene(proj)

    assert check is not None and check.status == "warn" and check.data["outside_worktrees"] is None, check
    assert "GIT_DIR is set" in check.details and _GENERIC_1005 not in check.details, check.details
    assert str(tmp_path / "elsewhere.git") not in check.details


@pytest.mark.parametrize("fenced", [True, False], ids=["fenced", "unfenced"])
def test_1005_a_scratch_folder_that_cannot_be_listed_is_still_reported_next_to_the_new_wording(
    tmp_path, monkeypatch, fenced
):
    """Real problem next to the new wording (the acceptance condition): a location the scratch scan cannot list is
    still named as a warning beside the unknown-list wording, fenced or not."""
    proj = _team_1005(tmp_path)
    if fenced:
        _fence_at_1005(monkeypatch, proj, tmp_path)
    else:
        _unfenced_1005(monkeypatch, tmp_path)

    def refuse(self):
        raise PermissionError("simulated access denied")

    monkeypatch.setattr(Path, "iterdir", refuse)

    check = doctor._check_scratch_hygiene(proj)

    assert check is not None and check.status == "warn", check
    assert "could not be listed" in check.details, check.details
    assert (_FENCED_1005 if fenced else _GENERIC_1005) in check.details, check.details


# -------------------------------------------------------------------------------------- #1005: the liaison wording


def _liaison_1005(tmp_path: Path) -> Store:
    s = Store(tmp_path / "team")
    s.init(["lead", "w1"])
    s.set_operator_facing("lead")
    return s


def test_1005_a_liaison_with_no_readable_heartbeat_is_told_to_start_listening(tmp_path):
    s = _liaison_1005(tmp_path)

    c = doctor._check_operator_facing(s)

    assert c.status == "warn"
    assert "has no readable heartbeat yet" in c.details, c.details
    assert "never listened" not in c.details and "no Claude activity heartbeat hook is installed" not in c.details
    assert c.fix.startswith("start lead listening so messages can be seen"), c.fix
    assert "wait --for lead" in c.fix and "for an interactive Claude liaison" in c.fix, c.fix
    assert c.fix.index("wait --for lead") < c.fix.index("install-activity-hook"), c.fix


@pytest.mark.parametrize("json_output", [False, True], ids=["plain", "json"])
def test_1005_full_doctor_shows_the_liaison_next_step_and_keeps_its_exit(tmp_path, monkeypatch, capsys, json_output):
    s = _liaison_1005(tmp_path)

    _rc, out, _scratch, liaison = _doctor_1005(s.root, capsys, json_output=json_output)

    if json_output:
        assert liaison["status"] == "warn" and "has no readable heartbeat yet" in liaison["details"], liaison
    else:
        assert "has no readable heartbeat yet" in out and "start lead listening" in out, out


@pytest.mark.parametrize(
    "problem", ["stale", "corrupt", "pending-escalation", "unreadable-hook-settings", "wrong-hook-identity"]
)
def test_1005_a_real_liaison_problem_is_still_reported_next_to_the_new_wording(tmp_path, problem):
    s = _liaison_1005(tmp_path)
    heartbeat = s.state_dir / "lead.heartbeat"
    if problem == "stale":
        heartbeat.write_text("2026-01-01T00:00:00Z", encoding="utf-8")
    elif problem == "corrupt":
        heartbeat.write_text("not a time", encoding="utf-8")
    elif problem == "pending-escalation":
        s.send(
            sender="w1",
            recipient="lead",
            kind="question",
            body="need operator",
            meta={"request_id": "esc-1005", "needs_operator": "true"},
        )
    elif problem == "unreadable-hook-settings":
        settings = s.root / ".claude" / "settings.json"
        settings.parent.mkdir(parents=True)
        settings.write_text("{not json", encoding="utf-8")
    else:
        _write_stale_heartbeat(s)
        _write_claude_post_tool_hook(s.root, "agenttalk heartbeat --hook --fallback-for w1")

    c = doctor._check_operator_facing(s)

    assert c.status == "warn", c
    assert "pending escalations may sit unread" in c.details, c.details
    expected = {
        "stale": "last seen",
        "corrupt": "has no readable heartbeat yet",
        "pending-escalation": "has no readable heartbeat yet",
        "unreadable-hook-settings": "settings.json is unreadable",
        "wrong-hook-identity": "wrong identity",
    }[problem]
    assert expected in c.details, c.details


def test_1005_an_invalid_liaison_is_still_an_error(tmp_path):
    s = _liaison_1005(tmp_path)
    s.remove_agent("lead")

    c = doctor._check_operator_facing(s)

    assert c.status == "error" and "NOT in the roster" in c.details, c


# ------------------------------------------------------------------------------------- #1005 fix round (the reader)


@pytest.mark.parametrize("hook", ["none", "neutral", "wrong-identity", "matching-fallback"])
def test_1005_r1_with_no_readable_heartbeat_listening_comes_first_for_every_hook_state(tmp_path, hook):
    """The reader's P2: with no readable heartbeat, every hook state puts the listening command first in the fix; a
    hook problem is still named in the details, and its own step follows as an option."""
    s = _liaison_1005(tmp_path)
    command = {
        "neutral": "agenttalk heartbeat --hook",
        "wrong-identity": "agenttalk heartbeat --hook --fallback-for w1",
        "matching-fallback": "agenttalk heartbeat --hook --fallback-for lead",
    }.get(hook)
    if command:
        _write_claude_post_tool_hook(s.root, command)

    c = doctor._check_operator_facing(s)

    assert c.status == "warn" and "has no readable heartbeat yet" in c.details, c
    problem = {
        "none": None,
        "neutral": "neutral",
        "wrong-identity": "wrong identity",
        "matching-fallback": "fallback hook is installed",
    }[hook]
    if problem:
        assert problem in c.details, c.details
    assert c.fix.startswith("start lead listening so messages can be seen"), c.fix
    assert "wait --for lead" in c.fix, c.fix
    hook_step = {
        "none": "install-activity-hook",
        "neutral": "AGENTTALK_SELF",
        "wrong-identity": "install-activity-hook",
        "matching-fallback": "reload",
    }[hook]
    assert hook_step in c.fix and c.fix.index("wait --for lead") < c.fix.index(hook_step), c.fix


def test_1005_r1_a_stale_heartbeat_keeps_its_hook_first_fixes(tmp_path):
    """Control: the listening-first rule is for a liaison with no readable heartbeat; a stale one keeps its fixes."""
    s = _liaison_1005(tmp_path)
    _write_stale_heartbeat(s)
    _write_claude_post_tool_hook(s.root, "agenttalk heartbeat --hook --fallback-for w1")

    c = doctor._check_operator_facing(s)

    assert c.status == "warn" and "wrong identity" in c.details and "last seen" in c.details, c
    assert c.fix.startswith("run `"), c.fix


# --------------------------------------------------------- #1005 fix round 4: the `.worktrees` route for Git's words

@pytest.mark.parametrize("scope", [[], ["--to-request", "req-1005"]], ids=["any", "one-request"])
def test_1005_a_liaison_waiting_without_heartbeats_counts_as_listening(tmp_path, scope):
    # The comment of 4 December: a watch with `--heartbeat-interval 0` writes no heartbeat, only its waiting record
    s = _liaison_1005(tmp_path)
    if scope:
        s.send(sender="lead", recipient="w1", kind="question", body="q", meta={"request_id": "req-1005"})
    waiter = subprocess.Popen(
        [sys.executable, "-m", "agenttalk", "--root", str(s.root), "wait", "--for", "lead", *scope,
         "--timeout", "120", "--heartbeat-interval", "0"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        env={**os.environ, "PYTHONPATH": str(Path(doctor.__file__).resolve().parents[1])},
    )
    try:
        deadline = time.monotonic() + 60
        while s.read_waiting("lead") is None and waiter.poll() is None and time.monotonic() < deadline:
            time.sleep(0.05)
        assert s.read_waiting("lead") is not None and waiter.poll() is None
        assert s.read_heartbeat("lead") is None

        running = doctor._check_operator_facing(s)
    finally:
        waiter.kill()
        waiter.wait(timeout=30)

    assert (running.status, running.details) == ("ok", "liaison lead: active"), running
    # the wait is gone (killed, its record left behind): the warning is back
    assert s.read_waiting("lead") is not None
    assert doctor._check_operator_facing(s).status == "warn"

_MARKER_1005 = "made-up-marker-1005"
_SECRET_PLACE_1005 = "C:/made-up-secret-place/team"


@pytest.mark.parametrize(
    "stderr,plain_reason",
    [
        (
            f"fatal: {_MARKER_1005} at '{_SECRET_PLACE_1005}'\n".encode(),
            "Git could not list registered worktrees for this team folder",
        ),
        (
            f"fatal: detected dubious ownership in repository at '{_SECRET_PLACE_1005}' {_MARKER_1005}\n".encode(),
            "Git reported dubious ownership of the repository",
        ),
    ],
    ids=["generic", "dubious-ownership"],
)
@pytest.mark.parametrize("json_output", [False, True], ids=["plain", "json"])
def test_1005_r4_the_worktrees_folder_warning_never_repeats_gits_words(
    tmp_path, monkeypatch, capsys, stderr, plain_reason, json_output
):
    """The maintainers' read (P2): with a `.worktrees` folder, scratch discovery reports that folder as one it could not
    trust, with the failed listing's own reason, Git's words included (paths, anything Git printed). Doctor now names
    it in its own words, as for the listing itself; the separate `.worktrees` warning stays."""
    proj = _team_1005(tmp_path, git=True)
    (proj / ".worktrees").mkdir()
    _unfenced_1005(monkeypatch, tmp_path)
    _git_answers_1005(monkeypatch, (128, b"", stderr))

    _rc, out, check, _ = _doctor_1005(proj, capsys, json_output=json_output)

    text = (check["details"] + " " + check["fix"]) if json_output else out
    for raw in (_MARKER_1005, "made-up-secret-place", "fatal:"):
        assert raw not in out, out
    assert "could not be listed or trusted" in text and ".worktrees" in text, text
    assert f".worktrees ({plain_reason})" in text, text
    if json_output:
        assert check["status"] == "warn" and check["data"]["outside_worktrees"] is None, check


@pytest.mark.parametrize(
    "failure",
    [
        subprocess.SubprocessError(f"{_MARKER_1005} at {_SECRET_PLACE_1005}"),
        subprocess.TimeoutExpired(["git", "-C", _SECRET_PLACE_1005, "worktree", "list", _MARKER_1005], 30),
        OSError(f"{_MARKER_1005} at {_SECRET_PLACE_1005}"),
    ],
    ids=["subprocess-error", "timeout", "os-error-without-strerror"],
)
@pytest.mark.parametrize("json_output", [False, True], ids=["plain", "json"])
def test_1005_a_git_that_cannot_be_run_is_named_without_the_failures_own_text(
    tmp_path, monkeypatch, capsys, failure, json_output
):
    """S6 of the read: a failure to run Git carries its own text, which can name a private path. Both warnings (the
    list and the `.worktrees` folder) say only that Git could not be run."""
    proj = _team_1005(tmp_path, git=True)
    (proj / ".worktrees").mkdir()
    _unfenced_1005(monkeypatch, tmp_path)
    real = janitor._run_git_checked

    def run_git(repo, *args, **kwargs):
        if args[:2] == ("worktree", "list"):
            raise failure
        return real(repo, *args, **kwargs)

    monkeypatch.setattr(janitor, "_run_git_checked", run_git)

    _rc, out, check, _ = _doctor_1005(proj, capsys, json_output=json_output)

    text = (check["details"] + " " + check["fix"]) if json_output else out
    for raw in (_MARKER_1005, "made-up-secret-place"):
        assert raw not in out, out
    assert "the registered checkouts could not be checked: Git could not be run" in text, text
    assert ".worktrees (Git could not be run)" in text, text
    if json_output:
        assert check["status"] == "warn" and check["data"]["outside_worktrees"] is None, check


def test_1005_r4_under_a_fence_the_worktrees_folder_warning_is_unchanged(tmp_path, monkeypatch):
    """Control: under a store fence no Git is started; the `.worktrees` folder is reported with doctor's own fence
    reason, as before."""
    proj = _team_1005(tmp_path, git=True)
    (proj / ".worktrees").mkdir()
    _fence_at_1005(monkeypatch, proj, tmp_path)

    check = doctor._check_scratch_hygiene(proj)

    assert check is not None and check.status == "warn" and _FENCED_1005 in check.details, check
    assert ".worktrees (doctor does not start Git under a store fence)" in check.details, check.details
