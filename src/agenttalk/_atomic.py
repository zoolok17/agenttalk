"""Shared atomic-write helper.

Both the message store and the codex-config editor need to update
files in a way that survives a crash or concurrent reader without
ever leaving a half-written file on disk. The implementation is
"write to a sibling temp file, then ``os.replace``", which is atomic
on both NTFS and POSIX.
"""

from __future__ import annotations

import os
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path


# Process-local "the rename path is blocked" latch (0.28.1 / Codex sandbox).
# A SUPERVISED codex agent runs in a workspace-write sandbox that holds a
# write-tracking handle on every file the process creates, for the PROCESS
# LIFETIME - so the temp + os.replace below can NEVER complete the rename
# ([WinError 5]). Once we observe that ONCE, every later write in this process
# skips the futile temp+retry and goes straight to a direct final-path write.
# Atomic-first on normal hosts; fast-direct once the sandbox is detected.
_sandbox_direct_write = False


def _is_windows() -> bool:
    """Platform check used by the write paths below. A FUNCTION (not a direct
    ``os.name`` read) so tests can simulate Windows/POSIX by patching THIS -
    patching ``os.name`` globally corrupts pathlib's flavour on the host and
    breaks unrelated Path ops (CI POSIX failure, 2026-06-19)."""
    return os.name == "nt"


def write_text(path: Path, text: str, *, encoding: str = "utf-8",
               newline: str = "\n", require_replace: bool = False, recovery: bool = False) -> None:
    """Durably write ``text`` to ``path`` - atomic where the platform allows it.

    Normal path (POSIX + ordinary Windows): write a sibling temp file, fsync it,
    then ``os.replace`` it into place, so a concurrent reader always sees either
    the old file or the complete new one (never a partial) and the result
    survives a crash. On POSIX the parent dir is fsynced; on Windows the rename
    is retried briefly to ride out a transient reader sharing-violation.

    Codex-sandbox fallback (Windows ONLY, after the bounded retry still fails
    with PermissionError/[WinError 5]): the workspace-write sandbox makes the
    rename impossible, so fall back to a DIRECT final-path write of the same
    content (open + write + flush + fsync) and latch ``_sandbox_direct_write`` so
    subsequent writes skip the doomed temp+retry. This is the ONLY in-workspace
    write primitive that works under that sandbox; crash-atomicity is weaker on
    this path (a reader can catch a half-write), which is acceptable because the
    bus's readers tolerate a torn read (cursor() validates the id; the .heartbeat
    /.waiting readers degrade to "no signal"; a torn message json fails its load
    and is skipped). NOT taken on POSIX / normal Windows - a real rename failure
    there still raises. Set require_replace to refuse an in-place write even in the sandbox.
    """
    global _sandbox_direct_write
    path.parent.mkdir(parents=True, exist_ok=True)
    if _sandbox_direct_write and not require_replace:
        _direct_write(path, text, encoding=encoding, newline=newline, recovery=recovery)
        return
    fd, tmp = tempfile.mkstemp(prefix=path.name + ".", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding=encoding, newline=newline) as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())  # data durable before the rename exposes it
        try:
            _replace_with_retry(tmp, path)
        except PermissionError:
            if require_replace or not _is_windows():
                raise   # a genuine POSIX rename failure must still surface
            # The bounded retry is exhausted (a transient reader violation would
            # have cleared inside _replace_with_retry, keeping the atomic path) -
            # the Windows sandbox blocks the rename for good. Direct-write the
            # final path; LATCH the flag ONLY after that SUCCEEDS (Codex
            # guardrail: never flip on a mere WinError5). A failing direct-write
            # raises loudly + leaves the flag false.
            _direct_write(path, text, encoding=encoding, newline=newline, recovery=recovery)
            _sandbox_direct_write = True
            try:
                os.unlink(tmp)
            except OSError:
                pass            # in-sandbox unlink may be blocked too; harmless
            return
        _fsync_dir(path.parent)   # make the rename itself durable (POSIX)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


@contextmanager
def _recovery_file(path: Path, mode: str):
    # Check the open file before cutting it short. A link could point back to the original.
    copy = path.with_name(path.name + ".recover")

    def opener(name, flags):
        return os.open(name, flags | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0), 0o600)

    if copy.is_symlink():
        raise OSError(f"Cannot use a link for {copy.name}")
    with open(copy, mode, encoding="utf-8", newline="\n", opener=opener) as f:
        opened = os.fstat(f.fileno())
        if not copy.is_file() or opened.st_nlink != 1 or not os.path.samestat(copy.lstat(), opened):
            raise OSError(f"Cannot use {copy.name} as a private copy")
        yield f


def read_recoverable(path: Path, parse) -> dict:
    try:
        return parse(path.read_text(encoding="utf-8"))
    except (ValueError, RecursionError) as exc:
        # A previous copy can be out of date. Leave the decision to the person reading the error.
        try:
            with _recovery_file(path, "r") as f:
                parse(f.read())
        except (ValueError, OSError, RecursionError):
            raise exc from None
        raise ValueError(f"{exc}. If {path.name}.recover has the right changes, copy it over {path.name}.") from exc


def _direct_write(path: Path, text: str, *, encoding: str, newline: str, recovery: bool) -> None:
    if recovery:
        with _recovery_file(path, "a") as copy:
            copy.truncate(0)
            copy.write(text)
            copy.flush()
            os.fsync(copy.fileno())
    with open(path, "w", encoding=encoding, newline=newline) as f:
        f.write(text)
        f.flush()
        os.fsync(f.fileno())


def _replace_with_retry(src: str, dst: Path) -> None:
    """``os.replace``, retried briefly on Windows then RAISING on a persistent
    PermissionError (the caller decides whether to fall back).

    On Windows a concurrent reader holding ``dst`` open without
    FILE_SHARE_DELETE makes ``os.replace`` raise PermissionError
    (ERROR_ACCESS_DENIED / SHARING_VIOLATION). A transient reader is gone within
    a few ms, so a SHORT bounded backoff (<200ms total) rides it out; a PERSISTENT
    failure (the Codex sandbox's process-lifetime handle) then propagates so
    ``write_text`` can fall back to a direct write. POSIX renames don't hit this
    and replace once.
    """
    if not _is_windows():
        os.replace(src, dst)
        return
    for delay in (0.01, 0.02, 0.04, 0.08):   # ~0.15s total, < 200ms
        try:
            os.replace(src, dst)
            return
        except PermissionError:
            time.sleep(delay)
    os.replace(src, dst)  # final attempt — raises PermissionError if still blocked


def _fsync_dir(directory: Path) -> None:
    """Best-effort fsync of a directory so a rename into it is durable.

    POSIX-only and fail-quiet: a directory fd can't be fsynced on Windows
    (and isn't required there), and a failure here must never turn an
    otherwise-successful write into an error.
    """
    if _is_windows():
        return
    try:
        dfd = os.open(str(directory), os.O_RDONLY)
        try:
            os.fsync(dfd)
        finally:
            os.close(dfd)
    except OSError:
        pass
