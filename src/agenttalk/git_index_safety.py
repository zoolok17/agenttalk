"""Read-only checks for work that status and parent WIP commits can miss."""

from dataclasses import dataclass
import ntpath
import os
from pathlib import Path
import re
import stat
import subprocess  # nosec B404

from agenttalk import printed_commands as pc

HIDDEN = (
    "Git is skipping checks on tracked files; save or inspect them before clearing assume-unchanged or skip-worktree"
)
UNKNOWN = "could not check whether Git is hiding tracked files"
SUBMODULE = (
    "checkout contains a materialized submodule; save its work separately and remove or deinitialize it "
    "yourself before retrying"
)
SUBMODULE_UNKNOWN = "could not check whether this checkout contains a materialized submodule"
SUBMODULE_NOT_CLEAN = "a submodule is not verifiably clean; inspect its files and Git index"
# The variables that make Git work on another repository (or index) than the one agenttalk names with `-C` (#942).
GIT_REPOSITORY_OVERRIDES = ("GIT_DIR", "GIT_WORK_TREE", "GIT_COMMON_DIR", "GIT_INDEX_FILE",
                            "GIT_OBJECT_DIRECTORY", "GIT_ALTERNATE_OBJECT_DIRECTORIES")


def original_objects_env(env=None):
    """Keep Git from reading grafts, including in child Git processes."""
    result = dict(os.environ if env is None else env)
    # The null device is not a directory, so no graft file can exist beneath it.
    result["GIT_GRAFT_FILE"] = os.path.join(os.devnull, "agenttalk-grafts")
    return result


def git_repository_override(environ=os.environ) -> str | None:
    """The first of them that is present (even when empty: Git then fails or reads another place), or None."""
    return next((name for name in GIT_REPOSITORY_OVERRIDES if name in environ), None)


def git_override_text(name: str) -> str:  # why nothing was done; it names the variable only, never its value
    return (f"{name} is set, so Git would work on the repository it names instead of the store's own; nothing was "
            f"read or changed. Git sets it for commands run from its hooks: run agenttalk outside the hook, or clear "
            f"{name}, then try again")


STORE_WITHOUT_REPOSITORY = (
    "the store folder has no Git repository of its own: Git finds another one above it, and this command would prune "
    "and count that repository's checkout registrations as the store's; nothing was read or changed. Give the store "
    "folder its own repository (git init in it), or move the store to the top of its repository, then try again "
    "(lane assign, deliver and abandon still work in such a store)")
STORE_REPOSITORY_UNKNOWN = (
    "could not establish that the store folder has a Git repository of its own: Git gave no usable top level for it "
    "(a bare repository above it, or Git did not answer); nothing was read or changed. Give the store folder its own "
    "repository (git init in it), then try again")


def status_args(untracked: str = "normal") -> list[str]:
    """The one `git status` for a cleanliness decision. A file-system monitor named in the checkout's own settings
    (`core.fsmonitor`) can answer "nothing changed" for a real edit, and Git starts that program while it reads, so
    it is turned off, and so is the untracked cache (#797). `untracked` is the policy: "no" (tracked work only: a lane
    checkout, where a submodule's untracked files are left out too), "normal" or "all"."""
    if untracked not in {"no", "normal", "all"}:
        raise ValueError("unsupported untracked policy")
    return [
        "-c",
        "core.fsmonitor=false",
        "-c",
        "core.untrackedCache=false",
        "status",
        "--porcelain",
        f"--untracked-files={untracked}",
        "--ignore-submodules=untracked" if untracked == "no" else "--ignore-submodules=none",
    ]


STATUS_ARGS = status_args("normal")


@dataclass(frozen=True)
class Inspection:
    state: str
    reason: str | None = None


def _checkout_root(root, *, env=None):
    override = git_repository_override(os.environ if env is None else env)
    if override is not None:
        raise ValueError(git_override_text(override))
    command = [
        "git",
        "-C",
        str(root),
        "--no-replace-objects",
        "-c",
        "core.useReplaceRefs=false",
        "rev-parse",
        "--show-toplevel",
    ]
    # Fixed read-only Git command, with no shell or user-selected operation.
    result = subprocess.run(command, capture_output=True, timeout=15, env=original_objects_env(env))  # noqa: S603  # nosec B603
    if result.returncode != 0 or not isinstance(result.stdout, bytes) or not result.stdout.endswith(b"\n"):
        raise ValueError("checkout root read failed")
    raw = result.stdout[:-1]
    name = os.fsdecode(raw)
    checkout = Path(name)
    if not raw or b"\0" in raw or os.fsencode(name) != raw or not checkout.is_absolute():
        raise ValueError("invalid checkout root")
    return checkout


def _git_says_no_repository(root) -> bool:
    """True only for Git's own discovery diagnostic: the FIRST line of its answer (asked in English) is "fatal: not a
    git repository (or any ...)". Other errors quote paths, which can say anything: words elsewhere do not count."""
    env = {**os.environ, "LC_ALL": "C", "LANGUAGE": "C"}
    command = ["git", "-C", str(root), "rev-parse", "--git-dir"]
    # Fixed read-only Git command, with no shell or user-selected operation.
    result = subprocess.run(command, capture_output=True, timeout=15, env=env)  # noqa: S603  # nosec B603
    first = (result.stderr.splitlines() or [b""])[0].lower()
    return result.returncode == 128 and first.startswith(b"fatal: not a git repository (or any")


def store_repository_text(root) -> str | None:
    """Why the repository Git finds from the store folder `root` is not the store's own (#946), or None: its top
    level is the store folder, or Git itself answers "not a git repository" (nothing to confuse). A linked worktree
    passes: its `.git` is a file, but Git's top level is still the folder. Every other failure gives the second text,
    never "the store owns it": a bare repository above (Git finds it but has no work tree), Git that cannot be
    started or does not answer in time, an answer that cannot be read."""
    try:
        try:
            return None if os.path.samefile(_checkout_root(root), root) else STORE_WITHOUT_REPOSITORY
        except ValueError:  # no usable top level: only Git's own "not a git repository" means no repository here
            return None if _git_says_no_repository(root) else STORE_REPOSITORY_UNKNOWN
    except (OSError, subprocess.SubprocessError):
        return STORE_REPOSITORY_UNKNOWN


def _records(root, option, *, env=None):
    override = git_repository_override(os.environ if env is None else env)
    if override is not None:
        raise ValueError(git_override_text(override))
    command = [
        "git",
        "-C",
        str(root),
        "--no-replace-objects",
        "-c",
        "core.useReplaceRefs=false",
        # #797: `ls-files` would start a file-system monitor the checkout's settings name; its flags do not need one.
        "-c",
        "core.fsmonitor=false",
        "ls-files",
        "--cached",
        option,
        "-z",
        "--full-name",
    ]
    # Fixed read-only Git command, with no shell or user-selected operation.
    result = subprocess.run(  # noqa: S603  # nosec B603
        command,
        capture_output=True,
        timeout=15,
        env=original_objects_env(env),
    )
    if result.returncode != 0 or not isinstance(result.stdout, bytes):
        raise ValueError("index read failed")
    output = result.stdout
    if not output:
        return []
    if not output.endswith(b"\0"):
        raise ValueError("incomplete index listing")
    return output[:-1].split(b"\0")


def _path(raw):
    """A path from Git's index, relative to the checkout. On Windows a drive (`C:x`), a leading backslash or any `:`
    cannot be a plain relative name; on Linux and macOS `C:x` and `\\x` are legal file names (#797)."""
    name = os.fsdecode(raw)
    windows = os.name == "nt"
    if (
        os.fsencode(name) != raw
        or not name
        or name.startswith("/")
        or (windows and (ntpath.splitdrive(name)[0] or name.startswith("\\") or ":" in name))
    ):
        raise ValueError("invalid index path")
    parts = re.split(r"[\\/]" if os.name == "nt" else "/", name)
    if any(part in {"", ".", ".."} for part in parts):
        raise ValueError("escaping index path")
    return Path(*parts)


def _plain_directory(info):
    return (
        stat.S_ISDIR(info.st_mode)
        and not stat.S_ISLNK(info.st_mode)
        and not (getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT)
    )


def _entry(root, relative):
    """Absence is safe only below verified plain directory prefixes."""
    current = Path(root)
    if not _plain_directory(os.lstat(current)):
        raise ValueError("uncertain checkout root")
    parts = relative.parts
    for number, part in enumerate(parts):
        current = current / part
        try:
            info = os.lstat(current)
        except FileNotFoundError:
            # Every earlier prefix was proved to be a real directory. In particular,
            # Windows WinError 3 below a plain file cannot reach this exception.
            return None
        if number == len(parts) - 1:
            return info
        if not _plain_directory(info):
            raise ValueError("uncertain index path ancestry")
    raise ValueError("empty index path")


def check_hidden_index(root, *, env=None, _root_verified=False) -> Inspection:
    try:
        root = Path(root) if _root_verified else _checkout_root(root, env=env)
        hidden = False
        for record in _records(root, "-v", env=env):
            if len(record) < 3 or record[1:2] != b" " or record[:1] not in [bytes([c]) for c in b"HSMRCK?hsmrck"]:
                raise ValueError("invalid index tag")
            tag, path = record[:1], _path(record[2:])
            if tag in [bytes([c]) for c in b"hsmrck"]:
                hidden = True
            elif tag == b"S" and _entry(root, path) is not None:
                hidden = True
        return Inspection("hidden", HIDDEN) if hidden else Inspection("safe")
    except (OSError, ValueError, UnicodeError, subprocess.TimeoutExpired):
        return Inspection("unverifiable", UNKNOWN)


def check_materialized_submodules(root) -> Inspection:
    try:
        root = _checkout_root(root)
        hidden = False
        for record in _records(root, "--stage"):
            header, separator, raw = record.partition(b"\t")
            if not separator or not re.fullmatch(
                rb"(?:100644|100755|120000|160000) [0-9a-f]{40}(?:[0-9a-f]{24})? [0-3]", header
            ):
                raise ValueError("invalid staged index record")
            path = _path(raw)
            if not header.startswith(b"160000 "):
                continue
            info = _entry(root, path)
            if info is None:
                continue
            if not _plain_directory(info):
                hidden = True
            else:
                with os.scandir(Path(root) / path) as entries:
                    if next(entries, None) is not None:
                        hidden = True
        return Inspection("hidden", SUBMODULE) if hidden else Inspection("safe")
    except (OSError, ValueError, UnicodeError, subprocess.TimeoutExpired):
        return Inspection("unverifiable", SUBMODULE_UNKNOWN)


def check_close_submodules(root, *, env=None, _root_verified=False) -> Inspection:
    """Check nested indexes and refuse content in uninitialized submodules."""
    try:
        pending = [Path(root) if _root_verified else _checkout_root(root, env=env)]
        while pending:
            checkout = pending.pop()
            for record in _records(checkout, "--stage", env=env):
                header, separator, raw = record.partition(b"\t")
                if not separator or not re.fullmatch(
                    rb"(?:100644|100755|120000|160000) [0-9a-f]{40}(?:[0-9a-f]{24})? [0-3]", header
                ):
                    raise ValueError("invalid staged index record")
                relative = _path(raw)
                if not header.startswith(b"160000 "):
                    continue
                info = _entry(checkout, relative)
                if info is None:
                    continue
                if not _plain_directory(info):
                    return Inspection("hidden", SUBMODULE_NOT_CLEAN)
                folder = checkout / relative
                try:
                    metadata = os.lstat(folder / ".git")
                except FileNotFoundError:
                    with os.scandir(folder) as entries:
                        if next(entries, None) is not None:
                            return Inspection("hidden", SUBMODULE_NOT_CLEAN)
                    continue
                if stat.S_ISLNK(metadata.st_mode) or (
                    getattr(metadata, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
                ):
                    raise ValueError("uncertain submodule metadata")
                if not (stat.S_ISREG(metadata.st_mode) or stat.S_ISDIR(metadata.st_mode)):
                    raise ValueError("invalid submodule metadata")
                if not os.path.samefile(_checkout_root(folder, env=env), folder):
                    raise ValueError("submodule is not its own checkout")
                if check_hidden_index(folder, env=env).state != "safe":
                    return Inspection("hidden", SUBMODULE_NOT_CLEAN)
                # Fixed read-only Git command, with no shell or user-selected operation.
                result = subprocess.run(  # noqa: S603,S607  # nosec B603 B607
                    ["git", "-C", str(folder), "--no-replace-objects", "-c", "core.useReplaceRefs=false", *STATUS_ARGS],
                    capture_output=True,
                    timeout=15,
                    env=original_objects_env(env),
                )
                if result.returncode != 0 or not isinstance(result.stdout, bytes):
                    raise ValueError("submodule status failed")
                if result.stdout:
                    return Inspection("hidden", SUBMODULE_NOT_CLEAN)
                pending.append(folder)
        return Inspection("safe")
    except (OSError, ValueError, UnicodeError, subprocess.TimeoutExpired):
        return Inspection("unverifiable", SUBMODULE_NOT_CLEAN)


def keep_reason(root) -> str | None:
    flags = check_hidden_index(root)
    return flags.reason or check_materialized_submodules(root).reason


def inspection_guidance(folder, *, uncertain=False) -> str:
    try:
        folder = _checkout_root(folder)
    except (OSError, ValueError, UnicodeError, subprocess.TimeoutExpired):
        templates = ["git -C {folder} rev-parse --show-toplevel"]
        uncertain = True
    else:
        templates = ["git -C {folder} ls-files -v"]
    if not uncertain:
        templates += [
            "git -C {folder} update-index --no-assume-unchanged -- <file>",
            "git -C {folder} update-index --no-skip-worktree -- <file>",
        ]
    commands, note = pc.cmds(
        templates,
        folder=str(folder),
        shown_limit=pc.PATH_SHOWN_MAX_CHARACTERS,
        source="is the local folder being inspected",
        lookup="use the full checkout path from this operation; select a file only after inspection",
    )
    text = (
        f"Checkout folder: {pc.line(str(folder))}. First save or inspect the work. "
        "List the files: lowercase tags mean assume-unchanged, "
        "and S means skip-worktree. "
    )
    if not uncertain:
        text += "Lowercase s means both. Clear only the flag you have inspected, then retry. "
    if "--show-toplevel" in templates[0]:
        text += "Resolve the checkout top-level first, then use that folder to inspect the index. "
    text += "Replace the placeholders before running a template. " + "; ".join(f"`{command}`" for command in commands)
    return text + (f" ({note})" if note else "")
