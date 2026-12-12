"""#1050: the wrapper's stderr tee must not turn a refused write into exit code 120.

When the real standard error is a pipe whose reader has closed, the tee swallows the write error, but the refused
bytes stay in the real stream's buffered layer; Python tries to flush them again at exit, fails, and the process
exits 120 instead of its own code. An in-process test cannot see this (pytest's capture has no buffered layer), so
each case runs the tee, installed the way the wrapper installs it, in a child process whose stderr is such a pipe.
"""

import io
import os
import subprocess
import sys

import pytest

from agenttalk import wrapper_logs

OWN_EXIT = 7
NONCE = "a" * 32
MAX_BYTES = 4096  # the smallest supported cap; with two segments the inherited stream may take 2048 bytes
SEGMENTS = 2


@pytest.fixture(autouse=True)
def _restore_crash_print_target(monkeypatch: pytest.MonkeyPatch) -> None:
    """The in-process installs below record their stderr log in _LAST_STDERR_LOG_CONFIG and never clear it (one
    command per process in production). Restore it around every test here, or a later crash print in this worker
    lands in this test's temp file (as in tests/test_wrapper_logs.py)."""
    monkeypatch.setattr(wrapper_logs, "_LAST_STDERR_LOG_CONFIG", None)


CHILD = f"""\
import sys

from agenttalk import wrapper_logs

if sys.argv[1] == "queued-before":
    sys.stderr.write("queued before the tee, no newline")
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


def run_child(tmp_path, mode, *, base_bytes=0, flags=(), unbuffered_env=False, open_pipe=False):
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
    env.pop("PYTHONUNBUFFERED", None)
    if unbuffered_env:
        env["PYTHONUNBUFFERED"] = "1"
    write_end = subprocess.PIPE if open_pipe else closed_pipe()
    try:
        return logs, subprocess.run(  # noqa: S603 - this interpreter, a script the test wrote, no shell
            [sys.executable, *flags, str(script), mode],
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


UNBUFFERED = {"-u": {"flags": ["-u"]}, "PYTHONUNBUFFERED=1": {"unbuffered_env": True}}


@pytest.mark.parametrize("how", list(UNBUFFERED))
def test_an_unbuffered_stderr_still_receives_the_line_byte_for_byte(tmp_path, how):
    """The review of ef8379fd: under -u or PYTHONUNBUFFERED, stderr's buffer is itself a raw stream (no .raw). The tee
    must write to it directly, the same raw way, not forward nothing; an open pipe gets the line byte for byte."""
    _, child = run_child(tmp_path, "line", open_pipe=True, **UNBUFFERED[how])
    assert (child.returncode, child.stderr) == (OWN_EXIT, b"an ordinary diagnostic line\n")


def test_an_unbuffered_stderr_over_a_closed_pipe_keeps_the_childs_exit_code(tmp_path):
    _, child = run_child(tmp_path, "line", flags=["-u"])
    assert child.returncode == OWN_EXIT


def test_bytes_queued_before_the_tee_are_not_cleared_a_known_limit(tmp_path):
    """The plan's stated limit: stderr text queued before the tee is installed (no newline, so not yet flushed) meets
    the installation's own flush, which fails on the closed pipe and leaves it queued; the raw path never touched those
    bytes, so Python still fails to flush them at exit (120). The fix clears only what the tee itself forwards."""
    _, child = run_child(tmp_path, "queued-before")
    assert child.returncode == 120


# ------------------------------------------------------------------ in process: the raw path, below the buffered layer
class Raw(io.RawIOBase):
    """A raw writer that keeps what it took: at most `step` bytes a call, or `refuse` (raised, or 0 / None returned).
    Once it has refused, it is never asked again: a second call means bytes were queued (and would loop forever)."""

    def __init__(self, step=None, refuse="no"):
        self.got, self.calls, self.step, self.refuse = bytearray(), 0, step, refuse

    def writable(self):
        return True

    def fileno(self):  # it stands for an operating-system stream (an in-memory sink keeps the buffered path)
        return 99

    def write(self, data):
        self.calls += 1
        if self.refuse != "no" and self.calls > 1:
            raise OSError("asked again for refused bytes")
        if isinstance(self.refuse, BaseException):
            raise self.refuse
        if self.refuse != "no":
            return self.refuse
        taken = bytes(data[: self.step or len(data)])
        self.got += taken
        return len(taken)


def tee_over(tmp_path, original, *, base_bytes=0, raw=True):
    (tmp_path / "stderr.log").write_bytes(b"x" * base_bytes)
    return wrapper_logs.BoundedStreamTee(
        original, tmp_path / "stderr.log", max_bytes=4096, segment_count=4, raw_original=raw
    )  # each segment 1024 bytes: forwarded up to 1024, the tail ring holds 3072


def text_over(raw):
    return io.TextIOWrapper(io.BufferedWriter(raw), encoding="utf-8", line_buffering=True)


def tail_bytes(tmp_path):
    return b"".join(
        (tmp_path / f"stderr.log.{n}").read_bytes() for n in (1, 2, 3) if (tmp_path / f"stderr.log.{n}").exists()
    )


@pytest.mark.parametrize("size", [100, 1024, 3000], ids=["below-the-cap", "at-the-cap", "over-the-cap"])
def test_the_raw_path_forwards_up_to_the_cap_at_once_and_the_tail_keeps_every_byte(tmp_path, size):
    raw = Raw()
    tee = tee_over(tmp_path, text_over(raw))
    text = "x" * (size - 1) + "\n"
    tee.write(text)  # no flush anywhere: what reached the raw writer is already visible (I4)
    assert bytes(raw.got) == text.encode()[:1024]
    tee.write("more\n")
    assert len(raw.got) == min(size + 5, 1024)  # the cap holds across writes
    assert tail_bytes(tmp_path) == (text + "more\n").encode()  # written first and complete


def test_a_newline_reaches_a_real_file_without_any_flush(tmp_path):
    original = (tmp_path / "real-stderr.txt").open("w", encoding="utf-8", buffering=1)
    tee = tee_over(tmp_path, original)
    tee.write("final diagnostic\n")
    assert (tmp_path / "real-stderr.txt").read_bytes() == b"final diagnostic\n"  # LF kept, no CRLF expansion
    original.close()


def test_the_cap_never_splits_a_utf8_code_point(tmp_path):
    raw = Raw()
    tee_over(tmp_path, text_over(raw), base_bytes=1).write("é" * 600)  # 1023 bytes left: an odd boundary
    assert bytes(raw.got).decode("utf-8") == "é" * 511


def test_short_writes_are_continued_until_every_byte_is_taken(tmp_path):
    raw = Raw(step=3)
    tee_over(tmp_path, text_over(raw)).write("a short-write line\n")
    assert bytes(raw.got) == b"a short-write line\n" and raw.calls == 7


@pytest.mark.parametrize("refuse", [BrokenPipeError(), OSError("closed"), ValueError("closed file"), 0, None])
def test_a_refused_write_stops_and_leaves_nothing_in_the_buffer(tmp_path, refuse):
    raw = Raw(refuse=refuse)
    original = text_over(raw)
    tee = tee_over(tmp_path, original)
    tee.write("refused line\n")
    assert raw.calls == 1  # one try, no loop on a refusal or on no progress
    original.flush()  # what Python does at exit: nothing was queued, so nothing is written again
    assert raw.calls == 1 and tail_bytes(tmp_path) == b"refused line\n"


def test_stdout_and_bufferless_streams_keep_their_own_path(tmp_path):
    raw = Raw()
    tee_over(tmp_path, text_over(raw), raw=False).write("stdout line\n")  # stdout: through the buffer, as before
    assert bytes(raw.got) == b"stdout line\n" and raw.calls == 1
    double = io.StringIO()
    other = tmp_path / "b"
    other.mkdir()
    tee_over(other, double).write("double line\n")  # a bufferless test double keeps .write()
    assert double.getvalue() == "double line\n"


# ------------------------------------------------------------------ in-memory stderr: nothing to refuse, keeps the text
def env_for(tmp_path):
    return {
        wrapper_logs.ENV_STDOUT_PATH: str(tmp_path / "stdout.log"),
        wrapper_logs.ENV_STDERR_PATH: str(tmp_path / "stderr.log"),
        wrapper_logs.ENV_LAUNCH_NONCE: NONCE,
        wrapper_logs.ENV_MAX_BYTES: "4096",
        wrapper_logs.ENV_SEGMENT_COUNT: "4",
    }


def test_working_stderr_over_bytesio_keeps_bytes(tmp_path, monkeypatch):
    """The maintainers' read of e5be56ae: a BytesIO buffer is no operating-system stream, so it keeps the buffered
    path; the bytes arrive as written (no CRLF translation)."""
    sink = io.BytesIO()
    stream = io.TextIOWrapper(sink, encoding="utf-8", line_buffering=True)
    monkeypatch.setattr(sys, "stderr", stream)
    with wrapper_logs.installed_standard_streams_from_environment(env_for(tmp_path), expected_nonce=NONCE):
        sys.stderr.write("diagnostic é\r\n")
    assert sink.getvalue() == b"diagnostic \xc3\xa9\r\n"
    stream.close()


def test_pytest_captured_stderr_keeps_diagnostic(tmp_path, capsys):
    with wrapper_logs.installed_standard_streams_from_environment(env_for(tmp_path), expected_nonce=NONCE):
        sys.stderr.write("diagnostic\n")
    assert capsys.readouterr().err == "diagnostic\n"


def test_a_capture_style_stderr_keeps_every_line(tmp_path, monkeypatch):
    """Built the way pytest builds its capture stream (write_through, no newline translation)."""
    stream = io.TextIOWrapper(io.BytesIO(), encoding="UTF-8", newline="", write_through=True)
    monkeypatch.setattr(sys, "stderr", stream)
    with wrapper_logs.installed_standard_streams_from_environment(env_for(tmp_path), expected_nonce=NONCE):
        sys.stderr.write("first\n")
        sys.stderr.write("second, no newline")
    stream.flush()
    assert stream.buffer.getvalue() == b"first\nsecond, no newline"


# ------------------------------------------------------------------ a real file, but no raw writer to go below
class FileBackedBuffer(io.BufferedIOBase):
    """The cross-vendor read of cdefbd51: a working buffer over a real file that gives its file number but has no raw
    writer (no .raw, and not a RawIOBase)."""

    def __init__(self, file):
        self.file = file

    def writable(self):
        return True

    def fileno(self):
        return self.file.fileno()

    def write(self, data):
        return self.file.write(data)

    def flush(self):
        self.file.flush()


def test_a_file_backed_buffer_without_a_raw_writer_still_receives_the_line(tmp_path, monkeypatch):
    """With no raw writer to go below, the installed stderr keeps the buffered path rather than forward nothing."""
    with (tmp_path / "real-stderr.txt").open("wb", buffering=0) as real:
        stream = io.TextIOWrapper(FileBackedBuffer(real), encoding="utf-8", write_through=True)
        monkeypatch.setattr(sys, "stderr", stream)
        with wrapper_logs.installed_standard_streams_from_environment(env_for(tmp_path), expected_nonce=NONCE):
            sys.stderr.write("diagnostic\n")
        stream.close()
    assert (tmp_path / "real-stderr.txt").read_bytes() == b"diagnostic\n"
    assert tail_bytes(tmp_path) == b"diagnostic\n"  # the log copy is unchanged
