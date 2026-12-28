"""Exercise wrap's own errors before any program can start."""

import errno
import io
import json
import os
import stat
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime

import pytest

from agenttalk import _atomic, cli, recovery, wrapper_logs
from agenttalk.wrapper import run
from test_recovery import _dir_link


@pytest.fixture
def wrap(store, monkeypatch):
    monkeypatch.setattr(wrapper_logs, "_LAST_STDERR_LOG_CONFIG", None)
    monkeypatch.delenv(wrapper_logs.ENV_LAUNCH_NONCE, raising=False)
    monkeypatch.setattr(run, "select_runtime_mode", lambda *_: "source")
    monkeypatch.setattr(run, "preflight_launch_runtime", lambda argv, *_: run.LaunchPreflightResult(argv))

    def launch(agent="alpha", nonce=None):
        extra = ["--supervisor-launch-nonce", nonce] if nonce else []
        return cli.main(["--root", str(store.root), *extra, "wrap", "--for", agent, "--", "codex"])

    return launch


def fail_wrap(monkeypatch, error):
    def crash(**kwargs):
        print("invented child output", file=sys.stderr)
        raise error

    monkeypatch.setattr(run, "run_wrapper", crash)


def test_manual_crash_status_shows_only_path_and_local_file_time(store, wrap, monkeypatch, capsys):
    error = RuntimeError("invented private text")
    fail_wrap(monkeypatch, error)
    with pytest.raises(RuntimeError) as caught:
        wrap()
    assert caught.value is error
    relative = ".agenttalk/state/wrap-crashes/alpha.txt"
    path = store.root / relative
    report = path.read_text(encoding="utf-8")
    assert "Traceback" in report and "in crash" in report and "RuntimeError: invented private text" in report
    assert "invented child output" not in report
    if os.name != "nt":
        assert stat.S_IMODE(path.stat().st_mode) == stat.S_IMODE((store.state_dir / "alpha.cursor").stat().st_mode)
    err = capsys.readouterr().err
    assert relative in err and "RuntimeError: invented private text" in err
    saved = datetime(2024, 1, 15, 0, 12, 34).astimezone()
    os.utime(path, (saved.timestamp(), saved.timestamp()))
    for flags in ([], ["--json"]):
        assert cli.main(["--root", str(store.root), "status", *flags]) == 0
        out = capsys.readouterr().out
        assert "invented private text" not in out and out.count(relative) == 1
        if flags:
            rows = {row["name"]: row for row in json.loads(out)["agents"]}
            assert rows["alpha"]["last_wrap_crash"] == relative
            assert rows["alpha"]["last_wrap_crash_at"] == saved.isoformat()
            assert {"last_wrap_crash", "last_wrap_crash_at"}.isdisjoint(rows["beta"])
        else:
            line = next(line for line in out.splitlines() if relative in line)
            assert "alpha" in line.split("cursor=")[0]
            assert f"last saved manual wrap crash: 2024-01-15 00:12, {relative}" in line


def test_large_crash_keeps_a_readable_tail_then_replaces_it(store, wrap, monkeypatch):
    fail_wrap(monkeypatch, RuntimeError("€" * 30_000 + "end"))
    with pytest.raises(RuntimeError):
        wrap()
    path = store.state_dir / "wrap-crashes/alpha.txt"
    first = path.read_bytes()
    assert 65_500 < len(first) <= 65_536
    assert first.decode().endswith("€end\n")
    fail_wrap(monkeypatch, RuntimeError("next"))
    with pytest.raises(RuntimeError):
        wrap()
    assert list(path.parent.iterdir()) == [path]
    assert path.read_text(encoding="utf-8").endswith("RuntimeError: next\n")
    assert "€end" not in path.read_text(encoding="utf-8")


@pytest.mark.parametrize("size", [65_535, 65_536, 65_537])
def test_only_a_report_over_the_limit_loses_its_beginning(store, size):
    report = "start" + "x" * (size - 8) + "end"
    path = store.root / store.save_wrap_crash("alpha", report)
    saved = path.read_bytes()
    assert len(saved) == min(size, 65_536)
    assert saved.endswith(b"end")
    assert (saved == report.encode()) == (size <= 65_536)


@pytest.mark.parametrize("existing", [False, True])
@pytest.mark.parametrize("blocked", ["disk full", "interrupted", "rename", "already using direct writes"])
def test_failed_save_preserves_original_and_never_publishes_partial_file(
    store, wrap, monkeypatch, capsys, existing, blocked
):
    path = store.state_dir / "wrap-crashes/alpha.txt"
    path.parent.mkdir()
    if existing:
        path.write_bytes(b"previous")
    error = RuntimeError("original")
    attempted = []

    def unavailable(*_):
        attempted.append(True)
        if blocked == "interrupted":
            raise KeyboardInterrupt
        if blocked == "disk full":
            raise OSError(errno.ENOSPC, "full")
        raise PermissionError("blocked")

    def crash(**kwargs):
        monkeypatch.setattr(_atomic, "_sandbox_direct_write", blocked == "already using direct writes")
        monkeypatch.setattr(_atomic, "_is_windows", lambda: True)
        if blocked in ("disk full", "interrupted"):
            monkeypatch.setattr(os, "fsync", unavailable)
        else:
            monkeypatch.setattr(_atomic, "_replace_with_retry", unavailable)
        raise error

    monkeypatch.setattr(run, "run_wrapper", crash)
    with pytest.raises(RuntimeError) as caught:
        wrap()
    assert attempted and caught.value is error
    err = capsys.readouterr().err
    assert "RuntimeError: original" in err and "wrap-crashes" not in err
    assert list(path.parent.iterdir()) == ([path] if existing else [])
    if existing:
        assert path.read_bytes() == b"previous"


def test_no_error_stream_still_saves_and_raises_the_original(store, wrap, monkeypatch):
    broken = io.StringIO()
    broken.close()
    monkeypatch.setattr(sys, "stderr", broken)
    error = RuntimeError("original")

    def crash(**kwargs):
        raise error

    monkeypatch.setattr(run, "run_wrapper", crash)
    with pytest.raises(RuntimeError) as caught:
        wrap()
    assert caught.value is error
    assert "RuntimeError: original" in (store.state_dir / "wrap-crashes/alpha.txt").read_text(encoding="utf-8")
    assert cli.console_main(["--root", str(store.root), "wrap", "--for", "alpha", "--", "codex"]) == 1


def test_two_agents_crashing_together_keep_separate_reports(store, wrap, monkeypatch):
    together = threading.Barrier(2, timeout=10)

    def crash(agent, **kwargs):
        together.wait()
        raise RuntimeError(f"from {agent}")

    monkeypatch.setattr(run, "run_wrapper", crash)
    with ThreadPoolExecutor(max_workers=2) as pool:
        jobs = {agent: pool.submit(wrap, agent) for agent in ("alpha", "beta")}
        for agent, job in jobs.items():
            with pytest.raises(RuntimeError, match=f"from {agent}"):
                job.result()
            report = (store.state_dir / f"wrap-crashes/{agent}.txt").read_text(encoding="utf-8")
            assert report.endswith(f"RuntimeError: from {agent}\n")


def test_manual_normal_stop_child_failure_and_interrupt_do_not_log(store, wrap, monkeypatch, capsys):
    for code in (0, 7):
        monkeypatch.setattr(run, "run_wrapper", lambda code=code, **kwargs: code)
        assert wrap() == code
        assert capsys.readouterr() == ("", "")
    fail_wrap(monkeypatch, KeyboardInterrupt())
    assert wrap() == 130
    assert not (store.state_dir / "wrap-crashes").exists()


def test_supervised_crash_uses_only_existing_log(store, wrap, monkeypatch):
    nonce = "a" * 32
    monkeypatch.setenv(wrapper_logs.ENV_LAUNCH_NONCE, nonce)
    monkeypatch.setenv(wrapper_logs.ENV_STDOUT_PATH, str(store.root / "stdout.log"))
    monkeypatch.setenv(wrapper_logs.ENV_STDERR_PATH, str(store.root / "stderr.log"))
    fail_wrap(monkeypatch, RuntimeError("supervised"))
    with pytest.raises(RuntimeError):
        wrap(nonce=nonce)
    assert not (store.state_dir / "wrap-crashes").exists()
    assert any(b"RuntimeError: supervised" in file.read_bytes() for file in store.root.glob("stderr.log*"))


def test_redirected_folder_cannot_receive_private_text(store, wrap, monkeypatch):
    outside = store.root / "outside"
    outside.mkdir()
    _dir_link(store.state_dir / "wrap-crashes", outside)
    fail_wrap(monkeypatch, RuntimeError("private"))
    with pytest.raises(RuntimeError, match="private"):
        wrap()
    assert not list(outside.iterdir())


def test_an_existing_link_cannot_overwrite_another_file(store, monkeypatch):
    other = store.root / "other"
    other.write_bytes(b"untouched")
    path = store.state_dir / "wrap-crashes/alpha.txt"
    path.parent.mkdir()
    os.link(other, path)
    monkeypatch.setattr(_atomic, "_sandbox_direct_write", True)
    store.save_wrap_crash("alpha", "RuntimeError: private")
    assert other.read_bytes() == b"untouched"
    assert b"RuntimeError: private" in path.read_bytes()


def test_setup_crash_uses_only_a_safe_name(store, wrap, monkeypatch):
    def crash(self):
        raise RuntimeError("setup failed")

    monkeypatch.setattr(type(store), "load_config", crash)
    for agent in ("../../outside", "alpha"):
        with pytest.raises(RuntimeError, match="setup failed"):
            wrap(agent)
    assert not (store.dir / "outside.txt").exists()
    assert "setup failed" in (store.state_dir / "wrap-crashes/alpha.txt").read_text(encoding="utf-8")


def test_reset_archives_crash_and_backup_keeps_live_and_archived_copies(store, wrap, monkeypatch):
    fail_wrap(monkeypatch, RuntimeError("private"))
    with pytest.raises(RuntimeError):
        wrap()
    path = store.state_dir / "wrap-crashes/alpha.txt"
    previous = path.read_bytes()
    _, archived = store.reset()
    assert not path.exists()
    assert (archived / "state/wrap-crashes/alpha.txt").read_bytes() == previous
    fail_wrap(monkeypatch, RuntimeError("next session"))
    with pytest.raises(RuntimeError):
        wrap()
    backup = recovery.create_backup(store, dest_root=store.root / "backups")
    old_session = backup.destination / archived.relative_to(store.dir)
    assert (old_session / "state/wrap-crashes/alpha.txt").read_bytes() == previous
    assert (backup.destination / "state/wrap-crashes/alpha.txt").read_bytes() == path.read_bytes()
