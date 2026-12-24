"""Tests for #156 increment 1: `agenttalk backup` / `agenttalk.recovery`.

Covers exactly what reviewer-3's GO-WITH-CHANGES named as required: a
concurrent-send-during-backup load test proving the fence stays brief (the
#154 regression guard), a manifest/identity test, and a hardlink-fallback
test. Also covers the self-check (manifest vs. actual bytes) and the
sequence corroboration, since both code paths already exist and are real
guarantees worth pinning.
"""

from __future__ import annotations

import errno
import json
import os
import threading
import time
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

from agenttalk import recovery
from agenttalk.store import STORE_FENCE_ENV, Store, StoreFenceError


def _store(root: Path, *, n_seed_messages: int = 0) -> Store:
    s = Store(root)
    s.init(["alpha", "beta"])
    for i in range(n_seed_messages):
        s.send(sender="alpha", recipient="beta", body=f"seed-{i}")
    return s


# --------------------------------------------------------- manifest/identity

def test_backup_manifest_matches_actual_snapshot_bytes(tmp_path: Path) -> None:
    store_root = tmp_path / "project"
    dest_root = tmp_path / "recovery"
    s = _store(store_root, n_seed_messages=3)

    result = recovery.create_backup(s, dest_root=dest_root)

    manifest = json.loads((result.destination / "manifest.json").read_text())
    assert manifest["project_id"] == result.project_id
    assert manifest["manifest_hash"] == result.manifest_hash
    assert manifest["file_count"] == result.file_count == len(result.files)
    assert set(manifest["files"]) == set(result.files)
    # Every hash in the manifest matches the actual byte content that landed
    # in the snapshot directory - not just an internally-consistent lie.
    for rel, expected_hash in manifest["files"].items():
        actual = recovery._hash_file(result.destination / rel)
        assert actual == expected_hash, rel
    # Lock/guard artifacts must never appear in the snapshot at all (#156:
    # hardlinking or copying them risks aliasing a live lock's inode).
    assert not any(recovery._is_lock_artifact(Path(f).name) for f in manifest["files"])


def test_backup_project_id_is_stable_across_delete_and_recreate(tmp_path: Path) -> None:
    # The whole point of path-derived identity (#156's design comment):
    # deleting and recreating the store at the SAME path must recompute the
    # identical project_id, so a later backup still lands in the same
    # recovery/<project_id>/ directory as an earlier one.
    store_root = tmp_path / "project"
    dest_root = tmp_path / "recovery"
    s1 = _store(store_root)
    first = recovery.create_backup(s1, dest_root=dest_root)

    import shutil
    shutil.rmtree(store_root)
    s2 = _store(store_root)
    second = recovery.create_backup(s2, dest_root=dest_root)

    assert first.project_id == second.project_id
    assert first.destination.parent == second.destination.parent
    assert first.destination != second.destination  # distinct timestamped backups


def test_backup_sequence_at_snapshot_matches_publication_order(tmp_path: Path) -> None:
    store_root = tmp_path / "project"
    dest_root = tmp_path / "recovery"
    s = _store(store_root, n_seed_messages=5)

    result = recovery.create_backup(s, dest_root=dest_root)

    order = s._read_message_publication_order()
    assert result.sequence_at_snapshot == order["append_sequence"] == 5


def test_backup_refuses_uninitialized_store(tmp_path: Path) -> None:
    s = Store(tmp_path / "never-initialized")
    with pytest.raises(FileNotFoundError):
        recovery.create_backup(s, dest_root=tmp_path / "recovery")


def test_backup_excludes_every_lock_artifact_the_store_can_create(tmp_path: Path) -> None:
    """reviewer-3's PR #177 finding: a hand-maintained exclusion list missed
    several `_exclusive_lock`-class marker files (operation-publication.lock,
    the per-agent waiting/awaiting/lead-loop-lease locks - one of which,
    `lead-loop-lease.lock`, wasn't even in the reviewer's own list). Covers
    both shapes a lock leaves on disk: (a) every hidden `.generation` guard,
    produced by a normal clean acquire-then-release of every lock the real
    store API exposes (`_exclusive_lock`'s own `finally` unlinks the BARE
    marker on a clean release - the guard is the only thing that persists);
    (b) a BARE marker left behind the way a crashed holder leaves one -
    `_exclusive_lock`'s own docstring documents this as "ownerless legacy
    crash remnants" - reproduced the same way reviewer-3's own executed
    proof did (writing the file directly, since forcing a real mid-acquire
    crash isn't practical in a unit test). Then backs up and asserts, for
    every one of these files: it still shows hardlink count 1 on the LIVE
    store afterward (the actual failure mode - a hardlinked marker breaks
    every future acquisition of that lock), and its name never appears in
    the manifest. Exercises `store.is_lock_or_guard_artifact` transitively
    through `recovery._is_lock_artifact` - must go red if recovery.py ever
    reverts to its own separate hand list instead of that shared
    predicate (verified manually: reverting to the pre-fix six-name list
    makes this test fail on the missed bare names below)."""
    store_root = tmp_path / "project"
    dest_root = tmp_path / "recovery"
    s = _store(store_root)

    # (a) Clean acquire/release of every lock the real store API exposes -
    # leaves every .generation guard behind.
    with s.config_lock():
        pass
    with s.coverage_transaction_lock():
        pass
    with s.coverage_handoff_lock():
        pass
    with s._supervisor_lifecycle_lock():
        pass
    with s._powershell_selection_lock():
        pass
    with s._waiting_lock("alpha"):
        pass
    with s._awaiting_lock("alpha"):
        pass
    with s._lead_loop_lease_lock("alpha"):
        pass
    with s._exclusive_lock(s.state_dir / "operation-publication.lock",
                           what="wrapper operation publication"):
        pass
    with s._retirement_lock():
        pass
    with s._message_publication_lock():
        pass

    # (b) Simulate a crashed holder for every BARE marker name that a
    # clean release removes - this is the actual shape reviewer-3's
    # executed proof used, and the actual gap the old hand list had.
    bare_marker_paths = [
        s.dir / "config.lock",
        s.dir / "supervisor-lifecycle.lock",
        s.dir / "powershell-host.lock",
        s.dir / "assurance" / "coverage.lock",
        s.dir / "assurance" / "coverage-handoff.lock",
        s.state_dir / "operation-publication.lock",
        s.state_dir / "alpha.waiting.lock",
        s.awaiting_dir / "alpha.lock",
        s.state_dir / "alpha.lead-loop-lease.lock",
    ]
    for p in bare_marker_paths:
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text('{"pid": 999999, "protocol": "o_excl_v2", '
                     '"generation": "dead", "at": "2020-01-01T00:00:00Z"}',
                     encoding="utf-8")

    # Enumerate the files we EXPECT to be lock artifacts independently of
    # `recovery._is_lock_artifact` (the function under test) - every
    # ".generation" guard on disk (a name shape store.py itself reserves
    # for exactly this, not something recovery.py invented) plus the bare
    # markers this test wrote directly. A circular enumeration (asking the
    # function under test what IT thinks counts) is exactly how the
    # original version of this test stayed green despite the gap reviewer-3
    # found - it never catches a name the predicate itself is missing.
    generation_guards = [p for p in store_root.rglob(".*.generation") if p.is_file()]
    expected_lock_paths = generation_guards + bare_marker_paths
    assert len(generation_guards) >= 11, sorted(p.name for p in generation_guards)
    for p in expected_lock_paths:
        assert p.is_file(), p  # every path this test itself created

    # The function under test must classify every one of them as a lock
    # artifact - this is the assertion that actually fails under the old
    # hand list, for the bare marker names it never enumerated.
    misclassified = [p.name for p in expected_lock_paths if not recovery._is_lock_artifact(p.name)]
    assert misclassified == [], (
        f"recovery._is_lock_artifact fails to recognize: {misclassified} - "
        f"these would be hardlinked/copied into a backup and alias a live lock"
    )

    result = recovery.create_backup(s, dest_root=dest_root)

    for p in expected_lock_paths:
        assert p.stat().st_nlink == 1, (
            f"{p.name}: hardlink count changed - a live acquisition of this "
            f"lock would now fail with 'unsafe lock path'"
        )
    manifest_names = {Path(rel).name for rel in result.files}
    aliased = manifest_names & {p.name for p in expected_lock_paths}
    assert aliased == set(), f"lock artifact(s) leaked into the backup: {aliased}"


# ------------------------------------------------------------------ self-check

def test_backup_self_check_catches_a_tampered_staged_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    store_root = tmp_path / "project"
    dest_root = tmp_path / "recovery"
    s = _store(store_root, n_seed_messages=2)

    real_hash_file = recovery._hash_file
    seen: set[Path] = set()

    def flaky_hash_file(path: Path) -> str:
        # First time each path is hashed = the manifest's recorded value;
        # the SECOND time the SAME path is hashed = the self-check re-read.
        # Corrupt only that second read so the guard has something real to
        # catch, regardless of how many files a tiny store happens to have.
        if path in seen:
            return "0" * 64
        seen.add(path)
        return real_hash_file(path)

    monkeypatch.setattr(recovery, "_hash_file", flaky_hash_file)

    with pytest.raises(ValueError, match="self-check failed"):
        recovery.create_backup(s, dest_root=dest_root)

    # No half-published backup: only .tmp-* staging dirs (if anything) may
    # remain, no directory that looks like a completed, timestamped backup.
    published = [
        p for p in dest_root.rglob("*")
        if p.is_dir() and not p.name.startswith(".tmp-") and p.parent != dest_root
    ]
    assert published == []


# --------------------------------------------------------------- hardlink fallback

def test_backup_falls_back_to_copy_when_hardlinks_unsupported(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    store_root = tmp_path / "project"
    dest_root = tmp_path / "recovery"
    s = _store(store_root, n_seed_messages=3)

    monkeypatch.setattr(recovery, "_probe_hardlink_support", lambda *_a, **_kw: False)

    result = recovery.create_backup(s, dest_root=dest_root)

    assert result.hardlink_used is False
    assert result.file_count > 0
    for rel, expected_hash in result.files.items():
        assert recovery._hash_file(result.destination / rel) == expected_hash
    # Copied files are independent inodes - mutating the live store file
    # must never change the snapshot's already-hashed content.
    live_file = next(iter(s.messages_dir.glob("*.json")))
    original = live_file.read_text(encoding="utf-8")
    live_file.write_text(original + "\n// tampered\n", encoding="utf-8")
    for rel, expected_hash in result.files.items():
        assert recovery._hash_file(result.destination / rel) == expected_hash


# ------------------------------------- a store and a backup folder on different filesystems (#505)

def _link_that_cannot_cross_devices(
    monkeypatch: pytest.MonkeyPatch, store_root: Path, dest_root: Path, *, only: str | None = None,
) -> list[str]:
    """Make os.link behave as it does between two drives: a link from the store into the backup
    folder fails (EXDEV; Windows says WinError 17), while a link inside either side still works.
    With `only`, just the store files whose name contains it fail. Returns the refused sources."""
    from agenttalk.store import STORE_FENCE_ENV
    monkeypatch.delenv(STORE_FENCE_ENV, raising=False)  # the fence forces copies, hiding the link path
    real_link = os.link
    refused: list[str] = []

    def link(src, dst, *args, **kwargs):
        crossing = str(src).startswith(str(store_root)) and str(dst).startswith(str(dest_root))
        if crossing and (only is None or only in Path(src).name):
            refused.append(str(src))
            raise OSError(errno.EXDEV, "Invalid cross-device link", str(src))
        return real_link(src, dst, *args, **kwargs)

    monkeypatch.setattr(recovery.os, "link", link)
    return refused


def test_backup_works_when_the_store_and_the_backup_folder_are_on_different_drives(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    store_root = tmp_path / "project"
    dest_root = tmp_path / "recovery"
    s = _store(store_root, n_seed_messages=3)
    refused = _link_that_cannot_cross_devices(monkeypatch, store_root, dest_root)

    result = recovery.create_backup(s, dest_root=dest_root)

    assert result.hardlink_used is False  # nothing was linked, and the manifest says so
    assert json.loads(result.manifest_path.read_text())["hardlink_used"] is False
    assert result.file_count > 0
    for rel, expected_hash in result.files.items():
        assert recovery._hash_file(result.destination / rel) == expected_hash
    assert refused, "the test must really have refused the links from the store"


def test_backup_copies_a_file_whose_link_fails_after_the_probe_passed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A probe is a guess about one file. If a later link still fails, that file is copied, the
    backup completes, and the manifest does not claim every file was hardlinked."""
    store_root = tmp_path / "project"
    dest_root = tmp_path / "recovery"
    s = _store(store_root, n_seed_messages=3)
    refused = _link_that_cannot_cross_devices(monkeypatch, store_root, dest_root, only=".json")
    monkeypatch.setattr(recovery, "_probe_hardlink_support", lambda *_a, **_kw: True)

    result = recovery.create_backup(s, dest_root=dest_root)

    assert refused, "the test must really have refused some links"
    assert result.hardlink_used is False
    for rel, expected_hash in result.files.items():
        assert recovery._hash_file(result.destination / rel) == expected_hash


def test_backup_still_hardlinks_when_the_store_and_the_backup_folder_share_a_filesystem(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Positive control: the fix must not turn hardlinks off where they work."""
    from agenttalk.store import STORE_FENCE_ENV
    monkeypatch.delenv(STORE_FENCE_ENV, raising=False)
    store_root = tmp_path / "project"
    s = _store(store_root, n_seed_messages=2)
    probe = tmp_path / "probe"
    probe.write_bytes(b"x")
    try:
        os.link(probe, tmp_path / "probe.link")
    except OSError:
        pytest.skip("this filesystem has no hard links")

    result = recovery.create_backup(s, dest_root=tmp_path / "recovery")

    messages = sorted(s.messages_dir.glob("*.json"))
    assert len(messages) == 2 and result.files_linked == 2 and result.files_link_failed == 0
    for live in messages:
        assert os.path.samefile(live, result.destination / "messages" / live.name)
    assert result.hardlink_used is False  # every other file is copied on purpose (#1243)


# ------------------------------------------------ concurrent-send load test (#154)

def test_backup_fence_does_not_cause_send_timeouts_under_concurrent_load(
    tmp_path: Path,
) -> None:
    """The actual regression guard for the #154 disagreement: while a backup
    runs, concurrent `send()` calls must not time out waiting for the SAME
    generation guard (a fence held across a whole validation pass did exactly
    that in production: 12 documented wrapper deaths). Seeds a few hundred
    messages so the clone has real work to do, then hammers concurrent sends
    from multiple threads while a backup runs, and asserts zero TimeoutErrors
    anywhere. The test store fence is on here, so the clone is made of byte
    copies, not hard links."""
    store_root = tmp_path / "project"
    dest_root = tmp_path / "recovery"
    s = _store(store_root, n_seed_messages=300)

    send_errors: list[Exception] = []
    backup_errors: list[Exception] = []
    stop = threading.Event()

    def sender(w: int) -> None:
        i = 0
        while not stop.is_set():
            try:
                s.send(sender="alpha", recipient="beta", body=f"w{w}-m{i}")
            except Exception as e:  # noqa: BLE001 - collected, asserted below
                send_errors.append(e)
                return
            i += 1

    def backer_upper() -> None:
        try:
            recovery.create_backup(s, dest_root=dest_root)
        except Exception as e:  # noqa: BLE001 - collected, asserted below
            backup_errors.append(e)

    senders = [threading.Thread(target=sender, args=(w,)) for w in range(6)]
    for t in senders:
        t.start()
    time.sleep(0.05)  # let senders get into their tight loop first
    backup_thread = threading.Thread(target=backer_upper)
    backup_thread.start()
    backup_thread.join(timeout=30)
    assert not backup_thread.is_alive(), "backup did not finish within 30s"
    stop.set()
    for t in senders:
        t.join(timeout=10)

    assert backup_errors == []
    timeout_errors = [e for e in send_errors if isinstance(e, TimeoutError)]
    assert timeout_errors == [], (
        f"{len(timeout_errors)} send() TimeoutError(s) attributable to the "
        f"backup fence - this is the exact #154 regression shape: {timeout_errors[:3]}"
    )
    assert send_errors == [], send_errors


# ----------------------------------------------- the store fence (#427)


def _fenced_store(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Store, Path, Path]:
    """(a store inside a fence, the fence, a per-user folder outside it) with no
    AGENTTALK_RECOVERY_DIR. The test probes the fence on purpose, so its refusals go to a
    report of its own, not to the run's."""
    fence = tmp_path / "fence"
    s = _store(fence / "project", n_seed_messages=1)
    user = tmp_path / "user"
    monkeypatch.setenv(STORE_FENCE_ENV, str(fence))
    monkeypatch.setenv("AGENTTALK_STORE_FENCE_REPORT", str(tmp_path / "own-report.txt"))
    monkeypatch.delenv("AGENTTALK_RECOVERY_DIR", raising=False)
    monkeypatch.setenv("LOCALAPPDATA", str(user))  # the per-user default on Windows
    monkeypatch.setenv("XDG_CONFIG_HOME", str(user))  # and elsewhere
    return s, fence, user


def _dir_link(link: Path, target: Path) -> None:
    """A folder link that needs no administrator: a junction on Windows, a symlink elsewhere."""
    if os.name == "nt":
        import _winapi

        _winapi.CreateJunction(str(target), str(link))
    else:
        os.symlink(target, link, target_is_directory=True)


@pytest.mark.parametrize("override", [None, "elsewhere"])
def test_backup_under_the_fence_refuses_a_destination_outside_it_and_writes_nothing(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    override: str | None,
) -> None:
    s, _fence, user = _fenced_store(tmp_path, monkeypatch)
    if override:
        monkeypatch.setenv("AGENTTALK_RECOVERY_DIR", str(tmp_path / override))

    with pytest.raises(StoreFenceError):
        recovery.create_backup(s)

    assert not user.exists()
    assert not (tmp_path / "elsewhere").exists()


def test_backup_under_the_fence_refuses_a_folder_inside_it_that_leads_outside(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    s, fence, _user = _fenced_store(tmp_path, monkeypatch)
    outside = tmp_path / "outside"
    outside.mkdir()
    link = fence / "recovery"
    _dir_link(link, outside)
    try:
        with pytest.raises(StoreFenceError):
            recovery.create_backup(s, dest_root=link / "project")
        assert list(outside.iterdir()) == []
    finally:
        if os.name == "nt":
            os.rmdir(link)  # removes the junction itself, never what it points to
        else:
            os.unlink(link)


def test_backup_under_the_fence_into_a_folder_inside_it_still_works(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    s, fence, user = _fenced_store(tmp_path, monkeypatch)
    monkeypatch.setenv("AGENTTALK_RECOVERY_DIR", str(fence / "recovery"))

    result = recovery.create_backup(s)

    assert (fence / "recovery").resolve() in result.destination.resolve().parents
    assert result.file_count > 0
    assert not user.exists()


def test_agenttalk_backup_under_the_fence_prints_the_refusal_and_exits_2(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from agenttalk import cli

    s, _fence, user = _fenced_store(tmp_path, monkeypatch)

    assert cli.main(["--root", str(s.root), "backup"]) == 2
    err = capsys.readouterr().err
    assert err.startswith("agenttalk backup: refusing ") and STORE_FENCE_ENV in err
    assert not user.exists()


# ----------------------------------------- #1200: the folder a backup is built in is no deeper than the finished one


def _deepest(store: Store) -> tuple[int, int]:
    """(longest file path, longest folder path) inside the store that a backup copies, as Windows counts them."""
    files = recovery._list_files(store.dir)
    names = [p.relative_to(store.dir) for p in files if not recovery._is_lock_artifact(p.name)]
    return max(len(str(name)) for name in names), max(len(str(name.parent)) for name in names)


def _final_name_length() -> int:
    return len(recovery._timestamp_dirname(datetime.now(timezone.utc)))


def _deepest_dest_root(tmp_path: Path, store: Store) -> Path:
    """A backup folder as deep as it can be with every finished file of ``store`` within the Windows limits (a file path
    of at most 259 characters, a folder path of at most 247)."""
    deepest_file, deepest_folder = _deepest(store)
    room = min(259 - deepest_file, 247 - deepest_folder) - _final_name_length() - 2  # two path separators
    base = tmp_path / "r"
    if room - len(str(base)) - 1 < 1:
        pytest.skip(f"the test folder {base} is already too deep for this check")
    dest_root = base / ("d" * (room - len(str(base)) - 1))
    assert len(str(dest_root)) == room
    return dest_root


@pytest.mark.skipif(os.name != "nt", reason="the path length limit is the one of Windows")
def test_a_backup_into_a_folder_as_deep_as_the_finished_backup_allows_works(tmp_path: Path) -> None:
    """#1200: the folder a backup is built in had a name 17 characters longer than the finished backup's, so a backup
    into a deep folder failed while copying although the finished backup would have fit. Here the backup folder is as
    deep as it can be with every finished file within the Windows limits (a file path of at most 259 characters, a
    folder path of at most 247); before the fix, copying the first message failed."""
    s = _store(tmp_path / "p", n_seed_messages=2)
    dest_root = _deepest_dest_root(tmp_path, s)

    result = recovery.create_backup(s, dest_root=dest_root)

    assert result.file_count == len(result.files) > 0
    for rel, expected in result.files.items():  # the finished backup can be read back, every file of it
        assert recovery._hash_file(result.destination / rel) == expected, rel


def test_the_folder_a_backup_is_built_in_is_named_as_long_as_the_finished_backup(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """#1200: shorter would let a backup be published whose files are too long to open; longer made deep backups
    fail while copying."""
    s = _store(tmp_path / "p", n_seed_messages=1)
    built_in = []
    clone = recovery._clone_with_retries

    def watched(store_dir, staging, **kwargs):
        built_in.append(staging)
        return clone(store_dir, staging, **kwargs)

    monkeypatch.setattr(recovery, "_clone_with_retries", watched)
    result = recovery.create_backup(s, dest_root=tmp_path / "r")
    (staging,) = built_in
    assert staging.name.startswith(".tmp-")
    assert len(staging.name) == len(result.destination.name) == _final_name_length()
    assert staging.parent == result.destination.parent and not staging.exists()


def test_the_hard_link_probe_name_is_no_longer_than_the_finished_backup_name(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """#1200: a long probe name failed on a deep folder, and the backup then copied every file instead of linking."""
    s = _store(tmp_path / "p", n_seed_messages=1)
    staging = tmp_path / "r" / ".tmp-probe"
    staging.mkdir(parents=True)
    made = []

    def link(src, dst):
        made.append(Path(dst))
        raise OSError(errno.EXDEV, "not here")

    monkeypatch.setattr(recovery.os, "link", link)
    assert recovery._probe_hardlink_support(s.dir, staging) is False
    (probe,) = made
    assert probe.parent == staging and len(probe.name) <= _final_name_length()


def _drawn(*values: int):
    """Stands in for the uuid module: each uuid4() gives the next value, in the first hex digits (the part kept);
    ``left`` holds the values not drawn yet."""
    left = list(values)
    return SimpleNamespace(uuid4=lambda: uuid.UUID(int=left.pop(0) << 100), left=left)


def _staging_name_for(value: int) -> str:
    return (".tmp-" + uuid.UUID(int=value << 100).hex)[: _final_name_length()]


def test_a_staging_name_already_in_use_is_drawn_again(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """#1200: the shorter random part is drawn again when the folder is there already; that folder is left alone."""
    s = _store(tmp_path / "p", n_seed_messages=1)
    dest_root = tmp_path / "r"
    taken = dest_root / _staging_name_for(1)
    taken.mkdir(parents=True)
    (taken / "another backup.txt").write_text("in progress", encoding="utf-8")
    fake = _drawn(1, 1, 2)
    monkeypatch.setattr(recovery, "uuid", fake)

    result = recovery.create_backup(s, dest_root=dest_root)

    assert result.file_count > 0 and fake.left == []  # taken, taken, then free
    assert [p.name for p in taken.iterdir()] == ["another backup.txt"]
    assert sorted(p.name for p in dest_root.iterdir()) == sorted([taken.name, result.destination.name])


def test_a_backup_whose_every_staging_name_is_in_use_refuses_and_changes_nothing(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    s = _store(tmp_path / "p", n_seed_messages=1)
    dest_root = tmp_path / "r"
    taken = dest_root / _staging_name_for(1)
    taken.mkdir(parents=True)
    fake = _drawn(*[1] * 20)
    monkeypatch.setattr(recovery, "uuid", fake)

    with pytest.raises(FileExistsError, match="all taken"):
        recovery.create_backup(s, dest_root=dest_root)

    assert len(fake.left) == 20 - recovery._STAGING_ATTEMPTS  # it gives up after a few names, it does not loop
    assert [p.name for p in dest_root.iterdir()] == [taken.name]
    assert list(taken.iterdir()) == []


_NOW = datetime(2026, 12, 22, 10, 0, 0, 123000, tzinfo=timezone.utc)


def _earlier_backup(dest_root: Path, name: str) -> Path:
    earlier = dest_root / name
    earlier.mkdir(parents=True)
    (earlier / "manifest.json").write_text("an earlier backup", encoding="utf-8")
    return earlier


@pytest.mark.skipif(os.name != "nt", reason="the path length limit is the one of Windows")
def test_a_backup_whose_timestamp_name_is_taken_fits_where_the_first_one_did(tmp_path: Path) -> None:
    """#1200: when the folder name a backup would get is taken (two backups of one store in the same millisecond), the
    other name was 9 characters longer, so a backup that only just fit was published with files too long to open."""
    s = _store(tmp_path / "p", n_seed_messages=2)
    dest_root = _deepest_dest_root(tmp_path, s)
    earlier = _earlier_backup(dest_root, "20261222T100000-123Z")

    result = recovery.create_backup(s, dest_root=dest_root, now=_NOW)

    for rel, expected in result.files.items():  # the finished backup can be read back, every file of it
        assert recovery._hash_file(result.destination / rel) == expected, rel
    assert result.destination.name == "20261222T100000-124Z"
    assert [p.name for p in earlier.iterdir()] == ["manifest.json"]


def test_a_taken_timestamp_name_moves_to_the_next_free_millisecond(tmp_path: Path) -> None:
    """#1200: the other name is a timestamp of the same length, later than the one taken; the manifest keeps the real
    time."""
    s = _store(tmp_path / "p", n_seed_messages=1)
    dest_root = tmp_path / "r"
    taken = [_earlier_backup(dest_root, name) for name in ("20261222T100000-123Z", "20261222T100000-124Z")]

    result = recovery.create_backup(s, dest_root=dest_root, now=_NOW)

    assert result.destination.name == "20261222T100000-125Z"
    assert json.loads(result.manifest_path.read_text(encoding="utf-8"))["created_at"] == "2026-12-22T10:00:00.123000Z"
    for earlier in taken:
        assert (earlier / "manifest.json").read_text(encoding="utf-8") == "an earlier backup"
    assert sorted(p.name for p in dest_root.iterdir()) == [*(p.name for p in taken), result.destination.name]


def test_a_backup_whose_every_timestamp_name_is_taken_refuses_and_leaves_nothing(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    s = _store(tmp_path / "p", n_seed_messages=1)
    dest_root = tmp_path / "r"
    names = ["20261222T100000-123Z", "20261222T100000-124Z", "20261222T100000-125Z"]
    for name in names:
        _earlier_backup(dest_root, name)
    monkeypatch.setattr(recovery, "_FINAL_NAME_ATTEMPTS", 2)

    with pytest.raises(FileExistsError, match="all taken"):
        recovery.create_backup(s, dest_root=dest_root, now=_NOW)

    assert sorted(p.name for p in dest_root.iterdir()) == names  # the staging folder is gone, nothing was published


def test_backup_can_publish_when_its_fallback_name_is_taken_during_the_rename(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """#1200, the maintainers' read: three backups in the same millisecond. The third found its name taken and chose
    the next one, but another backup took that name between the look and the rename, and the rename failed ("access
    denied" on Windows). It takes the next free name instead; no earlier backup is lost."""
    s = _store(tmp_path / "p", n_seed_messages=1)
    root = tmp_path / "snapshots"
    first = recovery.create_backup(s, dest_root=root, now=_NOW)
    replace = os.replace
    overlapping = []

    def finish_another_backup_first(src, dst):
        if Path(src).parent == root and Path(src).name.startswith(".tmp-") and not overlapping:
            with monkeypatch.context() as other:
                other.setattr(os, "replace", replace)
                overlapping.append(recovery.create_backup(s, dest_root=root, now=_NOW + timedelta(milliseconds=1)))
        return replace(src, dst)

    monkeypatch.setattr(os, "replace", finish_another_backup_first)
    last = recovery.create_backup(s, dest_root=root, now=_NOW)
    backups = [first, *overlapping, last]
    assert len({item.destination for item in backups}) == 3
    for item in backups:
        assert item.manifest_path.is_file()
        assert all(recovery._hash_file(item.destination / path) == digest for path, digest in item.files.items())
