"""Damaged per-agent files must not stop a wrapper or its message accounting."""

from pathlib import Path

import pytest

from agenttalk import cli
from agenttalk.store import Store
from agenttalk.wrapper import health, session


DAMAGED = [b"", b"{", b"[]", b"12", b"\xff", b"[" * 50000 + b"]" * 50000]
IDS = ["empty", "cut-off", "list", "number", "non-utf8", "deep"]


def make_store(tmp_path):
    store = Store(tmp_path)
    store.state_dir.mkdir(parents=True, exist_ok=True)
    return store


@pytest.mark.parametrize("content", DAMAGED, ids=IDS)
def test_damaged_attempt_file_reads_as_missing(tmp_path, content):
    store = make_store(tmp_path)
    path = store._attempts_path("beta")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)
    assert store.dead_letter_attempts("beta") == {"schema_version": 1, "agent": "beta", "messages": {}}
    assert path.read_bytes() == content


@pytest.mark.parametrize("content", DAMAGED, ids=IDS)
def test_damaged_session_is_fresh_and_silent_for_readers(tmp_path, capsys, content):
    store = make_store(tmp_path)
    path = session._session_path(store, "beta")
    path.write_bytes(content)
    state = session.load_session(store, "beta", "codex")
    assert state.cli == "codex" and state.codex_thread_id is None
    assert not capsys.readouterr().err
    assert path.read_bytes() == content
    assert list(store.state_dir.iterdir()) == [path]


class StopStartup(Exception):
    pass


def startup(store, monkeypatch):
    def stop(*args, **kwargs):
        raise StopStartup()

    monkeypatch.setattr(health, "WrapperHealthWriter", stop)
    with pytest.raises(StopStartup):
        cli._wrap_loop_mode(
            store,
            "beta",
            cli="codex",
            base_argv=[],
            sender="beta",
            min_interval=0,
            render=False,
            lifecycle_log=object(),
        )


@pytest.mark.parametrize("content", DAMAGED, ids=IDS)
def test_start_warns_once_for_unusable_session(tmp_path, capsys, monkeypatch, content):
    store = make_store(tmp_path)
    path = session._session_path(store, "beta")
    path.write_bytes(content)
    startup(store, monkeypatch)
    lines = capsys.readouterr().err.splitlines()
    assert len(lines) == 1 and str(path) in lines[0]
    assert "new conversation" in lines[0].lower() and "error" in lines[0].lower()
    assert path.read_bytes() == content
    assert list(store.state_dir.iterdir()) == [path]


def test_start_reports_read_error_and_missing_file_is_silent(tmp_path, capsys, monkeypatch):
    store = make_store(tmp_path)
    path = session._session_path(store, "beta")
    startup(store, monkeypatch)
    assert capsys.readouterr().err == ""
    path.write_text("{}", encoding="utf-8")
    read_text = Path.read_text

    def locked(self, *args, **kwargs):
        if self == path:
            raise PermissionError("held by another program\nretry")
        return read_text(self, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", locked)
    startup(store, monkeypatch)
    lines = capsys.readouterr().err.splitlines()
    assert len(lines) == 1 and str(path) in lines[0]
    assert "PermissionError" in lines[0] and "held by another program" in lines[0]
    assert "new conversation" in lines[0].lower()


def test_partial_session_object_still_loads(tmp_path, capsys):
    store = make_store(tmp_path)
    session._session_path(store, "beta").write_text('{"cli":"codex", "turns":7}', encoding="utf-8")
    state = session.load_session(store, "beta", "codex")
    assert state.turns == 7
    assert not capsys.readouterr().err


def test_capacity_views_do_not_warn_about_damaged_session(tmp_path, capsys):
    store = Store(tmp_path)
    store.init(["beta"])
    session._session_path(store, "beta").write_text("[]", encoding="utf-8")
    root = ["--root", str(tmp_path)]
    assert cli.main([*root, "capacity", "refresh", "--for", "beta", "--source", "codex"]) == 0
    assert "cannot use session" not in capsys.readouterr().err
    assert cli.main([*root, "capacity", "show"]) == 0
    assert "cannot use session" not in capsys.readouterr().err


def test_partial_attempts_object_still_loads(tmp_path):
    store = make_store(tmp_path)
    path = store._attempts_path("beta")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text('{"messages":{"message-1":{"attempts_started":2}}}', encoding="utf-8")
    assert store.dead_letter_attempts("beta") == {"messages": {"message-1": {"attempts_started": 2}}}
