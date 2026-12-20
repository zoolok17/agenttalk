"""#1144: when the browser check does not say that its browser ended, the failure says what the check did tell us.
No browser and no node is started here: the check is replaced by a stand-in."""

from __future__ import annotations

import subprocess
from types import SimpleNamespace

import pytest
import test_console2_browser as browser_test


def _timed_out(stderr):
    return subprocess.TimeoutExpired(["node", "SECRET-ARGUMENT"], 280, stderr=stderr)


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
    # fresh copies, so that nothing here stops the real-browser tests of the same run
    monkeypatch.setattr(browser_test, "_NOT_CONFIRMED_ENDED", set())
    monkeypatch.setattr(browser_test, "_STOP_STARTING_BROWSERS", [])
    ticks = iter([100.0, 100.5])
    monkeypatch.setattr(browser_test, "time", SimpleNamespace(monotonic=lambda: next(ticks)))
    verified = []

    def run(command, **options):
        if isinstance(answer, Exception):
            raise answer
        return answer

    with pytest.raises(AssertionError) as failure:
        browser_test._run_node_check(["node"], tmp_path / "profile", run, verified.append)
    message = str(failure.value)
    assert "a test browser was not confirmed ended" in message and "folder profile stays in place" in message
    assert f"the check {ended} after 0.5 s" in message
    assert message.endswith(f"its error text: {text}")
    assert "CUT-OFF" not in message and "SECRET-ARGUMENT" not in message
    # as before: the folder stays, no further browser starts, the saved state is not read
    assert browser_test._NOT_CONFIRMED_ENDED == {tmp_path / "profile"}
    assert len(browser_test._STOP_STARTING_BROWSERS) == 1 and verified == []
