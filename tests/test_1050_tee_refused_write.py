"""#1050: the wrapper's stderr tee must not turn a refused write into exit code 120.

When the real standard error is a pipe whose reader has closed, the tee swallows the write error, but the refused
bytes stay in the real stream's buffered layer; Python tries to flush them again at exit, fails, and the process
exits 120 instead of its own code. An in-process test cannot see this (pytest's capture has no buffered layer), so
each case runs the tee, installed the way the wrapper installs it, in a child process whose stderr is such a pipe.
"""

import os
import subprocess
import sys

import pytest

from agenttalk import wrapper_logs

OWN_EXIT = 7
NONCE = "a" * 32
MAX_BYTES = 4096  # the smallest supported cap; with two segments the inherited stream may take 2048 bytes
SEGMENTS = 2

CHILD = f"""\
import sys

from agenttalk import wrapper_logs

with wrapper_logs.installed_standard_streams_from_environment(expected_nonce={NONCE!r}):
    if sys.argv[1] == "line":
        sys.stderr.write("an ordinary diagnostic line\\n")
    elif sys.argv[1] == "over-cap":
        sys.stderr.write("x" * 5000 + "\\n")
sys.exit({OWN_EXIT})
"""


def closed_pipe():
    """A pipe whose reader is already closed: (write end) or a skip where writing to it does not fail."""
    read_end, write_end = os.pipe()
    os.close(read_end)
    try:
        os.write(write_end, b"x")
    except OSError:
        return write_end
    os.close(write_end)
    pytest.skip("a write to a pipe whose reader is closed does not fail on this platform")


def run_child(tmp_path, mode, *, base_bytes=0):
    script = tmp_path / "child.py"
    script.write_text(CHILD, encoding="utf-8")
    logs = tmp_path / "logs"
    logs.mkdir()
    (logs / "stderr.log").write_bytes(b"x" * base_bytes)
    env = {
        **os.environ,
        wrapper_logs.ENV_STDOUT_PATH: str(logs / "stdout.log"),
        wrapper_logs.ENV_STDERR_PATH: str(logs / "stderr.log"),
        wrapper_logs.ENV_LAUNCH_NONCE: NONCE,
        wrapper_logs.ENV_MAX_BYTES: str(MAX_BYTES),
        wrapper_logs.ENV_SEGMENT_COUNT: str(SEGMENTS),
    }
    write_end = closed_pipe()
    try:
        return logs, subprocess.run(  # noqa: S603 - this interpreter, a script the test wrote, no shell
            [sys.executable, str(script), mode],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=write_end,
            env=env,
            timeout=120,
            check=False,
        )
    finally:
        os.close(write_end)


@pytest.mark.parametrize(
    "mode, base_bytes",
    [
        ("nothing", 0),  # control: nothing goes to the broken stream
        ("line", 0),  # one ordinary diagnostic line
        ("over-cap", 0),  # a write that crosses the cap: the first 2048 bytes still go to the broken stream
        ("over-cap", MAX_BYTES // SEGMENTS),  # the inherited stream is already at its cap: nothing is forwarded
    ],
    ids=["nothing-written", "one-line", "crossing-the-cap", "past-the-cap"],
)
def test_the_child_keeps_its_own_exit_code_when_stderr_is_a_closed_pipe(tmp_path, mode, base_bytes):
    logs, child = run_child(tmp_path, mode, base_bytes=base_bytes)
    assert (logs / ".committed").exists(), "the tee was not installed in the child"  # the installer's own marker
    assert child.returncode == OWN_EXIT, f"{mode}: exit {child.returncode}, expected the child's own {OWN_EXIT}"
