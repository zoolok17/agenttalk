"""Intents that could not be read are listed apart from damaged ones and stay in place (#1187)."""

import ctypes
import json
import sys
from contextlib import contextmanager
from ctypes import wintypes

import pytest

from agenttalk import cli

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="Windows file sharing")


@contextmanager
def held_exclusively(path):
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    create = kernel.CreateFileW
    create.argtypes = [
        wintypes.LPCWSTR,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.LPVOID,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.HANDLE,
    ]
    create.restype = wintypes.HANDLE
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    handle = create(str(path), 0x80000000, 0, None, 3, 0x80, None)
    if handle == wintypes.HANDLE(-1).value:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        yield
    finally:
        kernel.CloseHandle(handle)


def test_held_healthy_intent_is_reported_separately(store, capsys):
    record = store.write_intent("send", {"target": "beta", "body": "hello"})
    path = store.intents_active_dir / f"{record['intent_id']}.json"
    before = path.read_bytes()
    with held_exclusively(path):
        assert cli.main(["--root", str(store.root), "supervise", "--drain-intents", "--max-per-tick", "0"]) == 0
        summary = json.loads(capsys.readouterr().out)
        assert summary["unreadable_intent_count"] == 1
        assert path.name in summary["unreadable_intent_files"]
        assert path.name not in summary.get("quarantine_failed_files", [])
    assert path.read_bytes() == before
    assert store.read_intent(record["intent_id"]) == record
    assert cli.main(["--root", str(store.root), "supervise", "--drain-intents", "--max-per-tick", "0"]) == 0
    summary = json.loads(capsys.readouterr().out)
    assert "unreadable_intent_files" not in summary and summary["quarantined_invalid"] == 0


def test_persistently_unreadable_intent_is_left_in_place(store, capsys):
    path = store.intents_active_dir / "x.json"
    path.mkdir(parents=True)
    for _ in range(2):
        assert cli.main(["--root", str(store.root), "supervise", "--drain-intents", "--max-per-tick", "0"]) == 0
        summary = json.loads(capsys.readouterr().out)
        assert summary["unreadable_intent_files"] == [path.name]
        assert summary["unreadable_intent_count"] == 1
        assert path.name not in summary.get("quarantine_failed_files", [])
        assert path.is_dir()
