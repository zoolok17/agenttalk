"""#1347: a backup never holds what is secret in an agent's own Codex folder, ``codex-home/<agent>/``: the sign-in
``auth.json``, the tool-server sign-ins ``.credentials.json`` and the folder ``.sandbox-secrets``.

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
from test_recovery import _dir_link, _store

SECRET = "invented-sign-in-for-test-1347"
OPERATIONS = Path(__file__).resolve().parents[1] / "docs" / "OPERATIONS.md"
OTHER_FILES = [  # near the sign-in, by name or by place, and still copied
    "codex-home/alpha/config.toml",
    "codex-home/alpha/sessions/auth.json",
    "codex-home/auth.json",
    "codex-home/alpha/auth.json.md",
    "state/auth.json",
    "codex-home/.credentials.json",
    "codex-home/alpha/.credentials.json.bak",
    "codex-home/alpha/sessions/.credentials.json",
    "codex-home/alpha/sessions/.sandbox-secrets/note.txt",
    "codex-home/alpha/.sandbox-secrets.md",
    "codex-home/alpha/.sandbox/log.txt",
]
SECRET_FILES = ("auth.json", ".credentials.json")
SANDBOX = ".sandbox-secrets"
EVERY_SECRET = [*SECRET_FILES, f"{SANDBOX}/sandbox_users.json", f"{SANDBOX}/deeper/more.json"]


def project(tmp_path, *, sign_in="file"):
    """A store with two agents' Codex folders. ``sign_in``: how alpha's and beta's secrets are there."""
    store = _store(tmp_path / "project", n_seed_messages=2)
    for rel in OTHER_FILES:
        (store.dir / rel).parent.mkdir(parents=True, exist_ok=True)
        (store.dir / rel).write_text("kept", encoding="utf-8")
    real = tmp_path / "own-codex"
    (real / SANDBOX).mkdir(parents=True)
    for name in (*SECRET_FILES, f"{SANDBOX}/sandbox_users.json"):
        (real / name).write_text(SECRET, encoding="utf-8")
    for agent in ("alpha", "beta"):
        home = store.dir / "codex-home" / agent
        home.mkdir(parents=True, exist_ok=True)
        if sign_in == "file":
            for name in EVERY_SECRET:
                (home / name).parent.mkdir(parents=True, exist_ok=True)
                (home / name).write_text(SECRET, encoding="utf-8")
            continue
        try:
            for name in SECRET_FILES:
                (home / name).symlink_to(real / name)
            (home / SANDBOX).symlink_to(real / SANDBOX, target_is_directory=True)
        except OSError:
            pytest.skip("this account may not make file links")
    if sign_in == "broken link":
        shutil.rmtree(real)
    return store


def left_out(path):
    """Is ``path``, relative to the store, one of the two agents' secrets?"""
    return any(path == f"codex-home/{a}/{n}" or path.startswith(f"codex-home/{a}/{SANDBOX}/")
               for a in ("alpha", "beta") for n in SECRET_FILES)


def holds_no_sign_in(result):
    manifest = json.loads(result.manifest_path.read_text(encoding="utf-8"))
    assert not [name for name in manifest["files"] if left_out(name)]
    for agent in ("alpha", "beta"):
        for name in (*SECRET_FILES, SANDBOX):
            assert not os.path.lexists(result.destination / "codex-home" / agent / name)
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
    assert result.secrets_left_out == (8 if sign_in == "file" else 6)  # a linked folder counts once


@pytest.mark.parametrize("kind", ["file", "dangling"], ids=["link", "broken link"])
def test_a_modeled_link_is_left_out(tmp_path, monkeypatch, kind):
    """The same for links where this account may not make them: the listing reports the file as a link."""
    store = project(tmp_path)
    _model_links(monkeypatch, {store.dir / "codex-home" / a / n: kind for a in ("alpha", "beta") for n in SECRET_FILES})
    result = recovery.create_backup(store, dest_root=tmp_path / "backups")
    holds_no_sign_in(result)
    assert result.secrets_left_out == 8


@pytest.mark.parametrize("gone", [False, True], ids=["folder there", "folder gone"])
def test_a_linked_sandbox_folder_is_left_out(tmp_path, gone):
    """The folder link that needs no administrator: a junction on Windows, a symlink elsewhere."""
    store = _store(tmp_path / "project")
    real = tmp_path / "elsewhere"
    real.mkdir()
    (real / "sandbox_users.json").write_text(SECRET, encoding="utf-8")
    (store.dir / "codex-home" / "alpha").mkdir(parents=True)
    _dir_link(store.dir / "codex-home" / "alpha" / SANDBOX, real)
    if gone:
        shutil.rmtree(real)
    result = recovery.create_backup(store, dest_root=tmp_path / "backups")
    assert result.secrets_left_out == 1
    assert not [name for name in result.files if name.startswith("codex-home/")]
    assert not os.path.lexists(result.destination / "codex-home" / "alpha" / SANDBOX)


def test_a_differently_written_name_is_the_same_sign_in(tmp_path):
    """On a disk that ignores case, Codex reads ``Auth.json`` as its sign-in."""
    store = _store(tmp_path / "project")
    home = store.dir / "Codex-Home" / "alpha"
    (home / ".Sandbox-Secrets").mkdir(parents=True)
    for name in ("Auth.JSON", ".CREDENTIALS.json", ".Sandbox-Secrets/Users.json"):
        (home / name).write_text(SECRET, encoding="utf-8")
    result = recovery.create_backup(store, dest_root=tmp_path / "backups")
    assert result.secrets_left_out == 3
    assert not [name for name in result.files if name.casefold().startswith("codex-home/")]


@pytest.mark.parametrize("sign_ins", [0, 8])
def test_the_command_says_how_many_were_left_out(tmp_path, monkeypatch, capsys, sign_ins):
    monkeypatch.setenv("AGENTTALK_RECOVERY_DIR", str(tmp_path / "backups"))
    store = project(tmp_path) if sign_ins else _store(tmp_path / "project")
    for extra in ([], ["--json"]):
        capsys.readouterr()
        assert cli.main(["--root", str(store.root), "backup", *extra]) == 0
        out = capsys.readouterr().out
        assert SECRET not in out
        if extra:
            assert json.loads(out)["secret_files_left_out"] == sign_ins
        else:
            line = f"  left out:   {sign_ins} Codex sign-in and secret item(s); a linked folder is one\n"
            assert line in out if sign_ins else "left out" not in out  # nothing left out, no line (#1363)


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
        patch.setattr(recovery, "_is_codex_secret", lambda _rel: False)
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
    assert result.secrets_left_out == 1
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


def backup_bytes(result):
    return b"".join(p.read_bytes() for p in result.destination.rglob("*") if p.is_file())


def secret_store(tmp_path, rel):
    store = _store(tmp_path / "project", n_seed_messages=2)
    for agent in ("alpha", "beta"):
        (store.dir / "codex-home" / agent / "sessions").mkdir(parents=True)
    (store.dir / "state").mkdir(exist_ok=True)
    (store.dir / rel).parent.mkdir(parents=True, exist_ok=True)
    return store


@pytest.mark.parametrize("secret", ["auth.json", ".credentials.json", f"{SANDBOX}/users.json"])
@pytest.mark.parametrize("second", [
    "codex-home/alpha/sessions/second.jsonl", "codex-home/beta/sessions/second.jsonl",
    "state/second.json", "messages/second.json",
])
def test_a_second_name_of_a_sign_in_is_left_out_too(tmp_path, secret, second):
    """A hard link: the same file under another name, wherever it lies in the store."""
    store = secret_store(tmp_path, f"codex-home/alpha/{secret}")
    (store.dir / "codex-home" / "alpha" / secret).write_text(SECRET, encoding="utf-8")
    os.link(store.dir / "codex-home" / "alpha" / secret, store.dir / second)
    result = recovery.create_backup(store, dest_root=tmp_path / "backups")
    assert SECRET.encode() not in backup_bytes(result)
    assert second not in result.files
    assert result.secrets_left_out == 2


def test_a_second_name_beside_a_sign_in_kept_elsewhere_is_left_out(tmp_path):
    """The sign-in's other name lies outside the store: the store's own extra name is still the same file."""
    store = secret_store(tmp_path, "codex-home/alpha/auth.json")
    own = tmp_path / "own-auth.json"
    own.write_text(SECRET, encoding="utf-8")
    os.link(own, store.dir / "codex-home" / "alpha" / "auth.json")
    os.link(own, store.dir / "state" / "second.json")
    result = recovery.create_backup(store, dest_root=tmp_path / "backups")
    assert SECRET.encode() not in backup_bytes(result)


def test_a_linked_folder_is_not_a_way_back_to_a_sign_in(tmp_path):
    """A junction on Windows, a symlink elsewhere: ``messages`` leading to an agent's Codex folder."""
    store = secret_store(tmp_path, "codex-home/alpha/auth.json")
    (store.dir / "codex-home" / "alpha" / "auth.json").write_text(SECRET, encoding="utf-8")
    link = store.dir / ("state/home" if os.name == "nt" else "archived")
    if link.exists():
        shutil.rmtree(link)
    _dir_link(link, store.dir / "codex-home" / "alpha")
    result = recovery.create_backup(store, dest_root=tmp_path / "backups")
    assert SECRET.encode() not in backup_bytes(result)


@pytest.mark.parametrize("how", ["sign-in link into the store", "linked sandbox folder", "link to the sign-in"])
def test_file_links_do_not_carry_a_sign_in(tmp_path, how):
    store = secret_store(tmp_path, "codex-home/alpha/auth.json")
    home = store.dir / "codex-home" / "alpha"
    other = store.dir / "state" / "plain.json"
    try:
        if how == "sign-in link into the store":
            other.write_text(SECRET, encoding="utf-8")
            (home / "auth.json").symlink_to(other)
        elif how == "link to the sign-in":
            (home / "auth.json").write_text(SECRET, encoding="utf-8")
            other.symlink_to(home / "auth.json")
        else:  # the folder is one entry; a file in it has a second name in the store
            real = tmp_path / "sandbox"
            real.mkdir()
            (real / "users.json").write_text(SECRET, encoding="utf-8")
            os.link(real / "users.json", other)
            (home / SANDBOX).symlink_to(real, target_is_directory=True)
    except OSError:
        pytest.skip("this account may not make file links")
    result = recovery.create_backup(store, dest_root=tmp_path / "backups")
    assert SECRET.encode() not in backup_bytes(result)


def test_a_store_without_second_names_is_not_asked_who_each_file_is(tmp_path, monkeypatch):
    store = project(tmp_path)
    asked = []
    real = recovery._identity
    monkeypatch.setattr(recovery, "_identity", lambda p: asked.append(p) or real(p))
    result = recovery.create_backup(store, dest_root=tmp_path / "backups")
    assert len(asked) == result.secrets_left_out


def test_an_agent_folder_linked_to_a_place_in_the_store_hides_nothing(tmp_path):
    """``codex-home/alpha`` leads elsewhere in the store, so the sign-in also lies there under a plain path."""
    store = _store(tmp_path / "project")
    real = store.dir / "state" / "alpha-home"
    real.mkdir(parents=True)
    (real / "auth.json").write_text(SECRET, encoding="utf-8")
    (store.dir / "codex-home").mkdir()
    _dir_link(store.dir / "codex-home" / "alpha", real)
    try:
        result = recovery.create_backup(store, dest_root=tmp_path / "backups")
    except recovery.BackupLinkRefused:
        assert os.name != "nt"  # only a Windows junction is gone through; elsewhere nothing is published
        return
    assert SECRET.encode() not in backup_bytes(result)


def test_the_printed_commands_list_what_an_older_backup_brought_back(tmp_path):
    """Run the two listing commands of "Restore manually" as printed, from a project folder."""
    language, shell = ("powershell", shutil.which("pwsh")) if os.name == "nt" else ("bash", shutil.which("bash"))
    if not shell:
        pytest.skip("no shell to run the printed command")
    text = OPERATIONS.read_text(encoding="utf-8")
    command = next(b for b in re.findall(rf"^ *```{language}\n(.*?)^ *```", text, re.M | re.S) if SANDBOX in b)
    home = tmp_path / ".agenttalk" / "codex-home"
    came_back = [home / "alpha" / "auth.json", home / "alpha" / SANDBOX, home / "beta" / ".credentials.json"]
    came_back[1].mkdir(parents=True)
    for path in (came_back[0], came_back[2], home / "alpha" / "config.toml"):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(SECRET, encoding="utf-8")
    ran = subprocess.run([shell, *(["-NoProfile"] if os.name == "nt" else []), "-c", command.strip()], cwd=tmp_path,
                         capture_output=True, text=True, timeout=120)
    listed = sorted(Path(tmp_path, line).resolve() for line in ran.stdout.split())
    assert listed == sorted(path.resolve() for path in came_back), ran.stdout + ran.stderr
    assert SECRET not in ran.stdout + ran.stderr
