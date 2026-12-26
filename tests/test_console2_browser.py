"""Real-browser check of the console v2 stream and B8 work board (the one browser-driving test is
skipped unless AGENTTALK_TEST_REAL_BROWSER=1 gives the permission - GitHub's hosted machines set it, a person does
it on purpose - and then a missing browser or node is a failure, not a skip; the launch-flags unit test below it
always runs).

The DOM stub in the node tests models detachment and focus, but only a real browser proves that
(F1) a thread scrolled while detached loses its position and (F2) a redraw that replaces a focused
control drops focus to <body>. The page under test is the REAL /v2 shell and scripts, served with
the console CSP by a tiny stdlib server that also answers the four feeds with fixed JSON (30 chat
messages, two needs cards and two board items, all of whose ages grow on every read). The browser
is driven over the DevTools protocol by tests/console2_browser_check.mjs, which also drives the
board: hash-navigating to #board, then proving its keyed cards keep focus and scroll across an
ordinary redraw exactly like the stream's needs-you cards and chat thread do, plus j/k/Escape.
"""
from __future__ import annotations

import errno
import json
import os
import platform
import re
import shutil
import socket
import subprocess
import sys
import threading
import time
import contextlib
import urllib.request
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from agenttalk import web

REPO_ROOT = Path(__file__).resolve().parents[1]
CHECK = REPO_ROOT / "tests" / "console2_browser_check.mjs"
# The ONE list of switches that keep a test browser from signing in to an account, syncing, installing extensions or
# opening anything but the page under test. console2_browser_check.mjs reads the same file and always adds it to
# the launch.
SWITCHES_FILE = REPO_ROOT / "tests" / "console2_browser_switches.json"
ISOLATION_SWITCHES: list[str] = json.loads(SWITCHES_FILE.read_text(encoding="utf-8"))["switches"]
LEAD = "claude-agenttalk-lead"
PROJECT = "proj-browser"

# PR #230 delta review, F2: the subprocess timeout must exceed the check's OWN worst-case elapsed
# time - the SUM of every phase, each already independent/sequential, never nested (the startup
# phase is now itself ONE shared 90s budget, not two 90s budgets composed - see
# console2_browser_check.mjs's STARTUP_BUDGET_MS/makeDeadline):
#   startup (DevTools up AND a page target found - ONE shared budget) ......... 90.0s
#   post-navigate settle sleep .................................................. 3.5s
#   F1 stream redraw wait (waitForTextChange, its own independent 30s budget) . 30.0s
#   F2 stream redraw wait (waitForTextChange) .................................. 30.0s
#   board-cards-render wait loop (100 attempts x 150ms) ......................... 15.0s
#   board meta redraw wait (waitForTextChange) .................................. 30.0s
#   first-draw wait (thread and watched label, FIRST_DRAW_BUDGET_MS, #315) ..... 60.0s
#   misc small fixed sleeps and CDP round-trips (keyboard/overlay steps, etc.) ...  5.0s
#                                                                              ----------
#   worst case, one full scenario ............................................ 263.5s
# 280s leaves ~16s of headroom above that computed worst case of a scenario that RUNS. (A second attempt after a
# network-buffer error or an exit-86 start, see run_browser_check, is a separate subprocess with its own timeout.)
# The phone case (#1121) is shorter: start-up 90, settle 3.5, first draw 60 (the same constant) and the tap 0.6.
# #944: the start-up steps also have their own limits now (30 s each; 120 s for the session start). A step that
# never answers ends the check with exit 86 after its own limit; this sum is not changed by them, and slow-but-
# answering steps could in theory add up to more than any one limit (120 + 4 x 30 s), which this note does not bound.
BROWSER_CHECK_TIMEOUT_S = 280

# #315: the one console line a Windows runner prints when it runs out of network buffers after hours of
# tests. It is the machine, not the page, so it alone earns one more try; any other problem never does.
BUFFER_SPACE_PROBLEM = "log: Failed to load resource: net::ERR_NO_BUFFER_SPACE"

# #944: the node check's own exit code when the browser never answered a start-up step. It alone earns one retry:
# page text and child output can never produce an exit code (#955 read).
NO_ANSWER_EXIT = 86
# the check's own exit code when the open-pages check failed (a foreign page, or a list that could not be read
# or was empty)
ISOLATION_EXIT = 87
# the last line of the check's output, printed only when the browser it started has really ended
ENDED_LINE = "browser ended: confirmed"


def _only_buffer_space_problems(problems: list[str]) -> bool:
    return bool(problems) and all(problem == BUFFER_SPACE_PROBLEM for problem in problems)


def run_browser_check(url: str, profile: Path, flags: list[str], *, browser: str | None = None,
                      run=subprocess.run, extra_args: tuple[str, ...] = (), behaviour=None, before_retry=None,
                      verify=None) -> dict:
    """Run console2_browser_check.mjs and return what it measured.

    If the check finished and its ONLY console problems are the network-buffer line above, it runs once
    more, in a fresh browser process (a fresh debugging port the browser picks) with a fresh profile
    folder, and says so in the test output. A second buffer error is returned as it is, so the test fails as before. A
    check that exits with an error (except exit 86, below), or any other console problem, is never retried:
    the first result is the result. Exit 86 (NO_ANSWER_EXIT: one of the check's own start-up limits fired) is the
    only exit that earns one retry, in a fresh profile; text in stderr never does.

    The retry forgives only the machine's network error, never a page that misbehaved. So before the
    retry is granted, `behaviour` (the test's own assertions on every other measurement) runs on the
    FIRST result: if it fails, that failure is the result and a clean second run cannot erase it.

    After EVERY browser this starts (a failed first attempt and the retry too) `verify(profile)` looks at what the
    browser saved about accounts, after it ended and before anything else starts or is deleted; it raises when a
    sign-in is seen or the state cannot be read (default: `_assert_signed_out`). Only a test that replaces `run` with a
    stand-in passes another one.

    The second attempt must start from the same state as the first. `before_retry` (the page fixture's
    `restart_clock`) runs just before it, so the fixture's cards, which age at 60x real time from the
    first request, do not carry the time the first attempt took into the second.
    """
    browser = browser or BROWSER
    verify = _assert_signed_out if verify is None else verify
    out: dict = {}
    for attempt in (1, 2):
        attempt_profile = profile if attempt == 1 else profile.with_name(profile.name + "-retry")
        result = _run_node_check(
            ["node", str(CHECK), browser, url, str(attempt_profile), json.dumps(flags), *extra_args],
            attempt_profile, run, verify,
        )
        if attempt == 1 and result.returncode == NO_ANSWER_EXIT:
            said = [line for line in result.stderr.splitlines() if line.startswith("console2 browser check: no start:")]
            why = said[0] if said else "console2 browser check: the browser never answered a start-up step"
            print(f"{why}; retrying once in a fresh profile (#944, #229)")
            if before_retry is not None:
                before_retry()
            continue
        # A browser binary that exists but fails to start is a hard FAILURE, never a skip -
        # result.stderr carries the launched process's own stderr on that path (see the .mjs).
        assert result.returncode == 0, result.stderr
        out = json.loads(result.stdout)
        if attempt == 1 and _only_buffer_space_problems(out.get("problems") or []):
            if behaviour is not None:
                behaviour(out)  # the first run's other measurements must already pass
            print("console2 browser check: the runner ran out of network buffers "
                  f"({BUFFER_SPACE_PROBLEM!r}); retrying once with a fresh profile and port (#315)")
            if before_retry is not None:
                before_retry()
            continue
        break
    return out


# A browser the tests start runs only where nobody's account can be reached. A list of launch switches cannot promise
# that a future browser stays signed out (on Windows a new empty profile signed in the owner's account by itself), so
# ONE permission decides, for this file and for console2_browser_check.mjs alike: this variable, set to exactly 1. The
# workflow (tests.yml) sets it on GitHub's own hosted machines only, dev_gate.py passes it on only as the value 1, and a
# person sets it on purpose. Nothing else (CI, GITHUB_ACTIONS, the other two test variables) counts.
REAL_BROWSER_VAR = "AGENTTALK_TEST_REAL_BROWSER"


def _real_browser_skip_reason(env=None) -> str | None:
    """None when a real browser may be started, otherwise the sentence the skipped test shows."""
    env = os.environ if env is None else env
    if env.get(REAL_BROWSER_VAR) == "1":
        return None
    return (
        "this test starts a real web browser; away from GitHub's own machines that browser could sign in to the "
        "account of whoever uses this computer, so it is off here. To run it on purpose, set "
        f"{REAL_BROWSER_VAR}=1: it lets the tests start the browser once per test with a new empty profile (deleted "
        "afterwards, the browser's own settings, Windows and your accounts are not changed) and it stops at "
        "the first sign-in it sees."
    )


_STOP_STARTING_BROWSERS: list[str] = []


def _require_real_browser() -> None:
    """Called first by every fixture that leads to a real browser. Where the permission is not given: skip. Where it is
    given it is a promise that these tests run, so a missing browser or node, or an earlier problem, is a failure."""
    reason = _real_browser_skip_reason()
    if reason is not None:
        pytest.skip(reason)
    if BROWSER is None:
        pytest.fail(f"{REAL_BROWSER_VAR}=1 promises the real-browser tests run, but no Chromium-family browser was "
                    "found (AGENTTALK_TEST_BROWSER can name one)", pytrace=False)
    if shutil.which("node") is None:
        pytest.fail(f"{REAL_BROWSER_VAR}=1 promises the real-browser tests run, but node was not found", pytrace=False)
    if _STOP_STARTING_BROWSERS:
        pytest.fail(_STOP_STARTING_BROWSERS[0], pytrace=False)


def _account_state(profile: Path) -> int | None:
    """What the browser saved about accounts in `profile`: how many, or None for "could not read".
    Only a number or None leaves this function; the saved record itself never does (it can hold an account's data, and
    a failing assertion that held it would print it)."""
    try:
        prefs = json.loads((profile / "Default" / "Preferences").read_text(encoding="utf-8"))
        if not isinstance(prefs, dict):
            return None
        accounts = prefs.get("account_info")
    except Exception:  # noqa: BLE001 - any failure means "could not read"; nothing of the file is kept
        return None
    if accounts is None:
        return 0
    return len(accounts) if isinstance(accounts, (list, dict)) else 1


def _assert_signed_out(profile: Path) -> None:
    """After a test browser ended: it must have saved no account. "Could not read" is not "fine". Either way no further
    browser is started in this session. The messages carry no data from the profile (a number at most)."""
    state = _account_state(profile)
    if state == 0:
        return
    message = ("a test browser's saved state could not be read, so it is not known to be signed out"
               if state is None else f"a test browser saved {state} signed-in account(s) in its new profile")
    _refuse_more_starts(message)
    raise AssertionError(message)


def _refuse_more_starts(message: str) -> None:
    _STOP_STARTING_BROWSERS.append(message + "; no further test browser is started in this session")


# Folders whose browser was not confirmed ended: left in place, named in the failure, never deleted from under it.
_NOT_CONFIRMED_ENDED: set[Path] = set()


# A word of the error text counts as an address when it holds "//", "@", a colon with something right after it (a
# scheme, a host with a port, any IPv6 address), this computer's own name or an IPv4 address; also when the sign is
# escaped. So a form nobody thought of is taken out too, and so is a harmless word such as 10:05.
_ADDRESS = re.compile(r"/\\?/|@|:\S|(?:%(?:25)*|\\u00|\\x)(?:2f|3a|40)|\blocalhost\b|\b\d{1,3}(?:\.\d{1,3}){3}\b",
                      re.IGNORECASE)
_FIELD_NAME = re.compile(r'"\w+":')  # in JSON, such as "code":21: its colon says nothing about an address
_OWN_LINE = re.compile(r"console2_browser_check\.mjs(?::\d+){1,2}")


def _without_address(word: re.Match) -> str:
    """The word, or a note in its place when it holds an address; a line number of the check itself is kept."""
    if not _ADDRESS.search(_FIELD_NAME.sub("", word[0])):
        return word[0]
    own = _OWN_LINE.search(word[0])
    return own[0] if own else "(address removed)"


def _what_the_check_said(result, problem, began: float) -> str:
    """How the check ended, after how long, and the end of its error text (#1144). Never raises. A page exception can
    name the page's address, so addresses are taken out, before the cut: half an address is not recognised."""
    try:
        ended = f"ended with exit code {result.returncode}" if problem is None else (
            # the kind only: the text of a timeout repeats the whole command
            "timed out" if isinstance(problem, subprocess.TimeoutExpired) else f"was ended by {type(problem).__name__}")
        errors = getattr(result if problem is None else problem, "stderr", None) or ""
        if isinstance(errors, bytes):  # a timeout on Linux and macOS gives bytes, also with text=True
            errors = errors.decode("utf-8", "replace")
        errors = re.sub(r"\S+", _without_address, errors).strip()[-2000:] or "(none)"
        return f"the check {ended} after {time.monotonic() - began:.1f} s; its error text: {errors}"
    except BaseException as exc:  # the failure itself must still be reported
        return f"(diagnostic unavailable: {type(exc).__name__})"


def _run_node_check(command, profile: Path, run, verify):
    """Run the node check once, then look at what its browser saved - but only if it SAID its browser ended.
    The check's last output line is ENDED_LINE, printed only when its own child, the browser, has really ended. Python
    knows no process but the check it started itself, and ends nothing by a number. Without that line, whatever the
    reason (an error, a timeout, an abnormal end): this raises, no further browser starts in this run, the saved state
    is not read, and the folder stays and is named. The line is taken off the output before it is returned."""
    began = time.monotonic()
    result = problem = None
    try:
        result = run(command, capture_output=True, text=True, encoding="utf-8", timeout=BROWSER_CHECK_TIMEOUT_S,
                     cwd=REPO_ROOT)
        said = result.stdout.rstrip().splitlines()[-1:] == [ENDED_LINE]
    except BaseException as exc:  # a timeout, or anything else that ended the run without the check's own word
        said, problem = False, exc
    if not said:
        # first what protects the folder and stops further starts, then the words about it
        _NOT_CONFIRMED_ENDED.add(profile)
        _refuse_more_starts("a test browser was not confirmed ended")
        raise AssertionError(f"a test browser was not confirmed ended (the check did not say '{ENDED_LINE}'); its "
                             f"folder {profile.name} stays in place, and its saved state is not read; "
                             + _what_the_check_said(result, problem, began))
    result.stdout = result.stdout.rstrip()[:-len(ENDED_LINE)]
    if (result.returncode != NO_ANSWER_EXIT or "check: no start:" not in result.stderr  # #229: then it may have
            or (profile / "Default" / "Preferences").exists()):  # saved nothing at all; a saved file is looked at
        verify(profile)
    return result


def _no_verify(profile: Path) -> None:
    """For a test that replaces the node check with a stand-in: no browser was started, nothing to look at."""


def _find_browser() -> str | None:
    env = os.environ.get("AGENTTALK_TEST_BROWSER")
    if env and Path(env).is_file():
        return env
    for name in ("msedge", "chrome", "chromium", "chromium-browser", "google-chrome"):
        found = shutil.which(name)
        if found:
            return found
    for path in (
        r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        "/usr/bin/google-chrome", "/usr/bin/chromium", "/usr/bin/chromium-browser",
        "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
    ):
        if Path(path).is_file():
            return path
    return None


def _browser_launch_flags(system: str) -> list[str]:
    """The Chromium-family launch flags for `system` (a `platform.system()`-shaped string:
    "Linux", "Darwin" or "Windows" - never queried internally, so every branch is exercisable
    from any host, including this one, where CI's linux/macos legs cannot actually be run).

    Fix for PR #214: this check was written and only ever exercised against Edge on Windows;
    on a linux CI runner (typically containerized, often effectively root, with a small
    /dev/shm) the SAME flags the Windows leg used let the browser process fail to start at
    all, with no sandbox or shared-memory workaround. macOS needs neither: it is not
    containerized and Chrome's normal sandbox works there in CI the same as anywhere else.

    Fix for PR #221 (N4 follow-up): a headless target with no real OS window can still
    "occlude" itself and drift `document.hidden`/`visibilityState` back to backgrounded mid-run
    (observed even after an explicit `/json/activate` - console2_browser_check.mjs re-asserts it
    before the board section for exactly this reason), which stalls the board's OWN F6 hidden-tab
    pause indefinitely. These two flags are Chromium's own documented switches for headless/CI
    testing to disable that occlusion-based throttling at the source.
    """
    common = [
        "--headless=new", "--disable-gpu", "--no-first-run", "--no-default-browser-check",
        "--disable-backgrounding-occluded-windows", "--disable-renderer-backgrounding",
    ]
    if system == "Linux":
        return common + ["--no-sandbox", "--disable-dev-shm-usage"]
    return common


def test_the_isolation_switches_keep_a_test_browser_without_account_extensions_and_other_pages() -> None:
    """A browser started with a new empty profile must not sign in to anybody's account. On Edge, Windows signed in
    the owner's account by itself, synced, installed that account's extensions and opened their pages;
    `--disable-sync` alone did not stop the sign-in, `--disable-features=msImplicitSignin` does (found by launching
    one switch at a time, see the note in console2_browser_check.mjs). Pure test: the list the check really launches
    with must keep each of these switches."""
    for needed in ("--disable-features=msImplicitSignin", "--disable-sync", "--disable-extensions",
                   "--disable-component-extensions-with-background-pages", "--disable-background-networking",
                   "--disable-default-apps"):
        assert needed in ISOLATION_SWITCHES, needed
    assert all(flag.startswith("--") for flag in ISOLATION_SWITCHES)
    assert len(set(ISOLATION_SWITCHES)) == len(ISOLATION_SWITCHES)
    # the platform flags must not undo them (one place for the list: they are not repeated there)
    for system in ("Linux", "Darwin", "Windows"):
        assert not set(_browser_launch_flags(system)) & set(ISOLATION_SWITCHES)


def _remove_profile(profile: Path) -> None:
    """Delete the folders a test's browser start made: the profile and the retry's. The browser process may still hold
    files for a moment after it was told to quit, so a few tries each. A folder whose browser was not confirmed ended is
    left in place. One thing that fails does not stop the others; everything that stays is reported together."""
    stayed = []
    for folder in (profile, profile.with_name(profile.name + "-retry")):
        if folder in _NOT_CONFIRMED_ENDED:
            stayed.append(f"{folder.name} (its browser is not confirmed ended; left in place)")
            continue
        for _ in range(10):
            shutil.rmtree(folder, ignore_errors=True)
            if not folder.exists():
                break
            time.sleep(0.5)
        else:
            stayed.append(folder.name)
    if stayed:
        raise AssertionError("could not clean up the test browser: " + ", ".join(stayed))


@contextlib.contextmanager
def _profile_removed_at_end(profile: Path):
    """Yield `profile` and delete it at the end - also when the test body or the browser failed. The folders must not
    exist at the start (the check makes each one itself), so what exists at the end was made by this test."""
    for folder in (profile, profile.with_name(profile.name + "-retry")):
        assert not folder.exists(), f"{folder.name} exists before the test browser started"
    try:
        yield profile
    finally:
        _remove_profile(profile)


def test_the_profile_folder_is_deleted_at_the_end_also_after_a_failure(tmp_path: Path) -> None:
    profile = tmp_path / "profile"
    with pytest.raises(RuntimeError):
        with _profile_removed_at_end(profile):
            profile.mkdir()
            (profile / "Preferences").write_text("{}", encoding="utf-8")
            profile.with_name("profile-retry").mkdir()
            raise RuntimeError("the test failed")
    assert not profile.exists() and not (tmp_path / "profile-retry").exists()
    with _profile_removed_at_end(tmp_path / "never-made"):
        pass  # a profile that was never made is not an error


def test_a_locked_folder_does_not_stop_the_others_from_being_deleted(tmp_path, monkeypatch) -> None:
    profile = tmp_path / "profile"
    for name in ("profile", "profile-retry"):
        (tmp_path / name).mkdir()
        (tmp_path / name / "x").write_text("x", encoding="utf-8")
    real_rmtree = shutil.rmtree
    monkeypatch.setattr(time, "sleep", lambda s: None)
    monkeypatch.setattr(shutil, "rmtree",
                        # "profile" is the locked one
                        lambda p, **kw: None if Path(p).name == "profile" else real_rmtree(p, **kw))
    with pytest.raises(AssertionError) as stayed:
        _remove_profile(profile)
    assert str(stayed.value).endswith(": profile") and not (tmp_path / "profile-retry").exists()


def test_a_browser_that_is_not_said_to_have_ended_stops_everything(tmp_path, _browsers_still_allowed) -> None:
    """The check says "browser ended: confirmed" as its last line, only when its browser really ended. Without that
    line - a normal exit without it, an error, a timeout - the test fails, nothing more starts, the saved state is not
    read and the folder stays and is named. Nothing is ended by a number."""
    profile = tmp_path / "profile"
    for what in ("exit without the line", "timeout", "error"):
        verified: list = []

        def run(command, what=what, **kwargs):
            if what == "timeout":
                raise subprocess.TimeoutExpired(command, 1)
            if what == "error":
                raise OSError("could not start")
            return subprocess.CompletedProcess(command, 0, stdout="{}\n", stderr="")

        with pytest.raises(AssertionError, match="not confirmed ended"):
            _run_node_check(["node"], profile, run, verified.append)
        assert verified == [], f"{what}: the saved state is not read"
        assert "not confirmed ended" in _STOP_STARTING_BROWSERS[-1]
        (tmp_path / "profile").mkdir(exist_ok=True)
        with pytest.raises(AssertionError, match="left in place"):  # cleanup leaves it, and says so
            _remove_profile(profile)
        assert profile.exists()
        _NOT_CONFIRMED_ENDED.discard(profile)


def test_the_check_must_say_its_browser_ended_before_the_saved_state_is_read(tmp_path) -> None:
    said: list = []

    def run(command, **kwargs):
        return subprocess.CompletedProcess(command, 0, stdout='{"problems": []}\n' + ENDED_LINE + "\n", stderr="")

    result = _run_node_check(["node"], tmp_path / "profile", run, said.append)
    assert said == [tmp_path / "profile"] and json.loads(result.stdout) == {"problems": []}  # the line is taken off


def test_one_permission_alone_lets_a_real_browser_start() -> None:
    off = _real_browser_skip_reason({})
    assert off is not None and REAL_BROWSER_VAR in off and "sign in" in off and "account" in off
    assert _real_browser_skip_reason({REAL_BROWSER_VAR: "1"}) is None
    for not_one in ("true", "0", "", "2", " 1"):  # only the value 1 counts
        assert _real_browser_skip_reason({REAL_BROWSER_VAR: not_one}) is not None
    # nothing else gives the permission: not the two variables a GitHub leg sets, not CI, not both together
    others = {"AGENTTALK_TEST_GATEWAY_PORTS": "1", "AGENTTALK_TEST_BUILD_TOOLS": "1", "CI": "true",
              "GITHUB_ACTIONS": "true", "RUNNER_ENVIRONMENT": "github-hosted"}
    assert _real_browser_skip_reason(others) is not None
    assert _real_browser_skip_reason({**others, REAL_BROWSER_VAR: "0"}) is not None


def test_where_the_permission_is_given_a_missing_browser_or_node_fails_instead_of_skipping(monkeypatch) -> None:
    monkeypatch.setenv(REAL_BROWSER_VAR, "1")
    here = sys.modules[__name__]
    monkeypatch.setattr(here, "BROWSER", None)
    with pytest.raises(pytest.fail.Exception, match="no Chromium-family browser was found"):
        _require_real_browser()
    monkeypatch.setattr(here, "BROWSER", "a-browser")
    monkeypatch.setattr(shutil, "which", lambda name: None)
    with pytest.raises(pytest.fail.Exception, match="node was not found"):
        _require_real_browser()
    monkeypatch.delenv(REAL_BROWSER_VAR)
    with pytest.raises(pytest.skip.Exception):  # without the permission it is a skip, as before
        _require_real_browser()


def test_the_gate_passes_the_permission_on_as_the_value_1_only() -> None:
    from agenttalk import dev_gate
    assert dev_gate.REAL_BROWSER_TESTS_VAR == REAL_BROWSER_VAR
    assert dev_gate.FORWARDED_TEST_VARIABLES[REAL_BROWSER_VAR] == "1"


def _write_preferences(profile: Path, text: str) -> None:
    (profile / "Default").mkdir(parents=True)
    (profile / "Default" / "Preferences").write_text(text, encoding="utf-8")


def test_the_saved_account_state_is_a_number_or_could_not_read(tmp_path) -> None:
    assert _account_state(tmp_path / "none") is None  # no file
    _write_preferences(tmp_path / "a", "{not json")
    assert _account_state(tmp_path / "a") is None
    _write_preferences(tmp_path / "b", "[]")
    assert _account_state(tmp_path / "b") is None  # valid JSON but not a record
    _write_preferences(tmp_path / "c", '{"other": 1}')
    assert _account_state(tmp_path / "c") == 0
    _write_preferences(tmp_path / "d", '{"account_info": [{"x": 1}, {"x": 2}]}')
    assert _account_state(tmp_path / "d") == 2


@pytest.fixture
def _browsers_still_allowed():
    before = list(_STOP_STARTING_BROWSERS)
    yield
    _STOP_STARTING_BROWSERS[:] = before


def test_a_sign_in_or_an_unreadable_state_stops_further_starts(tmp_path, monkeypatch, _browsers_still_allowed) -> None:
    monkeypatch.setenv(REAL_BROWSER_VAR, "1")
    monkeypatch.setattr(sys.modules[__name__], "BROWSER", "a-browser")
    monkeypatch.setattr(shutil, "which", lambda name: "node")
    _require_real_browser()  # allowed so far
    with pytest.raises(AssertionError, match="could not be read"):
        _assert_signed_out(tmp_path / "never-started")  # "could not read" is not "fine"
    with pytest.raises(pytest.fail.Exception, match="no further test browser"):
        _require_real_browser()


MARKER_IN_ACCOUNT = "PLANTED-MARKER-IN-ACCOUNT-INFO"
MARKER_ELSEWHERE = "PLANTED-MARKER-ELSEWHERE-IN-THE-RECORD"


def test_a_failed_check_does_not_print_what_the_profile_holds(tmp_path) -> None:
    """The saved record has an invented account with a marker in it, and another marker in an unrelated key. A real
    failing test (run by a second pytest, its whole output captured) that calls the check must not print either."""
    profile = tmp_path / "profile"
    _write_preferences(profile, json.dumps({"account_info": [{"email": MARKER_IN_ACCOUNT}],
                                            "other": MARKER_ELSEWHERE}))
    inner = tmp_path / "test_inner_failure.py"
    inner.write_text(
        "import sys\n"
        f"sys.path.insert(0, {str(Path(__file__).parent)!r})\n"
        "import test_console2_browser as t\n"
        "def test_the_check_fails():\n"
        f"    t._assert_signed_out(__import__('pathlib').Path({str(profile)!r}))\n",
        encoding="utf-8")
    env = {**os.environ, "PYTHONPATH": os.pathsep.join([str(REPO_ROOT / "src"), os.environ.get("PYTHONPATH", "")])}
    done = subprocess.run(  # noqa: S603
        [sys.executable, "-m", "pytest", str(inner), "-p", "no:cacheprovider", "-q", "--tb=long", "-l", "-rA"],
        capture_output=True, text=True, encoding="utf-8", timeout=240, cwd=tmp_path, env=env)
    shown = done.stdout + done.stderr
    assert done.returncode == 1 and "signed-in account" in shown, "the inner test must really fail on the check"
    assert MARKER_IN_ACCOUNT not in shown and MARKER_ELSEWHERE not in shown


def _crash_after_first_attempt(profile_names: list, verify):
    def run(command, **kwargs):
        profile_names.append(("run", Path(command[4]).name))
        return subprocess.CompletedProcess(command, NO_ANSWER_EXIT if len(profile_names) == 1 else 0,
                                           stdout=json.dumps({"problems": []}) + "\n" + ENDED_LINE + "\n", stderr="")
    return run


def test_every_browser_is_checked_after_it_ended_and_before_the_next_one_starts(tmp_path) -> None:
    order: list = []
    run = _crash_after_first_attempt(order, None)
    run_browser_check("http://x/v2", tmp_path / "profile", [], browser="browser", run=run,
                      verify=lambda p: order.append(("verify", p.name)))
    # the failed first attempt (exit 86) is looked at before the retry starts, and the retry after it
    assert order == [("run", "profile"), ("verify", "profile"), ("run", "profile-retry"), ("verify", "profile-retry")]


def test_a_sign_in_in_the_failed_first_attempt_stops_the_retry(tmp_path) -> None:
    order: list = []
    run = _crash_after_first_attempt(order, None)

    def signed_in(profile):
        raise AssertionError("signed in")

    with pytest.raises(AssertionError, match="signed in"):
        run_browser_check("http://x/v2", tmp_path / "profile", [], browser="browser", run=run, verify=signed_in)
    assert order == [("run", "profile")]  # no second browser was started


def test_browser_launch_flags_are_correct_per_platform() -> None:
    """Pure-function unit test: runs unconditionally (no browser or node required), and so is
    the one part of this fix actually verified locally - the real launch on linux/macos CI is
    not (see the module docstring)."""
    linux = _browser_launch_flags("Linux")
    assert "--no-sandbox" in linux and "--disable-dev-shm-usage" in linux
    assert "--headless=new" in linux and "--disable-gpu" in linux
    assert "--disable-backgrounding-occluded-windows" in linux and "--disable-renderer-backgrounding" in linux
    for other_system in ("Darwin", "Windows"):
        flags = _browser_launch_flags(other_system)
        assert "--no-sandbox" not in flags and "--disable-dev-shm-usage" not in flags
        assert "--headless=new" in flags and "--disable-gpu" in flags
        assert "--disable-backgrounding-occluded-windows" in flags and "--disable-renderer-backgrounding" in flags


BROWSER = _find_browser()


def _iso(when: datetime) -> str:
    return when.isoformat().replace("+00:00", "Z")


def _state(now: datetime, grown: int = 0) -> dict:
    def agent(name: str, state: str, since_s: int) -> dict:
        return {
            "name": name, "cli": name.split("-")[0], "last_seen": _iso(now - timedelta(seconds=3)),
            "last_seen_age_seconds": 3,
            "health": {"state": state, "since": _iso(now - timedelta(seconds=since_s)), "updated_at": _iso(now),
                       "last_progress_at": None, "age_seconds": 1, "stale": False, "reason_code": "x", "warnings": []},
        }
    return {"schema_version": 1, "generated_at": _iso(now), "roots": [{
        "label": "browser", "path": "x", "project_id": PROJECT, "errors": [], "operator_facing": LEAD,
        # the second agent's age is inflated by "grown" (like /api/attention below) so the roster's
        # own rendered text really does change on every poll, exercising the rail render path -
        # not merely relying on it being skipped because nothing in the view changed at all.
        "agents": [agent(LEAD, "idle_waiting", 3000),
                   agent("claude-agenttalk-developer-2", "idle_waiting", 2000 + grown)],
        "recent": [{"id": "1", "ts": _iso(now - timedelta(seconds=5)), "from": LEAD, "to": "operator",
                    "kind": "message", "subject": "s"}],
    }]}


def _handler(monotonic=time.monotonic, api_delay_s: float = 0.0, inject_js: str = ""):
    # PR #230 delta review, F1: aging used to start at HANDLER-CONSTRUCTION time (before Chromium
    # even launches), so a longer (but healthy) browser startup - #229's own fix allows up to 90s -
    # directly ate into the fixture's own 3600s (1h) granularity budget: the reviewer reproduced
    # this exactly by backdating `started` by 65s and getting "waiting 1h" on the very first read.
    # Aging is decoupled from startup duration by starting the clock lazily, on the FIRST request
    # this server actually receives (the earliest a page could possibly be exercising it) rather
    # than at construction time - real startup time, however long, is no longer charged against it.
    # `monotonic` is injectable (round 2, N2) so the real-browser fixture uses real time.monotonic
    # while the F1 regression test below can drive it with fixed readings instead of a real sleep.
    clock = {"started": None, "api_release": None}

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args) -> None:  # noqa: D401 - silence the test server
            return

        @staticmethod
        def restart_clock() -> None:
            """Start the aging (and the slow-data release) over, as for a brand-new attempt: the next
            request this server answers is its first again (see the note above on F1)."""
            clock["started"] = None
            clock["api_release"] = None

        def _send(self, body: bytes, ctype: str, csp: str) -> None:
            self.send_response(200)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Security-Policy", csp)
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self) -> None:  # noqa: N802
            if clock["started"] is None:
                clock["started"] = monotonic()
            path = self.path.split("?", 1)[0]
            if api_delay_s and path.startswith("/api/"):
                # A slow runner: every data request waits until one moment, measured from the first of them,
                # so the page's first draw comes late. The cards age from that moment, not from the wait.
                if clock["api_release"] is None:
                    clock["api_release"] = monotonic() + api_delay_s
                time.sleep(max(0.0, clock["api_release"] - monotonic()))
            now = datetime.now(timezone.utc)
            aging_from = clock["api_release"] if clock["api_release"] is not None else clock["started"]
            grown = int(max(0.0, monotonic() - aging_from) * 60)  # cards age 60 s per second: a new label every read
            if path == "/v2":
                self._send(web.render_console2(), "text/html; charset=utf-8", web._DASHBOARD_CSP)
            elif path.startswith("/static/") and path[len("/static/"):] in web._STATIC_ASSETS:
                ctype, data = web._STATIC_ASSETS[path[len("/static/"):]]
                if inject_js and path.endswith("/console2.js"):
                    data = data + b";" + inject_js.encode()  # a test-only fault, appended to the page's own script
                self._send(data, ctype, web._DEFAULT_CSP)
            elif path == "/api/state":
                self._send(json.dumps(_state(now, grown)).encode(), "application/json", web._DEFAULT_CSP)
            elif path == "/api/attention":
                # Both cards now start near zero (not ~1000s+, as before): a card's rendered age
                # label crosses from "Nm" to hour ("Nh") granularity at 3600 simulated seconds,
                # which this fixture's own 60x-accelerated `grown` reaches from a near-zero base
                # about a real MINUTE after `clock["started"]` is set (F1: the FIRST request this
                # server actually answers, not construction time - a slow browser startup, however
                # long, is never charged against this margin) - comfortably longer than this
                # check's own total run time on any realistic runner, however slow. From ~1000s+,
                # that margin was only ~40 real seconds, which is exactly what a real CI runner
                # exceeded (fix). card-2 is kept SLIGHTLY older (oldest-first queue order, "card-2
                # then card-1" - unchanged) so it is still the SURVIVING card once the M4b/R2/R3
                # key-path steps below defer the other one away; console2_browser_check.mjs
                # watches THIS card specifically, by its own stable data-c2-card key, never "the
                # first .c2-age" (which is what a real CI runner's queue/render order handed it,
                # non-deterministically, before this fix).
                items = [
                    {"id": "card-1", "source": "escalation", "source_label": "ESCALATION", "severity": "high",
                     "title": "Question 1", "agent": None, "detail": "why it matters",
                     "age_seconds": grown, "human_can_unblock_now": True},
                    {"id": "card-2", "source": "escalation", "source_label": "ESCALATION", "severity": "high",
                     "title": "Question 2", "agent": None, "detail": "why it matters",
                     "age_seconds": 50 + grown, "human_can_unblock_now": True},
                ]
                self._send(json.dumps({"target_root_project_id": PROJECT, "items": items}).encode(),
                           "application/json", web._DEFAULT_CSP)
            elif path == "/api/work-board":
                # B8: two real-envelope-shaped board items. board-a's last_work_event_at recedes by
                # the SAME accelerated `grown` counter as /api/attention above, so its rendered
                # "active ... ago" meta text changes on every ordinary redraw - the console2_browser_
                # check.mjs board section watches it the same way F1/F2 watch WATCHED_AGE_SELECTOR.
                items = [
                    {"work_item": "board-a", "title": None, "cycle": 1, "round": None, "legacy_cycle": False,
                     "candidate": None,
                     "obligations": [{"request_id": "rq-a1", "recipient": "claude-agenttalk-developer-2",
                                      "stage": "build", "state": "outstanding", "verdict": None}],
                     "verdicts": {}, "integration": {}, "workflow_column": "building", "reason": "build accepted",
                     "evidence": ["rq-a1"], "checks": None, "issues": [],
                     "first_dispatch_at": _iso(now - timedelta(seconds=1800)),
                     "last_work_event_at": _iso(now - timedelta(seconds=30 + grown))},
                    {"work_item": "board-b", "title": "Second item", "cycle": 2, "round": 1,
                     "legacy_cycle": False, "candidate": "a" * 40,
                     "obligations": [{"request_id": "rq-b1", "recipient": "codex-agenttalk-reviewer-1",
                                      "stage": "read", "state": "done", "verdict": "GO"}],
                     "verdicts": {"a" * 40: [{"reviewer": "codex-agenttalk-reviewer-1", "verdict": "GO",
                                              "reply": "rp-b1", "independent": True, "vendor": "openai"}]},
                     "integration": {}, "workflow_column": "ready",
                     "reason": "reviewed; independent GO; local checks not tracked",
                     "evidence": ["rq-b1"], "checks": "local checks not tracked", "issues": [],
                     "first_dispatch_at": _iso(now - timedelta(seconds=3600)),
                     "last_work_event_at": _iso(now - timedelta(seconds=10))},
                ]
                # Padding cards so the list genuinely overflows #c2-board's viewport - the scroll
                # check below is meaningless if two short cards never need a scrollbar at all.
                items += [
                    {"work_item": f"board-pad-{n}", "title": None, "cycle": 1, "round": None,
                     "legacy_cycle": False, "candidate": None,
                     "obligations": [{"request_id": f"rq-pad-{n}", "recipient": "claude-agenttalk-developer-2",
                                      "stage": "build", "state": "outstanding", "verdict": None}],
                     "verdicts": {}, "integration": {}, "workflow_column": "queued", "reason": "start unconfirmed",
                     "evidence": [f"rq-pad-{n}"], "checks": None, "issues": [],
                     "first_dispatch_at": _iso(now - timedelta(seconds=600)),
                     "last_work_event_at": _iso(now - timedelta(seconds=600))}
                    for n in range(12)
                ]
                payload = {
                    "schema_version": 1, "target_root_project_id": PROJECT, "generated_at": _iso(now),
                    "coverage": {"status": "complete"}, "items": items,
                    "legacy": {"open_request_count": 0, "known_lower_bound": 0}, "unassigned": {"count": 0},
                    "total_count": len(items), "truncated": False, "omitted_count": 0, "errors": [],
                    "window_days": 7,
                }
                self._send(json.dumps(payload).encode(), "application/json", web._DEFAULT_CSP)
            elif path == "/api/lead-chat":
                msgs = [{"id": f"m{n:03d}", "from": "operator" if n % 3 == 0 else LEAD, "to": LEAD,
                         "body": f"Message number {n} " + "x" * 60, "ts": _iso(now - timedelta(minutes=60 - n))}
                        for n in range(30)]
                self._send(json.dumps({"target_root_project_id": PROJECT, "available": True, "operator": "operator",
                                       "lead": LEAD, "messages": msgs}).encode(), "application/json", web._DEFAULT_CSP)
            elif path == "/favicon.ico":
                self.send_response(204)
                self.end_headers()
            else:
                self.send_error(404)
    return Handler


def _serve(handler):
    srv = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


class _Page(tuple):
    """(url, profile), which also knows how to restart the fixture's aging clock for a retry."""

    def __new__(cls, url: str, profile: Path, restart_clock):
        page = super().__new__(cls, (url, profile))
        page.restart_clock = restart_clock
        return page


@pytest.fixture
def page(tmp_path: Path):
    _require_real_browser()
    handler = _handler()
    srv = _serve(handler)
    try:
        with _profile_removed_at_end(tmp_path / "profile") as profile:
            yield _Page(f"http://127.0.0.1:{srv.server_address[1]}/v2", profile, handler.restart_clock)
    finally:
        srv.shutdown()
        srv.server_close()


# One page query for the watched card raises a TypeError, once - what a real page exception during the
# check's first-draw wait looks like to the check.
_ONE_SHOT_QUERY_ERROR = (
    "(function () { var q = document.querySelector.bind(document), n = 0;"
    " document.querySelector = function (s) {"
    " if (String(s).indexOf('card-2') >= 0 && n++ === 0) { throw new TypeError('injected query failure'); }"
    " return q(s); }; })();"
)


@pytest.fixture
def one_shot_query_error_page(tmp_path: Path):
    _require_real_browser()
    srv = _serve(_handler(inject_js=_ONE_SHOT_QUERY_ERROR))
    try:
        with _profile_removed_at_end(tmp_path / "profile") as profile:
            yield f"http://127.0.0.1:{srv.server_address[1]}/v2", profile
    finally:
        srv.shutdown()
        srv.server_close()


@pytest.fixture
def slow_first_draw_page(tmp_path: Path, request: pytest.FixtureRequest):
    """The same page, but its data arrives 6 seconds late (or as long as the test asks for), longer than the check's
    fixed settle sleep."""
    _require_real_browser()
    handler = _handler(api_delay_s=getattr(request, "param", 6.0))
    srv = _serve(handler)
    try:
        with _profile_removed_at_end(tmp_path / "profile") as profile:
            yield _Page(f"http://127.0.0.1:{srv.server_address[1]}/v2", profile, handler.restart_clock)
    finally:
        srv.shutdown()
        srv.server_close()


def test_fixture_aging_starts_on_first_request_not_construction() -> None:
    """PR #230 delta review, F1 regression, made deterministic in round 2 (N2): a real (but short)
    gap between constructing the fixture and its FIRST request (standing in for however long a real
    browser takes to start) must never be charged against the fixture's own aging clock. Before the
    F1 fix, `_handler(started)` took `time.monotonic()` as a constructor argument - a slow start was
    indistinguishable from genuine card age.

    Round 1 exercised this with a real 2s sleep and a loose `first_grown < 10` bound - which was
    itself load-sensitive (N2): do_GET reads the injected clock TWICE on the first request (once to
    lazily set clock["started"], once to compute `grown`), and under real time.monotonic those two
    reads can legitimately drift apart by more than 167ms of scheduler jitter alone, at this
    fixture's 60x acceleration - a correctly-lazy first request descheduled for 200ms between those
    two reads reports grown=12 and fails outright, adding a load-sensitive flake to a flake fix.

    Injecting a controllable `monotonic` callable removes both the real sleep AND the wall-clock
    bound: the TEST advances the clock explicitly (standing in for however long a real gap is,
    without waiting for one), so the exact epoch semantics can be asserted precisely instead of
    merely bounded. A plain canned reading sequence cannot express this: since nothing calls
    monotonic() during the "gap" itself, a sequential fake would hand the same next value to
    "started" whether the code reads it eagerly at construction or lazily at the first request -
    the two are only distinguishable if the clock can advance independently of being read."""

    class FakeMonotonic:
        def __init__(self, value: float) -> None:
            self.value = value

        def __call__(self) -> float:
            return self.value

    fake = FakeMonotonic(100.0)
    srv = ThreadingHTTPServer(("127.0.0.1", 0), _handler(monotonic=fake))
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        base = f"http://127.0.0.1:{srv.server_address[1]}"
        # The exact 65s the reviewer used to reproduce the original bug ("backdating `started` by
        # 65s ... 'waiting 1h' on the very first read") - a healthy but slow browser startup gap,
        # advanced directly with no real sleep and no other code ever reading the clock meanwhile.
        fake.value += 65.0
        with urllib.request.urlopen(f"{base}/api/attention", timeout=5) as resp:  # noqa: S310  # nosec B310  # nosemgrep
            first = json.loads(resp.read())
        # card-2's age is "50 + grown" (see the /api/attention branch below). Lazy (correct): started
        # is set to 165.0 AT this first read, so grown=(165.0-165.0)*60=0 EXACTLY. Eager (the F1 bug):
        # started would have been captured as 100.0 at construction, so grown=(165.0-100.0)*60=3900 -
        # unmistakably not 0.
        assert first["items"][1]["age_seconds"] - 50 == 0
        fake.value += 1.0   # a whole second - exact in binary float, no int()-truncation surprises
        with urllib.request.urlopen(f"{base}/api/attention", timeout=5) as resp:  # noqa: S310  # nosec B310  # nosemgrep
            second = json.loads(resp.read())
        # grown=(166.0-165.0)*60=60 EXACTLY - ages forward from the FIRST request's start, not from
        # construction, and is not re-latched on every request.
        assert second["items"][1]["age_seconds"] - 50 == 60
    finally:
        srv.shutdown()
        srv.server_close()


def _assert_measurements(out: dict) -> None:
    """Every measurement of the real-browser check except its console problems (see the test below)."""
    # F1: the thread is scrolled to its end on the first draw (it has 30 messages: it must overflow)
    initial = out["initial"]
    assert initial["connected"] and initial["height"] > initial["client"]
    assert abs(initial["top"] - (initial["height"] - initial["client"])) <= 1, initial
    # F1: scrolled up to 250, ordinary redraws (ages moved) leave it there, on the same element
    assert out["threadKept"] is True
    assert out["afterRedraw"]["top"] == 250, out["afterRedraw"]
    # F2: the focused Later button is still focused, and is the very same element, after redraws
    assert out["ageMoved"] is True, "the redraws really happened"
    assert out["focusAfter"]["tag"] == "BUTTON" and out["focusAfter"]["same"] is True, out["focusAfter"]
    assert out["focusAfter"]["key"].endswith("|later"), out["focusAfter"]
    # F2: deferring the focused card moves focus to another control in the stream, never to <body>
    after_later = out["focusAfterLater"]
    assert after_later["tag"] == "BUTTON" and after_later["inStream"] is True, after_later
    # F2: the rail is reconciled in place too - the avatar <img> survives an ordinary redraw
    assert out["railImageKept"] is True, out
    # M4b/R2: one key path (run first, focus still untouched from page load) - j selects the first
    # card (A), Enter focuses its first action (Later)
    assert out["firstCardSelectedAfterJ"] is True, out
    after_enter = out["focusAfterEnterOnSelected"]
    assert after_enter["tag"] == "BUTTON" and after_enter["sameAsFirstCardLater"] is True, after_enter
    # R3: a second j must move real focus WITH the selection, onto card B itself - never left behind
    # on card A's Later
    assert out["secondJMovedFocusToCardB"] is True, out
    # R2/R3: Enter opens B (the actually-highlighted card, an interactive control - its Later button);
    # a second native Enter must defer B specifically, never A, never diverted back to the selection
    assert out["focusAfterEnterOnB"]["tag"] == "BUTTON", out
    assert out["cardsAfterSecondEnter"] == 1, out
    assert out["remainingCardIsA"] is True, out
    # R2: a native Enter on a focused, unrelated interactive control (a theme button), with a card
    # still selected, must activate THAT control - never get diverted to the selection shortcut
    assert out["themeButtonKeptNativeEnter"] is True, out
    # R4: closing help restores focus to wherever it was invoked from - here, a focused Later button -
    # never a blanket default to the ? button
    assert out["r4FocusInOverlay"] is True, out
    assert out["r4FocusRestoredToInvoker"] is True, out
    assert out["r4InvokerStillConnected"] is True, out
    # M4b: the ? button opens the keyboard overlay, moves focus into it
    assert out["overlayOpenAfterClick"] is True, out
    assert out["focusInOverlayAfterClick"] is True, out
    # R1: native Tab and Shift+Tab are trapped on the overlay's one focusable control, never escaping
    # to the page beneath (the "Classic view" link); the background is genuinely `inert` while open
    assert out["focusAfterNativeTab"] is True, out
    assert out["focusAfterNativeShiftTab"] is True, out
    assert out["backgroundInertWhileOpen"] is True, out
    # R1: a native Enter on the (correctly still-focused) Close button closes the dialog and never
    # reaches the link outside it - the page never navigates away, and the background un-inerts
    assert out["overlayClosedAfterNativeEnterOnClose"] is True, out
    assert out["pathUnchangedAfterNativeEnter"] is True, out
    assert out["backgroundInertRemovedAfterClose"] is True, out
    # a native Escape still closes the overlay too, and returns focus to the button that opened it
    assert out["overlayClosedAfterNativeEscape"] is True, out
    assert out["focusBackOnKeysBtnAfterEscape"] is True, out
    # B8: the board - hash-navigating to #board swaps the stream/rail out for the board/detail pair
    assert out["boardShellSwapped"] is True, out
    # j selects the first card with REAL focus and the selected class together
    assert out["boardFirstSelectedWithFocus"] is True, out
    # a second j moves focus WITH the selection onto the next card, never left behind
    assert out["boardSecondJMovedFocus"] is True, out
    # the detail panel shows the selection (not the "select a card" placeholder) once one exists
    assert out["boardDetailShowsSelection"] is True, out
    # scrolling the board, then an ordinary redraw (the watched card's own age ticked) - the
    # container, the selected card and its focus all survive, exactly like the stream's thread/rail
    assert out["boardScrollKept"] is True, out
    assert out["boardContainerKept"] is True, out
    assert out["boardFocusKept"] is True, out
    # Escape clears the board selection
    assert out["boardSelectionClearedByEscape"] is True, out
    # F4: native Enter and Space (real CDP key events, not synthetic DOM ones) activate whichever
    # board card actually holds focus - a role="button" article gets none of this for free
    assert out["boardEnterActivatesFocusedCard"] is True, out
    assert out["boardSpaceActivatesFocusedCard"] is True, out
    # N2 (PR #221 delta round 2): the board's own Enter/Space handler must consume a key ONLY when
    # it actually handled a board card - a focused Conversation link or help button, both real
    # server-rendered/page-built controls unrelated to any card, keep their own native activation
    assert out["n2ConversationLinkNavigatesOnEnter"] is True, out
    assert out["n2HelpButtonStillOpensOnEnter"] is True, out


def _run_check_once(url: str, profile: Path, *extra_args: str):
    """One start of the node check without the retry (for the tests that look at one run), with the same look at the
    browser's saved account state afterwards."""
    flags = _browser_launch_flags(platform.system())
    return _run_node_check(["node", str(CHECK), BROWSER, url, str(profile), json.dumps(flags), *extra_args],
                           profile, subprocess.run, _assert_signed_out)


def test_thread_scroll_and_focus_survive_redraws_in_a_real_browser(page) -> None:
    url, profile = page
    out = run_browser_check(url, profile, _browser_launch_flags(platform.system()), behaviour=_assert_measurements,
                            before_retry=page.restart_clock)
    _assert_measurements(out)
    # the page raised no exception and the console CSP blocked nothing
    assert out["problems"] == [], out["problems"]


def test_a_test_browser_opens_only_our_page_and_signs_in_to_no_account(page) -> None:
    """After the start, and again after the page has loaded, the only things open are the browser's own window, an
    empty tab and our page: no account's pages, no extension pages or workers, no web page. (Edge on Windows signed in
    the owner's account by itself in a new profile and opened such pages; the switches in
    console2_browser_switches.json stop it.) The check reads the list of open pages over DevTools and needs no
    internet. The profile folder is the fixture's and is deleted at the end."""
    url, profile = page
    # ONE rule for what may be open: the check's own (console2_browser_check.mjs, classifyOpenPages). It ends the run at
    # once on a foreign page (exit 87), and run_browser_check checks the saved account state of every browser it
    # started, so reaching the next line already means both held. This test does not judge the pages a second time;
    # it only requires that both looks saw a list with a page in it.
    out = run_browser_check(url, profile, _browser_launch_flags(platform.system()), behaviour=_assert_measurements,
                            before_retry=page.restart_clock)
    for when in ("atStart", "afterLoad"):
        assert any(kind.startswith("page ") for kind in out["openTargets"][when]), out["openTargets"]
    assert _account_state(profile) == 0


def test_the_conversation_opens_at_the_newest_message_when_a_phone_taps_lead(page) -> None:
    """#1121: at 390 px the page opens on "Needs you" and the conversation is hidden. The first tap on "Lead" must
    show it at the newest message (30 messages in the fixture), not at the oldest. Real window, real tap, real
    layout."""
    url, profile = page
    result = _run_check_once(url, profile, "phone")
    assert result.returncode == 0, result.stderr
    phone = json.loads(result.stdout)["phone"]
    shown = json.dumps(phone)
    assert phone["thread"] and phone["width"] == 390 and phone["tab"] == "lead", shown
    assert phone["client"] > 0 and phone["messages"] == 30, shown
    assert phone["newestInView"] is True and phone["oldestInView"] is False, shown
    assert phone["top"] + phone["client"] >= phone["height"] - 2, shown  # scrolled to the end


@pytest.mark.parametrize("slow_first_draw_page", [26.0], indirect=True)
def test_the_phone_case_waits_for_a_late_first_draw(slow_first_draw_page) -> None:
    """The phone case gave up after 20 s on a slow runner while the desktop case waits 60 s (#315). The data here
    arrives 26 s late, past the old limit: the case must wait for the draw and then measure it."""
    url, profile = slow_first_draw_page
    result = _run_check_once(url, profile, "phone")
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout)["phone"]["newestInView"] is True, result.stdout


def test_check_catches_a_page_that_is_not_ours(page) -> None:
    """Negative control for the check above: with one more page opened on purpose (the browser is asked to open an
    address of a reserved name that never resolves), the run must end with the "isolation" exit code and say
    "foreign page" naming exactly that one page by kind. Without this the check could pass because it looks at
    nothing."""
    url, profile = page
    result = _run_check_once(url, profile, "extra-page")
    assert result.returncode == ISOLATION_EXIT, result.stderr
    # exactly one foreign page: the check's one plain line names that page and no other (an exact line, not a substring)
    foreign = [line for line in result.stderr.splitlines() if "foreign page" in line or "could not read" in line]
    assert foreign == ["foreign page (afterLoad): page http"], result.stderr


def test_browser_chooses_own_port_while_legacy_port_is_held(page) -> None:
    """A held old-range port is irrelevant when the browser chooses its own port.

    This is a wiring control: the old random chooser still passes about 499 in
    500 runs. The deterministic Node tests cover collision and ownership errors.
    """
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
        for port in range(9300, 9800):
            try:
                listener.bind(("127.0.0.1", port))
                break
            except OSError as error:
                if error.errno != errno.EADDRINUSE and getattr(error, "winerror", None) != 10048:
                    raise
        else:
            pytest.fail("the control cannot run: all 500 legacy debugging ports (9300-9799) are already in use, "
                        "free one or stop what holds them", pytrace=False)
        listener.listen()
        url, profile = page
        out = run_browser_check(
            url, profile, _browser_launch_flags(platform.system()), behaviour=_assert_measurements,
            before_retry=page.restart_clock,
        )
        _assert_measurements(out)
        assert out["problems"] == [], out["problems"]


def test_check_catches_a_redraw_that_breaks_scroll_after_setup(page) -> None:
    """Negative control for dev-4 finding F1: console2_browser_check.mjs's own "scroll" sabotage
    mode installs a MutationObserver that snaps the thread back to its bottom on every age
    redraw. If the scroll-setup (capturing the thread, writing scrollTop=250) and the age
    baseline it waits against were ever split back into two separate CDP round-trips, a redraw
    landing BETWEEN them would satisfy waitForAgeChange on evidence of the WRONG redraw - one
    that happened BEFORE our own scrollTop=250 write - and this sabotage would go completely
    undetected (afterRedraw.top would still read 250, the value WE just wrote, not yet touched
    by the sabotage's own reaction to a LATER redraw). With setup and baseline atomic, the
    sabotage is reliably caught: this must fail (afterRedraw.top != 250), never pass.
    """
    url, profile = page
    result = _run_check_once(url, profile, "scroll")
    assert result.returncode == 0, result.stderr
    out = json.loads(result.stdout)
    assert out["ageMoved"] is True, "the redraws really happened"
    assert out["afterRedraw"]["top"] != 250, (
        "the sabotage should have snapped scrollTop away from 250 on the redraw that followed "
        "setup - if this is 250, the atomic setup+baseline fix has regressed and a redraw "
        "landing before setup is being mistaken for one that happened after it"
    )


def test_check_waits_for_a_late_first_draw_instead_of_failing_on_a_missing_label(slow_first_draw_page) -> None:
    """#315, second symptom ("watched age label not found" on a loaded Windows runner): the check used to
    sleep a fixed 3.5 s after loading the page and then look for the watched label ONCE. On a runner whose
    first draw took longer, that one look found nothing and the test failed on a race, not on a real fault.
    The data here arrives 6 s late: the check must wait for the draw (bounded) and then pass."""
    out = _check_late_first_draw(slow_first_draw_page)
    _assert_late_first_draw(out)
    assert out["problems"] == [], out["problems"]  # no console error and no page exception while it waited


def _assert_late_first_draw(out: dict) -> None:
    assert out["initial"]["connected"] is True
    assert out["watchedLabelInitialText"], out


def _check_late_first_draw(page: _Page, run=subprocess.run, verify=None) -> dict:
    """The late-first-draw check, through the file's one retry for a buffer-space-only result (#226);
    the retry restarts the page's clock, so it waits for the slow data again."""
    flags = _browser_launch_flags(platform.system())
    return run_browser_check(*page, flags, run=run, behaviour=_assert_late_first_draw,
                             before_retry=page.restart_clock, verify=verify)



# --- #315: the buffer-space retry, proved with a stand-in for the node check (no browser needed) ----

def _standin(*answers):
    """A stand-in for subprocess.run that returns the given check results one after another, and
    records every command line it was given."""
    calls: list[list[str]] = []

    def run(command, **kwargs):
        calls.append(command)
        answer = answers[len(calls) - 1]
        if isinstance(answer, int):  # a check that exits with an error
            return subprocess.CompletedProcess(command, answer, stdout=ENDED_LINE + "\n", stderr="the check broke")
        if isinstance(answer, str):  # a check that exits with an error and says this
            return subprocess.CompletedProcess(command, 1, stdout=ENDED_LINE + "\n", stderr=answer)
        measured = answer if isinstance(answer, dict) else {"problems": answer}
        return subprocess.CompletedProcess(command, 0, stdout=json.dumps(measured) + "\n" + ENDED_LINE + "\n",
                                           stderr="")

    return run, calls


def _check_with(*answers, tmp_path: Path, behaviour=None):
    run, calls = _standin(*answers)
    out = run_browser_check("http://x/v2", tmp_path / "profile", ["--f"], browser="browser", run=run,
                            behaviour=behaviour, verify=_no_verify)
    return out, calls


def test_one_buffer_space_error_is_retried_once_in_a_fresh_profile_and_then_passes(tmp_path, capsys) -> None:
    out, calls = _check_with([BUFFER_SPACE_PROBLEM], [], tmp_path=tmp_path)
    assert out["problems"] == [] and len(calls) == 2
    assert calls[0][4] != calls[1][4] and calls[1][4].endswith("profile-retry")  # a fresh profile folder
    printed = capsys.readouterr().out
    assert "retrying once" in printed and "ERR_NO_BUFFER_SPACE" in printed  # said in the test output


def test_a_second_buffer_space_error_is_not_retried_again_and_so_fails_the_test(tmp_path) -> None:
    out, calls = _check_with([BUFFER_SPACE_PROBLEM], [BUFFER_SPACE_PROBLEM, BUFFER_SPACE_PROBLEM],
                             tmp_path=tmp_path)
    assert len(calls) == 2  # exactly one retry
    assert out["problems"] == [BUFFER_SPACE_PROBLEM, BUFFER_SPACE_PROBLEM]  # the test's own check then fails


@pytest.mark.parametrize("problems", [
    ["log: Failed to load resource: net::ERR_CONNECTION_REFUSED"],
    ['exception: "Uncaught TypeError"'],
    [BUFFER_SPACE_PROBLEM, "log: Refused to load the script because it violates the Content Security Policy"],
    ["log: Failed to load resource: net::ERR_NO_BUFFER_SPACE_2"],
], ids=["other network error", "page exception", "mixed with a real error", "a similar but different line"])
def test_any_other_console_problem_fails_at_once_without_a_retry(problems, tmp_path, capsys) -> None:
    out, calls = _check_with(problems, [], tmp_path=tmp_path)
    assert len(calls) == 1 and out["problems"] == problems
    assert "retrying" not in capsys.readouterr().out


# #944: one macOS run took the whole 240 s with no output; which step it was waiting in is not known.
# Exit 86 (a start-up limit fired) is retried once; see the control after these two tests.
def test_a_browser_that_never_answered_is_retried_once_in_a_fresh_profile(tmp_path, capsys) -> None:
    out, calls = _check_with(NO_ANSWER_EXIT, [], tmp_path=tmp_path)
    assert out["problems"] == [] and len(calls) == 2 and calls[1][4].endswith("profile-retry")
    assert "never answered" in capsys.readouterr().out


def test_a_browser_that_never_started_is_retried_and_the_output_says_why(tmp_path, capsys) -> None:  # #229
    said = "console2 browser check: no start: the browser was killed before it was ready"
    answers, verified = iter([(NO_ANSWER_EXIT, said), (0, "")]), []

    def run(command, **kwargs):
        code, errors = next(answers)
        return subprocess.CompletedProcess(command, code, stdout='{"problems": []}\n' + ENDED_LINE, stderr=errors)

    run_browser_check("http://x/v2", tmp_path / "profile", [], browser="browser", run=run, verify=verified.append)
    assert said in capsys.readouterr().out and verified == [tmp_path / "profile-retry"]  # nothing saved: not read


def test_page_text_that_contains_the_marker_does_not_earn_the_retry(tmp_path) -> None:
    # the reader's control (#955): a real page error that merely quotes the marker, with the check exiting 1
    run, calls = _standin("the browser answered\nError: page exception: BROWSER_NO_ANSWER")
    with pytest.raises(AssertionError, match="page exception"):
        run_browser_check("http://x/v2", tmp_path / "profile", [], browser="browser", run=run, verify=_no_verify)
    assert len(calls) == 1


def test_a_browser_that_never_answers_twice_fails_without_a_third_try(tmp_path) -> None:
    run, calls = _standin(NO_ANSWER_EXIT, NO_ANSWER_EXIT)
    with pytest.raises(AssertionError):
        run_browser_check("http://x/v2", tmp_path / "profile", [], browser="browser", run=run, verify=_no_verify)
    assert len(calls) == 2


def test_a_check_that_exits_with_an_error_is_never_retried(tmp_path) -> None:
    run, calls = _standin(1)
    with pytest.raises(AssertionError, match="the check broke"):
        run_browser_check("http://x/v2", tmp_path / "profile", [], browser="browser", run=run, verify=_no_verify)
    assert len(calls) == 1


def test_a_clean_first_run_runs_the_check_once(tmp_path) -> None:
    out, calls = _check_with([], tmp_path=tmp_path)
    assert out["problems"] == [] and len(calls) == 1


def _page_behaves(out: dict) -> None:
    """A small stand-in for _assert_measurements: the page kept its scroll position."""
    assert out["threadKept"] is True and out["afterRedraw"]["top"] == 250, out


def test_a_buffer_error_does_not_excuse_a_page_that_misbehaved_in_the_same_run(tmp_path, capsys) -> None:
    """The retry forgives the machine's network error, never broken page behaviour. The first run has the
    buffer line AND a lost scroll position; a clean second run must not wipe that out."""
    broken_first = {"problems": [BUFFER_SPACE_PROBLEM], "threadKept": False, "afterRedraw": {"top": 999}}
    clean_second = {"problems": [], "threadKept": True, "afterRedraw": {"top": 250}}
    with pytest.raises(AssertionError):
        _check_with(broken_first, clean_second, tmp_path=tmp_path, behaviour=_page_behaves)
    assert "retrying" not in capsys.readouterr().out


def test_a_buffer_error_with_otherwise_good_measurements_is_still_retried(tmp_path) -> None:
    good_first = {"problems": [BUFFER_SPACE_PROBLEM], "threadKept": True, "afterRedraw": {"top": 250}}
    clean_second = {"problems": [], "threadKept": True, "afterRedraw": {"top": 250}}
    out, calls = _check_with(good_first, clean_second, tmp_path=tmp_path, behaviour=_page_behaves)
    assert out["problems"] == [] and len(calls) == 2


def test_check_does_not_hide_a_page_exception_raised_while_it_waits_for_the_first_draw(
        one_shot_query_error_page) -> None:
    """The first-draw wait retries a label that is not there yet, and nothing else. A query that raises in
    the page (here one injected TypeError, once) must fail the check with its cause, not be retried until a
    later good query hides it."""
    url, profile = one_shot_query_error_page
    result = _run_check_once(url, profile)
    assert result.returncode != 0, "the injected page exception was swallowed"
    assert "injected query failure" in result.stderr, result.stderr
    assert "watched age label not found" not in result.stderr, result.stderr  # not replaced by the absent-label message


def _watched_card_age(url: str) -> int:
    """What the page's own data request would show for the watched card (card-2) right now."""
    origin = url.rsplit("/", 1)[0]
    with urllib.request.urlopen(origin + "/api/attention", timeout=10) as reply:  # noqa: S310 - the local fixture
        items = json.loads(reply.read())["items"]
    return next(item["age_seconds"] for item in items if item["id"] == "card-2")


def test_the_retry_starts_its_cards_young_again_even_if_the_first_attempt_took_long(tmp_path) -> None:
    """#315: the retry used a fresh browser profile but the same test server, whose aging clock starts once
    and runs at 60x. With a 65 s gap between the attempts the retry's watched card was already 3,950 s old
    (shown as "1h") instead of 50 s, and the check refused a healthy page. The clock must restart for
    every attempt."""
    now = {"t": 1000.0}
    handler = _handler(monotonic=lambda: now["t"])
    srv = _serve(handler)
    ages: list[int] = []
    url = f"http://127.0.0.1:{srv.server_address[1]}/v2"
    try:
        def run(command, **kwargs):
            ages.append(_watched_card_age(url))  # the page's first data request of this attempt
            if len(ages) == 1:
                now["t"] += 65.0  # the first attempt takes long to finish, the second to start
                measured = {"problems": [BUFFER_SPACE_PROBLEM]}
            else:
                measured = {"problems": []}
            return subprocess.CompletedProcess(command, 0, stdout=json.dumps(measured) + "\n" + ENDED_LINE + "\n",
                                               stderr="")

        out = run_browser_check(url, tmp_path / "profile", [], browser="browser", run=run,
                                before_retry=handler.restart_clock, verify=_no_verify)
    finally:
        srv.shutdown()
        srv.server_close()
    assert out["problems"] == []
    assert ages == [50, 50], ages  # not [50, 3950]


# --- #226: the late-first-draw check goes through the same one-retry path (stand-in, no browser needed) ---

LATE_GOOD = {"initial": {"connected": True}, "watchedLabelInitialText": "5s", "problems": []}


def test_late_first_draw_check_retries_a_buffer_space_only_result_once(tmp_path) -> None:
    run, calls = _standin({**LATE_GOOD, "problems": [BUFFER_SPACE_PROBLEM]}, LATE_GOOD)
    out = _check_late_first_draw(_Page("http://x/v2", tmp_path / "profile", lambda: None), run=run, verify=_no_verify)
    assert out["problems"] == [] and len(calls) == 2


def test_late_first_draw_check_still_fails_on_a_real_problem_without_a_retry(tmp_path) -> None:
    run, calls = _standin({**LATE_GOOD, "problems": ['exception: "Uncaught TypeError"']}, LATE_GOOD)
    out = _check_late_first_draw(_Page("http://x/v2", tmp_path / "profile", lambda: None), run=run, verify=_no_verify)
    assert len(calls) == 1 and out["problems"] == ['exception: "Uncaught TypeError"']



def test_late_first_draw_retry_starts_from_a_fresh_page(monkeypatch, tmp_path) -> None:
    """The retry must see the page as the first attempt did: the slow data waits 6 s again and the cards
    start young again, not carry on from where the first attempt left them (#226 review)."""
    now, waits, ages = {"t": 1000.0}, [], []
    monkeypatch.setattr(time, "sleep", lambda s: (waits.append(s), now.__setitem__("t", now["t"] + s)))
    handler = _handler(monotonic=lambda: now["t"], api_delay_s=6.0)
    srv = _serve(handler)
    url = f"http://127.0.0.1:{srv.server_address[1]}/v2"
    try:
        def run(command, **kwargs):
            ages.append(_watched_card_age(url))
            first = len(ages) == 1
            now["t"] += 65.0 if first else 0.0  # the first attempt takes long to finish
            measured = {**LATE_GOOD, "problems": [BUFFER_SPACE_PROBLEM] if first else []}
            return subprocess.CompletedProcess(command, 0, stdout=json.dumps(measured) + "\n" + ENDED_LINE + "\n",
                                               stderr="")

        _check_late_first_draw(_Page(url, tmp_path / "profile", handler.restart_clock), run=run, verify=_no_verify)
    finally:
        srv.shutdown()
        srv.server_close()
    assert (ages, waits) == ([50, 50], [6.0, 6.0])
