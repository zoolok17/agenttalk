"""Out-of-tree store backup (#156 increment 1).

The bus store (``.agenttalk/``) lives entirely inside the project tree, so
``rm -rf .agenttalk`` / ``Remove-Item -Recurse`` / a routine ``git clean
-fdx`` (which deletes ignored directories) destroys every message, the
roster, and the archived cold storage in one shot - see issue #156. This
module writes a verified, out-of-tree snapshot a project can be rebuilt
from.

Design (per the #156 design-review comment's own quiescence requirement,
and the reviewer-3 GO-WITH-CHANGES read of the first draft):

- **Identity**: ``signing.project_id_for_root`` - a pure path hash, already
  audited (see that function's own docstring for why it is anchored to the
  resolved root path rather than anything stored inside the attacker/
  incident-writable ``.agenttalk/``). Delete-and-recreate at the same path
  recomputes the identical id, which is exactly the property restore needs.
- **Location**: mirrors ``signing.default_keys_dir()`` - a per-user
  directory genuinely outside any git working tree (``%LOCALAPPDATA%\\
  agenttalk\\recovery`` / ``$XDG_CONFIG_HOME/agenttalk/recovery``), so it
  survives both ``git clean -fdx`` and an ``rm -rf`` of the project root.
- **What runs under the lock, and what does not**: issue #154 (still open)
  documents wrapper deaths from a generation-guard critical section that
  scales with store size (`_reserve_message_publication_sequence` calling
  `valid_messages()` while a lock is held). A full copy of the store plus a
  hash pass is strictly more work than that - holding the SAME class of lock
  across them would reproduce #154 at snapshot scale. Instead, the lock
  (`Store._message_publication_lock`) is held while the store is cloned and
  while the publication order is read and checked, and NOT for the hashing
  or the manifest write. The messages are HARDLINKED (`os.link` per
  file - directory-entry creation, not byte copying, so that part depends on
  the file COUNT, not the aggregate size). Every other file is copied byte by
  byte (#1243, the rule is ``store.is_copy_only_backup_path``), as is any
  message whose link fails and every file on a disk without hardlinks; that
  copying takes longer the more data there is, and it is spent inside the lock
  too. A link is the same file under a second name: only a file that is never
  changed in place may be linked, and a message is the one kind agenttalk
  guarantees that for (written once, under this lock, by renaming a finished
  file into place). The lock-free
  publication-order sequence is read once, inside the fence, immediately
  after the clone - not a substitute for the fence (the fence is what
  makes the clone of the messages and their order a real point-in-time view) -
  but a cheap,
  independently-verifiable number stamped into the manifest. Hashing and
  the manifest write happen AFTER the fence is released. A copied file can no
  longer change in the backup; a linked message could, only if someone edited
  it by hand in place after the backup (the restore check then reports it).
  A file that another program is writing while the copy reads it (agenttalk
  takes no lock on most of them) can be copied half-written.
- **Fallback**: a filesystem/mount that does not support hardlinks (cross-
  device, some network/container filesystems) falls back to a byte copy
  for the whole clone (the probe links one real message file into the backup
  folder, and a store with no message yet is copied; a file whose link still
  fails later is copied on its own, and the manifest's ``hardlink_used`` is
  true only if every file was linked, which a store practically never is now
  that only messages are linked) -
  still correct, just slower (and the fence
  duration becomes proportional to the amount of data again in that mode,
  which is the documented, unavoidable tradeoff of no hardlink support; the
  always-copied files and any file whose link fails add their copying time
  to the fence in the same way, even when the rest of the store is linked).

**Why not link more** (#1243): an earlier audit relied on every writer
replacing a file instead of changing it. That did not hold: logs such as
``knowledge/lesson-exposures.jsonl`` are appended to in place, and a person or
a tool can edit ``config.json`` or ``supervisor.json`` in place. A linked copy
of such a file changed with the live file, and its check code in the manifest
no longer matched. So the backup copies everything except the messages.
"""

from __future__ import annotations

import errno
import hashlib
import json
import os
import shutil
import stat
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path

from . import _atomic
from . import store as _store_mod
from . import __version__

RECOVERY_MANIFEST_SCHEMA_VERSION = 1
MANIFEST_FILENAME = "manifest.json"

# store.py's O_EXCL/generation-guard locks validate their own guard file's
# hardlink count == 1 on every acquisition (_validate_lock_file_stat) -
# deliberately, to detect exactly this kind of aliasing. Hardlinking one of
# these would not just corrupt the SNAPSHOT's own view of the lock; it would
# make every FUTURE acquisition on the LIVE store fail with "unsafe lock
# path" for as long as the backup (which is never deleted automatically)
# keeps the alias alive. Worse on Windows: a guard this module itself holds
# for the fence duration (message-publication) is byte-locked, so even a
# plain copy of it fails with a sharing-violation PermissionError while held
# - confirmed empirically, not just reasoned about. Lock/guard files are
# pure runtime coordination state, never durable data a restore needs (a
# fresh one is created on next use), so they are SKIPPED from the snapshot
# entirely rather than hardlinked or copied.
#
# The name predicate itself is NOT hand-maintained here (reviewer-3's PR
# #177 finding: a hand list here missed several `_exclusive_lock`-class
# marker files - operation-publication.lock, per-agent waiting/awaiting/
# lead-loop-lease locks - none individually tested, one of them reproduced
# the live wedge in an executed proof). ``store.is_lock_or_guard_artifact``
# is the single source of truth store.py's own lock code is defined next
# to, covering every current lock by naming convention (suffix-based, so a
# FUTURE lock is covered by construction) rather than needing a matching
# edit here every time a new lock is added.
_is_lock_artifact = _store_mod.is_lock_or_guard_artifact


def default_recovery_dir() -> Path:
    """Return the per-user recovery directory for this OS.

    Precedence: ``AGENTTALK_RECOVERY_DIR`` env var (mirrors
    ``signing.resolve_key_path``'s ``AGENTTALK_HMAC_KEY_FILE`` override
    precedence - explicit env always wins, both for tests that must never
    touch the real per-user location and for an operator who wants
    recovery storage on a different volume) > the default per-OS location.
    Otherwise mirrors ``signing.default_keys_dir()`` exactly (same base-dir
    resolution, different leaf) so recovery snapshots live beside the HMAC
    keys - both are per-user, both are genuinely outside any project tree.
    POSIX default: respects ``$XDG_CONFIG_HOME`` (defaults to
    ``~/.config``). Windows default: ``%LOCALAPPDATA%\\agenttalk\\recovery``.
    """
    env = os.environ.get("AGENTTALK_RECOVERY_DIR")
    if env:
        return Path(env).expanduser()
    if os.name == "nt":
        base = Path(os.environ.get("LOCALAPPDATA") or (Path.home() / "AppData" / "Local"))
        return base / "agenttalk" / "recovery"
    xdg = os.environ.get("XDG_CONFIG_HOME")
    base = Path(xdg) if xdg else Path.home() / ".config"
    return base / "agenttalk" / "recovery"


def recovery_project_dir(project_id: str) -> Path:
    """Per-project recovery root; one subdirectory per backup lives under
    here, named by UTC timestamp, each with its own self-contained
    manifest (increment-2-ready: ``restore`` picks a specific one, or the
    latest, without this module changing shape)."""
    return default_recovery_dir() / project_id


def _timestamp_dirname(now: datetime) -> str:
    return now.strftime("%Y%m%dT%H%M%S-%f")[:-3] + "Z"


@dataclass
class BackupResult:
    project_id: str
    destination: Path
    manifest_path: Path
    manifest_hash: str
    file_count: int
    total_bytes: int
    hardlink_used: bool  # every included file was hard-linked; only messages are linked, so practically always False
    sequence_at_snapshot: int | None
    fence_seconds: float
    files: dict[str, str] = field(default_factory=dict)
    files_linked: int = 0
    files_copied: int = 0  # eligible for a link but copied without trying: the probe found no hard-link support
    files_link_failed: int = 0  # a link was tried and failed (a store can span mounts); copied instead
    files_copied_on_purpose: int = 0  # every file that is not a message: see store.is_copy_only_backup_path
    items_left_out: int = 0


def mode_summary(result: BackupResult) -> str:
    """The words for `mode:` in the command's output, true for every mix of linked and copied files."""
    on_purpose = (
        f"{result.files_copied_on_purpose} other files copied, not linked"
        if result.files_copied_on_purpose
        else ""
    )
    failed = f"{result.files_link_failed} copied because a link failed" if result.files_link_failed else ""
    if result.hardlink_used:
        return "hardlink"
    if result.files_linked:
        return f"hardlink ({', '.join(x for x in (on_purpose, failed) if x)})"
    if result.files_link_failed:  # links were tried, none worked: that is not "no hardlink support"
        return f"copy (every link failed: {', '.join(x for x in (failed, on_purpose) if x)})"
    if result.files_copied:
        return "copy (no hardlink support)" + (f"; {on_purpose}" if on_purpose else "")
    return "copy (no file was eligible for linking" + (f"; {on_purpose}" if on_purpose else "") + ")"


class BackupStoreChanged(ValueError):
    """Paths the backup had listed kept disappearing while it copied, until the retry budget was used up. A ValueError,
    which `agenttalk backup` and `main()` already turn into a message and exit code 2."""


class BackupLinkRefused(ValueError):
    """A link cannot be included safely in the backup."""


_FOLDER_LINK = "Replace the link with a normal folder before retrying, or save that folder separately."
_BROKEN_LINK = (
    "Put back the file or folder it pointed to, replace the link with a normal copy of it, or remove the link if "
    "nothing is left to copy."
)
# Only Windows has this name; elsewhere no folder is a junction, and the stand-in matches no real tag.
_JUNCTION_TAG = getattr(stat, "IO_REPARSE_TAG_MOUNT_POINT", -1)


def _unfollowable_link(rel: Path, exc: OSError) -> str:
    """Name the link with advice for why it cannot be followed: gone or looping (WinError 1921), or not readable."""
    if isinstance(exc, FileNotFoundError):
        return f"Cannot back up link {rel}: it points nowhere. {_BROKEN_LINK}"
    if exc.errno == errno.ELOOP or getattr(exc, "winerror", None) == 1921:
        return f"Cannot back up link {rel}: it loops back on itself. {_BROKEN_LINK}"
    return (
        f"Cannot back up link {rel}: it cannot be read ({exc.strerror or exc}). "
        "Check that you may read the link and what it points to, then run the backup again."
    )


def _is_codex_secret(rel: Path) -> bool:
    """What is secret in an agent's own Codex folder, ``codex-home/<agent>/``, and is never put in a backup (#1347):
    the sign-in ``auth.json``, the tool-server sign-ins ``.credentials.json`` and all of ``.sandbox-secrets``. Any
    spelling of a name counts, because a disk that ignores case gives Codex that file."""
    parts = [part.casefold() for part in rel.parts]
    if len(parts) < 3 or parts[0] != "codex-home":
        return False
    return parts[2] == ".sandbox-secrets" or (len(parts) == 3 and parts[2] in ("auth.json", ".credentials.json"))


def _identity(path: str | Path) -> tuple[tuple[int, int] | None, int | None, int | None, int | None] | None:
    """The file number, name count, size and date; unknown details stay unknown."""
    try:
        found = os.stat(path)
    except FileNotFoundError:
        if os.path.lexists(path):
            return None
        raise _Vanished(str(path)) from None
    except OSError:
        return (None, None, None, None)
    if stat.S_ISREG(found.st_mode):
        return ((found.st_dev, found.st_ino) if found.st_ino else None,
                found.st_nlink if found.st_nlink and found.st_nlink > 0 else None, found.st_size, found.st_mtime_ns)


def _unchecked(file: str | Path) -> BackupLinkRefused:
    """The refusal for a file that could not be compared with a sign-in. It must never ask anyone to delete a file."""
    return BackupLinkRefused(
        f"Backup stopped; nothing was written. agenttalk could not check whether {file} is another name of a sign-in "
        "file. Close the programs that use it and run the backup again. Do not delete it.")


def _unlisted(place: object) -> None:
    """Stop the backup: ``place`` (a path, or the error of a listing) keeps a secret folder from being listed whole."""
    raise _Vanished(str(place)) if isinstance(place, FileNotFoundError) else BackupLinkRefused(
        f"Backup stopped; nothing was written. agenttalk cannot list {getattr(place, 'filename', place)}. Put a folder "
        "there instead of a link, or allow reading it; then run the backup again. Do not delete any secret.")


def _secret_names(root: Path):
    """A left-out entry and each file in it. ``root`` itself may be a link; no folder link inside it is followed."""
    if os.path.islink(root) or not os.path.isdir(root):
        yield root
    for folder, folders, files in os.walk(root, onerror=_unlisted) if os.path.isdir(root) else ():
        for path in (Path(folder, name) for name in (*folders, *files)):
            junction = getattr(os.lstat(path), "st_reparse_tag", 0) == _JUNCTION_TAG
            if junction or (path.name in folders and path.is_symlink()):
                _unlisted(path)
            elif path.name in files:
                yield path


def _same_file(src: Path, name: Path, key: tuple) -> bool:
    before, other, after = _identity(name), _identity(src), _identity(name)
    if not before or not other:
        raise _Vanished(str(name))
    if not before[0] or not other[0]:
        raise _unchecked(name)
    if before != after or before[0] != key:
        raise _Vanished(str(name))
    return (before[0] == other[0] and before[2:] == other[2:]
            and (not before[1] or not other[1] or before[1] == other[1]))


class _Vanished(Exception):
    """A folder or file listed for this pass was gone when it was reached: the pass is thrown away."""


# One budget, started inside the lock before the first listing and never reset: at most this many passes, and no new
# pass starts once the time has gone by (throwing an attempt away counts). It limits when a new pass may START; it
# does not bound how long the lock is held, and a file operation already running can outlast it. Senders waiting for
# the same lock give up after 10 seconds.
_MAX_PASSES = 3
_PASS_BUDGET_SECONDS = 3.0
_monotonic = time.monotonic


def _iter_files(root: Path, links: set[Path] | None = None):
    """Every file under ``root``. Unlike ``Path.rglob`` with ``is_file`` (which read a folder or file it cannot open as
    "nothing there" and return a shorter list), a failure raises: FileNotFoundError or NotADirectoryError when it
    vanished, any other OSError when it cannot be read. ``links`` receives each link and junction met."""
    links = set() if links is None else links
    pending = [root]
    while pending:
        with os.scandir(pending.pop()) as entries:
            for entry in entries:
                if entry.is_symlink():
                    if _is_lock_artifact(entry.name):
                        continue
                    path = Path(entry.path)
                    links.add(path)
                    try:
                        # A secret is listed even when its link leads nowhere: it is left out, not refused.
                        if _is_codex_secret(path.relative_to(root)) or entry.is_file():
                            yield path
                            continue
                        is_dir = entry.is_dir()
                        if path.parent == root and is_dir and any(
                            entry.name == name or (
                                entry.name.casefold() == name and os.path.lexists(root / name)  # case-sensitive disk
                                and os.path.samestat(os.lstat(path), os.lstat(root / name))
                            ) for name in ("messages", "archived")
                        ):
                            pending.append(path)
                            continue
                    except OSError as exc:
                        raise BackupLinkRefused(_unfollowable_link(path.relative_to(root), exc)) from exc
                    raise BackupLinkRefused(
                        f"Cannot back up link {path.relative_to(root)}: "
                        + ("it points to a folder. " + _FOLDER_LINK if is_dir else "it points nowhere. " + _BROKEN_LINK)
                    )
                elif entry.is_dir(follow_symlinks=False):
                    path = Path(entry.path)
                    # #1286: a Windows junction is followed; one whose target is gone (a disk not plugged in) or
                    # that loops is named, instead of looking like a store that kept changing.
                    if getattr(os.lstat(path), "st_reparse_tag", 0) == _JUNCTION_TAG:
                        rel = path.relative_to(root)
                        if len(rel.parts) > 3 and _is_codex_secret(rel):
                            _unlisted(path)  # before any walk into it: two that point back would never end
                        links.add(path)
                        try:
                            os.stat(path)
                        except OSError as exc:
                            if _is_codex_secret(path.relative_to(root)):
                                yield path  # it is left out, so it does not matter that its target is gone
                                continue
                            raise BackupLinkRefused(_unfollowable_link(path.relative_to(root), exc)) from exc
                    pending.append(path)
                elif entry.is_file():
                    yield Path(entry.path)


def _list_files(root: Path, links: set[Path] | None = None) -> list[Path]:
    return sorted(_iter_files(root, links))


def _probe_hardlink_support(store_dir: Path, staging: Path) -> bool:
    """Best-effort, cheap: hardlink one REAL store file into the staging dir
    and remove that link again. A hardlink cannot cross a filesystem, drive or
    mount boundary, so the probe has to run between the same two places the
    clone will use (#505: a probe that linked two files inside the backup
    folder only proved the destination could link, then the clone failed when
    the store was on another drive). It picks a file by the same rule as the clone, so only a message file (see
    store.is_copy_only_backup_path); a store with no message yet is copied."""
    messages_folder = _store_mod.backup_messages_folder_name(store_dir)
    try:
        src = next(
            (
                p
                for p in _iter_files(store_dir)
                if not _is_lock_artifact(p.name)
                and not _store_mod.is_copy_only_backup_path(
                    p.relative_to(store_dir).as_posix(), messages_folder=messages_folder
                )
            ),
            None,
        )
    except OSError:
        return False  # a guess that cannot be made means copying, which is always correct
    if src is None:
        return False
    probe = staging / ".link-probe"  # the staging folder is new and its own, so a fixed short name is free (#1200)
    try:
        os.link(src, probe)
        return True
    except OSError:
        return False
    finally:
        probe.unlink(missing_ok=True)


@dataclass
class _Clone:
    included: list[str] = field(default_factory=list)  # relative paths of every file made, posix style
    linked: int = 0
    copied: int = 0
    link_failed: int = 0
    on_purpose: int = 0
    left_out: int = 0


def _clone_tree(store_dir: Path, staging: Path, *, use_hardlinks: bool) -> _Clone:
    """One pass: clone the store into `staging`.

    A file whose link fails (the probe tried one file, a store can span mounts) is copied instead, so the clone
    completes and the manifest does not claim hard links it did not use. Lock files and their helper names are left
    out; every file that is not a message (see store.is_copy_only_backup_path) is copied, never linked. A folder or
    file that vanishes raises _Vanished; any other error, a listing error included, propagates and refuses the backup.
    """
    clone = _Clone()
    messages_folder = _store_mod.backup_messages_folder_name(store_dir)
    links: set[Path] = set()
    try:
        files = _list_files(store_dir, links)
    except (FileNotFoundError, NotADirectoryError) as exc:
        raise _Vanished(str(exc)) from exc
    for folder in ("messages", "archived"):
        source = store_dir / folder
        if os.path.islink(source) and source.is_dir():
            (staging / folder).mkdir(exist_ok=True)
    # A left-out file is also left out under another name. Asking who a file is costs a call, so all are asked only
    # when a left-out one has a second name or is a link into the store; else only those behind a link.
    # ``left``: the real path of each left-out name, so a link leading to one is left out without any file number.
    secrets, left, anywhere, inside = {}, set(), False, os.path.join(os.path.realpath(store_dir), "")
    rels = [p.relative_to(store_dir) for p in files]
    private = {rel.parts[:3] for rel in rels if _is_codex_secret(rel)}
    private.update(rel.parts for rel in rels if len(rel.parts) in (3, 5) and rel.parts[-2].casefold() == "wrap-crashes"
                   and rel.parts[-3].casefold().partition(".")[0] == "state")
    for parts in sorted(private):
        for name in _secret_names(store_dir.joinpath(*parts)):  # the whole secret folder, also when it is a link
            left.add(os.path.realpath(name))
            if known := _identity(name):
                behind = not links.isdisjoint((name, *name.parents))
                if not known[0] and (known[1] != 1 or (behind and os.path.realpath(name).startswith(inside))):
                    raise _unchecked(name)
                if known[0]:
                    secrets.setdefault(known[0], []).append(name)
                anywhere |= known[1] != 1 or (behind and os.path.realpath(name).startswith(inside))
    for src in files:
        if _is_lock_artifact(src.name) or src.parent == store_dir and _store_mod.is_link_probe(src):
            continue
        rel = src.relative_to(store_dir)
        behind = not links.isdisjoint((src, *src.parents))
        out = _is_codex_secret(rel) or (os.path.realpath(src) if behind else os.path.join(inside, rel)) in left
        ask = secrets and not out and (anywhere or behind)
        if ask and not (known := _identity(src)):
            raise _Vanished(rel.as_posix())  # a link whose target just went away
        if ask and not known[0]:
            raise _unchecked(rel)
        if out or (ask and known[0] in secrets and any(
            _same_file(src, name, known[0]) for name in secrets[known[0]]
        )):
            clone.left_out += 1
            continue
        posix = rel.as_posix()
        dst = staging / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        copy_only = _store_mod.is_copy_only_backup_path(posix, messages_folder=messages_folder)
        link_failed = False
        if use_hardlinks and not copy_only:
            try:
                os.link(src, dst)
                clone.linked += 1
                clone.included.append(posix)
                continue
            except OSError:
                link_failed = True
        try:
            shutil.copy2(src, dst)
        except FileNotFoundError as exc:
            if os.path.lexists(src):
                raise  # the source is there: the copy failed for another reason (a too-long path on Windows)
            raise _Vanished(posix) from exc
        clone.included.append(posix)
        if copy_only:
            clone.on_purpose += 1
        elif link_failed:
            clone.link_failed += 1
        else:
            clone.copied += 1
    return clone


def _clone_with_retries(store_dir: Path, staging: Path, *, use_hardlinks: bool) -> _Clone:
    """Run passes until one completes with nothing vanished, within the budget above. A pass that finds something gone
    is thrown away completely (if that fails, the error refuses the backup) and the store is listed again: skipping
    the file would publish a snapshot that holds neither the old name nor the one it was moved to. The walk only
    restarts on an error it sees: a file moved from a folder not yet listed into one already listed is in neither
    listing and can still be missed (docs/BACKUP.md says so; only messages are protected by the lock)."""
    started = _monotonic()
    passes = 0
    while passes < _MAX_PASSES and (passes == 0 or _monotonic() - started <= _PASS_BUDGET_SECONDS):
        passes += 1
        try:
            return _clone_tree(store_dir, staging, use_hardlinks=use_hardlinks)
        except _Vanished:
            shutil.rmtree(staging)
            staging.mkdir()
    raise BackupStoreChanged(
        f"the store kept changing while the backup copied it ({passes} passes, {_monotonic() - started:.1f} s); "
        "nothing was published. Run agenttalk backup again."
    )


def _backup_session_id(store) -> tuple[str, str | bytes]:
    try:
        raw = store.config_path.read_bytes()
    except OSError as exc:
        raise BackupStoreChanged(
            f"could not read {store.config_path}; nothing was published. Run agenttalk backup again."
        ) from exc
    try:
        session = json.loads(raw.decode("utf-8")).get("session_id")
        if isinstance(session, str) and session:
            return "session", session
    except (ValueError, AttributeError, RecursionError):
        pass
    return "bytes", raw


def _hash_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


_STAGING_ATTEMPTS = 5


def _make_staging_dir(project_dir: Path, length: int) -> Path:
    """Make the folder a backup is built in: ``.tmp-`` and random hex, exactly ``length`` characters, the length of the
    finished backup's name (#1200). Longer, a backup into a deep folder failed while copying although the finished one
    would fit (Windows refuses a path over 260 characters); shorter could publish files too long to open. Fifteen hex
    characters hold 56 random bits; a name already there is drawn again, never reused."""
    for _ in range(_STAGING_ATTEMPTS):
        staging = project_dir / (".tmp-" + uuid.uuid4().hex)[:length]
        try:
            staging.mkdir(exist_ok=False)
        except FileExistsError:
            continue
        return staging
    raise FileExistsError(f"{_STAGING_ATTEMPTS} random staging folder names were all taken in {project_dir}")


_FINAL_NAME_ATTEMPTS = 1000  # one second of later milliseconds


def _publish_backup(staging: Path, project_dir: Path, now: datetime) -> Path:
    """Rename the checked backup to its timestamp name or, when that is taken (two backups of one store in the same
    millisecond), to the next free millisecond. A name another backup takes between the look and the rename is skipped
    the same way. It never overwrites a prior backup, and the name stays exactly as long as the one the staging folder
    was measured against, so a backup that fit while copying fits when published (#1200). The manifest keeps the real
    time."""
    for step in range(_FINAL_NAME_ATTEMPTS + 1):
        candidate = project_dir / _timestamp_dirname(now + timedelta(milliseconds=step))
        if candidate.exists():
            continue
        try:
            os.replace(staging, candidate)
        except OSError:
            if not candidate.exists():
                raise  # not a name another backup took first
            continue
        return candidate
    raise FileExistsError(f"{_FINAL_NAME_ATTEMPTS} later backup folder names were all taken in {project_dir}")


def create_backup(store, *, dest_root: Path | None = None,
                  now: datetime | None = None) -> BackupResult:
    """Write a verified out-of-tree snapshot of ``store`` and return its
    manifest info. Raises on any failure - a caller printing a success
    message only sees one once this has actually returned.

    Staged under a ``.tmp-<random>`` sibling first and only renamed into its
    final timestamped name once the manifest is fully written and
    self-verified, so a killed backup never leaves a directory that looks
    like a complete one (the same discipline #156's design comment asks
    of ``restore``, applied here to the write side too).

    Under the store fence (``AGENTTALK_STORE_FENCE``) the destination must lie
    inside the fence, like the store; otherwise ``StoreFenceError`` is raised
    before any folder is made or file written.
    """
    if not store.initialized():
        raise FileNotFoundError(f"agenttalk not initialized at {store.root}; nothing to back up.")
    now = now or datetime.now(timezone.utc)
    project_id = store.project_id()
    project_dir = dest_root or recovery_project_dir(project_id)
    # A test or probe under the fence must not write its backup into the real per-user folder (#427).
    _store_mod.check_folder_fence(project_dir)
    project_dir.mkdir(parents=True, exist_ok=True)
    final_name = _timestamp_dirname(now)
    staging = _make_staging_dir(project_dir, len(final_name))
    try:
        # A hard link gives each store file a second name in the snapshot, which the store
        # fence (tests and probes) refuses; under the fence the snapshot is a copy instead.
        use_hardlinks = (
            not os.environ.get(_store_mod.STORE_FENCE_ENV)
            and _probe_hardlink_support(store.dir, staging)
        )
        sequence_at_snapshot: int | None = None
        fence_start = time.monotonic()
        with store._message_publication_lock():
            session_before = _backup_session_id(store)
            clone = _clone_with_retries(store.dir, staging, use_hardlinks=use_hardlinks)
            if _backup_session_id(store) != session_before:
                raise BackupStoreChanged(
                    "the store session changed during backup; nothing was published. Run agenttalk backup again."
                )
            order = store._read_message_publication_order()
            sequence_at_snapshot = order["append_sequence"] if order else None
        fence_seconds = time.monotonic() - fence_start
        hardlink_used = clone.linked > 0 and clone.copied + clone.link_failed + clone.on_purpose == 0

        files: dict[str, str] = {}
        total_bytes = 0
        for p in _list_files(staging):
            rel = p.relative_to(staging).as_posix()
            files[rel] = _hash_file(p)
            total_bytes += p.stat().st_size
        if sorted(files) != sorted(clone.included):  # what the store listing gave, not only what the folder now holds
            raise ValueError("backup self-check failed: the snapshot does not hold exactly the files that were copied")

        manifest_body = {
            "schema_version": RECOVERY_MANIFEST_SCHEMA_VERSION,
            "project_id": project_id,
            "project_root": str(store.root),
            "created_at": now.isoformat().replace("+00:00", "Z"),
            "agenttalk_version": __version__,
            "hardlink_used": hardlink_used,
            "sequence_at_snapshot": sequence_at_snapshot,
            "file_count": len(files),
            "total_bytes": total_bytes,
            "files": files,
        }
        manifest_hash = hashlib.sha256(
            json.dumps(files, sort_keys=True, separators=(",", ":")).encode("utf-8")
        ).hexdigest()
        manifest_body["manifest_hash"] = manifest_hash
        manifest_path = staging / MANIFEST_FILENAME
        _atomic.write_text(
            manifest_path,
            json.dumps(manifest_body, sort_keys=True, indent=2, ensure_ascii=False) + "\n",
        )

        # Self-verify before publishing: re-hash and compare, so a
        # transcription bug can never produce a manifest that lies about
        # its own clone.
        for rel, expected in files.items():
            actual = _hash_file(staging / rel)
            if actual != expected:
                raise ValueError(
                    f"backup self-check failed: {rel} hash changed between "
                    f"snapshot and manifest write ({expected} -> {actual})"
                )

        final_dir = _publish_backup(staging, project_dir, now)  # never silently overwrite a prior backup
    except BaseException:
        shutil.rmtree(staging, ignore_errors=True)
        raise

    return BackupResult(
        project_id=project_id,
        destination=final_dir,
        manifest_path=final_dir / MANIFEST_FILENAME,
        manifest_hash=manifest_hash,
        file_count=len(files),
        total_bytes=total_bytes,
        hardlink_used=hardlink_used,
        sequence_at_snapshot=sequence_at_snapshot,
        fence_seconds=fence_seconds,
        files=files,
        files_linked=clone.linked,
        files_copied=clone.copied,
        files_link_failed=clone.link_failed,
        files_copied_on_purpose=clone.on_purpose,
        items_left_out=clone.left_out,
    )
