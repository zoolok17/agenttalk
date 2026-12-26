"""#493: a wrapped agent must start from a linked virtual environment (Linux and macOS).
"

On POSIX `python -m venv` makes the environment's python a link to the system Python, and the
packages are found through `pyvenv.cfg` beside that link. Following the link lands on a Python
without agenttalk. These tests build a real linked environment that can import agenttalk only
through its own link (a `.pth` file inside it) and run the wrapper's own code from it.
"""
from __future__ import annotations

import errno
import os
import posixpath
import subprocess
import sys
import venv
from pathlib import Path

import pytest

from agenttalk import interpreter_path
from agenttalk.wrapper import run as wrapper_run

REPO = Path(__file__).resolve().parents[1]
POSIX = os.name != "nt"


def _env_without_python_paths() -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if k not in {"PYTHONPATH", "PYTHONHOME", "AGENTTALK_PY"}}
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    return env


@pytest.fixture()
def linked_venv(tmp_path: Path) -> Path:
    """A real linked virtual environment whose own python can import agenttalk and whose
"
    resolved (system) python cannot."""
    if not POSIX:
        pytest.skip("linked virtual environments are a Linux/macOS layout")
    home = tmp_path / "venv"
    venv.EnvBuilder(symlinks=True, with_pip=False, clear=True).create(home)
    python = home / "bin" / "python"
    if not python.is_symlink():
        pytest.skip("this Python builds environments without links")
    site = next((home / "lib").glob("python*/site-packages"))
    (site / "agenttalk_src.pth").write_text(str(REPO / "src") + "\n", encoding="utf-8")
    return python


@pytest.fixture()
def isolated_venv(linked_venv: Path, tmp_path: Path) -> Path:
    """The same environment, only when the Python behind the link cannot import agenttalk (the
    premise of the bug). Where agenttalk is also installed into the base Python (as CI does),
    the failure cannot show, so these tests skip."""
    behind = subprocess.run([str(linked_venv.resolve()), "-c", "import agenttalk"], capture_output=True,
                            text=True, env=_env_without_python_paths(), cwd=tmp_path)
    if behind.returncode == 0:
        pytest.skip("agenttalk is importable from the base Python here, so the bug cannot show")
    return linked_venv


def _run_in_venv(python: Path, code: str, cwd: Path) -> str:
    done = subprocess.run([str(python), "-c", code], capture_output=True, text=True,
                          env=_env_without_python_paths(), cwd=cwd, timeout=120)
    assert done.returncode == 0, done.stdout + done.stderr
    return done.stdout.strip()


def test_the_wrapper_names_the_environments_own_python(linked_venv: Path, tmp_path: Path) -> None:
    got = _run_in_venv(linked_venv, "from agenttalk.wrapper import run; print(run._agenttalk_py())", tmp_path)
    assert got == str(linked_venv)
    assert got != str(linked_venv.resolve())


def test_the_launch_self_check_passes_from_a_linked_environment(linked_venv: Path, tmp_path: Path) -> None:
    """Positive check, always run on POSIX: the real preflight (`<python> -m agenttalk --version`)
    from inside the environment is not blocked. It needs no negative control to mean something."""
    code = (
        "import sys, pathlib\n"
        "from agenttalk.wrapper import run\n"
        "ws = pathlib.Path(sys.argv[1])\n"
        "r = run.preflight_launch_runtime([sys.executable, '--version'], 'claude', ws)\n"
        "print('BLOCKED=' + str(r.blocked))\n"
    )
    done = subprocess.run([str(linked_venv), "-c", code, str(tmp_path)], capture_output=True, text=True,
                          env=_env_without_python_paths(), cwd=tmp_path, timeout=120)
    assert done.returncode == 0, done.stdout + done.stderr
    assert done.stdout.strip().endswith("BLOCKED=None"), done.stdout + done.stderr


def test_the_probe_command_runs_from_the_link(linked_venv: Path, tmp_path: Path) -> None:
    """Positive check, always run on POSIX: the pinned command the wrapper probes works."""
    pinned = _run_in_venv(linked_venv, "from agenttalk.wrapper import run; print(run._agenttalk_py())", tmp_path)
    done = subprocess.run([pinned, "-m", "agenttalk", "--version"], capture_output=True, text=True,
                          env=_env_without_python_paths(), cwd=tmp_path, timeout=120)
    assert done.returncode == 0, done.stdout + done.stderr


def test_negative_control_the_followed_link_has_no_agenttalk(isolated_venv: Path, tmp_path: Path) -> None:
    """Negative control (skips where agenttalk is also installed into the base Python): the path the
    old code used, the link followed to the system Python, cannot run agenttalk."""
    old = subprocess.run([str(isolated_venv.resolve()), "-m", "agenttalk", "--version"], capture_output=True,
                         text=True, env=_env_without_python_paths(), cwd=tmp_path, timeout=120)
    assert old.returncode != 0 and "No module named agenttalk" in old.stderr


def test_the_child_seat_is_told_to_use_the_environments_python(linked_venv: Path, tmp_path: Path) -> None:
    code = (
        "import pathlib, sys\n"
        "from agenttalk.wrapper import run\n"
        "print(run._child_env(pathlib.Path(sys.argv[1]))['AGENTTALK_PY'])\n"
    )
    done = subprocess.run([str(linked_venv), "-c", code, str(tmp_path)], capture_output=True, text=True,
                          env=_env_without_python_paths(), cwd=tmp_path, timeout=120)
    assert done.returncode == 0, done.stdout + done.stderr
    assert done.stdout.strip() == str(linked_venv)


def test_the_owed_action_dispatch_keeps_the_environments_python(linked_venv: Path, tmp_path: Path) -> None:
    code = (
        "from agenttalk.wrapper.obligations import DetectionCommitGate\n"
        "print(DetectionCommitGate._pinned_executable())\n"
    )
    env = _env_without_python_paths()
    env["AGENTTALK_PY"] = str(linked_venv)
    done = subprocess.run([str(linked_venv), "-c", code], capture_output=True, text=True, env=env,
                          cwd=tmp_path, timeout=120)
    assert done.returncode == 0, done.stdout + done.stderr
    assert done.stdout.strip() == str(linked_venv)


# ----------------------------------------- everywhere (no link needed)

def test_the_path_is_not_resolved_on_posix(monkeypatch: pytest.MonkeyPatch) -> None:
    def boom(self, *a, **k):
        raise AssertionError("must not follow links")

    monkeypatch.setattr(Path, "resolve", boom)
    here = os.path.abspath("env/bin/python")
    assert interpreter_path.launch_path("env/bin/python", windows=False) == here
    monkeypatch.setattr(sys, "executable", here)
    assert interpreter_path.launch_path(windows=False) == here


def test_windows_keeps_the_resolved_path(tmp_path: Path) -> None:
    exe = tmp_path / "x" / ".." / "python.exe"
    assert interpreter_path.launch_path(exe, windows=True) == str(exe.resolve())


@pytest.mark.skipif(os.name != "nt", reason="Windows path handling probe")
@pytest.mark.parametrize("name", ["python.exe", r"bin\..\python.exe", r"bin/./python.exe",
                                  r"C:\\missing\\..\\python.exe"])
def test_windows_path_forms_keep_path_resolve(name) -> None:
    assert interpreter_path.launch_path(name, windows=True) == str(Path(name).resolve())


def test_the_wrapper_uses_the_shared_helper(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(interpreter_path, "launch_path", lambda *a, **k: "SENTINEL")
    monkeypatch.setattr(wrapper_run, "launch_path", interpreter_path.launch_path)
    assert wrapper_run._agenttalk_py() == "SENTINEL"


def _make_directory_link(link: Path, target: Path) -> None:
    try:
        link.symlink_to(target, target_is_directory=True)
    except OSError as exc:
        unavailable = {errno.EPERM, errno.EACCES, errno.ENOSYS, errno.EOPNOTSUPP}
        if exc.errno in unavailable or getattr(exc, "winerror", None) == 1314:
            pytest.skip(f"directory symlinks unavailable: {exc}")
        raise


def _dotdot_through_a_link(tmp_path: Path) -> tuple[Path, Path]:
    if not POSIX:
        pytest.skip("Windows uses its unchanged resolved-path branch")
    real = tmp_path / "elsewhere" / "real" / "python"
    shortened = tmp_path / "opt" / "current" / "python"
    (real.parent / "bin").mkdir(parents=True)
    shortened.parent.mkdir(parents=True)
    for path, words in ((real, "right"), (shortened, "wrong")):
        path.write_text(f"#!/bin/sh\necho {words}\n", encoding="utf-8")
        path.chmod(0o755)
    _make_directory_link(shortened.parent / "bin", real.parent / "bin")
    return real, shortened


def test_dotdot_after_link_pins_and_runs_the_checked_file(tmp_path: Path, monkeypatch) -> None:
    real, shortened = _dotdot_through_a_link(tmp_path)
    named = f"{shortened.parent}/bin/../python"
    monkeypatch.setenv("AGENTTALK_PY", named)
    from agenttalk.wrapper.obligations import DetectionCommitGate

    handed = DetectionCommitGate._pinned_executable()
    assert handed == str(real) and os.path.samefile(handed, real)
    assert subprocess.run([handed], capture_output=True, text=True, timeout=30, check=True).stdout.strip() == "right"


def test_relative_dotdot_after_link_survives_a_cwd_change(tmp_path: Path, monkeypatch) -> None:
    real, shortened = _dotdot_through_a_link(tmp_path)
    monkeypatch.chdir(shortened.parent)
    handed = interpreter_path.launch_path("bin/../python", windows=False)
    assert handed == str(real)
    assert os.path.isabs(handed) and os.path.samefile(handed, real)
    monkeypatch.chdir(tmp_path)
    assert subprocess.run([handed], capture_output=True, text=True, timeout=30, check=True).stdout.strip() == "right"


def test_absolute_dotdot_path_does_not_need_cwd(monkeypatch) -> None:
    def missing():
        raise FileNotFoundError("working folder is gone")

    with monkeypatch.context() as m:
        m.setattr(interpreter_path.os, "path", posixpath)
        m.setattr(interpreter_path.os, "getcwd", missing)
        assert interpreter_path.launch_path("/opt/current/bin/../python", windows=False) == "/opt/current/python"


def test_relative_dotdot_path_needs_cwd(monkeypatch) -> None:
    def missing():
        raise FileNotFoundError("working folder is gone")

    with monkeypatch.context() as m:
        m.setattr(interpreter_path.os, "path", posixpath)
        m.setattr(interpreter_path.os, "getcwd", missing)
        with pytest.raises(FileNotFoundError):
            interpreter_path.launch_path("bin/../python", windows=False)


def test_relative_dotdot_path_resolves_parent(monkeypatch) -> None:
    with monkeypatch.context() as m:
        m.setattr(interpreter_path.os, "path", posixpath)
        m.setattr(interpreter_path.os, "getcwd", lambda: "/work/probe")
        assert interpreter_path.launch_path("bin/../python", windows=False) == "/work/probe/python"


def test_dotdot_preserves_the_following_directory_link(monkeypatch) -> None:
    seen = []

    def realpath(path):
        seen.append(path)
        return "/resolved"

    with monkeypatch.context() as m:
        m.setattr(interpreter_path.os, "path", posixpath)
        m.setattr(posixpath, "realpath", realpath)
        assert interpreter_path.launch_path("/venv/lib/../bin/python", windows=False) == "/resolved/bin/python"
    assert seen == ["/venv/lib/.."]


@pytest.mark.skipif(sys.platform != "linux", reason="real virtual environment regression requires Linux")
def test_linked_bin_after_dotdot_keeps_both_python_generations_in_the_venv(tmp_path) -> None:
    import json

    home = tmp_path / "venv"
    try:
        subprocess.run([sys.executable, "-m", "venv", "--without-pip", str(home)],
                       check=True, capture_output=True, text=True, timeout=120)
    except (OSError, subprocess.CalledProcessError, subprocess.TimeoutExpired) as exc:
        pytest.skip(f"cannot create a real virtual environment: {exc}")
    moved_bin = tmp_path / "moved-bin"
    (home / "bin").rename(moved_bin)
    _make_directory_link(home / "bin", moved_bin)
    named = str(home / "lib") + "/../bin/python"
    handed = interpreter_path.launch_path(named, windows=False)
    code = ("import json, subprocess, sys; "
            "child = subprocess.check_output([sys.executable, '-c', 'import sys; print(sys.prefix)'], text=True); "
            "print(json.dumps([sys.prefix, child.strip()]))")
    result = subprocess.run([handed, "-c", code], check=True, capture_output=True, text=True, timeout=30)
    assert json.loads(result.stdout) == [str(home), str(home)]


@pytest.mark.skipif(sys.platform != "linux", reason="real virtual environment regression requires Linux")
def test_linked_parent_dotdot_keeps_both_python_generations_in_the_right_venv(tmp_path) -> None:
    import json

    real = tmp_path / "elsewhere" / "real"
    other = tmp_path / "opt" / "current"
    for home in (real, other):
        try:
            subprocess.run([sys.executable, "-m", "venv", "--without-pip", str(home)],
                           check=True, capture_output=True, text=True, timeout=120)
        except (OSError, subprocess.CalledProcessError, subprocess.TimeoutExpired) as exc:
            pytest.skip(f"cannot create real virtual environments: {exc}")
    (real / "bin" / "sub").mkdir()
    _make_directory_link(other / "sub", real / "bin" / "sub")
    named = str(other / "sub") + "/../python"
    handed = interpreter_path.launch_path(named, windows=False)
    code = ("import json, subprocess, sys; "
            "child = subprocess.check_output([sys.executable, '-c', 'import sys; print(sys.prefix)'], text=True); "
            "print(json.dumps([sys.prefix, child.strip()]))")
    result = subprocess.run([handed, "-c", code], check=True, capture_output=True, text=True, timeout=30)
    assert json.loads(result.stdout) == [str(real), str(real)]


@pytest.mark.parametrize("name", ["", "python", "bin/./python", "bin//python/", "..hidden/python", "//opt//python"])
def test_paths_without_dotdot_keep_original_abspath_behavior(monkeypatch, name) -> None:
    with monkeypatch.context() as m:
        m.setattr(interpreter_path.os, "path", posixpath)
        m.setattr(interpreter_path.os, "getcwd", lambda: "/work/probe")
        assert interpreter_path.launch_path(name, windows=False) == posixpath.abspath(name)


@pytest.mark.parametrize("error", [errno.EPERM, errno.EACCES, errno.ENOSYS, errno.EOPNOTSUPP])
def test_link_helper_skips_known_capability_errors(tmp_path, monkeypatch, error) -> None:
    def denied(*args, **kwargs):
        raise OSError(error, "link capability unavailable")

    monkeypatch.setattr(Path, "symlink_to", denied)
    with pytest.raises(pytest.skip.Exception, match="directory symlinks unavailable"):
        _make_directory_link(tmp_path / "link", tmp_path / "target")


def test_link_helper_does_not_hide_other_errors(tmp_path, monkeypatch) -> None:
    def broken(*args, **kwargs):
        raise FileNotFoundError(errno.ENOENT, "target setup error")

    monkeypatch.setattr(Path, "symlink_to", broken)
    with pytest.raises((FileNotFoundError, pytest.skip.Exception)) as caught:
        _make_directory_link(tmp_path / "link", tmp_path / "target")
    assert isinstance(caught.value, FileNotFoundError), caught.value


def test_link_helper_skips_windows_missing_symlink_privilege(tmp_path, monkeypatch) -> None:
    def denied(*args, **kwargs):
        error = OSError(errno.EINVAL, "privilege not held")
        error.winerror = 1314
        raise error

    monkeypatch.setattr(Path, "symlink_to", denied)
    with pytest.raises(pytest.skip.Exception, match="privilege not held"):
        _make_directory_link(tmp_path / "link", tmp_path / "target")
