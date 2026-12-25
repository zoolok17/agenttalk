"""#1346: a drive without hard links (exFAT, FAT) is named in plain words; another refusal is not.

The missing hard link is simulated: `os.link` fails with what the system says on such a drive.
"""

from __future__ import annotations

import errno
import os

import pytest

from agenttalk import cli, doctor
from agenttalk.store import Store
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
