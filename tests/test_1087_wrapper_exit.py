"""A refused standard-stream flush must not replace the wrapper's own exit code."""

import os
import subprocess
import sys
from pathlib import Path

import pytest

from agenttalk import wrapper_logs

NONCE = "a" * 32
OWN_EXIT = 7

CHILD = r"""
import sys
from types import SimpleNamespace
from agenttalk import cli

mode = sys.argv[1]
if mode == "queued-stdout":
    sys.stdout.write("earlier stdout")
elif mode == "queued-stderr":
    sys.stderr.write("earlier stderr")

def wrapper(args):
    if mode in ("tee-stdout", "working"):
        sys.stdout.write("wrapper output\n")
    return 7

cli._cmd_wrap_with_logging = wrapper
cli.main = lambda argv: cli.cmd_wrap(SimpleNamespace(agent="worker", supervisor_launch_nonce="a" * 32))
sys.exit(cli.console_main([]))
"""


@pytest.mark.parametrize("mode", ["tee-stdout", "queued-stdout", "queued-stderr"])
def test_broken_stream_keeps_wrapper_exit_code(tmp_path, mode):
    read_end, write_end = os.pipe()
    os.close(read_end)
    try:
        try:
            os.write(write_end, b"x")
        except OSError:
            pass
        else:
            pytest.skip("platform does not refuse a pipe without a reader")
        env = {
            "SystemRoot": os.environ.get("SystemRoot", ""),
            "PATH": os.environ.get("PATH", ""),
            "PYTHONPATH": str(Path(__file__).resolve().parents[1] / "src"),
            "TEMP": str(tmp_path),
            "TMP": str(tmp_path),
            "USERPROFILE": str(tmp_path),
            "TEST_SECRET": "made-up-test-secret",
            wrapper_logs.ENV_STDOUT_PATH: str(tmp_path / "stdout.log"),
            wrapper_logs.ENV_STDERR_PATH: str(tmp_path / "stderr.log"),
            wrapper_logs.ENV_LAUNCH_NONCE: NONCE,
        }
        broken_stdout = mode != "queued-stderr"
        child = subprocess.run(
            [sys.executable, "-c", CHILD, mode],
            stdout=write_end if broken_stdout else subprocess.PIPE,
            stderr=subprocess.PIPE if broken_stdout else write_end,
            env=env,
            timeout=30,
            check=False,
        )
    finally:
        os.close(write_end)
    assert (tmp_path / ".committed").exists()
    assert child.returncode == OWN_EXIT


def test_working_output_is_preserved(tmp_path):
    env = {
        "SystemRoot": os.environ.get("SystemRoot", ""),
        "PATH": os.environ.get("PATH", ""),
        "PYTHONPATH": str(Path(__file__).resolve().parents[1] / "src"),
        "TEMP": str(tmp_path),
        "TMP": str(tmp_path),
        "USERPROFILE": str(tmp_path),
        "TEST_SECRET": "made-up-test-secret",
        wrapper_logs.ENV_STDOUT_PATH: str(tmp_path / "stdout.log"),
        wrapper_logs.ENV_STDERR_PATH: str(tmp_path / "stderr.log"),
        wrapper_logs.ENV_LAUNCH_NONCE: NONCE,
    }
    child = subprocess.run(
        [sys.executable, "-c", CHILD, "working"], capture_output=True, env=env, timeout=30, check=False
    )
    assert (child.returncode, child.stdout) == (OWN_EXIT, b"wrapper output\n")
