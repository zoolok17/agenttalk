"""#1054: a stderr whose buffer hides fileno() but writes to a real pipe must still keep the child's exit code.

#1050 forwards through the raw layer only when the stream's buffer has a working fileno(); anything else is taken
to be in memory and keeps the buffered path. A buffered writer can wrap a real operating-system stream and still
hide fileno(). Over a pipe whose reader has closed, the refused bytes then stay queued in that buffer, Python's
flush at exit fails again, and the child exits 120 instead of its own code. Each case below runs in a child process
(an in-process test cannot see the exit), with the tee installed the way the wrapper installs it. The in-memory
controls run in-process: whatever the fix does about refused writes, a sink that accepts the text must keep it.
"""

import io
import os
import subprocess
import sys

import pytest

from agenttalk import wrapper_logs

OWN_EXIT = 7
NONCE = "a" * 32
LINE = "an ordinary diagnostic line\n"

CHILD = f"""\
import io
import sys

from agenttalk import wrapper_logs


class HidingWriter(io.BufferedWriter):
    \"\"\"A buffered writer over the real stderr descriptor that does not tell its file number.\"\"\"

    def fileno(self):
        raise io.UnsupportedOperation("fileno is hidden")


class HidingFileIO(io.FileIO):
    def fileno(self):
        raise io.UnsupportedOperation("raw fileno is hidden")


class NoRawBuffer:
    def __init__(self):
        self.writer = io.BufferedWriter(io.FileIO(2, "wb", closefd=False))

    def fileno(self):
        return self.writer.fileno()

    def write(self, data):
        return self.writer.write(data)

    def flush(self):
        self.writer.flush()


class NoRawStderr:
    encoding = "utf-8"
    errors = "strict"
    line_buffering = True

    def __init__(self):
        self.buffer = NoRawBuffer()

    def write(self, text):
        self.buffer.write(text.encode("utf-8"))
        return len(text)

    def flush(self):
        self.buffer.flush()


if sys.argv[1] == "no-raw":
    sys.stderr = NoRawStderr()
else:
    raw_type = HidingFileIO if sys.argv[1] == "hide-both" else io.FileIO
    raw = raw_type(2, "wb", closefd=False)
    writer = io.BufferedWriter(raw) if sys.argv[1] == "plain" else HidingWriter(raw)
    sys.stderr = io.TextIOWrapper(writer, encoding="utf-8", line_buffering=True)
with wrapper_logs.installed_standard_streams_from_environment(expected_nonce={NONCE!r}):
    sys.stderr.write({LINE!r})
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


def env_for(logs):
    return {
        wrapper_logs.ENV_STDOUT_PATH: str(logs / "stdout.log"),
        wrapper_logs.ENV_STDERR_PATH: str(logs / "stderr.log"),
        wrapper_logs.ENV_LAUNCH_NONCE: NONCE,
        wrapper_logs.ENV_MAX_BYTES: "4096",
        wrapper_logs.ENV_SEGMENT_COUNT: "2",
    }


def run_child(tmp_path, *, open_pipe, writer="hide"):
    script = tmp_path / "child.py"
    script.write_text(CHILD, encoding="utf-8")
    logs = tmp_path / "logs"
    logs.mkdir()
    env = {**os.environ, **env_for(logs)}
    env.pop("PYTHONUNBUFFERED", None)
    write_end = subprocess.PIPE if open_pipe else closed_pipe()
    try:
        return logs, subprocess.run(  # noqa: S603 - this interpreter, a script the test wrote, no shell
            [sys.executable, str(script), writer],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=write_end,
            env=env,
            timeout=120,
            check=False,
        )
    finally:
        if not open_pipe:
            os.close(write_end)


def test_a_hidden_fileno_over_a_closed_pipe_keeps_the_childs_exit_code(tmp_path):
    """Our Codex reviewer's case on #1050 (5de72387): the child exits with its own code, not 120."""
    logs, child = run_child(tmp_path, open_pipe=False)
    assert (logs / ".committed").exists(), "the tee was not installed in the child"  # the installer's own marker
    assert child.returncode == OWN_EXIT, f"exit {child.returncode}, expected the child's own {OWN_EXIT}"


def test_the_same_writer_that_tells_its_fileno_keeps_the_childs_exit_code(tmp_path):
    """Control: the same buffered writer over the same closed pipe, telling its file number, already exits 7, so
    the exit 120 above comes from the hidden file number alone."""
    logs, child = run_child(tmp_path, open_pipe=False, writer="plain")
    assert (logs / ".committed").exists(), "the tee was not installed in the child"
    assert child.returncode == OWN_EXIT, f"exit {child.returncode}, expected the child's own {OWN_EXIT}"


def test_a_hidden_fileno_over_an_open_pipe_receives_the_line_byte_for_byte(tmp_path):
    """Control: the same hiding writer over a pipe that is read gets the line as written, and the child's code."""
    logs, child = run_child(tmp_path, open_pipe=True)
    assert (logs / ".committed").exists(), "the tee was not installed in the child"
    assert (child.returncode, child.stderr) == (OWN_EXIT, LINE.encode())


class _HidingMemoryWriter(io.BufferedWriter):
    def fileno(self):
        raise io.UnsupportedOperation("fileno is hidden")


class _MemoryRaw(io.RawIOBase):
    """An in-memory raw sink: it accepts every byte, so nothing written to it may be dropped."""

    def __init__(self):
        self.data = bytearray()

    def writable(self):
        return True

    def write(self, b):
        self.data += bytes(b)
        return len(b)


def test_a_hiding_writer_over_memory_still_receives_the_text(tmp_path, monkeypatch):
    """Control: a buffer that hides fileno() over an in-memory sink keeps every byte, as written."""
    sink = _MemoryRaw()
    stream = io.TextIOWrapper(_HidingMemoryWriter(sink), encoding="utf-8", line_buffering=True)
    monkeypatch.setattr(sys, "stderr", stream)
    with wrapper_logs.installed_standard_streams_from_environment(env_for(tmp_path), expected_nonce=NONCE):
        assert sys.stderr._raw is None
        assert sys.stderr._raw_only is False
        sys.stderr.write(LINE)
    stream.flush()
    assert bytes(sink.data) == LINE.encode()


def test_pytest_capture_still_receives_the_text(tmp_path, capsys):
    """Control: pytest's capture, which has no file number, still receives the tee's text."""
    with wrapper_logs.installed_standard_streams_from_environment(env_for(tmp_path), expected_nonce=NONCE):
        sys.stderr.write(LINE)
    assert capsys.readouterr().err == LINE


def test_hidden_buffer_with_descriptor_raw_writes_immediately(tmp_path):
    """A raw adapter with its own descriptor is selected even when the buffer hides it."""

    class DescriptorRaw(_MemoryRaw):
        def __init__(self, target):
            super().__init__()
            self.target = target

        def fileno(self):
            return self.target.fileno()

    with (tmp_path / "descriptor").open("wb") as target:
        sink = DescriptorRaw(target)
        stream = io.TextIOWrapper(_HidingMemoryWriter(sink), encoding="utf-8")
        tee = wrapper_logs.BoundedStreamTee(stream, tmp_path / "stderr.log", raw_original=True)
        tee.write("without a newline")
        assert bytes(sink.data) == b"without a newline"
        stream.close()


@pytest.mark.parametrize("error", [NotImplementedError, AttributeError])
def test_raw_fileno_failure_keeps_buffered_output(tmp_path, error):
    class UnavailableRaw(_MemoryRaw):
        def fileno(self):
            raise error("raw fileno unavailable")

    sink = UnavailableRaw()
    stream = io.TextIOWrapper(_HidingMemoryWriter(sink), encoding="utf-8", line_buffering=True)
    tee = wrapper_logs.BoundedStreamTee(stream, tmp_path / "stderr.log", raw_original=True)
    tee.write(LINE)
    stream.flush()
    assert bytes(sink.data) == LINE.encode()
    assert tee._raw is None and tee._raw_only is False
    stream.close()


@pytest.mark.parametrize("error", [RuntimeError, AttributeError])
@pytest.mark.parametrize("outer_fileno", [True, False])
def test_buffer_raw_property_failure_keeps_buffered_output(tmp_path, error, outer_fileno):
    class HiddenRaw(_HidingMemoryWriter):
        def fileno(self):
            if outer_fileno:
                return 99
            return super().fileno()

        @property
        def raw(self):
            raise error("raw property unavailable")

    sink = _MemoryRaw()
    stream = io.TextIOWrapper(HiddenRaw(sink), encoding="utf-8", line_buffering=True)
    tee = wrapper_logs.BoundedStreamTee(stream, tmp_path / "stderr.log", raw_original=True)
    tee.write(LINE)
    stream.flush()
    # AttributeError from a property is indistinguishable from a missing attribute.
    if outer_fileno and error is AttributeError:
        assert bytes(sink.data) == b""
        assert tee._raw is None and tee._raw_only is True
    else:
        assert bytes(sink.data) == LINE.encode()
        assert tee._raw is None and tee._raw_only is False
    stream.close()


def test_a_buffer_without_raw_over_a_closed_pipe_keeps_child_exit_code(tmp_path):
    logs, child = run_child(tmp_path, open_pipe=False, writer="no-raw")
    assert (logs / ".committed").exists()
    assert child.returncode == OWN_EXIT, f"exit {child.returncode}, expected the child's own {OWN_EXIT}"


def test_hidden_fileno_on_fileio_subclass_keeps_child_exit_code(tmp_path):
    logs, child = run_child(tmp_path, open_pipe=False, writer="hide-both")
    assert (logs / ".committed").exists()
    assert child.returncode == OWN_EXIT


def test_non_integer_raw_write_result_does_not_raise(tmp_path):
    class OddRaw(_MemoryRaw):
        def fileno(self):
            return 99

        def write(self, data):
            return object()

    stream = io.TextIOWrapper(_HidingMemoryWriter(OddRaw()), encoding="utf-8")
    tee = wrapper_logs.BoundedStreamTee(stream, tmp_path / "stderr.log", raw_original=True)
    tee.write(LINE)
    assert (tmp_path / "stderr.log.1").read_bytes() == LINE.encode()
    stream.close()
