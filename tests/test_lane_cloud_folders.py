"""A Windows cloud folder inside a lane can hide a store from checkout cleanup (#972)."""

import os
import stat
from contextlib import contextmanager, nullcontext
from pathlib import Path
from types import SimpleNamespace

import pytest

from agenttalk import cli
from test_lanes import _assign_worktree, _repo


def _mark_only_child(monkeypatch, child, attributes, tag, mode=stat.S_IFDIR, *, allow_listing=False):
    """Give the only child of this folder the same attributes and tag as a Windows listing."""
    scan = os.scandir

    def entry_stat(*, follow_symlinks):
        assert not follow_symlinks
        return SimpleNamespace(st_mode=mode, st_file_attributes=attributes, st_reparse_tag=tag)

    def listing(path):
        if isinstance(path, (int, bytes)):
            return scan(path)
        if Path(path) == child.parent:
            entry = SimpleNamespace(path=str(child), name=child.name, stat=entry_stat)
            return nullcontext(iter([entry]))
        if Path(path) == child and not allow_listing:
            pytest.fail("listing this folder could ask the cloud service for names")
        return scan(path)

    monkeypatch.setattr(os, "scandir", listing)


@pytest.mark.parametrize("attributes,tag", [
    (0x430, 0x9000701A),  # sync root inside a checkout
    (0x410, 0x9000601A),  # full, ordinary parent
    (0x401410, 0x9000401A),  # partial, ordinary parent
    (0x400010, 0),  # partial, cloud parent
    (0x410, 0),  # special folder with no tag available
])
def test_uncertain_folder_stops_the_scan_before_listing(tmp_path, monkeypatch, attributes, tag):
    child = tmp_path / "project"
    child.mkdir()
    _mark_only_child(monkeypatch, child, attributes, tag)
    with pytest.raises(OSError, match="project"):
        cli._lane_checkout_hazard(str(tmp_path))


def test_full_folder_with_hidden_mark_is_scanned_normally(tmp_path, monkeypatch):
    child = tmp_path / "project"
    child.mkdir()
    _mark_only_child(monkeypatch, child, 0x10, 0, allow_listing=True)
    assert cli._lane_checkout_hazard(str(tmp_path)) is None
    store = child / ".agenttalk"
    store.mkdir()
    assert cli._lane_checkout_hazard(str(tmp_path)) == ("store", str(store))


@pytest.mark.parametrize("attributes,tag,mode", [
    (0x20, 0, stat.S_IFREG),
    (0x420, 0x9000601A, stat.S_IFREG),
    (0x401620, 0x9000401A, stat.S_IFREG),
    (0x400020, 0, stat.S_IFREG),
    (0x410, 0xA0000003, stat.S_IFDIR),  # junction pointing inside
    (0x410, 0xA000000C, stat.S_IFLNK),
])
def test_cloud_files_and_internal_links_do_not_stop_cleanup(tmp_path, monkeypatch, attributes, tag, mode):
    child = tmp_path / "entry"
    if mode == stat.S_IFREG:
        child.touch()
    else:
        child.mkdir()  # the link target resolves inside this checkout
    _mark_only_child(monkeypatch, child, attributes, tag, mode)
    assert cli._lane_checkout_hazard(str(tmp_path)) is None


def test_abandon_names_the_folder_and_keeps_the_checkout_and_store(tmp_path, monkeypatch, capsys):
    root, base = _repo(tmp_path)
    checkout = Path(_assign_worktree(root, base)["worktree_path"])
    child = checkout / ".worktrees" / "synced-project"
    store = child / ".agenttalk"
    store.mkdir(parents=True)
    sentinel = store / "message"
    sentinel.write_bytes(b"keep")
    _mark_only_child(monkeypatch, child, 0x410, 0x9000601A)
    capsys.readouterr()

    cli.main(["--root", str(root), "lane", "abandon", "--id", "lwt"])

    shown = capsys.readouterr()
    assert "inside of this checkout could not be fully checked" in shown.err
    assert child.name in shown.err
    assert "is a cloud folder or another special folder and was therefore not looked into" in shown.err
    assert (checkout / ".git").is_file() and sentinel.read_bytes() == b"keep"


@contextmanager
def _temporary_cloud_folders(root, *folders):
    """Register the new folder `root` as a cloud root, make `folders` inside it cloud folders, then unregister."""
    import ctypes as ct

    try:
        cloud = ct.WinDLL("cldapi")
    except OSError:
        pytest.skip("Windows Cloud Files is unavailable")

    class Registration(ct.Structure):
        _fields_ = [
            ("size", ct.c_ulong), ("name", ct.c_wchar_p), ("version", ct.c_wchar_p),
            ("root_id", ct.c_void_p), ("root_length", ct.c_ulong),
            ("file_id", ct.c_void_p), ("file_length", ct.c_ulong), ("provider_id", ct.c_ulong * 4),
        ]

    class Policies(ct.Structure):
        _fields_ = [(name, ct.c_ulong) for name in ("size", "hydration", "population", "sync", "links", "management")]

    registration = Registration(ct.sizeof(Registration), "Temporary checkout test", "1")
    policies = Policies(ct.sizeof(Policies), 2, 2)  # full file reads and full directory listings on demand
    # Register a fresh, fully populated root in sync. Never update an existing registration.
    result = cloud.CfRegisterSyncRoot(str(root), ct.byref(registration), ct.byref(policies), 6)
    assert result & 0xffffffff != 0x80070057, "invalid sync root parameters"
    if result < 0:
        pytest.skip(f"cannot register a temporary sync root here ({result & 0xffffffff:#x})")
    try:
        kernel = ct.WinDLL("kernel32", use_last_error=True)
        kernel.CreateFileW.restype = ct.c_void_p
        for folder in folders:
            # Open the existing folder for reading and writing with FILE_FLAG_BACKUP_SEMANTICS.
            handle = ct.c_void_p(kernel.CreateFileW(str(folder), 0xC0000000, 7, None, 3, 0x02000000, None))
            if handle.value == ct.c_void_p(-1).value:
                raise ct.WinError(ct.get_last_error())
            try:
                name = folder.name.encode()
                result = cloud.CfConvertToPlaceholder(handle, name, len(name), 1, None, None)
                assert result == 0, hex(result & 0xffffffff)
            finally:
                if not kernel.CloseHandle(handle):
                    raise ct.WinError(ct.get_last_error())
        yield
    finally:
        result = cloud.CfUnregisterSyncRoot(str(root))
        assert result == 0, hex(result & 0xffffffff)


@pytest.mark.skipif(os.name != "nt", reason="requires Windows Cloud Files")
def test_real_cloud_folder_below_a_plain_parent_keeps_the_checkout(tmp_path):
    root = tmp_path / "sync"
    checkout = root / "checkout"
    child = checkout / "project"
    (child / ".agenttalk").mkdir(parents=True)
    with _temporary_cloud_folders(root, child):
        with os.scandir(checkout) as entries:
            info = next(entries).stat(follow_symlinks=False)
        if not info.st_file_attributes & 0x400:
            pytest.skip("Windows hides the cloud mark from this directory listing")
        with pytest.raises(OSError, match="project"):
            cli._lane_checkout_hazard(str(checkout))


@pytest.mark.skipif(os.name != "nt", reason="requires Windows Cloud Files")
def test_real_cloud_checkout_with_a_store_two_levels_down(tmp_path):
    import ctypes as ct

    root = tmp_path / "sync"
    checkout = root / "checkout"
    project = checkout / "project"
    inner = project / "inner"
    store = inner / ".agenttalk"
    store.mkdir(parents=True)
    set_mode = ct.WinDLL("ntdll").RtlSetProcessPlaceholderCompatibilityMode
    set_mode.restype = ct.c_char
    with _temporary_cloud_folders(root, checkout, project, inner):
        previous = set_mode(ct.c_char(1))  # this process only: hide the cloud marks
        try:
            assert cli._lane_checkout_hazard(str(checkout)) == ("store", str(store))
            set_mode(ct.c_char(2))  # show them
            with os.scandir(checkout) as entries:
                assert next(entries).stat(follow_symlinks=False).st_file_attributes & 0x400
            with pytest.raises(OSError, match="project is a cloud folder"):
                cli._lane_checkout_hazard(str(checkout))
        finally:
            set_mode(previous)
