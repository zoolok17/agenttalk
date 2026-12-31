"""#859: the shared ask-wait-report helper. It asks a process known only by a number to leave, waits for it to show
that it has ended, and reports one that has not; it never stops anything."""

import threading
import time
import types
from pathlib import Path

import pytest

import process_test_helpers as helpers
from test_process_cleanup_rule import stops_by_number  # noqa: F401 - the trap, used by name


def _fast_clock():
    """A clock that jumps one second per look, so a wait of 20 s does not take 20 s."""
    ticks = iter(range(100_000))
    return types.SimpleNamespace(monotonic=lambda: next(ticks), sleep=lambda seconds: None)


def test_a_process_that_does_not_leave_is_reported_and_never_stopped(tmp_path, stops_by_number):  # noqa: F811
    leave = tmp_path / "leave"

    with pytest.raises(AssertionError, match=r"process 4242 .*has not left.*it was not stopped"):
        helpers.ask_wait_report([4242], leave, look=lambda pid: "alive", clock=_fast_clock())

    assert leave.is_file() and stops_by_number == []


def test_an_answer_that_could_not_look_is_never_taken_for_ended(tmp_path, stops_by_number):  # noqa: F811
    looks = {1111: "ended", 2222: "unknown"}

    with pytest.raises(AssertionError) as failed:
        helpers.ask_wait_report([1111, 2222], tmp_path / "leave", look=looks.__getitem__, clock=_fast_clock())

    assert "2222" in str(failed.value) and "1111" not in str(failed.value) and stops_by_number == []


def test_processes_that_leave_are_waited_for_and_nothing_is_reported(tmp_path, stops_by_number):  # noqa: F811
    looked: dict = {}

    def look_twice(pid):  # each one has left by its second look
        looked[pid] = looked.get(pid, 0) + 1
        return "ended" if looked[pid] >= 2 else "alive"

    helpers.ask_wait_report([1, 2], tmp_path / "leave", look=look_twice, clock=_fast_clock())

    assert looked == {1: 2, 2: 2} and stops_by_number == []


def test_a_leave_file_that_cannot_be_written_is_reported_after_the_wait(tmp_path, stops_by_number):  # noqa: F811
    looked = []
    missing = tmp_path / "no-such-folder" / "leave"

    with pytest.raises(AssertionError, match="could not be written"):
        helpers.ask_wait_report([4242], missing, look=lambda pid: looked.append(pid) or "ended", clock=_fast_clock())

    assert looked and stops_by_number == []  # it still waited for the process


@pytest.mark.parametrize(
    ("text", "number"),
    [("", None), ("42", None), ("4242", None), ("4242\n", 4242), (" 4242 \n", 4242), ("abc\n", None)],
    ids=["empty", "half", "no-line-ending", "complete", "spaces", "not-a-number"],
)
def test_a_number_counts_only_once_its_line_is_complete(tmp_path, text, number):
    pid_file = tmp_path / "pid"
    pid_file.write_text(text, encoding="utf-8")

    assert helpers.read_pid_file(pid_file) == number


def test_a_missing_number_file_has_no_number(tmp_path):
    assert helpers.read_pid_file(tmp_path / "pid") is None


def test_an_empty_or_half_written_number_file_is_read_again_until_it_is_complete(tmp_path, stops_by_number):  # noqa: F811
    # The maintainers' P3: a file that is there but not yet complete is "not started yet", never a number to wait for.
    pid_file = tmp_path / "pid"
    pid_file.write_text("", encoding="utf-8")

    def write_later():
        time.sleep(0.3)
        pid_file.write_text("42", encoding="utf-8")  # half written: the first digits of 4242
        time.sleep(0.3)
        pid_file.write_text("4242\n", encoding="utf-8")

    writer = threading.Thread(target=write_later)
    writer.start()
    looked = []
    try:
        helpers.ask_wait_report_for_pid_file(
            pid_file, tmp_path / "leave", look=lambda pid: looked.append(pid) or "ended"
        )
    finally:
        writer.join()

    assert looked and set(looked) == {4242} and stops_by_number == []


def test_a_helper_that_never_wrote_its_number_leaves_nothing_to_wait_for(tmp_path, stops_by_number):  # noqa: F811
    leave = tmp_path / "leave"
    looked = []

    helpers.ask_wait_report_for_pid_file(
        tmp_path / "pid", leave, look=lambda pid: looked.append(pid) or "alive", clock=_fast_clock()
    )

    assert leave.is_file() and looked == [] and stops_by_number == []  # the leave file is there for a late start


def test_a_number_file_that_holds_something_else_is_reported(tmp_path, stops_by_number):  # noqa: F811
    pid_file = tmp_path / "pid"
    pid_file.write_text("abc\n", encoding="utf-8")

    with pytest.raises(AssertionError, match="abc"):
        helpers.ask_wait_report_for_pid_file(
            pid_file, tmp_path / "leave", look=lambda pid: "ended", clock=_fast_clock()
        )

    assert stops_by_number == []


@pytest.mark.parametrize("text", ["4242", "not-a-pid"], ids=["digits", "not-a-number"])
def test_a_number_file_still_incomplete_at_the_end_of_the_wait_is_reported(tmp_path, stops_by_number, text):  # noqa: F811
    # Review round 2: a helper can stall while it writes its number, so a row still without its line ending at the end
    # of the wait is no proof that it never started. It is reported with the test, the file and its length; no number
    # is taken from it, and no process is looked at or stopped.
    pid_file, leave = tmp_path / "pid", tmp_path / "leave"
    pid_file.write_text(text, encoding="utf-8")
    looked = []

    with pytest.raises(AssertionError) as failed:
        helpers.ask_wait_report_for_pid_file(
            pid_file, leave, look=lambda pid: looked.append(pid) or "ended", clock=_fast_clock()
        )

    said = str(failed.value)
    assert "test_a_number_file_still_incomplete_at_the_end_of_the_wait_is_reported" in said
    assert str(pid_file) in said and f"{len(text)} characters" in said and "not-a-pid" not in said
    assert leave.is_file() and looked == [] and stops_by_number == []


def test_the_leave_file_is_written_before_the_number_is_waited_for(tmp_path, stops_by_number):  # noqa: F811
    # A helper that starts late finds the leave file at its first look and leaves at once.
    pid_file, leave = tmp_path / "pid", tmp_path / "leave"
    seen = []

    def look(pid):
        seen.append(leave.is_file())
        return "ended"

    pid_file.write_text("4242\n", encoding="utf-8")
    helpers.ask_wait_report_for_pid_file(pid_file, leave, look=look, clock=_fast_clock())

    assert seen and all(seen) and stops_by_number == []


def test_the_report_says_what_becomes_of_a_process_without_a_cap(tmp_path, stops_by_number):  # noqa: F811
    # Review round 1: the default "ends by itself within its fixed lifetime" is only true for a helper that has a cap.
    with pytest.raises(AssertionError) as failed:
        helpers.ask_wait_report(
            [4242], None, look=lambda pid: "alive", clock=_fast_clock(), then="it stays until it handles its release"
        )

    assert "it stays until it handles its release" in str(failed.value)
    assert "fixed lifetime" not in str(failed.value) and stops_by_number == []


@pytest.mark.parametrize("asked", [False, True], ids=["never-asked", "asked"])
def test_a_helper_loop_ends_within_its_cap_even_when_it_is_never_asked(tmp_path, asked):
    leave = tmp_path / "leave"
    if asked:
        leave.write_text("leave\n", encoding="utf-8")
    code = "\n".join(
        ["import time", "from pathlib import Path", f"leave = Path({str(leave)!r})"]
        + helpers.wait_for_leave_lines("leave", lifetime=0.5)
    )
    import subprocess
    import sys

    started = time.monotonic()
    child = subprocess.Popen([sys.executable, "-c", code])
    try:
        assert child.wait(timeout=30) == 0
    finally:
        if child.poll() is None:
            child.kill()  # this test's own process object, which the rule allows, and only after a failure
            child.wait(timeout=30)
    assert time.monotonic() - started < 25


def test_the_full_helper_loop_lasts_about_two_minutes():
    lines = helpers.wait_for_leave_lines("leave")
    assert lines[0] == f"for _ in range({round(helpers.HELPER_LIFETIME / 0.02)}):" and helpers.HELPER_LIFETIME == 120


def test_the_probe_says_ended_only_for_a_process_that_has_ended():
    import subprocess
    import sys

    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    try:
        assert helpers.state(child.pid) == "alive"
    finally:
        child.kill()  # this test's own process object: allowed by the rule
        child.wait()
    assert helpers.state(child.pid) == "ended"


def test_the_exit_grace_file_uses_the_shared_probe():
    import test_wrapper_exit_grace as exit_grace

    assert exit_grace._state is helpers.state
    assert Path(exit_grace.__file__).name == "test_wrapper_exit_grace.py"
