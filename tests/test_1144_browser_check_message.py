"""#1144: when the browser check does not say that its browser ended, the failure says what the check did tell us.
No browser and no node is started here: the check is replaced by a stand-in."""

from __future__ import annotations

import json
import subprocess
from types import SimpleNamespace

import pytest
import test_console2_browser as browser_test


def _timed_out(stderr):
    return subprocess.TimeoutExpired(["node", "SECRET-ARGUMENT"], 280, stderr=stderr)


def _failure(monkeypatch, profile, answer) -> str:
    """The message of a check that gives ``answer`` (or raises it); what must hold each time is checked here."""
    # fresh copies, so that nothing here stops the real-browser tests of the same run
    monkeypatch.setattr(browser_test, "_NOT_CONFIRMED_ENDED", set())
    monkeypatch.setattr(browser_test, "_STOP_STARTING_BROWSERS", [])
    ticks = iter([100.0, 100.5])
    monkeypatch.setattr(browser_test, "time", SimpleNamespace(monotonic=lambda: next(ticks)))
    verified = []

    def run(command, **options):
        if isinstance(answer, BaseException):
            raise answer
        return answer

    with pytest.raises(AssertionError, match="a test browser was not confirmed ended") as failure:
        browser_test._run_node_check(["node"], profile, run, verified.append)
    # as before: the folder stays and is named, no further browser starts, the saved state is not read
    assert browser_test._NOT_CONFIRMED_ENDED == {profile}
    assert len(browser_test._STOP_STARTING_BROWSERS) == 1 and verified == []
    assert f"folder {profile.name} stays in place" in str(failure.value)
    return str(failure.value)


@pytest.mark.parametrize(
    "answer, ended, text",
    [
        (
            subprocess.CompletedProcess([], 88, stdout="{}\n", stderr="the process exited early"),
            "ended with exit code 88",
            "the process exited early",
        ),
        (
            subprocess.CompletedProcess([], 1, stdout="", stderr="CUT-OFF" + "x" * 1993 + "the end"),
            "ended with exit code 1",
            "x" * 1993 + "the end",
        ),
        (_timed_out("no answer yet"), "timed out", "no answer yet"),
        # bytes, also with text=True: Linux and macOS
        (_timed_out(b"half a letter \xc3"), "timed out", "half a letter \ufffd"),
        (_timed_out(None), "timed out", "(none)"),
        (FileNotFoundError("node"), "was ended by FileNotFoundError", "(none)"),
    ],
    ids=["exit", "long text", "timeout", "timeout with bytes", "timeout without text", "error"],
)
def test_an_unconfirmed_end_says_how_the_check_ended_and_what_it_said(tmp_path, monkeypatch, answer, ended, text):
    message = _failure(monkeypatch, tmp_path / "profile", answer)
    assert message.endswith(f"the check {ended} after 0.5 s; its error text: {text}")
    assert "CUT-OFF" not in message and "SECRET-ARGUMENT" not in message


def test_a_page_exception_is_told_without_the_address_of_the_page(tmp_path, monkeypatch):
    """As the check's `evaluate` builds it: the whole exception as JSON, with a JavaScript stack inside."""
    stack = "Error: card is gone\n    at draw (http://invented.example:8123/v2/INVENTED?seat=x:10:5)"
    stack += "\n    at go (blob:INVENTED)"
    page = "Error: page exception: " + json.dumps({"className": "Error", "description": stack})
    own = "\n    at evaluate (file:///C:/Users/INVENTED/tests/console2_browser_check.mjs:433:34)\n"
    more = (
        "INVENTED@example.test ws://127.0.0.1:9/INVENTED 127.0.0.1:8123/INVENTED http%3A%2F%2FINVENTED about:INVENTED"
    )
    message = _failure(monkeypatch, tmp_path / "profile", subprocess.CompletedProcess([], 1, "", page + own + more))
    assert "INVENTED" not in message and "invented" not in message and "8123" not in message
    assert message.count("(address removed)") == 7
    assert "page exception" in message and "card is gone" in message and "at draw" in message
    assert "at evaluate console2_browser_check.mjs:433:34" in message  # where the check stopped is still told


def test_an_address_that_the_cut_would_split_is_taken_out_too(tmp_path, monkeypatch):
    text = "http://invented.example/" + "INVENTED" * 10 + " " + "x" * 1950
    message = _failure(monkeypatch, tmp_path / "profile", subprocess.CompletedProcess([], 1, "", text))
    assert "INVENTED" not in message and message.endswith("x" * 1950)


class _RaisingText(Exception):
    @property
    def stderr(self):
        raise RuntimeError("no text")


@pytest.mark.parametrize(
    "answer, end",
    [
        (_timed_out(1), "(diagnostic unavailable: TypeError)"),
        (subprocess.CompletedProcess([], 1, "", 1), "(diagnostic unavailable: TypeError)"),
        (_RaisingText(), "(diagnostic unavailable: RuntimeError)"),
        (None, "the check was ended by AttributeError after 0.5 s; its error text: (none)"),
    ],
    ids=["error with a number", "result with a number", "raising property", "no result"],
)
def test_malformed_error_text_never_hides_the_unconfirmed_end(tmp_path, monkeypatch, answer, end):
    assert _failure(monkeypatch, tmp_path / "profile", answer).endswith(end)
