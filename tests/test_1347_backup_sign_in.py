"""#1347: a backup never holds an agent's own Codex sign-in, ``codex-home/<agent>/auth.json``.

Every file and every "sign-in" here is invented, in the test's own folder.
"""

import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from agenttalk import cli, recovery
from test_1272_backup_links import _model_links
from test_recovery import _store

SECRET = "invented-sign-in-for-test-1347"
OPERATIONS = Path(__file__).resolve().parents[1] / "docs" / "OPERATIONS.md"
OTHER_FILES = [  # near the sign-in, by name or by place, and still copied
    "codex-home/alpha/config.toml",
    "codex-home/alpha/sessions/auth.json",
    "codex-home/auth.json",
    "codex-home/alpha/auth.json.md",
    "state/auth.json",
]


def project(tmp_path, *, sign_in="file"):
    """A store with two agents' Codex folders. ``sign_in``: how alpha's and beta's auth.json are there."""
    store = _store(tmp_path / "project", n_seed_messages=2)
    for rel in OTHER_FILES:
        (store.dir / rel).parent.mkdir(parents=True, exist_ok=True)
        (store.dir / rel).write_text("kept", encoding="utf-8")
    real = tmp_path / "own-codex" / "auth.json"
    real.parent.mkdir()
    real.write_text(SECRET, encoding="utf-8")
    for agent in ("alpha", "beta"):
        path = store.dir / "codex-home" / agent / "auth.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        if sign_in == "file":
            path.write_text(SECRET, encoding="utf-8")
            continue
        try:
            path.symlink_to(real)
        except OSError:
            pytest.skip("this account may not make file links")
    if sign_in == "broken link":
        real.unlink()
    return store


def holds_no_sign_in(result):
    manifest = json.loads(result.manifest_path.read_text(encoding="utf-8"))
    for agent in ("alpha", "beta"):
        assert f"codex-home/{agent}/auth.json" not in manifest["files"]
        assert not os.path.lexists(result.destination / "codex-home" / agent / "auth.json")
    assert set(OTHER_FILES) <= set(manifest["files"])
    for path in result.destination.rglob("*"):
        assert not path.is_symlink()
        if path.is_file():
            assert SECRET.encode() not in path.read_bytes()


@pytest.mark.parametrize("sign_in", ["file", "link", "broken link"])
def test_a_backup_leaves_the_sign_ins_out(tmp_path, sign_in):
    store = project(tmp_path, sign_in=sign_in)
    result = recovery.create_backup(store, dest_root=tmp_path / "backups")
    holds_no_sign_in(result)
    assert result.sign_ins_left_out == 2


@pytest.mark.parametrize("kind", ["file", "dangling"], ids=["link", "broken link"])
def test_a_modeled_link_is_left_out(tmp_path, monkeypatch, kind):
    """The same for links where this account may not make them: the listing reports the file as a link."""
    store = project(tmp_path)
    _model_links(monkeypatch, {store.dir / "codex-home" / a / "auth.json": kind for a in ("alpha", "beta")})
    result = recovery.create_backup(store, dest_root=tmp_path / "backups")
    holds_no_sign_in(result)
    assert result.sign_ins_left_out == 2


def test_a_differently_written_name_is_the_same_sign_in(tmp_path):
    """On a disk that ignores case, Codex reads ``Auth.json`` as its sign-in."""
    store = _store(tmp_path / "project")
    (store.dir / "Codex-Home" / "alpha").mkdir(parents=True)
    (store.dir / "Codex-Home" / "alpha" / "Auth.JSON").write_text(SECRET, encoding="utf-8")
    result = recovery.create_backup(store, dest_root=tmp_path / "backups")
    assert result.sign_ins_left_out == 1
    assert not any(name.casefold().endswith("auth.json") for name in result.files)


@pytest.mark.parametrize("sign_ins", [0, 2])
def test_the_command_says_how_many_were_left_out(tmp_path, monkeypatch, capsys, sign_ins):
    monkeypatch.setenv("AGENTTALK_RECOVERY_DIR", str(tmp_path / "backups"))
    store = project(tmp_path) if sign_ins else _store(tmp_path / "project")
    for extra in ([], ["--json"]):
        capsys.readouterr()
        assert cli.main(["--root", str(store.root), "backup", *extra]) == 0
        out = capsys.readouterr().out
        assert SECRET not in out
        if extra:
            assert json.loads(out)["sign_in_files_left_out"] == sign_ins
        else:
            assert f"  left out:   {sign_ins} Codex sign-in file(s)\n" in out


def verify(tmp_path, result):
    """Run verify-backup.py exactly as docs/OPERATIONS.md prints it."""
    text = OPERATIONS.read_text(encoding="utf-8")
    block = next(b for b in re.findall(r"^ *```python\n(.*?)^ *```", text, re.M | re.S) if "manifest_hash" in b)
    script = tmp_path / "verify-backup.py"
    script.write_text("\n".join(line[3:] for line in block.splitlines()), encoding="utf-8")
    return subprocess.run([sys.executable, "-I", str(script), str(result.destination), result.manifest_hash],
                          capture_output=True, text=True, timeout=60)


def test_the_printed_check_accepts_a_new_and_an_old_backup(tmp_path, monkeypatch):
    store = project(tmp_path)
    new = recovery.create_backup(store, dest_root=tmp_path / "new")
    with monkeypatch.context() as patch:  # an older agenttalk copied the sign-in and listed it
        patch.setattr(recovery, "_is_codex_sign_in", lambda _rel: False)
        old = recovery.create_backup(store, dest_root=tmp_path / "old")
    assert "codex-home/alpha/auth.json" in old.files
    for result in (new, old):
        checked = verify(tmp_path, result)
        assert checked.returncode == 0, checked.stdout + checked.stderr


@pytest.mark.source_layout
def test_the_supervisor_makes_the_sign_in_again_after_a_restore(tmp_path):
    from test_supervisor import _checkout_runtime_env, _exec_helpers, _pick_powershell, _pslit

    shell = _pick_powershell()
    if not shell or os.name != "nt":
        pytest.skip("the supervisor's PowerShell part runs on Windows")
    root = tmp_path / "root"
    root.mkdir()
    helpers = _exec_helpers(root, source_checkout=True)
    own = tmp_path / "own-codex"
    (own / "skills" / "agenttalk-listen").mkdir(parents=True)
    (own / "auth.json").write_text(SECRET, encoding="utf-8")
    (own / "config.toml").write_text("k = 1", encoding="utf-8")
    home = root / ".agenttalk" / "codex-home" / "codex-test"
    home.mkdir(parents=True)
    shutil.copy(own / "auth.json", home / "auth.json")
    from agenttalk.store import Store

    result = recovery.create_backup(Store(root), dest_root=tmp_path / "backups")
    assert result.sign_ins_left_out == 1
    (home / "auth.json").unlink()  # what a restore of this backup holds
    harness = "\n".join([
        helpers,
        f"$Root = {_pslit(str(root))}",
        f"$AgenttalkCmd = {_pslit(str(root / '.agenttalk' / 'bin' / 'agenttalk.cmd'))}",
        f"$env:CODEX_HOME = {_pslit(str(own))}",
        "if (-not (Seed-CodexHome 'codex-test' 'unelevated')) { exit 3 }",
    ])
    script = root / ".agenttalk" / "seed.ps1"  # beside supervisor.ps1: the function seeds below its own folder
    script.write_text(harness, encoding="utf-8-sig")
    ran = subprocess.run([shell, "-NoProfile", "-File", str(script)], capture_output=True, text=True,
                         timeout=120, env=_checkout_runtime_env())
    assert ran.returncode == 0, ran.stdout + ran.stderr
    assert (home / "auth.json").read_text(encoding="utf-8") == SECRET
