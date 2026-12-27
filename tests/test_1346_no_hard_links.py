"""#1346: a drive without hard links (exFAT, FAT) is named in plain words; another refusal is not.

The missing hard link is simulated: `os.link` fails with what the system says on such a drive.
"""

from __future__ import annotations

import errno
import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

import agenttalk
from agenttalk import cli, doctor
from agenttalk.store import Store, hard_link_refusal
from agenttalk.wrapper import session

PLAIN = "has no hard links"
# Windows: invalid function, not supported. Elsewhere: what Linux and macOS give for the missing link.
NO_LINKS = [1, 50] if os.name == "nt" else [errno.EPERM, errno.ENOTSUP, errno.EOPNOTSUPP, errno.ENOSYS]
# Windows: access denied, file in use, path not found. Elsewhere: no permission, read-only file system.
OTHER = [5, 32, 3] if os.name == "nt" else [errno.EACCES, errno.EROFS]


def refusing(code):
    def link(*_args, **_kwargs):
        if os.name == "nt":
            raise OSError(errno.EINVAL, "Incorrect function", None, code)
        raise OSError(code, os.strerror(code))

    return link


@pytest.fixture(autouse=True)
def _own_folder(monkeypatch):
    for name in ("AGENTTALK_ROOT", "AGENTTALK_SELF", "AGENTTALK_HMAC_KEY_FILE"):
        monkeypatch.delenv(name, raising=False)


def run(capsys, *args):
    code = cli.main(list(args))
    out = capsys.readouterr()
    return code, out.out, out.err


def make_store(tmp_path):
    store = Store(tmp_path)
    store.init(["lead", "dev"])
    return store


def leftovers(folder):
    return sorted(p.name for p in folder.rglob("*") if p.name.endswith((".prepare", ".unlink", ".lock", "link-probe")))


@pytest.mark.parametrize("code", NO_LINKS)
def test_init_says_the_drive_has_no_hard_links(tmp_path, monkeypatch, capsys, code):
    monkeypatch.setattr(os, "link", refusing(code))
    rc, _out, err = run(capsys, "--root", str(tmp_path), "init", "--agents", "lead,dev")
    assert rc == 2
    words_wanted = (PLAIN, "agenttalk needs them", "exFAT and FAT have none", "NTFS", "--root", "System error")
    for words in (*words_wanted, str(tmp_path)):
        assert words in err
    assert "could not clean" not in err and "Traceback" not in err
    assert leftovers(tmp_path) == []
    assert not (tmp_path / ".agenttalk" / "config.json").exists()


def test_a_second_init_on_a_drive_with_hard_links_works_on_what_the_first_left(tmp_path, monkeypatch, capsys):
    with monkeypatch.context() as m:
        m.setattr(os, "link", refusing(NO_LINKS[0]))
        assert run(capsys, "--root", str(tmp_path), "init", "--agents", "lead,dev")[0] == 2
    rc, _out, err = run(capsys, "--root", str(tmp_path), "init", "--agents", "lead,dev")
    assert rc == 0, err
    assert run(capsys, "--root", str(tmp_path), "roster", "add", "third")[0] == 0


def test_a_writing_command_says_it_and_a_reading_command_still_works(tmp_path, monkeypatch, capsys):
    make_store(tmp_path)
    monkeypatch.setattr(os, "link", refusing(NO_LINKS[0]))
    rc, _out, err = run(capsys, "--root", str(tmp_path), "roster", "add", "third")
    assert rc == 2
    assert PLAIN in err and "could not clean" not in err
    assert "third" not in Store(tmp_path).load_config()["agents"]
    assert leftovers(tmp_path) == []
    assert run(capsys, "--root", str(tmp_path), "status")[0] == 0
    # a send needs no hard link
    assert run(capsys, "--root", str(tmp_path), "send", "--from", "lead", "--to", "dev", "-m", "hi")[0] == 0


@pytest.mark.parametrize("code", OTHER)
def test_another_refusal_is_not_explained_as_a_drive_without_hard_links(tmp_path, monkeypatch, capsys, code):
    make_store(tmp_path)
    monkeypatch.setattr(os, "link", refusing(code))
    rc, _out, err = run(capsys, "--root", str(tmp_path), "roster", "add", "third")
    assert rc != 0
    assert "hard link" not in err
    assert not [c for c in doctor.run(tmp_path).checks if c.name == "hard_links"]


def test_doctor_has_its_own_finding_and_does_not_advise_powershell(tmp_path, monkeypatch):
    make_store(tmp_path)
    monkeypatch.setattr(os, "link", refusing(NO_LINKS[0]))
    checks = {c.name: c for c in doctor.run(tmp_path).checks}
    assert checks["hard_links"].status == "error"
    assert PLAIN in checks["hard_links"].details and "--root" in checks["hard_links"].details
    host = checks["powershell_host"]
    assert "PowerShell 7" not in f"{host.details} {host.fix}"
    assert leftovers(tmp_path) == []


def test_doctor_says_nothing_about_hard_links_on_a_good_drive(tmp_path):
    make_store(tmp_path)
    assert "hard_links" not in {c.name for c in doctor.run(tmp_path).checks}
    assert leftovers(tmp_path / ".agenttalk" / "state") == []


def test_the_session_backup_says_the_same(tmp_path, monkeypatch):
    store = make_store(tmp_path)
    session._session_path(store, "dev").parent.mkdir(parents=True, exist_ok=True)
    session._session_path(store, "dev").write_text("{}", encoding="utf-8")
    monkeypatch.setattr(os, "link", refusing(NO_LINKS[0]))
    with pytest.raises(OSError, match=PLAIN):
        session._backup_session_record(store, "dev", "fr-aaaaaaaaaaaa")
    assert not list(store.state_dir.glob("*before-fresh*"))


# What `os.link` does in a child process that then ends hard, as on a power cut: no `finally` runs.
STOPPED = {
    "before the link": "lambda *a, **k: os._exit(7)",
    "after the link": "lambda *a, **k: (real(*a, **k), os._exit(7))",
}


def stop_a_check(folder, when):
    code = ("import os, sys; from pathlib import Path; from agenttalk.store import hard_link_refusal; real = os.link; "
            f"os.link = {STOPPED[when]}; hard_link_refusal(Path(sys.argv[1]))")
    env = {**os.environ, "PYTHONPATH": str(Path(agenttalk.__file__).parents[1])}
    child = subprocess.run([sys.executable, "-c", code, str(folder)], env=env, capture_output=True, timeout=60)
    assert child.returncode == 7, child.stderr


def make_old(*paths):
    two_hours_ago = time.time() - 7200
    for path in paths:
        os.utime(path, (two_hours_ago, two_hours_ago))


def probes(folder):
    return sorted(p.name for p in folder.iterdir() if "link-probe" in p.name)


@pytest.mark.parametrize("when, left", [("before the link", 1), ("after the link", 2)])
def test_the_next_check_removes_what_a_stopped_check_left(tmp_path, when, left):
    folder = make_store(tmp_path).dir
    stop_a_check(folder, when)
    stale = probes(folder)
    assert len(stale) == left
    make_old(*(folder / name for name in stale))
    doctor.run(tmp_path)
    assert probes(folder) == []


def test_a_young_file_and_a_file_that_is_not_ours_stay(tmp_path):
    folder = make_store(tmp_path).dir
    token = "0123456789abcdef0123456789abcdef"
    young = folder / f".{token}.link-probe"   # another check that is running now
    young.touch()
    not_ours = [folder / name for name in (
        f"{token}.link-probe", f".{token}.link-probe3", f".{token}.link-probe.bak", ".notes.link-probe",
        f".{token[:-1]}.link-probe")]
    for path in not_ours:
        path.touch()
    a_folder = folder / f".{token}.link-probe2"
    a_folder.mkdir()
    elsewhere = folder / "state" / f".{token}.link-probe"
    elsewhere.touch()
    make_old(*not_ours, a_folder, elsewhere)
    assert hard_link_refusal(folder) is None
    assert all(path.exists() for path in [young, a_folder, elsewhere, *not_ours])


def test_a_leftover_that_cannot_be_removed_is_no_error(tmp_path, monkeypatch):
    folder = make_store(tmp_path).dir
    stale = folder / ".0123456789abcdef0123456789abcdef.link-probe"
    stale.touch()
    make_old(stale)
    real = Path.unlink

    def held(path, *args, **kwargs):
        if path.name == stale.name:
            raise PermissionError("in use")
        return real(path, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", held)
    assert hard_link_refusal(folder) is None
    assert stale.exists()


def test_a_backup_leaves_a_stopped_checks_files_out(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("AGENTTALK_RECOVERY_DIR", str(tmp_path / "recovery"))
    store = make_store(tmp_path / "project")
    stop_a_check(store.dir, "after the link")
    assert len(probes(store.dir)) == 2
    not_ours = store.dir / "state" / ".0123456789abcdef0123456789abcdef.link-probe2"   # one folder down: not a probe
    not_ours.write_text("keep me", encoding="utf-8")
    rc, out, err = run(capsys, "--root", str(tmp_path / "project"), "backup", "--json")
    assert rc == 0, err
    copied = Path(json.loads(out)["destination"])
    kept = [p for p in copied.rglob("*") if "link-probe" in p.name]
    assert [(p.parent.name, p.name) for p in kept] == [("state", not_ours.name)]
    assert kept[0].read_text(encoding="utf-8") == "keep me"
