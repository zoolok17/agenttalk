"""#842 + #856 (B, plan round 7 with zteam's six points): the janitor keeps what Git does not track.

- Point 2: after its own commits it looks at ignored files again, in every checkout of the candidate (a commit hook can
  make new ones, also in another checkout); before them it refuses a file whose staged version `git add -A` would lose.
- Point 4 and zteam's point 3: a folder in `.worktrees` that Git does not list and that has no `.git` is kept, and so
  is `.worktrees` itself when a setting selects it as a whole.
- #856: the work-in-progress save reads Git's answers as UTF-8; an answer that cannot be read refuses.

Real Git in throwaway repositories.
"""

import subprocess
import tempfile
from pathlib import Path

import pytest

from agenttalk import git_index_safety as index_safety
from agenttalk import janitor
from test_janitor import _git, _init_repo

HOOK_NOTES = "hook-notes.log"
STAGED = "staged version"  # point 2: "a file has a staged version and newer changes that are not staged; ..."
NO_GIT = "has no .git file"  # point 4: "a folder in .worktrees that has no .git file and that Git does not list; ..."


@pytest.fixture
def cfg(tmp_path, monkeypatch):
    (tmp_path / "temp").mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path / "temp"))  # the sweep also looks at the temporary folder
    repo = tmp_path / "repo"
    _init_repo(repo)
    (repo / ".git/info/exclude").write_text(".agenttalk/\n.env\n*.log\n", encoding="utf-8")
    (repo / ".worktrees").mkdir()
    return janitor.JanitorConfig.load(repo)


def _show(folder: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["git", "-C", str(folder), *args], capture_output=True, text=True, check=False)


def _hook(repo: Path, body: str) -> None:
    hook = repo / ".git" / "hooks" / "pre-commit"
    hook.parent.mkdir(parents=True, exist_ok=True)
    hook.write_text("#!/bin/sh\n" + body, encoding="utf-8", newline="\n")
    hook.chmod(0o755)


def _checkout(repo: Path, folder: Path, branch: str) -> Path:
    _git(repo, "worktree", "add", "-qb", branch, str(folder))
    (folder / "wip.txt").write_text("unsaved work\n", encoding="utf-8")  # dirty: the sweep commits it first
    return folder


# --- point 2: a commit hook that makes an ignored file ------------------------------------------------------------


def test_842_point_2_an_ignored_file_a_commit_hook_makes_keeps_the_checkout(cfg):
    wt = _checkout(cfg.repo, cfg.repo / ".worktrees" / "left", "left")
    _hook(cfg.repo, f"echo 'made by the hook' > {HOOK_NOTES}\n")

    text = janitor.apply(cfg, janitor.build_report(cfg))

    assert (wt / HOOK_NOTES).read_text(encoding="utf-8").strip() == "made by the hook", text
    assert "REFUSED (kept)" in text and HOOK_NOTES in text, text


def test_842_zteam_1_the_look_after_the_commits_covers_every_checkout_of_the_candidate(cfg, tmp_path):
    """Two unused checkouts in one task folder. The commit hook of the second writes an ignored file into the first,
    whose own look after its commit has already passed: only a look at all of them after all commits sees it."""
    cfg.scratch_root, cfg.keep_days = tmp_path / "scratch", 0
    task = cfg.scratch_root / "agent" / "task"
    task.mkdir(parents=True)
    first, second = _checkout(cfg.repo, task / "one", "one"), _checkout(cfg.repo, task / "two", "two")
    _hook(cfg.repo, (  # the first commit only leaves a mark; the second writes into the other checkout
        f'if [ -f ../hook-ran ]; then for d in ../one ../two; do [ "$d" = "../$(basename "$PWD")" ] || '
        f'echo "made by the hook" > "$d/{HOOK_NOTES}"; done; fi\ntouch ../hook-ran\n'))

    text = janitor.apply(cfg, janitor.build_report(cfg))

    made = [folder / HOOK_NOTES for folder in (first, second) if (folder / HOOK_NOTES).exists()]
    assert (task / "hook-ran").exists() and len(made) == 1, text  # both commits ran, and one file was made
    assert made[0].read_text(encoding="utf-8").strip() == "made by the hook", text
    assert first.is_dir() and second.is_dir() and HOOK_NOTES in text, text


# --- point 2 and zteam's point 2: a staged version that `git add -A` would lose -----------------------------------


@pytest.mark.parametrize("state", ["MM", "AM", "AD", "MD"])
def test_842_point_2_a_staged_version_with_other_changes_is_never_overwritten(cfg, state):
    """The first letter is a staged change, the second a different unstaged one (zteam: a deletion on disk counts
    too). `git add -A` would replace the staged version, which then lives only as an unreachable object."""
    wt = cfg.repo / ".worktrees" / "left"
    _git(cfg.repo, "worktree", "add", "-qb", "left", str(wt))
    name = "tracked.txt" if state.startswith("M") else "new.txt"
    (wt / name).write_text("v1\n", encoding="utf-8")
    _git(wt, "add", name)
    if state.endswith("M"):
        (wt / name).write_text("v2\n", encoding="utf-8")
    else:
        (wt / name).unlink()
    assert _show(wt, "status", "--porcelain").stdout.startswith(f"{state} "), _show(wt, "status", "--porcelain")

    result = janitor.wip_commit_dirty_worktree(wt, default_branches=["master"])

    assert _show(wt, "show", f":{name}").stdout == "v1\n", result.message  # the staged version is still in the index
    assert "wip:" not in _show(wt, "log", "-1", "--format=%s").stdout  # nothing was committed
    assert result.refused is True and STAGED in result.message, result.message


def test_842_point_2_the_sweep_keeps_a_checkout_with_a_staged_version_it_would_lose(cfg):
    wt = cfg.repo / ".worktrees" / "left"
    _git(cfg.repo, "worktree", "add", "-qb", "left", str(wt))
    (wt / "tracked.txt").write_text("v1\n", encoding="utf-8")
    _git(wt, "add", "tracked.txt")
    (wt / "tracked.txt").write_text("v2\n", encoding="utf-8")

    text = janitor.apply(cfg, janitor.build_report(cfg))

    assert wt.is_dir() and _show(wt, "show", ":tracked.txt").stdout == "v1\n", text
    assert STAGED in text, text


# --- point 4 and zteam's point 3: `.worktrees` ---------------------------------------------------------------------


@pytest.mark.parametrize("apply", [False, True], ids=["preview", "apply"])
def test_842_point_4_a_folder_in_worktrees_with_no_git_that_git_does_not_list_is_kept(cfg, apply):
    half = cfg.repo / ".worktrees" / "half"
    half.mkdir()
    (half / "notes.txt").write_text("only copy", encoding="utf-8")

    report = janitor.build_report(cfg)
    text = janitor.apply(cfg, report) if apply else janitor.format_report(report, cfg, apply=False)

    assert (half / "notes.txt").read_text(encoding="utf-8") == "only copy", text
    assert NO_GIT in text, text


@pytest.mark.parametrize(
    "settings",
    [{"repo_dir_families": [".work*"]}, {"root": ".worktrees"}],
    ids=["a-family-names-worktrees", "scratch-root-is-worktrees"],
)
def test_842_zteam_3_no_setting_takes_worktrees_or_a_folder_in_it_that_git_does_not_list(cfg, settings):
    """A setting such as `.work*` selects `.worktrees` as a whole; it is protected, so point 4 is still asked."""
    kept = cfg.repo / ".worktrees" / "half" / "task" / "notes.txt"
    kept.parent.mkdir(parents=True)
    kept.write_text("only copy", encoding="utf-8")
    if "root" in settings:
        cfg.scratch_root, cfg.keep_days = cfg.repo / settings["root"], 0
    cfg.repo_dir_families = settings.get("repo_dir_families", cfg.repo_dir_families)

    text = janitor.apply(cfg, janitor.build_report(cfg))

    assert (cfg.repo / ".worktrees").is_dir(), text
    assert kept.read_text(encoding="utf-8") == "only copy", text


def test_842_zteam_3_worktrees_itself_is_kept_when_it_also_holds_a_clean_checkout(cfg):
    """The folder walk finds the checkout inside, so only the rule for `.worktrees` itself keeps the unknown folder (the
    clean checkout is a candidate of its own and goes, as before)."""
    clean = cfg.repo / ".worktrees" / "clean"
    _git(cfg.repo, "worktree", "add", "-qb", "clean", str(clean))
    kept = cfg.repo / ".worktrees" / "half" / "notes.txt"
    kept.parent.mkdir()
    kept.write_text("only copy", encoding="utf-8")
    cfg.repo_dir_families = [".work*"]

    text = janitor.apply(cfg, janitor.build_report(cfg))

    assert kept.read_text(encoding="utf-8") == "only copy", text
    assert ".worktrees itself is never removed whole" in text, text


@pytest.mark.parametrize("answer", ["M\n", "MM\n", "XY file.txt\n", "?? \n", "?? file\0MM other\n", "?? wip.txt",
                                    "   both-blank.txt\n", "?? a.txt\n\nMM b.txt\n", "!! ignored.txt\n",
                                    "?M odd.txt\n"])
def test_842_point_2_a_successful_status_line_in_the_wrong_form_refuses_the_save(cfg, monkeypatch, answer):
    """Fix rounds 1 and 2: only newline-ended `XY <path>` lines that this status can give are understood (no NUL, no
    empty line, no unterminated last line); any other successful answer could hide a staged version."""
    wt = _checkout(cfg.repo, cfg.repo / ".worktrees" / "odd", "odd")
    asked = _fake_status_once(monkeypatch, answer)
    result = janitor.wip_commit_dirty_worktree(wt, default_branches=cfg.default_branches)
    assert result.refused is True and "not in the expected form" in result.message, result.message
    assert ("add", "-A") not in asked, asked


def test_842_point_2_a_rename_line_is_in_the_expected_form(cfg, monkeypatch):
    """The control: `R  old -> new` is what a staged rename looks like, and the save goes on."""
    wt = _checkout(cfg.repo, cfg.repo / ".worktrees" / "renamed", "renamed")
    asked = _fake_status_once(monkeypatch, "R  old.txt -> new.txt\n?? wip.txt\n")
    result = janitor.wip_commit_dirty_worktree(wt, default_branches=cfg.default_branches)
    assert result.refused is False and ("add", "-A") in asked, result.message


def _fake_status_once(monkeypatch, answer: str) -> list:
    """The first status the save asks gets `answer` (a successful one); every other Git call is real."""
    real, asked = janitor._run_git_checked, []

    def run(repo, *args, **kwargs):
        asked.append(args)
        if list(args) == index_safety.STATUS_ARGS and asked.count(args) == 1:
            return 0, answer, ""
        return real(repo, *args, **kwargs)

    monkeypatch.setattr(janitor, "_run_git_checked", run)
    return asked


@pytest.mark.parametrize("state", ["TM", "TD"])
def test_842_point_2_a_staged_type_change_with_other_changes_is_never_overwritten(cfg, state):
    """Fix round 2: a tracked symbolic link replaced by a regular file and staged (T), then changed again. The link is
    made in Git's index only (mode 120000), so no Windows privilege is needed to make one on disk."""
    wt = cfg.repo / ".worktrees" / "typed"
    _git(cfg.repo, "worktree", "add", "-qb", "typed", str(wt))
    blob = subprocess.run(["git", "-C", str(wt), "hash-object", "-w", "--stdin"], input="tracked.txt",
                          capture_output=True, text=True, check=True).stdout.strip()
    _git(wt, "update-index", "--add", "--cacheinfo", f"120000,{blob},link")
    _git(wt, "commit", "-qm", "a link")
    (wt / "link").write_text("v1\n", encoding="utf-8")
    _git(wt, "rm", "-q", "--cached", "link")
    _git(wt, "add", "link")  # a regular file now: the staged type change
    if state.endswith("M"):
        (wt / "link").write_text("v2\n", encoding="utf-8")
    else:
        (wt / "link").unlink()
    assert _show(wt, "status", "--porcelain").stdout.startswith(f"{state} link"), _show(wt, "status", "--porcelain")

    result = janitor.wip_commit_dirty_worktree(wt, default_branches=["master"])

    assert _show(wt, "show", ":link").stdout == "v1\n", result.message  # the staged version is still in the index
    assert "wip:" not in _show(wt, "log", "-1", "--format=%s").stdout
    assert result.refused is True and STAGED in result.message, result.message


@pytest.mark.parametrize("state", ["MT", "AT"])
def test_842_point_2_an_unstaged_type_change_over_a_staged_version_is_never_overwritten(cfg, state):
    """Fix round 3: a link staged in Git's index (M: new contents; A: a new file), then a regular file on disk in its
    place, which Git reads as an unstaged type change (`core.symlinks` on). No Windows privilege is needed."""
    wt = cfg.repo / ".worktrees" / "typed"
    _git(cfg.repo, "worktree", "add", "-qb", "typed", str(wt))
    _git(wt, "config", "core.symlinks", "true")
    name = "link" if state == "MT" else "newlink"
    if state == "MT":
        _git(wt, "update-index", "--add", "--cacheinfo", f"120000,{_blob(wt, 'old-target')},link")
        _git(wt, "commit", "-qm", "a link")
    _git(wt, "update-index", "--add", "--cacheinfo", f"120000,{_blob(wt, 'staged-target')},{name}")
    (wt / name).write_text("a regular file\n", encoding="utf-8")
    assert _show(wt, "status", "--porcelain").stdout.startswith(f"{state} {name}"), _show(wt, "status", "--porcelain")

    result = janitor.wip_commit_dirty_worktree(wt, default_branches=["master"])

    assert _show(wt, "show", f":{name}").stdout == "staged-target", result.message  # the staged link survives
    assert "wip:" not in _show(wt, "log", "-1", "--format=%s").stdout
    assert result.refused is True and STAGED in result.message, result.message


def test_842_point_2_an_unresolved_merge_is_never_marked_resolved(cfg):
    """Fix round 3: `git add -A` on a conflict (UU) would stage the file with its conflict markers as resolved."""
    wt = cfg.repo / ".worktrees" / "merging"
    _git(cfg.repo, "worktree", "add", "-qb", "merging", str(wt))
    for branch, text in (("merging", "base\n"), ("other", "theirs\n"), ("merging", "ours\n")):
        _git(wt, "checkout", "-q", "-B" if branch == "other" else "--no-guess", branch)  # other: from the base commit
        (wt / "both.txt").write_text(text, encoding="utf-8")
        _git(wt, "add", "both.txt")
        _git(wt, "commit", "-qm", text.strip())
    _show(wt, "merge", "-q", "other")  # fails: both sides changed the line
    assert _show(wt, "status", "--porcelain").stdout.startswith("UU both.txt"), _show(wt, "status", "--porcelain")

    result = janitor.wip_commit_dirty_worktree(wt, default_branches=["master"])

    assert _show(wt, "ls-files", "-u").stdout.strip(), result.message  # still unmerged: nothing marked it resolved
    assert result.refused is True and "unresolved merge" in result.message, result.message


def _blob(folder: Path, text: str) -> str:
    return subprocess.run(["git", "-C", str(folder), "hash-object", "-w", "--stdin"], input=text, capture_output=True,
                          text=True, check=True).stdout.strip()


# --- #856: the work-in-progress save reads Git's answers as UTF-8 ---------------------------------------------------


def _as_the_code_page_reads(monkeypatch, change):
    """Run Git for real, then hand back its bytes as a Windows machine with code page 1252 would read them: decoded
    with the encoding the call asked for, or with the code page when it asked for none. `change(argv, result)` may
    alter the bytes first."""
    real = janitor.subprocess.run

    def run(argv, **kwargs):
        text, encoding, errors = kwargs.pop("text", False), kwargs.pop("encoding", None), kwargs.pop("errors", None)
        result = change(argv, real(argv, **kwargs))
        if text or encoding:
            for name in ("stdout", "stderr"):
                value = getattr(result, name)
                if isinstance(value, bytes):
                    setattr(result, name, value.decode(encoding or "cp1252", errors or "strict"))
        return result

    monkeypatch.setattr(janitor.subprocess, "run", run)


def test_856_a_wip_save_whose_git_answer_is_not_utf_8_refuses_in_plain_words(cfg, monkeypatch):
    wt = _checkout(cfg.repo, cfg.repo / ".worktrees" / "left", "left")

    def hook_said_a_code_page_byte(argv, result):
        if "commit" in argv:
            result.stdout = (result.stdout or b"") + b"hook: caf\xe9\n"
        return result

    _as_the_code_page_reads(monkeypatch, hook_said_a_code_page_byte)

    result = janitor.wip_commit_dirty_worktree(wt, default_branches=["master"])

    assert result.refused is True and "could not be read as UTF-8" in result.message, result.message


def test_856_a_wip_save_names_a_file_outside_the_code_page_as_git_wrote_it(cfg, monkeypatch):
    wt = _checkout(cfg.repo, cfg.repo / ".worktrees" / "left", "left")
    name = "memo-\U0001f642.txt"

    def add_refuses_naming_the_file(argv, result):
        if argv[-2:] == ["add", "-A"]:
            result.returncode, result.stderr = 128, f"fatal: cannot add {name}\n".encode("utf-8")
        return result

    _as_the_code_page_reads(monkeypatch, add_refuses_naming_the_file)

    result = janitor.wip_commit_dirty_worktree(wt, default_branches=["master"])

    assert result.refused is True and name in result.message, result.message


# --- the maintainers' six points on da8aedc9 -------------------------------------------------------------------------


@pytest.mark.parametrize("code", [0, 1])
def test_842_six_1_a_hook_message_that_is_not_utf_8_never_stops_the_save(cfg, code):
    """A real hook prints the byte E9 (a code-page letter) to stderr. On Windows the reading runs in a thread, where a
    decoding error is lost and the error text comes back empty; the save must still answer, with the hook's words."""
    wt = _checkout(cfg.repo, cfg.repo / ".worktrees" / "left", "left")
    _hook(cfg.repo, f"printf 'hook: caf\\351\\n' >&2\nexit {code}\n")

    result = janitor.wip_commit_dirty_worktree(wt, default_branches=["master"])

    assert result.refused is bool(code), result.message
    assert not code or ("git commit failed" in result.message and "hook: caf\\xe9" in result.message), result.message


@pytest.mark.parametrize("change", ["tracked", "new"])
def test_842_six_2_a_second_save_that_changes_the_first_checkout_keeps_the_folder(cfg, tmp_path, change):
    """The commit hook of the second save changes a tracked file of the first checkout, or writes a new ordinary file
    there, after the first checkout's own look has passed: the look after the last save must see it."""
    cfg.scratch_root, cfg.keep_days = tmp_path / "scratch", 0
    task = cfg.scratch_root / "agent" / "task"
    task.mkdir(parents=True)
    first, second = _checkout(cfg.repo, task / "one", "one"), _checkout(cfg.repo, task / "two", "two")
    target, write = ("wip.txt", ">>") if change == "tracked" else ("new.txt", ">")
    _hook(cfg.repo, (
        f'if [ -f ../hook-ran ]; then for d in ../one ../two; do [ "$d" = "../$(basename "$PWD")" ] || '
        f'echo "made by the hook" {write} "$d/{target}"; done; fi\ntouch ../hook-ran\n'))

    text = janitor.apply(cfg, janitor.build_report(cfg))

    assert (task / "hook-ran").exists() and first.is_dir() and second.is_dir(), text
    assert "REFUSED (kept)" in text, text


def test_842_six_3_a_repository_whose_git_folder_is_spelled_otherwise_is_kept(cfg):
    """Windows finds `.git` in any spelling, so `.GiT` is a repository there: it is not a candidate to delete."""
    odd = cfg.repo / ".worktrees" / "odd"
    _show(cfg.repo, "init", "-q", str(odd))
    (odd / ".git").rename(odd / ".GiT")
    (odd / "notes.txt").write_text("only copy", encoding="utf-8")

    text = janitor.apply(cfg, janitor.build_report(cfg))

    assert (odd / "notes.txt").read_text(encoding="utf-8") == "only copy", text
    assert (odd / ".GiT").is_dir(), text


def _branch_look_fails(monkeypatch, printed: str) -> None:
    """Git's look at the branch exits 128; with `printed`, it still wrote something on stdout first."""
    real = janitor._run_git_checked

    def branch_look_fails(repo, *args, **kwargs):
        if list(args) == ["rev-parse", "--abbrev-ref", "HEAD"]:
            return 128, printed, "fatal: the branch look failed here"
        return real(repo, *args, **kwargs)

    monkeypatch.setattr(janitor, "_run_git_checked", branch_look_fails)


@pytest.mark.parametrize("printed", ["", "feature\n"], ids=["no-output", "with-output"])
def test_842_six_4_a_branch_that_could_not_be_read_keeps_the_checkout(cfg, monkeypatch, printed):
    """A failed look at the branch is not "no branch", nor the branch it printed: the clean checkout is kept, and the
    reason says so."""
    clean = cfg.repo / ".worktrees" / "clean"
    _git(cfg.repo, "worktree", "add", "-qb", "clean", str(clean))
    _branch_look_fails(monkeypatch, printed)

    text = janitor.apply(cfg, janitor.build_report(cfg))

    assert clean.is_dir() and "the branch could not be read" in text, text


def test_842_six_4_a_save_never_commits_on_a_branch_look_that_failed_with_output(cfg, monkeypatch):
    wt = _checkout(cfg.repo, cfg.repo / ".worktrees" / "left", "left")
    _branch_look_fails(monkeypatch, "feature\n")

    result = janitor.wip_commit_dirty_worktree(wt, default_branches=["master"])

    assert result.refused is True and "an unresolvable HEAD" in result.message, result.message
    assert _show(wt, "status", "--porcelain").stdout.strip() == "?? wip.txt", result.message


def test_842_six_4_a_checkout_with_no_commit_yet_is_kept_as_unreadable(cfg):
    """Real Git: with no commit yet, `rev-parse --abbrev-ref HEAD` prints "HEAD" and exits 128."""
    fresh = cfg.repo / ".worktrees" / "fresh"
    _git(cfg.repo, "worktree", "add", "-q", "--detach", str(fresh))  # `worktree add --orphan` needs Git 2.42
    _git(fresh, "checkout", "-q", "--orphan", "fresh")
    looked = _show(fresh, "rev-parse", "--abbrev-ref", "HEAD")
    assert (looked.returncode, looked.stdout.strip()) == (128, "HEAD"), looked

    text = janitor.apply(cfg, janitor.build_report(cfg))

    assert fresh.is_dir() and "the branch could not be read" in text, text


def test_842_a_held_commit_stays_reachable_when_a_branch_name_is_not_utf_8(cfg):
    wt = cfg.repo / ".worktrees" / "loose"
    _git(cfg.repo, "worktree", "add", "-q", "--detach", str(wt))
    _git(cfg.repo, "pack-refs", "--all")
    refs = cfg.repo / ".git" / "packed-refs"  # written as bytes: Windows has no file name for the byte E9
    head = _show(wt, "rev-parse", "HEAD").stdout.strip().encode("ascii")
    held = [line for line in refs.read_bytes().splitlines() if not line.startswith(b"#")]
    refs.write_bytes(b"\n".join(sorted([*held, head + b" refs/heads/caf\xe9"], key=lambda r: r.split()[1])) + b"\n")
    listed = subprocess.run(["git", "-C", str(wt), "for-each-ref", "--contains", "HEAD"], capture_output=True,
                            check=False)
    if b"caf\xe9" not in listed.stdout:
        pytest.skip("this Git cannot store a branch name that is not UTF-8")

    text = janitor.apply(cfg, janitor.build_report(cfg))

    assert not wt.exists(), text
