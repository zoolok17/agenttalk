from pathlib import Path

import pytest

from agenttalk import cli, doctor
from agenttalk.store import Store


@pytest.mark.parametrize("force", [False, True])
@pytest.mark.parametrize("denied", ["file", "folder"])
def test_init_refuses_when_settings_cannot_be_inspected(tmp_path, monkeypatch, capsys, force, denied):
    store = Store(tmp_path)
    store.init(["original"])
    before = store.config_path.read_bytes()
    denied_path = store.config_path if denied == "file" else store.dir
    real_stat = Path.stat
    seen = []

    def blocked(path, *args, **kwargs):
        if path == store.config_path:
            seen.append(path)
            raise PermissionError(13, "private system detail", str(denied_path))
        return real_stat(path, *args, **kwargs)

    def exists(path, *args, **kwargs):
        if path == store.config_path:
            try:
                path.stat()
            except PermissionError:
                return False
        return original_exists(path, *args, **kwargs)

    original_exists = Path.exists
    with monkeypatch.context() as patch:
        patch.setattr(Path, "stat", blocked)
        patch.setattr(Path, "exists", exists)
        args = ["--root", str(tmp_path), "init", "--agents", "replacement", "--no-packs"]
        if force:
            args.append("--force")
        rc = cli.main(args)
    output = capsys.readouterr()
    assert seen and rc == 2
    assert str(denied_path) in output.err
    assert "nothing was changed" in output.err.lower()
    assert "rights" in output.err.lower()
    assert "system returned an error" in output.err.lower()
    assert store.config_path.read_bytes() == before


@pytest.mark.parametrize("denied", ["file", "folder"])
def test_doctor_does_not_suggest_init_when_inspection_is_denied(tmp_path, monkeypatch, denied):
    store = Store(tmp_path)
    store.init(["original"])
    denied_path = store.config_path if denied == "file" else store.dir
    real_stat = Path.stat
    seen = []

    def blocked(path, *args, **kwargs):
        if path == store.config_path:
            seen.append(path)
            raise PermissionError(13, "private system detail", str(denied_path))
        return real_stat(path, *args, **kwargs)

    original_exists = Path.exists

    def exists(path, *args, **kwargs):
        if path == store.config_path:
            try:
                path.stat()
            except PermissionError:
                return False
        return original_exists(path, *args, **kwargs)

    monkeypatch.setattr(Path, "stat", blocked)
    monkeypatch.setattr(Path, "exists", exists)
    check = doctor._check_init(store)
    assert seen and check.status == "error"
    assert "init" not in (check.fix or "").lower()
    assert "rights" in (check.fix or "").lower()


@pytest.mark.parametrize("force", [False, True])
def test_init_does_not_replace_settings_when_read_is_denied(tmp_path, monkeypatch, capsys, force):
    store = Store(tmp_path)
    store.init(["original"])
    before = store.config_path.read_bytes()
    real_read_text = Path.read_text
    seen = []

    def blocked(path, *args, **kwargs):
        if path == store.config_path:
            seen.append(path)
            raise PermissionError(13, "private system detail", str(path))
        return real_read_text(path, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(Path, "read_text", blocked)
        args = ["--root", str(tmp_path), "init", "--agents", "replacement", "--no-packs"]
        if force:
            args.append("--force")
        rc = cli.main(args)
    output = capsys.readouterr()
    assert seen and rc == 2 and store.config_path.read_bytes() == before
    assert str(store.config_path) in output.err
    assert "nothing was changed" in output.err.lower() and "rights" in output.err.lower()


def test_doctor_does_not_suggest_force_when_settings_read_is_denied(tmp_path, monkeypatch):
    store = Store(tmp_path)
    store.init(["original"])
    real_read_text = Path.read_text

    def blocked(path, *args, **kwargs):
        if path == store.config_path:
            raise PermissionError(13, "private system detail", str(path))
        return real_read_text(path, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", blocked)
    check = doctor._check_init(store)
    assert check.status == "error"
    assert "--force" not in (check.fix or "")
    assert "rights" in (check.fix or "").lower()


def test_force_still_repairs_readable_damaged_settings(tmp_path):
    store = Store(tmp_path)
    store.dir.mkdir()
    store.config_path.write_text("{bad", encoding="utf-8")
    assert cli.main(["--root", str(tmp_path), "init", "--agents", "replacement", "--force", "--no-packs"]) == 0
    assert store.load_config()["agents"] == ["replacement"]


def test_doctor_report_handles_older_python_exists_refusal(tmp_path, monkeypatch):
    store = Store(tmp_path)
    store.init(["original"])
    real_stat = Path.stat

    def blocked(path, *args, **kwargs):
        if path == store.config_path:
            raise PermissionError(13, "private system detail", str(path))
        return real_stat(path, *args, **kwargs)

    real_exists = Path.exists

    def older_exists(path, *args, **kwargs):
        if path == store.config_path:
            path.stat()
        return real_exists(path, *args, **kwargs)

    monkeypatch.setattr(Path, "stat", blocked)
    monkeypatch.setattr(Path, "exists", older_exists)
    for name in ("_check_multi_store", "_check_skill_currency", "_check_powershell_host"):
        monkeypatch.setattr(doctor, name, lambda *args: doctor.Check(name="unrelated", status="ok"))
    monkeypatch.setattr(doctor, "_check_powershell_artifacts", lambda *args: None)
    monkeypatch.setattr(doctor, "_check_scratch_hygiene", lambda *args: None)
    report = doctor.run(tmp_path)
    init = next(check for check in report.checks if check.name == "store.initialized")
    assert init.status == "error" and "init" not in init.fix.lower()
