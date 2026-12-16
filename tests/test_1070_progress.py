import pytest
from agenttalk import dev_gate as gate
from test_dev_gate import _manifest, _ci_inputs, _binding, _gate_repo


def test_linux_parts_required_in_aggregate(tmp_path):
    manifest = gate.validate_manifest(_manifest())
    inputs = gate.expected_ci_inputs(manifest)
    # One evidence file per part of each leg: 5 Python versions x (2 Linux + 10 Windows + 2 macOS parts).
    assert len(inputs) == 70
    for version in ("3.10", "3.11", "3.12", "3.13", "3.14"):
        for part in ("source", "wheel"):
            assert (f"linux/{version}", part) in inputs
    artifacts = _ci_inputs(manifest)
    artifacts = [item for item in artifacts if (item["ci_leg"], item.get("part")) != ("linux/3.12", "source")]
    with pytest.raises(gate.GateBlock, match="linux/3.12/source"):
        gate.aggregate_leg_artifacts(manifest, "release", artifacts, _binding(manifest, root=_gate_repo(tmp_path)))


@pytest.mark.parametrize("parallel", [False, True])
def test_pytest_progress_reaches_gate_output(tmp_path, capsys, parallel):
    import sys
    from pathlib import Path

    (tmp_path / "test_first.py").write_text("def test_one(): pass\ndef test_two(): pass\n", encoding="utf-8")
    (tmp_path / "test_second.py").write_text("def test_three(): pass\n", encoding="utf-8")
    argv = gate.isolated_tool_argv(
        sys.executable,
        "pytest",
        "-q",
        "-p",
        "no:cacheprovider",
        "--basetemp",
        str(tmp_path / "pt"),
        *(["-p", "xdist.plugin", "-n", "2", "--dist", "loadgroup"] if parallel else []),
        str(tmp_path / "test_first.py"),
        str(tmp_path / "test_second.py"),
        candidate_import_root=Path("src").resolve(),
    )
    outcome = gate.run_command(
        check_id="pytest-source-py314",
        argv=argv,
        cwd=tmp_path,
        env=gate._base_env(tmp_path),
        timeout_seconds=60,
        logs_dir=tmp_path / "logs",
    )
    assert outcome.status == "pass", outcome.diagnostic
    lines = capsys.readouterr().err.splitlines()
    assert sum("test_first.py" in line for line in lines) == 1
    assert sum("test_second.py" in line for line in lines) == 1


def test_progress_is_forwarded_before_the_child_finishes(tmp_path, monkeypatch):
    import sys
    import threading

    emitted = threading.Event()
    finished = []
    gate_file = tmp_path / "release"

    def report(line, *, file, flush):
        assert file is sys.stderr
        if line == "dev-gate: tests/test_pending.py":
            emitted.set()

    monkeypatch.setattr(gate, "print", report, raising=False)
    code = (
        "import pathlib, sys, time; "
        'print("dev-gate: tests/test_pending.py", flush=True); '
        "flag = pathlib.Path(sys.argv[1]); "
        'exec("while not flag.exists():\\n time.sleep(0.01)")'
    )

    def run():
        finished.append(
            gate.run_command(
                check_id="pytest-source-py314",
                argv=[sys.executable, "-c", code, str(gate_file)],
                cwd=tmp_path,
                env=gate._base_env(tmp_path),
                timeout_seconds=20,
                logs_dir=tmp_path / "logs",
            )
        )

    thread = threading.Thread(target=run)
    thread.start()
    try:
        assert emitted.wait(10), "no progress arrived while the child was running"
        assert not finished
    finally:
        gate_file.touch()
        thread.join(timeout=20)
    assert not thread.is_alive()
    assert finished[0].status == "pass"


def test_fast_exit_drains_every_progress_line(tmp_path, monkeypatch, capsys):
    import sys
    import threading
    from types import SimpleNamespace

    class PausedMonitor:
        def __init__(self, *, target, daemon):
            self.release = threading.Event()
            self.worker = threading.Thread(target=lambda: (self.release.wait(), target()), daemon=daemon)

        def start(self):
            self.worker.start()

        def join(self):
            self.release.set()
            self.worker.join()

    # Force the valid scheduling case where the monitor first runs after the child exits.
    monkeypatch.setattr(gate, "threading", SimpleNamespace(Event=threading.Event, Thread=PausedMonitor))
    code = 'for i in range(200): print(f"dev-gate: tests/test_{i:03d}.py")'
    outcome = gate.run_command(
        check_id="pytest-source-fast",
        argv=[sys.executable, "-c", code],
        cwd=tmp_path,
        env=gate._base_env(tmp_path),
        timeout_seconds=60,
        logs_dir=tmp_path / "logs",
    )
    assert outcome.status == "pass", outcome.diagnostic
    assert capsys.readouterr().err.splitlines() == [f"dev-gate: tests/test_{i:03d}.py" for i in range(200)]


def test_windows_group_launcher_forwards_each_file_and_writes_selection(tmp_path, capsys):
    import json
    import sys
    from pathlib import Path

    (tmp_path / "test_first.py").write_text("def test_one(): pass\ndef test_two(): pass\n", encoding="utf-8")
    (tmp_path / "test_second.py").write_text("def test_three(): pass\n", encoding="utf-8")
    report = tmp_path / "selection.json"
    argv = [
        sys.executable,
        "-I",
        "-c",
        gate._ISOLATED_PYTEST_GROUP_LAUNCHER,
        "pytest",
        str(Path("src").resolve()),
        str(report),
        "-q",
        "-p",
        "no:cacheprovider",
        "--basetemp",
        str(tmp_path / "pt"),
        str(tmp_path / "test_first.py"),
        str(tmp_path / "test_second.py"),
    ]
    outcome = gate.run_command(
        check_id="pytest-source-group",
        argv=argv,
        cwd=tmp_path,
        env=gate._base_env(tmp_path),
        timeout_seconds=120,
        logs_dir=tmp_path / "logs",
    )
    assert outcome.status == "pass", outcome.diagnostic
    assert len(json.loads(report.read_text(encoding="utf-8"))["ids"]) == 3
    captured = capsys.readouterr()
    assert captured.out == ""
    lines = captured.err.splitlines()
    assert sum("test_first.py" in line for line in lines) == 1
    assert sum("test_second.py" in line for line in lines) == 1


def test_cli_summary_stays_json_while_progress_goes_to_stderr(tmp_path, monkeypatch, capsys):
    import json
    import sys
    from types import SimpleNamespace

    from agenttalk import cli

    def execute_gate(**kwargs):
        outcome = gate.run_command(
            check_id="pytest-source-cli",
            argv=[sys.executable, "-c", 'print("dev-gate: tests/test_cli_example.py")'],
            cwd=tmp_path,
            env=gate._base_env(tmp_path),
            timeout_seconds=120,
            logs_dir=tmp_path / "logs",
        )
        assert outcome.status == "pass", outcome.diagnostic
        return SimpleNamespace(
            artifact={"verdict": "pass", "complete": True, "subject": {"candidate_sha": "a" * 40}},
            evidence_path=tmp_path / "evidence.json",
            evidence_sha256="b" * 64,
            exit_code=0,
        )

    monkeypatch.setattr(gate, "discover_repo_root", lambda: tmp_path)
    monkeypatch.setattr(gate, "reenter_candidate_source", lambda root, argv: None)
    monkeypatch.setattr(gate, "execute_gate", execute_gate)
    assert cli.main(["dev-gate"]) == 0
    captured = capsys.readouterr()
    assert len(captured.out.splitlines()) == 1
    assert json.loads(captured.out)["verdict"] == "pass"
    assert captured.err.splitlines() == ["dev-gate: tests/test_cli_example.py"]


_TWO_PIECE_CHILD = """\
import pathlib, sys, time
first, rest, ready, go = sys.argv[1], sys.argv[2], pathlib.Path(sys.argv[3]), pathlib.Path(sys.argv[4])
out = sys.stdout.buffer
out.write(bytes.fromhex(first))
out.flush()
ready.touch()
deadline = time.monotonic() + 30
while not go.exists() and time.monotonic() < deadline:
    time.sleep(0.01)
out.write(bytes.fromhex(rest) + (b"\\n" if sys.argv[5] == "newline" else b""))
out.flush()
"""


def _run_in_two_pieces(tmp_path, monkeypatch, first, rest, *, newline):
    """Run a child that writes one progress line in two pieces, with the gate's reader guaranteed to have read the
    first piece on its own before the second piece is written.

    The ordering is controlled, not timed: the child writes the first piece, flushes it and creates ``ready``, then
    waits for ``go``. The reader idles on the run's stop event whenever it has read everything in the log so far.
    ``go`` is created at the reader's second idle that starts after ``ready`` exists: between that idle and the one
    before it, the reader read the log to its end, which then held only the first piece."""
    import sys
    import threading
    from types import SimpleNamespace

    ready, go = tmp_path / "first-piece-written", tmp_path / "reader-saw-first-piece"
    idles = []

    class ObservedStop(threading.Event):
        def wait(self, timeout=None):
            if ready.exists() and not self.is_set():
                idles.append(True)
                if len(idles) == 2:
                    go.touch()
            return super().wait(timeout)

    monkeypatch.setattr(gate, "threading", SimpleNamespace(Event=ObservedStop, Thread=threading.Thread))
    script = tmp_path / "two_pieces.py"
    script.write_text(_TWO_PIECE_CHILD, encoding="utf-8")
    first = first.encode("utf-8") if isinstance(first, str) else first
    rest = rest.encode("utf-8") if isinstance(rest, str) else rest
    outcome = gate.run_command(
        check_id="pytest-source-partial",
        argv=[
            sys.executable,
            str(script),
            first.hex(),
            rest.hex(),
            str(ready),
            str(go),
            "newline" if newline else "none",
        ],
        cwd=tmp_path,
        env=gate._base_env(tmp_path),
        timeout_seconds=60,
        logs_dir=tmp_path / "logs",
    )
    assert outcome.status == "pass", outcome.diagnostic
    assert go.exists(), "the reader never idled after reading the first piece, so the ordering was not tested"
    return outcome


@pytest.mark.parametrize(
    ("first", "rest"),
    [
        ("dev-ga", "te: tests/test_split.py"),  # split inside the prefix: both pieces fail the prefix check
        ("dev-gate: tests/te", "st_split.py"),  # split after the prefix: a cut-off name would be forwarded
    ],
)
def test_a_progress_line_read_half_written_is_forwarded_whole_and_once(tmp_path, monkeypatch, capsys, first, rest):
    """#1070 P3-1: a progress line the reader catches before its newline is kept and joined to the rest, then
    forwarded once, whole, to stderr. Nothing is forwarded for a piece on its own."""
    _run_in_two_pieces(tmp_path, monkeypatch, first, rest, newline=True)
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err.splitlines() == ["dev-gate: tests/test_split.py"]


@pytest.mark.parametrize("split", [True, False])
def test_a_last_progress_line_without_a_newline_is_forwarded_once_when_the_run_ends(
    tmp_path, monkeypatch, capsys, split
):
    """The child ends with a progress line it never finished with a newline (it exited, crashed or was stopped right
    after writing it).

    Expected: forwarded once, whole, when the run ends; not dropped. The line names the test file that was running
    last, which is exactly what someone reading the gate's output needs when a run ends early, and the gate already
    knows the child is gone (the stop event is set), so the text cannot grow any more. It is forwarded only if it is
    a progress line (the same "dev-gate: " prefix check as every other line), and only once.

    ``split=False`` is a control: the reader sees the unfinished line in one piece, which the gate already forwards
    today; a fix must keep doing so."""
    if split:
        _run_in_two_pieces(tmp_path, monkeypatch, "dev-gate: tests/te", "st_last.py", newline=False)
    else:
        import sys

        outcome = gate.run_command(
            check_id="pytest-source-unfinished",
            argv=[sys.executable, "-c", 'import sys; sys.stdout.write("dev-gate: tests/test_last.py")'],
            cwd=tmp_path,
            env=gate._base_env(tmp_path),
            timeout_seconds=60,
            logs_dir=tmp_path / "logs",
        )
        assert outcome.status == "pass", outcome.diagnostic
    assert capsys.readouterr().err.splitlines() == ["dev-gate: tests/test_last.py"]


def test_split_utf8_character_is_forwarded_intact(tmp_path, monkeypatch, capsys):
    _run_in_two_pieces(tmp_path, monkeypatch, b"dev-gate: tests/test_\xc3", b"\xa9.py", newline=True)
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err.splitlines() == ["dev-gate: tests/test_\u00e9.py"]


def test_unfinished_non_progress_tail_is_not_forwarded(tmp_path, monkeypatch, capsys):
    _run_in_two_pieces(tmp_path, monkeypatch, b"dev-gate: one\nother te", b"xt", newline=False)
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err.splitlines() == ["dev-gate: one"]
