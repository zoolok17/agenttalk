"""Cross-platform scratch janitor (#148) - a Python port of the validated
`tools/cleanup-scratch.ps1` reference implementation.

Report mode (default) lists scratch candidates and dirty registered
worktrees without touching anything. Apply mode WIP-commits only dirty
worktrees selected for removal, on their own branch (never a default branch, never a detached
HEAD - both are refused outright, neither committed nor removed), removes
the allow-listed candidates, and prunes stale worktree registrations.
Never touches `.agenttalk/`, tracked files, a configured "foreign" folder
under the temp root, or the CONTENTS behind a symlink/junction (the link
itself is unlinked; its target is never touched). A path the ordinary,
link-safe delete cannot remove is kept and reported as FAILED, never
forced. Out of scope: a folder swapped for a link by another process
during the delete itself (single-user tool; see docs/ops/scratch-hygiene.md).

Config (optional, `.agenttalk/config.json`, key `"scratch"`, long form):

    {
      "scratch": {
        "root": "...",                    # see scratch.py
        "keep_days": 3,
        "tmp_keep_days": 1,
        "repo_dir_families": [...],       # fnmatch globs, repo root, directories
        "repo_file_families": [...],      # fnmatch globs, repo root, files
        "tmp_root": "...",                # default: the OS temp dir
        "tmp_families": [...],            # fnmatch globs, temp root, age-gated per entry
        "foreign": [...],                 # exact names under tmp_root: report, never remove
        "default_branches": ["master", "main"]
      }
    }

Every list has a built-in default (below) used when the key is absent, so
an unconfigured project still gets sane behaviour. Every family match is
CASE-SENSITIVE (fnmatch.fnmatch is case-insensitive on Windows, which
would over-match in the shared temp root - fnmatchcase is used instead).
"""

from __future__ import annotations

import contextlib
import dataclasses
import datetime
import fnmatch
import ntpath
import os
import re
import shutil
import stat
import subprocess  # nosec B404 - every call site below uses a resolved-path argv list, shell disabled
import tempfile
from pathlib import Path

from . import store as store_mod
from . import git_index_safety as index_safety
from .scratch import _read_scratch_config, default_scratch_root, resolve_keep_days

DEFAULT_REPO_DIR_FAMILIES = [
    ".review-*", ".pytest-*", ".pytest_cache", ".subreview-*", ".gw-*",
    ".codex-tmp-*", ".codex-review-tmp", ".tmp_pytest*",
]
DEFAULT_REPO_FILE_FAMILIES = [
    ".review-*.tar", ".review-*.zip", ".coverage",
]
# Narrower than the repo-root families on purpose: the OS temp root is
# shared with every OTHER program on the machine, so a family here must be
# specific enough not to collide with something real (reviewer-3 measured
# 157 false-positive matches on the old, broader list, including a live
# pytest run), and every match - file or directory - is still gated by
# tmp_keep_days below (see find_candidates). No estate/project-specific
# name belongs here (#148 requires the shipped defaults stay
# project-agnostic) - a project's own real-boot/integration-test scratch
# families belong in ITS OWN .agenttalk/config.json under
# scratch.tmp_families, never in this list.
DEFAULT_TMP_FAMILIES = [
    "pytest-of-*", "agenttalk-review-*", "agenttalk-reply-*",
    "agenttalk-gate-*", "agenttalk-probe-*", "agenttalk-wf-*",
    "mockitoboot*", "surefire*",
]
DEFAULT_TMP_KEEP_DAYS = 1
# Never removed regardless of family match, even if a candidate happens to
# collide with one of these names.
_ALWAYS_EXCLUDED_NAMES = {".agenttalk", ".claude", "docs", "tools"}
_ALWAYS_EXCLUDED_PREFIXES = ("launch-", "MANUAL-", ".wt-")
# A worktree on one of these, or a detached HEAD (git prints "HEAD" for
# `rev-parse --abbrev-ref HEAD` when detached), is refused outright.
_NEVER_AUTO_COMMIT_BRANCHES_SENTINELS = {None, "HEAD"}
# Only these ignored directories are disposable in a registered worktree.
# Keep this list shared so other cleanup commands can use the same policy.
IGNORED_CACHE_DIR_PATTERNS = ("__pycache__", ".pytest_cache", ".ruff_cache", "*.egg-info")


def _check_root(key: str, value: str) -> None:
    label = f"In .agenttalk/config.json under scratch, scratch.{key} ({store_mod.escape_controls(value)})"
    if value.replace("/", "\\").startswith(("\\\\?\\", "\\\\.\\")):
        raise ValueError(f"{label} has a device prefix. Use the ordinary path instead. Nothing was removed.")
    path = Path(value).absolute()
    store_mod.check_folder_fence(path)
    try:
        present = _exists(path)
        parts = path.parts + path.resolve(strict=present).parts
        if any(part.casefold() in {".git", ".agenttalk", ".worktrees"} for part in parts):
            reason = "the path includes .git, .agenttalk or .worktrees"
        elif present and any(name.casefold() in {".git", ".agenttalk"} for name in os.listdir(path)):
            reason = "this is a project folder containing .git or .agenttalk"
        else:
            return
    except (OSError, ValueError, RuntimeError) as exc:
        reason = f"could not check the folder ({store_mod.escape_controls(_exception_text(exc))})"
    raise ValueError(f"{label} - {reason}. Use a separate folder for temporary work. Nothing was removed.")


@dataclasses.dataclass
class JanitorConfig:
    repo: Path
    scratch_root: Path
    keep_days: int
    tmp_keep_days: int
    tmp_root: Path
    repo_dir_families: list[str]
    repo_file_families: list[str]
    tmp_families: list[str]
    foreign: list[str]
    default_branches: list[str]
    invalid_tmp_families: bool = False

    @classmethod
    def load(cls, repo: Path, *, check_roots: bool = False) -> "JanitorConfig":
        # Keep links visible to the scan's checks; resolve() would hide them.
        repo = Path(repo).absolute()
        cfg = _read_scratch_config(repo)
        for key in ("root", "tmp_root"):
            if check_roots and isinstance(cfg.get(key), str) and cfg[key]:
                _check_root(key, cfg[key])
        scratch_root = cfg.get("root")
        tmp_root = cfg.get("tmp_root")
        tmp_keep_days = cfg.get("tmp_keep_days")
        families = cfg.get("tmp_families", [])
        valid = isinstance(families, list) and all(isinstance(p, str) and p.strip() for p in families)
        return cls(
            repo=repo,
            scratch_root=Path(scratch_root).absolute()
            if isinstance(scratch_root, str) and scratch_root.strip() else default_scratch_root(repo.resolve()),
            keep_days=resolve_keep_days(repo),
            tmp_keep_days=tmp_keep_days if isinstance(tmp_keep_days, int) and tmp_keep_days >= 0
            else DEFAULT_TMP_KEEP_DAYS,
            # Only the system's own temp folder is resolved (macOS reaches it through the `/var` link). A saved
            # setting stays as written, so a link in it is still refused.
            tmp_root=Path(tmp_root).absolute() if tmp_root else Path(tempfile.gettempdir()).resolve(),
            repo_dir_families=list(cfg.get("repo_dir_families") or DEFAULT_REPO_DIR_FAMILIES),
            repo_file_families=list(cfg.get("repo_file_families") or DEFAULT_REPO_FILE_FAMILIES),
            tmp_families=families if valid else [], invalid_tmp_families=not valid,
            foreign=list(cfg.get("foreign") or []),
            default_branches=list(cfg.get("default_branches") or ["master", "main"]),
        )


@dataclasses.dataclass
class Candidate:
    path: Path
    mtime: float
    reason: str  # "repo-dir", "repo-file", "worktrees-dir", "tmp", "scratch-stale"
    link: bool = False  # a symlink/junction when found: removed as the link itself
    git_keep: str = ""  # Keep this project item even if no checkout is using it.


@dataclasses.dataclass
class JanitorReport:
    candidates: list[Candidate]
    # The registered checkouts, or None when Git's list of them is UNKNOWN (it could not be had or read reliably, or
    # it was not asked for: `registered_unknown` says why). Never `[]` for "could not tell": unknown decides nothing.
    registered_worktrees: list[Path] | None
    dirty_worktrees: list[Path]
    foreign_kept: list[Path]
    # Discovery locations that could not even be LISTED or TRUSTED (an
    # ACL-denied directory, or a .worktrees/ pass that had to fail closed
    # because git itself was unresolvable or unreliable there) - #148's
    # acceptance is "reported as FAILED, never silently skipped", so
    # these surface exactly like a removal failure, not a crash and not
    # a swallowed exception. Each entry names WHY, not just WHERE.
    access_errors: list[tuple[Path, str]]
    ancestor_ids: dict[Path, tuple[int, int] | None] | None = None
    apply_failed: bool = False
    # Candidates that a lane, launch or supervisor record still names (or whose use could not be checked), with the
    # reason. A preview only: `apply` reads the records again (#858).
    in_use: dict[Path, str] = dataclasses.field(default_factory=dict)
    # Why `registered_worktrees` is None: Git's reason on one line, or NOT_CHECKED when the scan stopped before the list
    # was asked for. `apply` keeps every folder, links too, and prunes nothing (#901).
    registered_unknown: str = ""
    # Checkouts whose activity check broke with an unexpected error (#909), each with its typed one-line detail, and
    # the candidates that hold them. Not an ordinary keep: the report fails, and `apply` leaves those candidates.
    check_failures: dict[Path, str] = dataclasses.field(default_factory=dict)
    failed_candidates: dict[Path, list[Path]] = dataclasses.field(default_factory=dict)
    fence_stops: dict[Path, str] = dataclasses.field(default_factory=dict)  # a fence refusal: apply stops there
    tmp_kept: list[Candidate] = dataclasses.field(default_factory=list)


def _is_excluded_name(name: str) -> bool:
    if name in _ALWAYS_EXCLUDED_NAMES:
        return True
    return any(name.startswith(p) for p in _ALWAYS_EXCLUDED_PREFIXES)


def _matches_any(name: str, patterns: list[str]) -> bool:
    # fnmatchcase, NOT fnmatch: fnmatch normalizes case on Windows, which
    # would over-match unrelated real files/dirs in a shared temp root.
    return any(fnmatch.fnmatchcase(name, pattern) for pattern in patterns)


def is_link_like(path: Path) -> bool:
    """True for a symlink OR a Windows reparse point (junction/mount point).

    `os.path.isjunction` only exists on Python 3.12+, so junctions are
    detected the version-independent way: `os.stat(path, follow_symlinks=
    False)` never follows a reparse point, and on Windows its
    `st_file_attributes` carries `FILE_ATTRIBUTE_REPARSE_POINT` (0x400) for
    BOTH symlinks and junctions. Candidates must NEVER be resolved through
    this - a link is removed as the link itself, never followed into its
    target (reviewer-3 finding P6A/P6B: `Path.resolve()` follows symlinks
    on POSIX too).
    """
    try:
        st = os.stat(path, follow_symlinks=False)
    except OSError:
        return False
    return _is_link_stat(st)


def _is_link_stat(st: os.stat_result) -> bool:
    """`is_link_like` for a result already read without following links."""
    if stat.S_ISLNK(st.st_mode):
        return True
    reparse_point = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)
    return bool(getattr(st, "st_file_attributes", 0) & reparse_point)


def _os_error_text(exc: OSError) -> str:
    """The system's own words for an OSError, without its filename fields."""
    return exc.strerror or str(exc) or type(exc).__name__


def _exception_text(exc: Exception) -> str:
    """The words for any caught failure: an OSError by the system's own words (`_os_error_text`), anything else (a
    subprocess timeout, another `SubprocessError`) by its own text, or its type's name when it has none. `strerror`
    belongs to an OSError only: reading it from another exception is an AttributeError at the worst moment."""
    return _os_error_text(exc) if isinstance(exc, OSError) else (str(exc) or type(exc).__name__)


def _ancestor_ids(cfg: JanitorConfig) -> tuple[dict[Path, tuple[int, int] | None], list[tuple[Path, str]]]:
    """Record each scanned root and its parents, starting at the drive root.

    A link that predates the scan is refused too. Do not resolve these paths:
    that would replace the evidence with the link's destination (#399).
    """
    identities: dict[Path, tuple[int, int] | None] = {}
    for root in (cfg.repo, cfg.scratch_root, cfg.tmp_root):
        root = root.absolute()
        for parent in (*reversed(root.parents), root):
            if parent in identities:
                continue
            try:
                st = os.lstat(parent)
            except FileNotFoundError as exc:
                if parent == root:
                    # An unused scratch/temp root may not exist yet. Remember
                    # that absence so its appearance cannot escape the recheck.
                    identities[parent] = None
                    continue
                return identities, [(parent, f"could not check ancestor: {_os_error_text(exc)}")]
            except OSError as exc:
                return identities, [(parent, f"could not check ancestor: {_os_error_text(exc)}")]
            if _is_link_stat(st) or not stat.S_ISDIR(st.st_mode):
                return identities, [(parent, "root or ancestor is a link or not a plain folder; scan refused")]
            if not st.st_ino:
                return identities, [(parent, "ancestor has no usable file identity; scan refused")]
            identities[parent] = (st.st_dev, st.st_ino)
    return identities, []


def _ancestor_change_reason(identities: dict[Path, tuple[int, int] | None] | None) -> str | None:
    if not identities:
        return "the scan did not verify the ancestors; nothing was deleted"
    # Shallower parents must be checked before lstat can traverse them.
    for parent in sorted(identities, key=lambda p: len(p.parts)):
        try:
            st = os.lstat(parent)
        except FileNotFoundError as exc:
            if identities[parent] is None:
                continue
            return f"could not check ancestor {parent}: {_os_error_text(exc)}; nothing was deleted"
        except OSError as exc:
            return f"could not check ancestor {parent}: {_os_error_text(exc)}; nothing was deleted"
        if _is_link_stat(st) or not stat.S_ISDIR(st.st_mode):
            return f"ancestor {parent} is a link or no longer a plain folder; nothing was deleted"
        if (st.st_dev, st.st_ino) != identities[parent]:
            return f"ancestor {parent} changed identity since the scan; nothing was deleted"
    return None


def _safe_iterdir(path: Path) -> tuple[list[Path], tuple[Path, str] | None]:
    """List `path`'s entries, or (on ANY OSError - permission denial,
    a vanished directory mid-scan, etc.) return an empty list plus the
    path and reason that failed, instead of raising out of discovery or
    silently returning nothing. The caller surfaces the failure as
    FAILED, with the reason quoted."""
    try:
        return sorted(path.iterdir()), None
    except OSError as exc:
        return [], (path, _os_error_text(exc))


def _run_git_checked(repo: Path, *args: str, raw: bool = False) -> tuple[int | None, str, str]:
    """Run git, returning (returncode, stdout, stderr). returncode is
    `None` if git itself is unresolvable - callers that need to
    distinguish "genuinely nothing to report" from "could not even run
    git" must check this, not just parse stdout. A prior version of this
    module returned "" for both cases from a single stdout-only helper,
    and every caller (worktree discovery, dirty-status checks, the
    post-commit clean confirmation) silently treated an unrunnable git
    the same as a successful, empty answer - the exact mechanism that let
    a live, dirty, untracked-file-holding worktree be removed with no
    refusal printed anywhere. `raw=True` returns the bytes Git wrote (no decoding with the console's encoding, no
    newline translation) for a caller that must keep paths exactly as Git wrote them."""
    if name := index_safety.git_repository_override():  # never another repository: Git is not started (#942)
        return 1, b"" if raw else "", index_safety.git_override_text(name)
    if list(args) == index_safety.STATUS_ARGS and (why := index_safety.excludes_file_reason(repo)):  # #962
        return 1, b"" if raw else "", why  # a status that new files could hide from is not a clean one
    git = shutil.which("git")
    if git is None:
        return None, "", "git is not resolvable"
    try:  # #856: Git writes UTF-8, so its text is read as UTF-8, never with the console's code page
        result = subprocess.run(  # nosec B603 - resolved executable, argv list
            [git, "-C", str(repo), *args],
            capture_output=True, text=not raw, check=False,
            **({} if raw else {"encoding": "utf-8", "errors": "surrogateescape"}),  # never a decoding error in a thread
        )
        if not raw:  # a byte that is not UTF-8 makes the answer unknown, and is shown as \xe9 in the error text
            result.stdout.encode("utf-8")
            result.stderr = result.stderr.encode("utf-8", "surrogateescape").decode("utf-8", "backslashreplace")
    except UnicodeError as exc:  # never "git is not resolvable": Git ran, and its answer could not be read
        return None, b"" if raw else "", f"Git's answer could not be read as UTF-8 ({exc})"
    return result.returncode, result.stdout, result.stderr


def _run_git(repo: Path, *args: str) -> str:
    """Best-effort stdout only - for call sites where a failure is
    genuinely harmless (e.g. the final `worktree prune`, or `git add`
    before a commit whose own result is checked separately)."""
    _rc, out, _err = _run_git_checked(repo, *args)
    return out


def get_registered_worktrees(repo: Path) -> list[Path]:
    """The old best-effort reader, kept only as the text reader that the strict one replaced: it returns `[]` when git
    is unresolvable or fails, and it reads Git's text as UTF-8. Nothing in the janitor or doctor
    decides, counts or warns on it any more (#901): they go by `_strict_listing`, which tells a failure from "none".
    Under a store fence, Git's registration files are fenced first (`_fence_registrations`); when that refuses or
    fails, Git is not asked and the answer is `[]`, as for a failed listing."""
    try:
        _fence_registrations(repo)
    except (store_mod.StoreFenceError, _UseCheckFailed):
        return []
    _rc, out, _err = _run_git_checked(repo, "worktree", "list", "--porcelain")
    worktrees = []
    for line in out.splitlines():
        if line.startswith("worktree "):
            worktrees.append(Path(line[len("worktree "):]))
    return worktrees


def _find_git_entries(root: Path) -> tuple[list[Path], bool]:
    """Every `.git` entry (a directory, for an ordinary clone, or a file,
    for a worktree's gitdir pointer) anywhere in `root`'s own tree, plus
    whether any nested subdirectory could not even be listed - an
    lstat-based walk, entirely independent of a runnable git. NEVER
    follows a symlink/junction - a link entry is checked for the name
    `.git` but never descended into, so whatever it points at is
    invisible to this walk either way. An unlistable subdirectory is
    reported via the second return value rather than raising or being
    silently read as "nothing here" (conservative: an unreadable
    subdirectory is exactly the kind of thing this walk exists to guard
    against, not a reason to assume it's safe)."""
    found: list[Path] = []
    entries, err = _safe_iterdir(root)
    if err is not None:
        return found, True
    unlistable = False
    for entry in entries:
        if entry.name.casefold() == ".git":  # Windows finds `.git` in any spelling
            found.append(entry)
            continue
        if is_link_like(entry):
            continue
        if entry.is_dir():
            sub_found, sub_unlistable = _find_git_entries(entry)
            found.extend(sub_found)
            unlistable = unlistable or sub_unlistable
    return found, unlistable


def _tree_contains_git_entry(root: Path) -> bool:
    """True if `root`'s own tree contains a `.git` entry anywhere, OR a
    nested subdirectory could not be listed - see `_find_git_entries`.
    Used when the strict list of checkouts could not be had: git itself cannot be
    trusted to say what is or isn't a worktree, so this is the fallback
    signal that a directory candidate might be (or contain) one, and must
    be refused rather than silently removed."""
    found, unlistable = _find_git_entries(root)
    return bool(found) or unlistable


def _git_entry_belongs_to_registered_worktree(git_entry: Path, registered: list[Path]) -> bool:
    """True if `git_entry` (a `.git` file or directory found somewhere
    inside a candidate's tree) is the `.git` of a worktree this janitor
    already knows is registered to `cfg.repo` - the owning worktree root
    is always `git_entry`'s parent, whether `.git` is a gitdir-pointer
    FILE (a linked worktree) or a DIRECTORY (an ordinary clone/the main
    worktree)."""
    owner = git_entry.parent
    return any(_same_worktree(owner, r) for r in registered)


def _same_worktree(left: Path, right: Path) -> bool:
    """Compare identity only; callers retain the original paths for link checks."""
    try:
        return left.samefile(right)
    except OSError:
        return False


def _contains_worktree(candidate: Path, worktree: Path) -> bool:
    # Git reports physical paths even when discovery used a link or '..'.
    # These resolved paths must never be used as deletion targets.
    physical_worktree = worktree.resolve()
    return candidate.resolve() in (physical_worktree, *physical_worktree.parents)


def _protected_worktree_content(root: Path, own_git: Path | None = None, checkouts: bool = True) -> str | None:
    """The first `.env` or `.agenttalk` entry, or any `.git` entry (a folder or a file, any letter case) below the
    checkout's own, as a reason, or None. Links are not descended into. Only the checkout root's own `.git` is skipped:
    Git lists nothing inside a nested one, and removing the checkout deletes another checkout (#842 point 1).
    `checkouts=False` skips every `.git`, as before: a sweep candidate's checkouts are judged one by one."""
    own_git = own_git or root / ".git"
    entries, error = _safe_iterdir(root)
    if error:
        return f"could not check worktree contents: {error[1]}"
    for entry in entries:
        if entry.name.casefold() in {".agenttalk", ".env"}:
            return f"protected worktree content: {entry.name}"
        if checkouts and entry != own_git and entry.name.casefold() == ".git":
            where = entry.parent.relative_to(own_git.parent).as_posix()
            return f"another checkout inside: {where} (a nested repository)"
        if entry == own_git or (not checkouts and entry.name == ".git") or is_link_like(entry):
            continue
        if entry.is_dir():
            reason = _protected_worktree_content(entry, own_git, checkouts)
            if reason:
                return reason
    return None


def _ignored_listing(worktree: Path, *more: str) -> tuple[list[str], str | None]:
    """Git's list of ignored entries, read from its bytes as UTF-8 (#856), or a failure text."""
    rc, out, err = _run_git_checked(worktree, "ls-files", "--others", "--ignored", "--exclude-standard", "-z", *more,
                                    raw=True)
    err = err.decode("utf-8", "replace") if isinstance(err, bytes) else err or ""
    if rc != 0 or not isinstance(out, bytes):
        why = err.strip() or (f"Git failed with exit code {rc}" if rc else "Git gave no list")
        return [], f"could not check ignored files: {why}"
    if out and (not out.endswith(b"\0") or out.startswith(b"\0") or b"\0\0" in out):  # -z ends each entry with one NUL
        return [], "could not check ignored files: Git's list was not in the expected form"
    try:
        return [name for name in out.decode("utf-8").split("\0") if name], None
    except UnicodeDecodeError as exc:
        return [], f"could not check ignored files: Git's list could not be read as UTF-8 ({exc})"


def ignored_worktree_findings(worktree: Path) -> tuple[list[str], str | None]:
    """The one rule for what a checkout holds that Git does not track, as `(names, failure)` (#842): worktree release,
    the janitor and the lane removals all ask it. `failure` is protected content, another checkout inside, or a list
    that could not be read; `names` are the ignored entries outside cache folders, a folder named as Git's folder form
    gives it (`node_modules/`). The caches are judged on every file's full path first (point 3): in the folder form,
    `pkg/__pycache__/only.pyc` alone shows as `pkg/`."""
    protected = _protected_worktree_content(worktree)
    if protected:
        return [], protected if protected.startswith("another") else f"ignored or unignored {protected}"
    files, failure = _ignored_listing(worktree)
    caches = list(IGNORED_CACHE_DIR_PATTERNS)
    kept = [name for name in files if not any(_matches_any(part, caches) for part in name.split("/")[:-1])]
    if failure or not kept:
        return [], failure
    entries, failure = _ignored_listing(worktree, "--directory", "--no-empty-directory")
    named = [e for e in entries if any(f == e or (e.endswith("/") and f.startswith(e)) for f in kept)]
    return ([], failure) if failure else (named or kept, None)


def ignored_worktree_keep_reason(worktree: Path) -> str | None:
    """Keep ignored work unless every entry belongs to a known cache directory."""
    names, failure = ignored_worktree_findings(worktree)
    return failure or (f"ignored content is not disposable: {names[0]}" if names else None)


def is_dirty_worktree(path: Path) -> bool:
    """True if the worktree has ANY uncommitted change - tracked or
    untracked - OR if `git status` itself could not be run/completed for
    it. An untracked file left behind by a `.worktrees/` removal is real,
    unrecovered work; it is no longer excluded from "dirty" the way a
    purely cosmetic ignored-file diff would be. Failing to determine the
    status at all is treated as dirty, not clean - it routes the worktree
    through the WIP-commit-or-refuse gate instead of silently letting an
    unconfirmed one through as "nothing to do here"."""
    if not (path / ".git").exists():
        return False
    # Include hidden new work; directory summaries are enough for this yes/no check.
    rc, out, _err = _run_git_checked(path, *index_safety.STATUS_ARGS)
    if rc != 0:
        return True
    return bool(out.strip()) or index_safety.check_hidden_index(path).state != "safe"


def worktree_branch(path: Path) -> str | None:
    rc, out, _err = _run_git_checked(path, "rev-parse", "--abbrev-ref", "HEAD")
    out = out.strip() if rc == 0 else ""  # #842: a failed look names no branch, whatever Git printed (None)
    return out or None


def worktree_head_reachable(path: Path) -> bool:
    """True if the worktree's HEAD commit is reachable from an existing
    branch, tag, or remote-tracking ref (`git for-each-ref --contains
    HEAD refs/heads refs/tags refs/remotes` is non-empty). `refs/remotes`
    is included deliberately: Rule 2's own recommended review-worktree
    form (`git worktree add --detach <scratch>/wt-<sha> <sha>`) is
    routinely detached at a fetched PR head that lives ONLY under
    `refs/remotes/origin/*` until it lands on a local branch - without
    it, that ordinary, disposable checkout would be refused on every
    single run for as long as it exists (over-refusal, not data loss,
    but it defeats the point of automated cleanup for the exact case the
    docs recommend). False (unreachable) also if the check itself could
    not be completed - fail closed: a detached HEAD whose reachability
    this janitor cannot confirm is exactly the case that must be
    protected, not assumed safe. Only meaningful for a DETACHED worktree
    (`worktree_branch` returning the literal string `"HEAD"` - git's own
    `rev-parse --abbrev-ref HEAD` prints "HEAD" for a detached checkout;
    `None` means that the look failed) - a worktree checked out onto a
    real branch is trivially reachable via that branch itself."""
    rc, out, _err = _run_git_checked(
        path, "for-each-ref", "--contains", "HEAD", "--format=%(objectname)", "--count=1",  # never a name
        "refs/heads", "refs/tags", "refs/remotes",
    )
    if rc != 0:
        return False
    return bool(out.strip())


def _strict_listing(repo: Path) -> tuple[list[Path] | None, str]:
    """(the strict list of registered checkouts, "") or (None, why it could not be had or read reliably). One reading
    for discovery and the report, so both decide on the same list; `apply` reads it again at the delete."""
    try:
        return _registered_worktrees_listed(repo), ""
    except _UseCheckFailed as failed:
        return None, getattr(failed, "why", str(failed))


def find_candidates(
    cfg: JanitorConfig, listing: tuple[list[Path] | None, str] | None = None, *,
    walk_tasks=True, keep=lambda _: None, keep_tmp=None,
) -> tuple[list[Candidate], list[tuple[Path, str]]]:
    _, ancestor_errors = _ancestor_ids(cfg)
    if ancestor_errors:
        return [], ancestor_errors
    seen: set[str] = set()
    out: list[Candidate] = []
    access_errors: list[tuple[Path, str]] = []
    # Computed ONCE: whether git's account of registered worktrees can be
    # trusted at all, and (when it can) what IS registered to cfg.repo.
    # Every directory candidate outside .worktrees/ is checked against
    # this regardless of discovery - the earlier version only ran the
    # `.git`-in-tree guard when discovery was UNTRUSTED, which is
    # backwards for a worktree registered to some OTHER clone (every seat
    # shares one scratch root - Rule 1) or a standalone clone: git being
    # perfectly resolvable for cfg.repo says nothing about whether a
    # tree elsewhere under the shared root belongs to it.
    # The list is the strict one (bytes, NUL boundaries), the same the report and the delete go by: the old text
    # reader turns a name with an accent or U+2028 into a path that does not exist, and a separate clone sitting at
    # that path would be taken for an owned checkout and removed as a plain folder. No strict list: nothing is trusted.
    strict_list, discovery_reason = listing if listing is not None else _strict_listing(cfg.repo)
    discovery_ok = strict_list is not None
    registered_worktrees = strict_list if strict_list is not None else []

    def add(path: Path, reason: str) -> None:
        # NEVER path.resolve() - that follows symlinks (POSIX) and would
        # silently retarget a link candidate onto whatever it points at
        # (P6A). normcase-of-the-given-path is dedup enough; identity, not
        # canonicalization.
        key = os.path.normcase(str(path))
        if key in seen or _is_excluded_name(path.name):
            return
        try:
            entry_stat = os.lstat(path)
        except OSError:
            return
        entry_mtime = entry_stat.st_mtime
        # No exemption for .worktrees/ entries: that pass adds EVERY
        # directory found there regardless of name (see below), not just
        # ones git actually knows about - an unregistered tree living
        # there (another clone's worktree dropped in by hand, a
        # standalone clone, or this repo's OWN worktree whose
        # `.git/worktrees/<name>` admin entry was separately lost) is
        # exactly as invisible to the list of registered checkouts as one
        # found anywhere else, and the dirty/refuse gate in apply() only
        # ever runs for entries git DOES still recognize as registered.
        if not is_link_like(path) and path.is_dir():
            git_entries, unlistable = _find_git_entries(path)
            if not discovery_ok:
                if git_entries or unlistable:
                    access_errors.append((
                        path,
                        "worktree discovery is not trusted (git unresolvable or "
                        "`worktree list` failed) and this directory's tree contains "
                        "a .git entry - refusing to remove",
                    ))
                    return
            else:
                foreign = [
                    g for g in git_entries
                    if not _git_entry_belongs_to_registered_worktree(g, registered_worktrees)
                ]
                if foreign or unlistable:
                    access_errors.append((
                        path,
                        "this directory's tree contains a .git entry that is not a "
                        "registered worktree of this repository (another clone's "
                        "worktree, a standalone clone, or an unlistable "
                        "subdirectory) - refusing to remove",
                    ))
                    return
        seen.add(key)
        out.append(Candidate(path=path, mtime=entry_mtime, reason=reason,
                             link=_is_link_stat(entry_stat)))

    if cfg.repo.is_dir():
        entries, err = _safe_iterdir(cfg.repo)
        if err is not None:
            access_errors.append(err)
        for entry in entries:
            # A link is a candidate in its own right (removed as a link,
            # never followed) - checked before is_dir()/is_file(), both of
            # which FOLLOW symlinks/junctions and would misclassify it.
            if is_link_like(entry):
                if _matches_any(entry.name, cfg.repo_dir_families + cfg.repo_file_families):
                    add(entry, "repo-dir")
                continue
            if entry.is_dir() and _matches_any(entry.name, cfg.repo_dir_families):
                add(entry, "repo-dir")
            elif entry.is_file() and _matches_any(entry.name, cfg.repo_file_families):
                add(entry, "repo-file")

    worktrees_dir = cfg.repo / ".worktrees"
    if worktrees_dir.is_dir():
        # FAIL CLOSED: candidate discovery here must be able to trust
        # git's own account of what is registered under .worktrees/ - a
        # directory this janitor cannot ask git about is NOT the same as
        # "not a worktree", and reading it that way is exactly how a
        # live, dirty, unregistered-in-its-own-eyes worktree used to be
        # removed as a plain candidate with no WIP-commit-or-refuse gate
        # ever applied to it (git unresolvable, or `worktree list` itself
        # failing - a damaged `.git`, "detected dubious ownership").
        # Nothing under .worktrees/ is touched until discovery is trusted.
        if not discovery_ok:
            access_errors.append((worktrees_dir, discovery_reason))
        else:
            entries, err = _safe_iterdir(worktrees_dir)
            if err is not None:
                access_errors.append(err)
            for entry in entries:
                # Every directory (or dir-like link) under .worktrees/ is a
                # candidate regardless of name - this location IS the
                # family; no separate name-family filter applies here.
                if is_link_like(entry) or entry.is_dir():
                    add(entry, "worktrees-dir")

    protected = set()
    if cfg.tmp_root.is_dir():
        cutoff = datetime.datetime.now().timestamp() - cfg.tmp_keep_days * 86400
        entries, err = _safe_iterdir(cfg.tmp_root)
        if err is not None:
            access_errors.append(err)
        for entry in entries:
            if entry.name in cfg.foreign:
                protected.add(Path(os.path.abspath(entry)))
                keep(entry)
                continue
            # The gate's evidence files share the folder prefix. Only report real folders by default.
            try:
                gate_folder = (not cfg.tmp_families and entry.name.startswith("agenttalk-dev-gate-")
                               and not is_link_like(entry) and entry.is_dir())
            except OSError:  # Older Python can raise when the folder's status is unavailable.
                continue
            if not gate_folder and not _matches_any(entry.name, cfg.tmp_families or DEFAULT_TMP_FAMILIES):
                continue
            if not cfg.tmp_families:
                protected.add(Path(os.path.abspath(entry)))
                if keep_tmp is None:  # Only the report needs the age of a protected entry.
                    continue
            # A DIRECTORY entry is aged by the newest mtime anywhere in
            # its tree, not its own top-level mtime: a directory's own
            # mtime does not change when a file nested inside it is
            # written, so a live file three levels down inside an
            # apparently-old top-level directory would otherwise be
            # deleted. A link or a plain file has no nested tree, so
            # lstat is already correct/complete for those.
            if is_link_like(entry) or (not gate_folder and not entry.is_dir()):
                try:
                    entry_mtime = os.lstat(entry).st_mtime
                except OSError:
                    continue
            else:
                entry_mtime, terr = _newest_mtime_in_tree(entry, at_least=cutoff)
                if terr is not None:
                    access_errors.append(terr)
                    continue
                if entry_mtime is None:
                    continue
            if entry_mtime >= cutoff:
                continue
            if cfg.tmp_families:
                add(entry, "tmp")
            else:
                keep_tmp(Candidate(entry, entry_mtime, "tmp-kept"))

    if cfg.scratch_root.is_dir():
        cutoff = datetime.datetime.now().timestamp() - cfg.keep_days * 86400
        agent_entries, err = _safe_iterdir(cfg.scratch_root)
        if err is not None:
            access_errors.append(err)
        for agent_dir in agent_entries:
            # A link ABOVE a candidate must not be walked through either -
            # a link-like agent/task entry is a candidate in its own
            # right (matching the repo-root pass), never recursed into.
            # It still needs its OWN age check against the same cutoff
            # first, though: a fresh junction (an operator's scratch
            # relocation, or a seat's live task link, age 0s) must not be
            # removed just because it happens to be link-like - only
            # once it is actually older than keep_days, exactly like
            # every other scratch-root candidate.
            if is_link_like(agent_dir):
                try:
                    link_mtime = os.lstat(agent_dir).st_mtime
                except OSError:
                    continue
                if link_mtime < cutoff:
                    add(agent_dir, "scratch-stale")
                continue
            if not agent_dir.is_dir():
                continue
            task_entries, terr = _safe_iterdir(agent_dir)
            if terr is not None:
                access_errors.append(terr)
            if any(p.name.casefold() in {".git", ".agenttalk"} for p in (agent_dir, *task_entries)):
                keep(agent_dir)
                continue
            for task_dir in task_entries:
                if is_link_like(task_dir):
                    try:
                        link_mtime = os.lstat(task_dir).st_mtime
                    except OSError:
                        continue
                    if link_mtime < cutoff:
                        add(task_dir, "scratch-stale")
                    continue
                if not task_dir.is_dir():
                    continue
                if not walk_tasks:  # doctor: open each task folder once, so an unreadable one is still named (#148)
                    _, oerr = _safe_iterdir(task_dir)
                    if oerr:
                        access_errors.append(oerr)
                    continue
                # Staleness is the NEWEST mtime anywhere in the tree, not
                # the task directory's own mtime (P3): a directory's mtime
                # only changes when an entry is added/removed/renamed
                # directly inside it, NOT when a file three levels down is
                # edited - live work under an old task directory would
                # otherwise be misclassified as stale and deleted.
                newest, nerr = _newest_mtime_in_tree(task_dir, at_least=cutoff)
                if nerr:
                    access_errors.append(nerr)
                if newest is not None and newest < cutoff:
                    add(task_dir, "scratch-stale")

    if protected:  # Overlapping roots can also select a kept entry, its parent or its contents.
        temp = Path(os.path.abspath(cfg.tmp_root))
        def removable(path: Path) -> bool:
            return path not in protected and protected.isdisjoint(path.parents) and not temp.is_relative_to(path)
        out = [c for c in out if removable(Path(os.path.abspath(c.path)))]
    return out, access_errors


def _newest_mtime_in_tree(
    root: Path, *, at_least: float | None = None
) -> tuple[float | None, tuple[Path, str] | None]:
    """The newest mtime of `root` itself or anything nested under it.
    Returns (None, (error_path, reason)) if any nested directory could
    not be listed, rather than silently under-counting staleness.

    `at_least`: if given, the caller only cares whether the tree is AT
    LEAST this fresh (e.g. "not stale" - past some cutoff), not the exact
    maximum - the walk returns as soon as it finds an entry that alone
    already clears the threshold, capping cost on a very large tree
    (this function runs once per scratch task on every `agenttalk
    doctor`/`janitor` invocation, so an unbounded walk scales with the
    total size of every task directory, not just the ones near the
    staleness boundary)."""
    try:
        newest = os.lstat(root).st_mtime
    except OSError as exc:
        return None, (root, _os_error_text(exc))
    if at_least is not None and newest >= at_least:
        return newest, None
    entries, err = _safe_iterdir(root)
    if err is not None:
        return None, err
    for entry in entries:
        if is_link_like(entry):
            try:
                newest = max(newest, os.lstat(entry).st_mtime)
            except OSError:
                pass
        elif entry.is_dir():
            sub_newest, sub_err = _newest_mtime_in_tree(entry, at_least=at_least)
            if sub_err is not None:
                return None, sub_err
            if sub_newest is not None:
                newest = max(newest, sub_newest)
        else:
            try:
                newest = max(newest, os.lstat(entry).st_mtime)
            except OSError:
                pass
        if at_least is not None and newest >= at_least:
            return newest, None
    return newest, None


def build_report(cfg: JanitorConfig, listing: tuple[list[Path] | None, str] | None = None) -> JanitorReport:
    """`listing` is a strict listing that was already read (and, under a store fence, fenced): the probes below then go
    to exactly the paths that were checked, not to a second reading that could differ."""
    ancestor_ids, ancestor_errors = _ancestor_ids(cfg)
    if ancestor_errors:
        # Discovery never ran and the list was never asked for: that is "not checked", not an empty list.
        return JanitorReport([], None, [], [], ancestor_errors, registered_unknown=NOT_CHECKED)
    if listing is None:
        listing = _strict_listing(cfg.repo)  # the same reading as the comparison at the delete, and as discovery's
    foreign, tmp_kept = [], []
    candidates, access_errors = find_candidates(cfg, listing, keep=foreign.append, keep_tmp=tmp_kept.append)
    # The one list for the whole report, or unknown. No fallback to another reader: with no list, nothing is counted,
    # probed or concluded from it (dirty checkouts, what lies inside a candidate, what uses it), and `apply` removes
    # nothing. Under a store fence the list was fenced at its source, so every path probed below is a checked one.
    registered = listing[0]
    known = registered is not None
    dirty = [
        w for w in (registered or [])
        if not _same_worktree(w, cfg.repo) and w.exists() and is_dirty_worktree(w)
    ]
    in_use, checked, failed_candidates, fence_stops = {}, {}, {}, {}
    for c in candidates if known else []:
        targets = [] if c.link else list(dict.fromkeys([*_checkouts_under(c, registered, cfg), c.path]))  # #849
        for w in targets:  # each checkout on its own, once (#909): an ordinary keep cannot hide another one's error
            if w not in checked:
                checked[w] = _in_use_reason(cfg, [w])
        if fenced := [checked[w][1] for w in targets if checked[w] and checked[w][0] == "fence"]:
            in_use[c.path] = fence_stops[c.path] = fenced[0]  # the fence wins over everything: the sweep stops
        elif failed := [w for w in targets if checked[w] and checked[w][0] == "failed"]:
            failed_candidates[c.path] = failed  # a failure wins over an ordinary keep in the same candidate
        elif reasons := [checked[w][1] for w in targets if checked[w]]:
            in_use[c.path] = reasons[0]
        if why := _leftover_keep_reason(c, cfg):
            in_use.setdefault(c.path, why)
    if known and (project_items := [c for c in candidates if c.reason != "worktrees-dir"
                                    and any(ancestor_ids.get(p) == ancestor_ids[cfg.repo] for p in c.path.parents)]):
        try:
            files = (index_safety._path(p) for p in index_safety._records(cfg.repo, option=None))
            tracked = {parent for file in files for parent in (file, *file.parents)}
            for c in project_items:
                if c.path.parent.resolve().relative_to(cfg.repo.resolve()) / c.path.name in tracked:
                    in_use[c.path] = c.git_keep = "Git tracks this path or files inside it. Review your changes in Git."
        except (OSError, ValueError, subprocess.SubprocessError):
            for c in project_items:
                checked[c.path] = ("failed", "Git could not list tracked files. Item not checked. Fix Git and retry.")
                failed_candidates[c.path] = [c.path]
    return JanitorReport(
        candidates=candidates, registered_worktrees=registered,
        dirty_worktrees=dirty, foreign_kept=foreign, access_errors=access_errors, tmp_kept=tmp_kept,
        ancestor_ids=ancestor_ids,
        in_use=in_use, registered_unknown="" if known else listing[1],
        check_failures={w: result[1] for w, result in checked.items() if result and result[0] == "failed"},
        failed_candidates=failed_candidates, fence_stops=fence_stops,
    )


_IN_USE_NEXT_STEP = (
    "; leave it until what uses it has finished (or the record that names it is retired), then run the sweep again"
)


def _in_use_text(exc: Exception) -> str:
    """A refusal because something uses the checkout, with what to do next."""
    return str(exc) + _IN_USE_NEXT_STEP


class _UseCheckFailed(Exception):
    """Whether anything is using a checkout could not be established (as opposed to: something is). `fence` is set
    when the cause was a refusal by the store fence: the sweep then stops (nothing more touches Git or the disk)."""

    fence = False


def _checkouts_under(c: Candidate, registered: list[Path], cfg: JanitorConfig) -> list[Path]:
    """The registered checkouts that removing `c` would remove, the main repository left out (it is never removed)."""
    return [w for w in registered if w.exists() and _contains_worktree(c.path, w) and not _same_worktree(w, cfg.repo)]


def _in_use_reason(cfg: JanitorConfig, targets: list[Path]) -> tuple[str, str] | None:
    """Why these checkouts must be kept because something uses them, or None. The same rules a release applies
    (`worktree_release`: active, pending and launch records, retained occupancy) and the same strict reading of the
    paths those records name; nothing is changed. A record that cannot be read or placed keeps them too (the reason says
    so), never read as idle. A listing: it takes no claim, so `apply` checks again."""
    from . import worktree_release  # imported here: that module imports this one

    # (kind, why), #909: "refused" (an ordinary keep), "fence" (the store fence refused: the sweep stops) or "failed"
    try:
        worktree_release.check_unused(cfg, targets)
    except worktree_release.Refused as exc:
        return ("fence" if isinstance(exc, worktree_release.FenceRefused) else "refused"), _in_use_text(exc)
    except Exception as exc:  # any ordinary error is "could not check"; an interruption still stops the run (#941)
        return ("fence" if isinstance(exc, store_mod.StoreFenceError) else "failed"), _could_not_check(exc)
    return None


def _use_check_failure(exc: Exception) -> str:
    return f"could not check whether anything is using it: {_exception_text(exc)}"


def _could_not_check(exc: Exception) -> str:
    """A preview's check that broke with an unexpected error (#909): its type and one line of detail."""
    return f"could not check ({type(exc).__name__}): {_one_line(_exception_text(exc))}"


def _why_listed(c: Candidate, cfg: JanitorConfig) -> str:
    """Why the preview lists `c` for removal, in plain words."""
    if c.reason == "worktrees-dir":
        return f"a {'link' if c.link else 'folder'} under .worktrees/"
    if c.reason == "scratch-stale":
        return f"an old {'link' if c.link else 'task folder'} in the scratch root"
    names = [cfg.repo_dir_families, cfg.repo_file_families]
    if c.reason == "repo-file":  # a file was matched by the file names, which `.review-*` of the folders overlaps
        names.reverse()
    families = cfg.tmp_families if c.reason == "tmp" else names[0] + names[1]
    name = next((p for p in families if fnmatch.fnmatchcase(c.path.name, p)), c.path.name)  # never crash a report
    return f"an old temporary item, name {name}" if c.reason == "tmp" else f"leftover name {name}"


def format_report(report: JanitorReport, cfg: JanitorConfig, *, apply: bool) -> str:
    if report.registered_worktrees is None:
        # An unknown list is never printed as a count: not 0, not the best-effort reader's number.
        if report.registered_unknown == NOT_CHECKED:
            registered_text = dirty_text = NOT_CHECKED
        else:
            registered_text, dirty_text = f"unknown ({report.registered_unknown})", "unknown"
    else:
        registered_text, dirty_text = str(len(report.registered_worktrees)), str(len(report.dirty_worktrees))
    held = {*report.in_use, *report.failed_candidates}
    removals = [c for c in sorted(report.candidates, key=lambda c: c.mtime) if c.path not in held]
    listed = report.registered_worktrees is not None  # without the list, --apply removes nothing
    lines = [
        f"agenttalk janitor  repo={cfg.repo}  tmp={cfg.tmp_root}  "
        f"scratch={cfg.scratch_root}  mode={'APPLY' if apply else 'REPORT'}",
        f"candidates: {len(removals) if listed else 0}   registered worktrees: {registered_text}",
        f"dirty registered worktrees: {dirty_text}",
    ]
    if report.registered_worktrees is None and report.registered_unknown != NOT_CHECKED:
        lines.append(
            "Which folders hold a checkout, or are in use, was not checked, so `--apply` keeps every folder (links "
            f"included) and prunes nothing: {_listing_next_step(report.registered_unknown)}, then run it again."
        )
    if report.dirty_worktrees:
        lines.append(
            "DIRTY includes checkouts that could not be fully checked; hidden tracked files are kept for inspection."
        )
    for w in report.dirty_worktrees:
        lines.append(f"  DIRTY {w}")
    if report.access_errors:
        lines.append(f"FAILED to list ({len(report.access_errors)}) - not silently skipped:")
        for p, reason in report.access_errors:
            lines.append(f"  {_scanned_root_relative(p, cfg)}: {reason}")
    shown: set[Path] = set()

    def kept(c: Candidate) -> list[str]:  # a failed checkout gets one line, under the first candidate that holds it
        if c.path not in report.failed_candidates:
            return [f"  {'REFUSED (kept)' if c.git_keep else 'KEPT'} {c.path}: {report.in_use[c.path]}"]
        new = [w for w in report.failed_candidates[c.path] if w not in shown]
        shown.update(new)
        return [f"  KEPT {w}: {report.check_failures[w]}" for w in new]

    if not apply:
        protected = [line for c in sorted(report.candidates, key=lambda c: c.mtime) if c.path in held
                     for line in kept(c)]
        for c in removals:
            when = datetime.datetime.fromtimestamp(c.mtime).strftime("%Y-%m-%d")
            lines.append(f"  {'' if listed else 'NOT CHECKED (kept) '}{when} {c.path}  ({_why_listed(c, cfg)})")
        lines.extend(protected)
    for f in report.foreign_kept:
        lines.append(f"  FOREIGN (kept) {f}")
    if cfg.invalid_tmp_families or report.tmp_kept:
        why = "invalid" if cfg.invalid_tmp_families else "missing or empty"
        lines.append(f'Shared temporary items are kept because scratch.tmp_families is {why} '
                     '— to allow removal, use a list like ["my-project-*"].')
        for c in sorted(report.tmp_kept, key=lambda c: c.mtime)[:15]:
            lines.append(f"  KEPT {c.path}")
        if len(report.tmp_kept) > 15:
            lines.append(f"  ... and {len(report.tmp_kept) - 15} more kept in the temporary folder")
    lines += [f"  KEPT {w}: {why}" for w, why in report.check_failures.items() if w not in shown]  # apply: all
    lines.append(f"could not check: {len(report.check_failures)}")
    if not apply:
        lines.append("re-run with --apply to delete and prune. Before a registered checkout is removed, the changes "
                     "that Git can see are saved as a commit. Ignored files in it, and every other file or folder "
                     "marked for removal above, are deleted without a copy." if listed else "`--apply` would remove "
                     "nothing: Git's registered checkouts were not listed, so no item above was checked.")
    return "\n".join(store_mod.report_line(line) for line in lines)


@dataclasses.dataclass
class WipCommitResult:
    message: str
    refused: bool  # True: preservation is not confirmed; the caller must keep the checkout.


def wip_commit_dirty_worktree(path: Path, *, default_branches: list[str]) -> WipCommitResult:
    """Commit ALL changes (tracked and untracked - P2) as a WIP commit on
    the worktree's own branch. Refuses (no commit, and the caller must not
    remove the directory either) if:
    - Git could be hiding tracked files, or materialized submodule work cannot
      be preserved by a commit in its parent repository.
    - the worktree is on a default branch OR is a detached HEAD (P1): a WIP
      commit made on a detached HEAD is reachable from no ref and becomes
      an unreachable object the moment the directory is removed -
      recoverable only until the next `git gc`, i.e. not really preserved.
      `--detach` is the ops doc's OWN recommended form for a review
      worktree, so this is not a corner case.
    - `git` cannot be resolved, `git add -A` fails, `git commit` fails (a
      refusing pre-commit hook, `commit.gpgsign` without a key, no
      configured user identity), or the worktree is STILL dirty after
      the commit supposedly succeeded. Never `--no-verify`: a
      refusing hook should keep the work, not be bypassed. Every one of
      these previously fell through silently - `check=False` on both git
      calls, no return-code check, always reporting "WIP committed" while
      apply() went on to remove the (still uncommitted) directory."""
    branch = worktree_branch(path)
    if branch in default_branches or branch in _NEVER_AUTO_COMMIT_BRANCHES_SENTINELS:
        label = branch or "an unresolvable HEAD"
        return WipCommitResult(
            message=f"  REFUSED dirty worktree on {label} (never auto-commit or remove "
                     f"a default branch or a detached HEAD): {path}",
            refused=True,
        )
    keep = index_safety.keep_reason(path)
    if keep:
        return _visibility_refusal(path, branch, keep)
    git = shutil.which("git")
    if git is None:
        return WipCommitResult(
            message=f"  REFUSED dirty worktree on {branch} (git not resolvable, cannot "
                     f"commit): {path}",
            refused=True,
        )
    rc, status, err = _run_git_checked(path, *index_safety.STATUS_ARGS)
    lines = status.split("\n")[:-1] if rc == 0 else []  # porcelain v1 without -z: every line ends with a newline
    why = (f"git status failed: {err.strip()}" if rc != 0
           else "Git's status answer was not in the expected form, so it is not known what `git add -A` would change"
           if rc == 0 and status and not status.endswith("\n")  # "XY <path>": no NUL, and "??" or two of " MTADRCU"
           or any(not re.fullmatch(r"(?!  )(\?\?|[ MTADRCU]{2}) [^\0\n]+", line) for line in lines)
           else "a file has a staged version and newer changes that are not staged, or an unresolved merge; `git add "
           "-A` would overwrite the staged version or mark the merge resolved: commit, unstage or resolve it by hand"
           if any(line[0] not in " ?" and line[1] != " " for line in lines) else None)
    if why:  # #842 point 2: any staged change (X) with any unstaged one (Y), an unmerged file included (UU, AA, DU)
        return WipCommitResult(message=f"  REFUSED dirty worktree on {branch} ({why}): {path}", refused=True)
    add_rc, _out, add_err = _run_git_checked(path, "add", "-A")  # #856: read as UTF-8
    if add_rc != 0:
        return WipCommitResult(
            message=f"  REFUSED dirty worktree on {branch} (git add -A failed, rc="
                     f"{add_rc}: {add_err.strip()}): {path}",
            refused=True,
        )
    stamp = datetime.datetime.now().isoformat(timespec="seconds")
    commit_rc, _out, commit_err = _run_git_checked(
        path, "commit", "-q", "-m", f"wip: preserve uncommitted worktree state before scratch cleanup ({stamp})")
    if commit_rc != 0:
        return WipCommitResult(
            message=f"  REFUSED dirty worktree on {branch} (git commit failed, rc="
                     f"{commit_rc}: {commit_err.strip()}): {path}",
            refused=True,
        )
    # Check for hidden new work after the commit; directory summaries are enough.
    status_rc, status_out, status_err = _run_git_checked(path, *index_safety.STATUS_ARGS)
    if status_rc != 0:
        return WipCommitResult(
            message=f"  REFUSED dirty worktree on {branch} (could not confirm clean after "
                     f"commit, git status rc={status_rc}: {status_err.strip()}): {path}",
            refused=True,
        )
    if status_out.strip():
        return WipCommitResult(
            message=f"  REFUSED dirty worktree on {branch} (still dirty after commit - "
                     f"refusing to remove): {path}",
            refused=True,
        )
    keep = index_safety.keep_reason(path)
    if keep:
        return _visibility_refusal(path, branch, keep)
    return WipCommitResult(message=f"  WIP committed on {branch}: {path}", refused=False)


def _leftover_keep_reason(c: Candidate, cfg: JanitorConfig, unknown: bool = True) -> str | None:
    """Why `c`, whatever rule named it, is kept: it touches `.worktrees` and holds or is store or `.env` (#1366)."""
    top = cfg.repo / ".worktrees"
    gone = False  # only a confirmed "not there" counts: a failed look goes on to the check, which then keeps it
    with contextlib.suppress(OSError):
        gone = not _exists(c.path)
    if c.link or gone or not (_contains_worktree(c.path, top) or _contains_worktree(top, c.path)):
        return None
    names = os.path.relpath(c.path.resolve(), top.resolve()).split(os.sep)  # the folder's own name counts too
    own = [f"protected worktree content: {name}" for name in names if name.casefold() in {".agenttalk", ".env"}]
    found = own[0] if own else _protected_worktree_content(c.path, checkouts=False)
    if not found and unknown and _contains_worktree(top, c.path):  # #842 point 4 and zteam point 3
        if c.path.resolve() == top.resolve():
            found = ".worktrees itself is never removed whole"
        elif not _exists(c.path / ".git") and _safe_iterdir(c.path)[0] and not _protected_worktree_content(c.path):
            found = ("it has no .git file and no checkout inside, and Git does not list it; it may be a half-made or "
                     "pruned checkout")
    return found and f"{found}; this is part of, or holds, .worktrees; look inside it before you remove anything"


def _visibility_guidance(path, reason):
    if reason in {index_safety.HIDDEN, index_safety.UNKNOWN}:
        return index_safety.inspection_guidance(path, uncertain=reason == index_safety.UNKNOWN)
    return ""


def _visibility_refusal(path, branch, reason):
    text = f"  REFUSED dirty worktree on {branch} ({reason}): {path}"
    guidance = _visibility_guidance(path, reason)
    return WipCommitResult(message=text + ("\n" + guidance if guidance else ""), refused=True)


def _make_tree_writable(path: Path) -> None:
    """Clear the read-only bit recursively before removal (Windows: git
    marks its own `.git/objects/**` blobs read-only, so a plain
    `shutil.rmtree` on a full clone hits PermissionError - reviewer-3's
    teardown observation). Best-effort; a failure here just means the
    remove attempt may also fail, and the path is then kept and reported.

    A link entry is skipped ENTIRELY, not just left unrecursed into:
    `os.chmod` follows symlinks by default on POSIX, so chmod-ing a
    symlink candidate would silently change its TARGET's
    mode - exactly the kind of reach-through-the-link this module exists
    to prevent everywhere else."""
    if is_link_like(path):
        return
    try:
        current = os.stat(path, follow_symlinks=False).st_mode
        os.chmod(path, current | stat.S_IWRITE)
    except OSError:
        pass
    if not path.is_dir():
        return
    entries, _err = _safe_iterdir(path)
    for entry in entries:
        _make_tree_writable(entry)


def _rmtree(path: Path) -> None:
    if is_link_like(path):
        # The link itself, never its target - os.remove works for a file
        # symlink; a directory symlink/junction needs rmdir on Windows.
        try:
            os.remove(path)
        except OSError:
            os.rmdir(path)
        return
    if path.is_dir():
        _make_tree_writable(path)
        shutil.rmtree(path)
    else:
        path.unlink()


def _failure_reason(exc: OSError, path: Path) -> str:
    """The OS's own words for why a delete failed, plus WHERE inside `path`
    when the error names an entry there - never an absolute path."""
    what = _os_error_text(exc)
    where = exc.filename
    if isinstance(where, str) and where:
        try:
            rel = os.path.relpath(where, path)
        except ValueError:  # on another drive
            rel = ""
        if rel and rel != os.curdir and not rel.startswith(os.pardir):
            return f"{what} (at {rel})"
    return what


def remove_plainly(path: Path) -> tuple[str, str | None]:
    """Remove `path` the ordinary, link-safe way and never try harder.

    `_rmtree` unlinks a link as the link itself, and `shutil.rmtree` unlinks
    a symlink or junction found nested in the tree without entering it (a
    link swapped in by another process during the delete is out of scope;
    see `_path_change_reason`). Returns ('absent', None), ('removed', None)
    ('FAILED', reason), or ('stopped', reason); 'absent' and 'removed' need a confirmed not-found
    (`_exists`). On stopped the path stays as the failed attempt left it, for
    the caller to keep and report - files removed before the failure stay
    removed, and read-only flags may have been cleared (`_make_tree_writable`).
    No ownership takeover, no permission grant and no mirror delete: each of
    those walks into a folder link nested in the tree and acts on whatever
    lies behind it (#342). Never raises."""
    try:
        if not _exists(path):
            return "absent", None
    except OSError as exc:
        return "FAILED", f"could not check whether it exists: {_os_error_text(exc)}"
    delete_reason = None
    try:
        _rmtree(path)
    except OSError as exc:
        delete_reason = _failure_reason(exc, path)
    try:
        gone = not _exists(path)
    except OSError as exc:
        return "stopped", delete_reason or f"could not confirm it is gone: {_os_error_text(exc)}"
    if gone:
        return "removed", None
    return "stopped", delete_reason or "still present after the delete"


def _exists(path: Path) -> bool:
    """False only for a CONFIRMED not-found. `os.path.lexists` reads any
    failed query (a denied metadata read, for one) as "not there", which
    would report a folder still on disk as absent or removed (#342 review);
    every other error is raised for the caller to report as FAILED."""
    try:
        os.lstat(path)
    except (FileNotFoundError, NotADirectoryError):
        return False
    return True


def _path_change_reason(c: Candidate, cfg: JanitorConfig) -> str | None:
    """Why `c` must be kept rather than deleted where it was found, or None.

    Checked immediately before the delete, with lstat (never following a
    link), in three cases:
    - The scanned root and every folder below it, down to the candidate's
      parent, must still be plain folders. A junction, symlink or other
      reparse point there keeps the candidate: a parent swapped for a
      junction after discovery would otherwise send the delete into the
      junction's target (#342 review, probe 1).
    - A candidate that was NOT a link when found and is one now is kept and
      reported.
    - A candidate that WAS already a link when found is removed as the link
      itself; what it points to is never touched. If it is no longer a link,
      it is kept.
    This compares link-or-not status with what discovery recorded
    (Candidate.link); it does not prove the object is the same one (no inode
    or file id). Any failed check keeps the candidate. What this cannot
    cover is a swap made by another process inside the delete itself; janitor
    is a single-user tool that runs while no other process rewrites the tree
    (see docs/ops/scratch-hygiene.md)."""
    found = _scanned_root_of(c.path, cfg)
    if found is None:
        return "it is not under a scanned root; nothing was deleted"
    label, root, rel = found
    try:
        root_stat = os.lstat(root)
    except OSError as exc:
        return f"could not check the scanned root [{label}]: {_os_error_text(exc)}; nothing was deleted"
    if _is_link_stat(root_stat) or not stat.S_ISDIR(root_stat.st_mode):
        return (f"the scanned root [{label}] is a link or no longer a plain folder; "
                "nothing was deleted")
    current = root
    for part in rel.parts[:-1]:
        current = current / part
        try:
            st = os.lstat(current)
        except (FileNotFoundError, NotADirectoryError):
            return None  # gone, so the candidate is too: removal reports it absent
        except OSError as exc:
            return (f"could not check the folder {current.relative_to(root)} on its path: "
                    f"{_os_error_text(exc)}; nothing was deleted")
        if _is_link_stat(st):
            return (f"the folder {current.relative_to(root)} on its path is now a link "
                    "(junction, symbolic link or other reparse point); nothing was deleted")
        if not stat.S_ISDIR(st.st_mode):
            return (f"{current.relative_to(root)} on its path is no longer a folder; "
                    "nothing was deleted")
    try:
        st = os.lstat(c.path)
    except (FileNotFoundError, NotADirectoryError):
        return None
    except OSError as exc:
        return f"could not check it before the delete: {_os_error_text(exc)}; nothing was deleted"
    if _is_link_stat(st) and not c.link:
        return ("it is now a link (junction, symbolic link or other reparse point), and it was "
                "not when it was found; nothing was deleted")
    if c.link and not _is_link_stat(st):
        return "it was a link when it was found and is not one now; nothing was deleted"
    return None


def _scanned_root_of(path: Path, cfg: JanitorConfig) -> tuple[str, Path, Path] | None:
    """(label, root, path relative to it) for the scanned root that holds
    `path` most closely: the scratch, tmp and repo roots of the report's
    first line. Never resolved: a link is named where it was found."""
    best: tuple[str, Path, Path] | None = None
    for label, root in (("scratch", cfg.scratch_root), ("tmp", cfg.tmp_root), ("repo", cfg.repo)):
        try:
            rel = path.relative_to(root)
        except ValueError:
            continue
        if best is None or len(rel.parts) < len(best[2].parts):
            best = (label, root, rel)
    return best


def _scanned_root_relative(path: Path, cfg: JanitorConfig) -> str:
    """`path` as `[<root>] <relative path>` (see `_scanned_root_of`)."""
    found = _scanned_root_of(path, cfg)
    return f"[{found[0]}] {found[2]}" if found else str(path)


def apply(cfg: JanitorConfig, report: JanitorReport) -> str:
    """Run apply mode: WIP-commit dirty worktrees, remove candidates, prune.
    Returns the report text (same shape as report mode, plus the apply
    summary)."""
    # An unknown list of registered checkouts is a failed sweep even with nothing to remove, so that it cannot look like
    # a successful one (#901).
    report.apply_failed = bool(report.access_errors) or report.registered_worktrees is None
    lines = format_report(report, cfg, apply=True).splitlines()

    def refuse_ancestry(reason: str) -> str:
        report.apply_failed = True
        return "\n".join(
            store_mod.report_line(line)
            for line in lines
            + [
                "removed summary:",
                f"  FAILED: {max(1, len(report.candidates))}",
                f"FAILED: {reason}; no worktree commit or prune was attempted after this failure",
                *[f"  {_scanned_root_relative(c.path, cfg)}: {reason}" for c in report.candidates],
            ]
        )

    reason = _ancestor_change_reason(report.ancestor_ids)
    if reason is not None:
        return refuse_ancestry(reason)
    summary: dict[str, int] = {}
    failed: list[tuple[Path, str]] = []
    stopped: list[tuple[Path, str]] = []
    not_checked: list[tuple[Path, str]] = []  # kept because nothing could show whether anything uses them
    from . import worktree_release  # imported here: that module imports this one

    held = contextlib.ExitStack()  # the occupancy claims of the candidate being processed
    fence_stop: str | None = None  # set when the store fence refused something after the preflight: the sweep stops
    try:
        for index, c in enumerate(report.candidates):
            held.close()  # the previous candidate's claims
            guard = None
            # Not checked unless the checks completed and the delete itself ran: an identity or ancestry failure at any
            # point leaves what is at the path unestablished, and the report must not advise removing it by hand.
            unchecked = True
            committed = False
            # A check the preview could not make stays a failure: a later read that passes does not clear it (#909).
            fence_stop = report.fence_stops.get(c.path)  # the preview's fence refusal stops the sweep here
            failed_here = report.failed_candidates.get(c.path)
            reason = (f"the check of {failed_here[0]} before the sweep broke; it was kept and not checked: "
                      f"{report.check_failures[failed_here[0]]}" if failed_here else None)
            reason = fence_stop or reason or _ancestor_change_reason(report.ancestor_ids) or _path_change_reason(c, cfg)
            if reason is None and report.registered_worktrees is None:
                # No list of the registered checkouts: neither the ancestor protection nor the lookup of checkouts
                # under a candidate can be done, in either direction of containment. A link is only unlinked and never
                # entered, but removing anything on an unknown list is a decision made blind: nothing is removed,
                # unlinked or committed (#901; #858 had exempted links).
                reason = _listing_message(report.registered_unknown, when="start")
            if reason is not None:
                result = "FAILED"
            else:
                # Complete all keep checks for this candidate before any WIP commit.
                # Link candidates are only unlinked, never entered or committed.
                worktrees = []
                try:
                    if not c.link:
                        worktrees = [w for w in report.registered_worktrees
                                     if w.exists() and _contains_worktree(c.path, w)]
                    keep = c.git_keep or _leftover_keep_reason(c, cfg, unknown=False)
                    for w in report.registered_worktrees:
                        if (not c.link and w.exists() and not _same_worktree(w, cfg.repo)
                                and not _same_worktree(w, c.path) and _contains_worktree(w, c.path)):
                            keep = (
                                "candidate is inside a registered worktree; keep it until the whole worktree is removed"
                            )
                            break
                    # Before any work-in-progress commit: is something using a checkout that removing this would
                    # remove? The same rules a release applies, with the lanes' occupancy claims kept until the
                    # candidate is done (#858). All of them are resolved first, so a parent of several checkouts is
                    # kept whole when any one is in use or cannot be checked.
                    in_use = [w for w in worktrees if not _same_worktree(w, cfg.repo)] + ([] if c.link else [c.path])
                    if in_use and not keep:
                        try:
                            guard = worktree_release.RemovalGuard(cfg, in_use, closed_window=True)
                            held.enter_context(guard)
                        except (worktree_release.FenceRefused, store_mod.StoreFenceError) as exc:
                            # The fence refused a path (a record's, translated, or the fence's own error): not an
                            # ordinary kept checkout. The sweep stops after this one.
                            failure = _UseCheckFailed(_use_check_failure(exc))
                            failure.fence = True
                            raise failure from exc
                        except worktree_release.Refused as exc:
                            keep = _in_use_text(exc)
                        except Exception as exc:  # any ordinary error: could not check (#941)
                            raise _UseCheckFailed(_use_check_failure(exc)) from exc
                    keep = keep or _leftover_keep_reason(c, cfg)  # #842 point 4, after the lanes' own reasons
                    for w in worktrees:
                        if keep:
                            break
                        if _same_worktree(w, cfg.repo):
                            keep = "the main repository is never committed or removed"
                            break
                        keep = index_safety.keep_reason(w) or ignored_worktree_keep_reason(w)
                        if keep:
                            break
                        branch = worktree_branch(w)
                        if branch is None:  # #842: Git names a detached HEAD "HEAD"; None is a look that failed
                            keep = "the branch could not be read, so it is not known whether it may be committed"
                            break
                        unsafe_branch = (branch in cfg.default_branches
                                         or branch in _NEVER_AUTO_COMMIT_BRANCHES_SENTINELS)
                        if unsafe_branch and is_dirty_worktree(w):
                            keep = "dirty worktree on a default branch or detached HEAD"
                            break
                        if (branch in _NEVER_AUTO_COMMIT_BRANCHES_SENTINELS
                                and not worktree_head_reachable(w)):
                            keep = ("detached worktree: no branch or tag is known to hold its commit "
                                    "(it could be lost on prune)")
                            break
                    if keep:
                        lines.append(f"  REFUSED (kept) {c.path}: {keep}")
                        guidance = _visibility_guidance(w, keep)
                        if guidance:
                            lines.append(guidance)
                        summary["refused"] = summary.get("refused", 0) + 1
                        continue
                except _UseCheckFailed as exc:
                    reason = str(exc)
                    if exc.fence:
                        fence_stop = reason
                except (OSError, RuntimeError) as exc:
                    reason = f"could not check worktree identity: {exc}"

                refused = False
                for w in worktrees:
                    if reason:
                        break
                    reason = _ancestor_change_reason(report.ancestor_ids) or _path_change_reason(c, cfg)
                    if reason:
                        break
                    if is_dirty_worktree(w):
                        commit = wip_commit_dirty_worktree(w, default_branches=cfg.default_branches)
                        lines.append(commit.message)
                        if commit.refused:
                            refused = True
                            break
                        committed = True
                if refused:
                    summary["refused"] = summary.get("refused", 0) + 1
                    continue
                if reason is None:
                    reason = _ancestor_change_reason(report.ancestor_ids) or _path_change_reason(c, cfg)
                if reason is None:
                    keep = None
                    # #842: a commit hook can make ignored files in any checkout of the candidate (zteam point 1)
                    for w in worktrees:
                        keep = (index_safety.keep_reason(w) or ignored_worktree_keep_reason(w)
                                or is_dirty_worktree(w) and f"{w} changed after the save (a commit hook can do that)")
                        if keep:
                            break
                    if keep:
                        lines.append(f"  REFUSED (kept) {c.path}: {keep}")
                        guidance = _visibility_guidance(w, keep)
                        if guidance:
                            lines.append(guidance)
                        summary["refused"] = summary.get("refused", 0) + 1
                        continue
                if reason is None:
                    # The read-only Git probes above may take time; retain the identity
                    # check immediately before the existing filesystem removal.
                    reason = _ancestor_change_reason(report.ancestor_ids) or _path_change_reason(c, cfg)
                if reason is not None:
                    result = "FAILED"
                else:
                    keep = None
                    removal = None
                    window_error = None
                    try:
                        # The last look, made at the removal: every record again under the lane writers' lock, and
                        # the set of checkouts that this removal takes with it.
                        with guard.final_window() if guard else contextlib.nullcontext():
                            keep = (_checkouts_changed(c, worktrees, cfg)
                                    or _leftover_keep_reason(c, cfg))
                            if keep is None and guard:
                                guard.reread()  # the very last look, after the comparison above
                            if keep is None:
                                unchecked = False  # every check completed; a failure from now on is the delete's own
                                removal = remove_plainly(c.path)
                                result, reason = removal
                    except (worktree_release.FenceRefused, store_mod.StoreFenceError) as exc:
                        # The fence refused a path after the preflight (a checkout registered outside the fence in the
                        # meantime, or a record path that leads outside): nothing after this touches Git or the disk
                        # (no further candidate, no prune). A `Refused` that is only "in use" is handled below.
                        window_error = _use_check_failure(exc)
                        fence_stop = window_error
                    except worktree_release.Refused as exc:
                        if removal is None:
                            keep = _in_use_text(exc)
                        else:
                            window_error = _in_use_text(exc)
                    except _UseCheckFailed as exc:
                        window_error = str(exc)
                        if exc.fence:
                            fence_stop = window_error
                    except Exception as exc:  # any ordinary error at the last look: could not check (#941)
                        if not unchecked and not isinstance(exc, (OSError, ValueError, TypeError)):
                            raise  # from the removal itself, which may have begun: never reported as kept (as before)
                        window_error = _use_check_failure(exc) if unchecked else _exception_text(exc)
                    if window_error is not None:
                        if removal is None:
                            # no result, but the delete had begun (unchecked is off): part of it may be gone
                            result, reason = "FAILED" if unchecked else "stopped", window_error
                            unchecked = True
                        elif result == "stopped":
                            reason = f"{reason}; {window_error}"
                        else:
                            report.apply_failed = True
                            lines.append(f"FAILED: {_scanned_root_relative(c.path, cfg)}: {window_error}")
                    if keep:
                        lines.append(f"  REFUSED (kept) {c.path}: {keep}")
                        summary["refused"] = summary.get("refused", 0) + 1
                        continue
            summary_key = "FAILED" if result == "stopped" else result
            summary[summary_key] = summary.get(summary_key, 0) + 1
            if result == "stopped":
                report.apply_failed = True
                detail = reason or "unknown"
                if worktrees:
                    if committed:
                        detail += "; work was committed before removal"
                    detail += "; git worktree list may still name the checkout until the folder is gone"
                # What is left may hold a store (#1366). After a fence stop nothing more is read: warn without looking.
                if why := "not checked for a team's store" if fence_stop else _leftover_keep_reason(c, cfg):
                    lines.append(f"  FAILED (removal started and stopped, do not remove it by hand) {c.path}: "
                                 f"{detail}. {why}")
                else:
                    stopped.append((c.path, detail))
            if result == "FAILED":
                report.apply_failed = True
                if not unchecked and (why := _leftover_keep_reason(c, cfg)):
                    lines.append(f"  FAILED (partly deleted, do not remove it by hand) {c.path}: {reason}. {why}")
                else:
                    (not_checked if unchecked else failed).append((c.path, reason or "unknown"))
            if fence_stop is not None:
                for later in report.candidates[index + 1:]:
                    summary["FAILED"] = summary.get("FAILED", 0) + 1
                    not_checked.append((later.path, "not looked at: the sweep stopped, the store fence refused a path"))
                break

    finally:
        held.close()

    prune_blocked = None
    if fence_stop is None:
        # Git's prune reads every registration and looks at the path each names, one made after the preflight too (a
        # kept checkout whose record path was refused from its text can be registered meanwhile): the registrations
        # prune will read are fenced, as written, before it runs, whichever way the sweep came here.
        try:
            _fence_registrations(cfg.repo)
        except store_mod.StoreFenceError as exc:
            fence_stop = _use_check_failure(exc)
        except _UseCheckFailed as exc:
            prune_blocked = str(exc)
    if fence_stop is not None:
        # Git's prune (and the listing after it) would read every registration, the one outside the fence too.
        report.apply_failed = True
        lines.append(
            f"FAILED: worktree prune skipped, and the sweep stopped: the store fence refused a path ({fence_stop})")
    elif prune_blocked is not None:
        report.apply_failed = True
        lines.append(f"FAILED: worktree prune skipped: {prune_blocked}")
    else:
        reason = _ancestor_change_reason(report.ancestor_ids)
        if reason is None and report.registered_worktrees is None:
            # Git forgets a checkout whose folder is gone: pruning on an unknown list decides that blind too.
            lines.append(
                f"FAILED: worktree prune skipped: the registered checkouts are unknown ({report.registered_unknown})"
            )
        elif reason is None:
            _run_git(cfg.repo, "worktree", "prune")
            try:
                after, why = _strict_listing(cfg.repo)  # the same strict reading: a failed one is unknown, not a 0
                next_step = _listing_next_step(why) if after is None else ""
            except store_mod.StoreFenceError as exc:
                # A registration outside the fence appeared after the prune: the count is unknown, and the report of
                # what the sweep did is still printed, with the refusal in it.
                after, why = None, f"the store fence refused a path: {exc}"
                next_step = "look at that registration before you run the sweep again"
            if after is None:
                report.apply_failed = True
                lines.append(f"registered worktrees after prune: unknown ({why}); {next_step}")
            else:
                lines.append(f"registered worktrees after prune: {len(after)}")
        else:
            report.apply_failed = True
            lines.append(f"FAILED: worktree prune skipped: {reason}")

    lines.append("removed summary:")
    for key, count in summary.items():
        lines.append(f"  {key}: {count}")
    if failed:
        lines.append(f"FAILED ({len(failed)}) - kept, not removed: janitor never forces a delete. "
                     "Look at each one, then remove it yourself:")
        for path, reason in failed:
            lines.append(f"  {_scanned_root_relative(path, cfg)}: {reason}")
    if stopped:
        lines.append(f"FAILED ({len(stopped)}) - removal started and stopped: part of each folder may already be gone, "
                     "and read-only marks inside it may have been cleared. Do not treat it as whole. Look at what is "
                     "left, starting where it stopped, and save what you need before you remove the rest:")
        for path, reason in stopped:
            lines.append(f"  {_scanned_root_relative(path, cfg)}: {reason}")
    if not_checked:
        # Never "remove it yourself": a folder whose checkout status could not be established may hold a live
        # checkout, and removing it by hand skips the very check that could not be made.
        lines.append(f"FAILED ({len(not_checked)}) - kept, not removed, and not checked: janitor could not establish "
                     "that these items were safe to delete, so do not remove them by hand. Fix the "
                     "cause named for each (for Git: fix Git for this repository), then run the sweep again:")
        for path, reason in not_checked:
            lines.append(f"  {_scanned_root_relative(path, cfg)}: {reason}")
    return "\n".join(store_mod.report_line(line) for line in lines)


NOT_CHECKED = "not checked"  # a report's `registered_unknown` when the list was never asked for
# `why` of a Git that does not know `-z` for `worktree list` (before Git 2.36): the next step is then an upgrade.
_OLD_GIT = "this Git does not know the `-z` form of `git worktree list` that janitor needs (Git 2.36 or newer)"
_UNKNOWN_SWITCH = re.compile(r"unknown (switch|option)\W{0,3}z\b", re.IGNORECASE)


def _one_line(text: str, limit: int = 200) -> str:
    """Git's own words as one short line that cannot start a line of its own or hide a character: a control character,
    a line or paragraph separator or an invisible mark is written out (`\\x1b`, `\\u2028`); it is cut to `limit`."""
    flat = " ".join(store_mod.escape_controls(text).split())
    return flat if len(flat) <= limit else flat[:limit] + "..."


def _listing_next_step(why: str) -> str:
    """What to do about a list of the registered checkouts that could not be had, in words that name the strict form
    janitor reads (`git worktree list --porcelain -z`), not the plain one: it may work where this one does not."""
    if why.startswith(_OLD_GIT):
        return "upgrade Git to 2.36 or newer, which can list the checkouts in the form janitor needs"
    return ("fix Git for this repository: `git worktree list --porcelain -z` (Git 2.36 or newer) must work there; "
            "if it reports dubious ownership for a repository you trust, review the `safe.directory` setting")


def _listing_message(why: str, *, when: str) -> str:
    """One failure text for every place that needs the list of checkouts and could not have it. `when` is where it
    was needed: "start" (the first list, for the whole sweep) or "delete" (the second look made at the removal)."""
    before = " to compare them before the delete" if when == "delete" else ""
    head = "could not list the registered checkouts" + before
    kept = "it was kept" if when == "delete" else "it was kept and nothing was removed"
    return (f"{head} ({why}); {kept}. Git could not list this repository's checkouts, so nothing shows that this "
            f"folder holds none, or lies inside one: {_listing_next_step(why)}, then run the sweep again")


def _listing_failure(why: str) -> "_UseCheckFailed":
    failed = _UseCheckFailed(_listing_message(why, when="delete"))
    failed.why = why  # discovery and the report show this plain reason, each with its own words around it
    return failed


def _split_worktree_records_z(out):
    """Records from `git worktree list --porcelain -z`: NUL ends each field and an empty
    field ends a record, so a path with a newline, U+2028 or any non-ASCII letter is one path, exactly as written.
    Anything that does not look like that output is not guessed at: `_UseCheckFailed`."""
    if isinstance(out, str):  # a stand-in that answers text
        out = out.encode("utf-8", "surrogateescape")
    if not out.endswith(b"\0\0"):
        # Every record ends with an empty field after its last field (git worktree: with -z "the terminator is NUL
        # instead of LF" and the empty line between records becomes an empty field), so complete output ends NUL NUL.
        # Output cut after a field, even after a NUL, is cut short.
        raise _listing_failure("its output is not complete (the last record is not closed)")
    records, in_record = [], False
    for field in out.split(b"\0")[:-1]:
        if field == b"":
            in_record = False
        elif field.startswith(b"worktree "):
            if in_record or len(field) == len(b"worktree "):
                raise _listing_failure("its output could not be read reliably")
            try:
                field[len(b"worktree "):].decode("utf-8")
            except UnicodeDecodeError:
                raise _listing_failure("a checkout path in its output is not valid UTF-8") from None
            records.append([field])
            in_record = True
        elif not in_record:
            raise _listing_failure("its output could not be read reliably")
        else:
            records[-1].append(field)
    if not records:
        raise _listing_failure("its output names no checkout")
    return records


def _parse_worktree_list_z(out) -> list[Path]:
    """The paths of `git worktree list --porcelain -z`, read from the bytes Git wrote: NUL ends every field and an empty
    field ends a record, so a path with a newline, U+2028 or any non-ASCII letter is one path, exactly as written.
    Anything that does not look like that output is not guessed at: `_UseCheckFailed`."""
    return [Path(record[0][len(b"worktree "):].decode("utf-8")) for record in _split_worktree_records_z(out)]


def _registered_worktrees_listed(repo: Path) -> list[Path]:
    """Git's list of registered worktrees, or `_UseCheckFailed` when it could not be had or read reliably.
    The text reader (`get_registered_worktrees`) answers `[]` for a failed listing and reads text as
    UTF-8; a list that reads either as "none registered" would hide a checkout. This one reads bytes with NUL
    boundaries (`-z`), and every caller, the first list and the later ones, goes by it. Its reason is one line:
    Git's own words are cut and any control character is written out. Under a fence, Git's own registration files
    are fenced first (`_fence_registrations`): Git's listing looks at every path they name."""
    _fence_registrations(repo)
    try:
        rc, out, err = _run_git_checked(repo, "worktree", "list", "--porcelain", "-z", raw=True)
    except (OSError, subprocess.SubprocessError) as exc:  # Git is there but could not be run
        raise _listing_failure(f"git could not be run: {_one_line(_exception_text(exc))}") from exc
    if rc is None or rc != 0:
        if isinstance(err, bytes):
            err = err.decode("utf-8", "replace")
        if rc is None:
            why = "git is not resolvable"
        elif rc == 129 and _UNKNOWN_SWITCH.search(err):  # Git's usage error for an option it does not have
            why = f"{_OLD_GIT} (rc={rc})"
        else:
            why = f"git worktree list failed, rc={rc}: {_one_line(err)}"
        raise _listing_failure(why)
    paths = _parse_worktree_list_z(out)
    # Fenced at the source: under AGENTTALK_STORE_FENCE every reading of the registered checkouts, the first and every
    # later one (the report, the sweep's last look, release), refuses a path outside the fence before the caller does
    # anything with it (a stat, a containment check, a probe). A checkout registered outside after an earlier reading is
    # caught here, not only by a check made once at the start.
    for path in paths:
        store_mod.check_folder_fence(path)
    return paths


def _fully_qualified(text: str, *, windows: bool = os.name == "nt") -> bool:
    """Whether a path names one place whatever folder and drive the program reading it is in, by the same rule on every
    Python (the running Python's `isabs` called `\\x` and `/x` absolute on Windows before 3.13). Windows: a drive with
    a root (`C:\\x`, `C:/x`) or a UNC share (`\\\\server\\share\\x`); the `\\\\?\\` and `\\\\.\\` forms are refused, and
    so are `C:x`, `\\x`, `/x` and any relative path. POSIX: a leading `/`. A lexical test only."""
    if not windows:
        return text.startswith("/")
    if text[:2] in ("\\\\", "//", "\\/", "/\\") and text[2:3] in ("?", "."):
        return False  # the extended and device forms
    drive, tail = ntpath.splitdrive(text)
    if drive[:1] in ("\\", "/"):  # a UNC share: it must name a server and a share
        return len([part for part in drive.replace("/", "\\").split("\\") if part]) >= 2
    return bool(drive) and tail[:1] in ("\\", "/")


def _fence_registrations(repo: Path) -> None:
    """Under AGENTTALK_STORE_FENCE: refuse (`StoreFenceError`) a checkout registered to `repo` outside the fence, read
    from Git's own files (`<common Git folder>/worktrees/<name>/gitdir`), BEFORE Git is asked for anything it builds
    from every registration: its list of checkouts, the prune, a removal. Each reads every one of those files and looks
    at the path it names (is its `.git` still there?), so a checkout registered outside after an earlier reading would
    be looked at by Git itself. The one check for every caller (the sweep, the report, release and the janitor
    command's fence check).

    No file outside the fence is read, written, removed or backed up here, the Git files included: each path (the
    `.git` file or folder, `commondir` and the folder it names, the `worktrees` folder, each entry folder and its
    `gitdir` file, and the checkout each names with its `.git`) is fenced BEFORE anything reads it. A path outside as
    written is refused from its text alone; a path inside goes through the fence's own check, which follows a link
    before it refuses one that leads out (#913; that reads folder metadata, never contents), so a link or junction
    among Git's files that leads outside is refused, and what it leads to is never read.
    A `gitdir` that names a relative path is refused as it is: Git versions read it from different folders.
    An entry Git drops without a look (no `gitdir` file, or an empty one) is passed over. A file that cannot be read
    or names a path with a NUL, keeps the list untrusted (`_UseCheckFailed`). Outside a fence nothing is done."""
    allowed = store_mod._fence()
    if allowed is None:
        return
    from . import worktree_release  # imported here: that module imports this one

    def fenced(path: Path) -> Path:
        if worktree_release._outside_as_written(path):
            store_mod._refuse(path, Path(os.path.abspath(path)), allowed)
        store_mod.check_folder_fence(path)
        return path

    def text_of(file: Path) -> str:  # `file` is fenced by the caller
        data = file.read_bytes().strip()
        if b"\0" in data:  # a path with a NUL cannot be looked at: the list is not reliable (#928)
            raise _listing_failure(f"the registration file {file} names a path with a NUL character")
        try:
            return data.decode("utf-8")
        except UnicodeDecodeError:
            store_mod._refuse(file, file, allowed, why="unplaced")
            raise  # not reached: `_refuse` raises

    def named_by(text: str, base: Path) -> Path:  # the path a Git file names, relative to `base` if so
        return Path(os.path.abspath(os.path.join(base, text)))

    try:
        dot_git = fenced(repo / ".git")
        if dot_git.is_file():  # `repo` is itself a linked checkout: `gitdir: <its Git folder>`
            git_dir = fenced(named_by(text_of(dot_git).removeprefix("gitdir:").strip(), repo))
        elif dot_git.is_dir():
            git_dir = dot_git
        else:
            return  # no Git folder of its own: Git has no registrations of this folder to read
        commondir = fenced(git_dir / "commondir")
        common = fenced(named_by(text_of(commondir), git_dir)) if commondir.is_file() else git_dir
        admin = fenced(common / "worktrees")
        if not admin.is_dir():
            return
        with os.scandir(admin) as listing:
            entries = sorted((Path(entry.path) for entry in listing), key=lambda p: p.name)
        for entry_path in entries:
            gitdir_file = fenced(fenced(entry_path) / "gitdir")  # the entry, then its file: a link is refused here
            named = text_of(gitdir_file) if gitdir_file.is_file() else ""
            if not named:
                continue
            if not _fully_qualified(named):
                # Git versions read a relative `gitdir` from different folders (the folder Git runs in, or this
                # entry's), and one with a root but no drive from whatever drive is current, so no one place can be
                # checked for it: refused as it is (the maintainers' lead, 2026-11-25).
                store_mod.refuse_unplaced(
                    f"the registration {gitdir_file}, whose gitdir is a relative path or has no drive ({named})")
            gitdir = Path(os.path.abspath(named))
            fenced(gitdir.parent)  # the checkout folder as Git lists it
            fenced(gitdir)  # and the `.git` in it that Git looks at
    except OSError as exc:
        raise _listing_failure(f"Git's registration files could not be read: {_os_error_text(exc)}") from exc


def _checkouts_changed(c: Candidate, worktrees: list[Path], cfg: JanitorConfig) -> str | None:
    """Why `c` must be kept because the registered checkouts under it are no longer the ones that were checked (one
    was added, or one is gone), or None. A candidate that held none is looked at again too: a checkout can be
    registered under a plain folder after the report was made. A link is only unlinked and is not looked at."""
    if c.link:
        return None
    now = [w for w in _registered_worktrees_listed(cfg.repo) if w.exists() and _contains_worktree(c.path, w)]
    if len(now) != len(worktrees) or not all(any(_same_worktree(w, x) for x in worktrees) for w in now):
        return "the registered checkouts under it changed while it was being checked; run the sweep again"
    return None
