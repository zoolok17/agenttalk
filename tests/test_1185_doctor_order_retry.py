"""Doctor retries an order file that is temporarily unavailable during replacement."""

import ctypes
import os
import threading

import pytest

from agenttalk import doctor, store as store_mod
from agenttalk.store import Store


@pytest.mark.skipif(os.name != "nt", reason="Windows sharing rules reproduce the replacement conflict")
def test_doctor_retries_a_real_replacement_with_a_held_sidecar(tmp_path, monkeypatch):
    reader = Store(tmp_path)
    reader.init(["alpha", "beta"])
    reader.send(sender="alpha", recipient="beta", body="first")
    writer = Store(tmp_path)
    ready = threading.Event()
    release = threading.Event()
    finished = threading.Event()
    failures = []
    atomic_write = store_mod._atomic_write_text
    read_order = reader._read_message_publication_order

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateFileW.argtypes = [
        ctypes.c_wchar_p,
        ctypes.c_uint32,
        ctypes.c_uint32,
        ctypes.c_void_p,
        ctypes.c_uint32,
        ctypes.c_uint32,
        ctypes.c_void_p,
    ]
    kernel.CreateFileW.restype = ctypes.c_void_p
    kernel.CloseHandle.argtypes = [ctypes.c_void_p]
    kernel.CloseHandle.restype = ctypes.c_int

    def paused_replacement(path, *args, **kwargs):
        result = atomic_write(path, *args, **kwargs)
        if path == writer._message_publication_order_path:
            handle = kernel.CreateFileW(str(path), 0x80000000, 0, None, 3, 0x80, None)
            if handle == ctypes.c_void_p(-1).value:
                raise ctypes.WinError(ctypes.get_last_error())
            try:
                ready.set()
                if not release.wait(15):
                    raise TimeoutError("doctor did not read the held sidecar")
            finally:
                kernel.CloseHandle(handle)
        return result

    def write():
        try:
            writer.send(sender="alpha", recipient="beta", body="concurrent")
        except Exception as exc:
            failures.append(exc)
        finally:
            finished.set()

    def read_and_release():
        try:
            return read_order()
        except ValueError as exc:
            assert isinstance(exc.__cause__, PermissionError)
            release.set()
            assert finished.wait(15)
            raise

    monkeypatch.setattr(store_mod, "_atomic_write_text", paused_replacement)
    monkeypatch.setattr(reader, "_read_message_publication_order", read_and_release)
    thread = threading.Thread(target=write)
    thread.start()
    try:
        assert ready.wait(15), failures
        check = doctor._check_publication_order(reader)
    finally:
        release.set()
        thread.join(15)
    assert not thread.is_alive() and not failures
    assert check.status == "ok", check.details


def test_unreadable_order_is_reported_after_exactly_one_retry(tmp_path, monkeypatch):
    store = Store(tmp_path)
    store.init(["alpha", "beta"])
    store.send(sender="alpha", recipient="beta", body="first")
    store._message_publication_order_path.write_text("{", encoding="utf-8")
    read = store._read_message_publication_order
    calls = []

    def counted_read():
        calls.append(1)
        return read()

    monkeypatch.setattr(store, "_read_message_publication_order", counted_read)
    check = doctor._check_publication_order(store)
    assert check.status == "error" and "sidecar is unreadable" in check.details
    assert len(calls) == 2


def test_invalid_order_is_not_retried(tmp_path, monkeypatch):
    store = Store(tmp_path)
    store.init(["alpha", "beta"])
    store.send(sender="alpha", recipient="beta", body="first")
    store._message_publication_order_path.write_text('{"schema_version": 999}', encoding="utf-8")
    read = store._read_message_publication_order
    calls = []

    def counted_read():
        calls.append(1)
        return read()

    monkeypatch.setattr(store, "_read_message_publication_order", counted_read)
    assert doctor._check_publication_order(store).status == "error"
    assert len(calls) == 1
