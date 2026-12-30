from pathlib import Path

import pytest

from agenttalk import supervisor
from agenttalk.store import Store


@pytest.mark.parametrize("force", [False, True])
@pytest.mark.parametrize("denied", ["file", "folder"])
def test_init_refuses_without_writes_when_supervisor_config_cannot_be_inspected(tmp_path, monkeypatch, force, denied):
    store = Store(tmp_path)
    store.dir.mkdir()
    config = store.dir / "supervisor.json"
    config.write_text("team settings", encoding="utf-8")
    denied_path = config if denied == "file" else store.dir
    old_stat, old_exists = Path.stat, Path.exists
    writes = []

    def stat(path, *args, **kwargs):
        if path == config:
            raise PermissionError(13, "invented private detail", str(denied_path))
        return old_stat(path, *args, **kwargs)

    def exists(path, *args, **kwargs):
        if path == config:
            return False  # Python 3.14 hides a failed inspection.
        return old_exists(path, *args, **kwargs)

    monkeypatch.setattr(Path, "stat", stat)
    monkeypatch.setattr(Path, "exists", exists)
    monkeypatch.setattr(supervisor, "_atomic_write_text", lambda *a, **kw: writes.append(a))
    monkeypatch.setattr(supervisor, "refresh_artifacts", lambda *a, **kw: writes.append(a) or {})
    with pytest.raises(OSError) as error:
        supervisor.init(store, force=force)
    assert str(denied_path) in str(error.value)
    assert "nothing was changed" in str(error.value)
    assert not writes
    assert config.read_text(encoding="utf-8") == "team settings"
