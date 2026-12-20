"""A refused standard-stream flush must not replace the wrapper's own exit code."""

import io
import os
import subprocess
import sys
from pathlib import Path

import pytest

from agenttalk import wrapper_logs
from agenttalk.store import Store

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
sys.exit(cli.console_main(["--root", "R", "wrap", "--for", "worker", "--", "codex"]))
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
        wrapper_logs.ENV_STDOUT_PATH: str(tmp_path / "stdout.log"),
        wrapper_logs.ENV_STDERR_PATH: str(tmp_path / "stderr.log"),
        wrapper_logs.ENV_LAUNCH_NONCE: NONCE,
    }
    child = subprocess.run(
        [sys.executable, "-c", CHILD, "working"], capture_output=True, env=env, timeout=30, check=False
    )
    assert (child.returncode, child.stdout) == (OWN_EXIT, b"wrapper output\n")


def test_wrap_leaves_working_streams_open_and_content_unchanged(monkeypatch):
    from agenttalk import cli

    stdout = io.StringIO("earlier stdout")
    stderr = io.StringIO("earlier stderr")
    monkeypatch.setattr(cli, "main", lambda argv: OWN_EXIT)
    with monkeypatch.context() as streams:
        streams.setattr(sys, "stdout", stdout)
        streams.setattr(sys, "stderr", stderr)
        result = cli.console_main(["--root", "R", "wrap", "--for", "worker", "--", "codex"])
    assert result == OWN_EXIT
    assert not stdout.closed and stdout.getvalue() == "earlier stdout"
    assert not stderr.closed and stderr.getvalue() == "earlier stderr"


@pytest.mark.parametrize("name", ["stdout", "stderr"])
def test_other_command_does_not_flush_or_close_broken_stream(monkeypatch, name):
    from agenttalk import cli

    class BrokenStream(io.StringIO):
        def flush(self):
            raise AssertionError("other commands must not flush here")

    stream = BrokenStream()
    monkeypatch.setattr(cli, "main", lambda argv: 2)
    with monkeypatch.context() as streams:
        streams.setattr(sys, name, stream)
        result = cli.console_main(["--root", "wrap", "status"])
    assert result == 2
    assert not stream.closed


def test_wait_with_broken_stdout_keeps_failure_and_error(tmp_path):
    store = Store(tmp_path)
    store.init(["alice", "bob"])
    store.send(sender="alice", recipient="bob", kind="message", body="hello")
    read_end, write_end = os.pipe()
    os.close(read_end)
    env = {
        "SystemRoot": os.environ.get("SystemRoot", ""),
        "PATH": os.environ.get("PATH", ""),
        "PYTHONPATH": str(Path(__file__).resolve().parents[1] / "src"),
        "TEMP": str(tmp_path),
        "TMP": str(tmp_path),
        "USERPROFILE": str(tmp_path),
    }
    try:
        child = subprocess.run(
            [sys.executable, "-m", "agenttalk", "--root", str(tmp_path), "wait", "--for", "bob", "--timeout", "3"],
            stdout=write_end,
            stderr=subprocess.PIPE,
            env=env,
            timeout=30,
            check=False,
        )
    finally:
        os.close(write_end)
    assert child.returncode != 0
    assert b"stdout" in child.stderr
