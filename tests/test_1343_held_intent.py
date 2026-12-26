"""Real Windows sharing modes against the supervisor's intent scan."""

import os
import subprocess
import sys
from pathlib import Path

import pytest

from agenttalk import intents
from agenttalk.store import Store


HOLDER = r'''
import ctypes, sys
from ctypes import wintypes
k = ctypes.WinDLL("kernel32", use_last_error=True)
open_file = k.CreateFileW
open_file.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p,
                      wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
open_file.restype = wintypes.HANDLE
close = k.CloseHandle
close.argtypes = [wintypes.HANDLE]
close.restype = wintypes.BOOL
h = open_file(sys.argv[1], 0x80000000, int(sys.argv[2]), None, 3, 0x80, None)
if h == ctypes.c_void_p(-1).value:
    raise ctypes.WinError(ctypes.get_last_error())
print("READY", flush=True)
sys.stdin.readline()
close(h)
'''


@pytest.mark.skipif(sys.platform != "win32", reason="Windows sharing semantics required")
@pytest.mark.parametrize("mode,share", [("exclusive", 0), ("read", 1), ("delete", 4)])
def test_real_handle_during_intent_scan(tmp_path, capsys, mode, share):
    store = Store(tmp_path / "store")
    store.init(["lead", "worker"])
    store.set_role("lead", "lead")
    rec = store.write_intent("send", {"target": "worker", "body": "test intent"})
    path = store._intent_path(rec["intent_id"])
    original = path.read_bytes()
    # The child has a minimal environment and only opens this test's file.
    child_env = {"SystemRoot": os.environ["SystemRoot"], "WINDIR": os.environ["SystemRoot"],
                 "TEMP": str(tmp_path), "TMP": str(tmp_path), "PROBE_SECRET": "made-up-secret"}
    child = subprocess.Popen([sys.executable, "-I", "-c", HOLDER, str(path), str(share)],
                             stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                             text=True, env=child_env, creationflags=subprocess.BELOW_NORMAL_PRIORITY_CLASS)
    try:
        assert child.stdout.readline().strip() == "READY"
        result = store.quarantine_invalid_intents(now_epoch=1000.0)
        error = capsys.readouterr().err
        exists_while_held = path.exists()
    finally:
        child.communicate(input="release\n", timeout=10)
    assert child.returncode == 0

    sink = store.control_audit_dir / "intents-invalid"
    moved = [p for p in sink.glob("*.json") if not p.name.endswith(".meta.json")]
    assert result["quarantined"] == 0 and exists_while_held and not moved
    if mode != "read":
        assert error == (f"agenttalk supervise: request file {path} could not be read (access denied: "
                         "another program may hold it open, or agenttalk may not have the right to read it); "
                         "agenttalk will try again on its next pass.\n")
        assert "damaged" not in error and "delete" not in error
        assert str(path) in error
    else:
        assert not error
    assert path.read_bytes() == original
    after = intents.drain_intents(store, pid=123, max_per_tick=1)
    again = intents.drain_intents(store, pid=123, max_per_tick=1)
    assert after["applied"] == 1 and again["applied"] == 0, (after, again, store.read_intent(rec["intent_id"]))
    assert [m.body for m in store.messages_for("worker")] == ["test intent"]



def test_disappearing_intent_is_silent_and_not_moved(tmp_path, capsys, monkeypatch):
    store = Store(tmp_path / "store")
    store.init(["lead", "worker"])
    rec = store.write_intent("send", {"target": "worker", "body": "test intent"})
    path = store._intent_path(rec["intent_id"])
    original_read = Path.read_bytes

    def read_after_removal(self):
        if self == path:
            self.unlink()
            raise FileNotFoundError("gone")
        return original_read(self)

    monkeypatch.setattr(Path, "read_bytes", read_after_removal)
    assert store.quarantine_invalid_intents()["quarantined"] == 0
    assert not path.exists()
    assert not list((store.control_audit_dir / "intents-invalid").glob("*.json"))
    assert capsys.readouterr().err == ""


@pytest.mark.skipif(sys.platform != "win32", reason="Windows sharing semantics required")
def test_held_finished_request_is_named_until_it_can_be_rotated(tmp_path):
    store = Store(tmp_path / "store")
    store.init(["lead", "worker"])
    rec = store.write_intent("send", {"target": "worker", "body": "finished"})
    store.mark_intent_terminal(rec["intent_id"], state=Store.INTENT_APPLIED)
    store.update_intent(rec["intent_id"], lambda item: item.update(terminal_at="2020-01-01T00:00:00Z"))
    path = store._intent_path(rec["intent_id"])
    original = path.read_bytes()
    child_env = {"SystemRoot": os.environ["SystemRoot"], "WINDIR": os.environ["SystemRoot"],
                 "TEMP": str(tmp_path), "TMP": str(tmp_path), "PROBE_SECRET": "made-up-secret"}
    child = subprocess.Popen([sys.executable, "-I", "-c", HOLDER, str(path), "1"],
                             stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                             text=True, env=child_env, creationflags=subprocess.BELOW_NORMAL_PRIORITY_CLASS)
    try:
        assert child.stdout.readline().strip() == "READY"
        rotation = intents.drain_intents(store, pid=123, now_epoch=1_700_000_000)["rotation"]
        assert rotation["failed_count"] == 1 and rotation["failed_files"] == [path.name]
        assert path.read_bytes() == original
    finally:
        child.communicate(input="release\n", timeout=10)
    assert child.returncode == 0
    assert intents.drain_intents(store, pid=123, now_epoch=1_700_000_000)["rotation"]["rotated"] == 1


@pytest.mark.skipif(sys.platform != "win32", reason="Windows sharing semantics required")
def test_read_shared_claim_is_skipped_while_other_work_continues(tmp_path, capsys):
    store = Store(tmp_path / "store")
    store.init(["lead", "worker"])
    store.set_role("lead", "lead")
    first = store.write_intent("send", {"target": "worker", "body": "first"})
    second = store.write_intent("send", {"target": "worker", "body": "second"})
    store.update_intent(first["intent_id"], lambda rec: rec.update(created_at="2020-01-01T00:00:00Z"))
    store.update_intent(second["intent_id"], lambda rec: rec.update(created_at="2020-01-02T00:00:00Z"))
    path = store._intent_path(first["intent_id"])
    child_env = {"SystemRoot": os.environ["SystemRoot"], "WINDIR": os.environ["SystemRoot"],
                 "TEMP": str(tmp_path), "TMP": str(tmp_path), "PROBE_SECRET": "made-up-secret"}
    child = subprocess.Popen([sys.executable, "-I", "-c", HOLDER, str(path), "1"],
                             stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                             text=True, env=child_env, creationflags=subprocess.BELOW_NORMAL_PRIORITY_CLASS)
    try:
        assert child.stdout.readline().strip() == "READY"
        result = intents.drain_intents(store, pid=123)
        error = capsys.readouterr().err
        assert result["examined"] == 2 and result["skipped"] == 1 and result["applied"] == 1
        assert error == (f"agenttalk supervise: request file {path} could not be accessed (access denied: "
                         "another program may hold it open, or agenttalk may not have the right to access it); "
                         "agenttalk will try again on its next pass.\n")
        assert store.read_intent(first["intent_id"])["state"] == "queued"
        assert [m.body for m in store.messages_for("worker")] == ["second"]
        assert not list((store.control_audit_dir / "intents-invalid").glob("*.json"))
    finally:
        child.communicate(input="release\n", timeout=10)
    assert child.returncode == 0
    assert intents.drain_intents(store, pid=123)["applied"] == 1
    assert intents.drain_intents(store, pid=123)["applied"] == 0
    assert [m.body for m in store.messages_for("worker")] == ["second", "first"]
