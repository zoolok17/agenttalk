"""An intent that a held Windows file keeps in place is counted and named (#1182)."""

import ctypes
from contextlib import contextmanager
from ctypes import wintypes

import pytest

from agenttalk import intents
from agenttalk.store import Store

pytestmark = pytest.mark.skipif(__import__("sys").platform != "win32", reason="Windows file sharing")


@contextmanager
def held_file(path):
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
    close = kernel.CloseHandle
    close.argtypes = [wintypes.HANDLE]
    handle = create(str(path), 0x80000000, 0x1 | 0x2, None, 3, 0x80, None)
    if handle == wintypes.HANDLE(-1).value:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        yield
    finally:
        close(handle)


@pytest.fixture
def bus(tmp_path):
    store = Store(tmp_path)
    store.init(["alice", "bob"])
    store.send(sender="alice", recipient="bob", body="before")
    return store


def test_held_invalid_intents_are_counted_and_named(bus):
    bus.intents_active_dir.mkdir(parents=True, exist_ok=True)
    held = bus.intents_active_dir / "bad.json"
    held.write_text("{bad", encoding="utf-8")
    with held_file(held):
        result = bus.quarantine_invalid_intents()
        assert result["quarantined"] == 0
        assert result["failed"] == [held.name]
        assert held.exists()
        summary = intents.drain_intents(bus, pid=123, max_per_tick=1)
        assert summary["quarantine_failed_count"] == 1
        assert summary["quarantine_failed_files"] == [held.name]
    assert bus.quarantine_invalid_intents()["quarantined"] == 1
