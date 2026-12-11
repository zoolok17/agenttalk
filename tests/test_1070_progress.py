import pytest
from agenttalk import dev_gate as gate
from test_dev_gate import _manifest, _ci_inputs, _binding, _gate_repo


def test_linux_parts_required_in_aggregate(tmp_path):
    manifest = gate.validate_manifest(_manifest())
    inputs = gate.expected_ci_inputs(manifest)
    assert len(inputs) == 40
    for version in ("3.10", "3.11", "3.12", "3.13"):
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
    lines = capsys.readouterr().out.splitlines()
    assert sum("test_first.py" in line for line in lines) == 1
    assert sum("test_second.py" in line for line in lines) == 1


def test_progress_is_forwarded_before_the_child_finishes(tmp_path, monkeypatch):
    import sys
    import threading

    emitted = threading.Event()
    finished = []
    gate_file = tmp_path / "release"

    def report(line, *, flush):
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
    assert capsys.readouterr().out.splitlines() == [f"dev-gate: tests/test_{i:03d}.py" for i in range(200)]
