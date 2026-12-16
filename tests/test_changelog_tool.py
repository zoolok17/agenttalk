"""scripts/changelog_tool.py: gather entry files into CHANGELOG.md, and check a pull request. Real Git, no network."""

import importlib.util
import json
import os
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location("changelog_tool", ROOT / "scripts" / "changelog_tool.py")
tool = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(tool)

LOG = (
    "# Changelog\n\n## [Unreleased]\n\n### Added\n\n- **Old (#1).** old\n\n"
    "## [1.0.0] - 2026-01-01\n\n### Fixed\n\n- **Shipped (#2).** shipped\n"
)
EOLS = pytest.mark.parametrize("eol", ["\n", "\r\n"])


def test_entry_files_are_committed_with_lf_line_endings():
    lines = (ROOT / ".gitattributes").read_text(encoding="utf-8").splitlines()
    assert "changelog.d/*.md text eol=lf" in lines


@pytest.fixture(autouse=True)
def _hermetic(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    env = dict.fromkeys(["HOME", "USERPROFILE", "XDG_CONFIG_HOME"], str(home))
    env.update(GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1", GIT_AUTHOR_NAME="t", GIT_COMMITTER_NAME="t")
    env.update(GIT_AUTHOR_EMAIL="t@x", GIT_COMMITTER_EMAIL="t@x")
    for key, value in env.items():
        monkeypatch.setenv(key, value)


def sh(repo, *args):
    return subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True).stdout.decode().strip()


def put(repo, rel, data):
    path = repo / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data.encode() if isinstance(data, str) else data)


def commit(repo, message="c"):
    sh(repo, "add", "-A")
    sh(repo, "commit", "-q", "-m", message)
    return sh(repo, "rev-parse", "HEAD")


def make(tmp_path, files, name="repo"):
    repo = tmp_path / name
    repo.mkdir()
    sh(repo, "init", "-q", "-b", "main")
    for rel, data in files.items():
        put(repo, rel, data)
    commit(repo)
    return repo


def body(n, word="text"):
    return f"- **Entry {n} (#{n}).** {word}\n"


def base(extra=None):
    return {"CHANGELOG.md": LOG, "changelog.d/README.md": "readme\n", **(extra or {})}


def gather(repo, version="2.0.0", *flags):
    return tool.main(["gather", "--version", version, "--date", "2026-11-09", *flags], repo=repo)


def snap(repo):
    files = [(p.name, p.read_bytes()) for p in sorted((repo / "changelog.d").rglob("*")) if p.is_file()]
    return sh(repo, "ls-files", "-s"), files, (repo / "CHANGELOG.md").read_bytes()


# ---- gather: the released tail, order, kept entries (tests 1, 4, 5, 6, 13) ----


@pytest.mark.parametrize("eol", [b"\n", b"\r\n"])
@pytest.mark.parametrize("final", [True, False])
def test_the_released_tail_stays_byte_identical_on_the_real_changelog(tmp_path, eol, final):
    raw = (ROOT / "CHANGELOG.md").read_bytes().replace(b"\r\n", b"\n").replace(b"\n", eol)
    raw = raw if final else raw.rstrip(b"\r\n")
    files = {"CHANGELOG.md": raw, "changelog.d/10-b.fixed.md": body(10), "changelog.d/2-a.added.md": body(2)}
    repo = make(tmp_path, base(files))
    top, tail = tool.split(raw)
    assert tool.spacing_problem(raw) is None and gather(repo, "9.9.9") == 0  # the real changelog: nothing is refused
    new = (repo / "CHANGELOG.md").read_bytes()
    assert new.endswith(tail)
    assert b"## [Unreleased]" + eol * 2 + b"## [9.9.9] - 2026-11-09" in new
    assert new[: len(new) - len(tail)].count(b"- **") == top.count(b"- **") + 2
    assert (b"\n" not in new[: len(new) - len(tail)].replace(b"\r\n", b"")) == (eol == b"\r\n")
    sep = eol + b"## ["  # what the docs tests split on: every released section is where it was
    assert new.split(sep)[3:] == raw.split(sep)[2:]


def test_sections_and_issue_numbers_come_out_in_order_after_the_entries_already_there(tmp_path):
    files = {
        f"changelog.d/{n}.md": body(i)
        for i, n in ((10, "10-z.added"), (2, "2-y.added"), (3, "3-x.removed"), (4, "4-w.changed"), (5, "5-v.fixed"))
    }
    repo = make(tmp_path, base(files))
    assert gather(repo) == 0
    expected = "## [2.0.0] - 2026-11-09\n\n### Added\n\n- **Old (#1).** old\n\n"
    expected += f"{body(2)}\n{body(10)}\n### Changed\n\n{body(4)}\n### Fixed\n\n{body(5)}\n### Removed\n\n{body(3)}\n"
    log = (repo / "CHANGELOG.md").read_text()
    assert (
        log
        == LOG.split("## [Unreleased]")[0]
        + "## [Unreleased]\n\n"
        + expected
        + "## [1.0.0]"
        + log.split("## [1.0.0]")[1]
    )


def test_dry_run_changes_nothing_and_a_real_run_deletes_only_the_entries_it_used(tmp_path, capsys):
    repo = make(tmp_path, base({"changelog.d/3-a.fixed.md": body(3)}))
    before = snap(repo)
    assert gather(repo, "2.0.0", "--dry-run") == 0
    assert body(3).strip() in capsys.readouterr().out and snap(repo) == before
    assert gather(repo) == 0
    assert [p.name for p in (repo / "changelog.d").iterdir()] == ["README.md"]


# ---- gather: refusals before anything changes (tests 2, 3, 9a, 9b, 11, identical bodies) ----


def test_a_candidate_that_changes_the_released_tail_is_refused_and_nothing_is_written(tmp_path, monkeypatch, capsys):
    repo = make(tmp_path, base({"changelog.d/3-a.fixed.md": body(3)}))
    before, real = snap(repo), tool.build
    monkeypatch.setattr(tool, "build", lambda *a: real(*a).replace(b"shipped", b"altered"))
    assert gather(repo) == 2
    assert "released part" in capsys.readouterr().err and snap(repo) == before


@pytest.mark.parametrize(
    "name, text",
    [
        ("285-x.bogus.md", body(1)),
        ("285-x.md", body(1)),
        ("x.fixed.md", body(1)),
        ("285-X.fixed.md", body(1)),
        ("notes.txt", body(1)),
        ("sub/285-x.fixed.md", body(1)),
        ("285-x.fixed.md", "no bullet\n"),
        ("285-x.fixed.md", "- **Entry.**\n# Heading\n"),
        ("285-x.fixed.md", body(1) + "\n## [9.9.9]\n"),  # an example heading must not enter the changelog as a fragment
        ("285-x.fixed.md", body(1) + "\n   ## [9.9.9]\n"),
        ("285-x.fixed.md", body(1) + "\n##\t[9.9.9]\n"),
        ("285-x.fixed.md", body(1) + "\n##[9.9.9]\n"),
    ],
)
def test_a_stray_or_misnamed_file_is_refused_never_skipped(tmp_path, capsys, name, text):
    repo = make(tmp_path, base({"changelog.d/" + name: text}))
    before = snap(repo)
    assert gather(repo) == 2
    assert name.split("/")[-1] in capsys.readouterr().err and snap(repo) == before


def test_two_entries_for_one_issue_are_both_taken_and_readme_is_left_alone(tmp_path):
    repo = make(tmp_path, base({"changelog.d/5-a.fixed.md": body(51), "changelog.d/5-b.fixed.md": body(52)}))
    assert gather(repo) == 0
    log = (repo / "CHANGELOG.md").read_text()
    assert body(51).strip() in log and body(52).strip() in log and (repo / "changelog.d/README.md").exists()


def test_a_version_that_is_already_in_the_changelog_is_refused_on_a_clean_fixture(tmp_path, capsys):
    done = LOG.replace("## [1.0.0]", "## [2.0.0] - 2026-02-02\n\n### Fixed\n\n- **Done (#9).** done\n\n## [1.0.0]")
    repo = make(tmp_path, base({"CHANGELOG.md": done, "changelog.d/5-a.fixed.md": body(5)}))
    before = snap(repo)
    assert gather(repo, "2.0.0") == 2
    assert "## [2.0.0] is already in CHANGELOG.md" in capsys.readouterr().err and snap(repo) == before


@EOLS
def test_an_entry_whose_text_is_already_recorded_is_refused_on_a_clean_fixture(tmp_path, capsys, eol):
    recorded = LOG.replace("- **Old (#1).** old\n", "- **Old (#1).** old\n\n" + body(7))
    repo = make(tmp_path, base({"CHANGELOG.md": recorded, "changelog.d/7-a.fixed.md": body(7).replace("\n", eol)}))
    before = snap(repo)
    assert gather(repo, "3.0.0") == 2
    assert "already recorded" in capsys.readouterr().err and snap(repo) == before


def test_a_repository_with_no_commit_is_refused_with_a_plain_reason(tmp_path, capsys):
    repo = tmp_path / "repo"
    repo.mkdir()
    sh(repo, "init", "-q", "-b", "main")
    put(repo, "CHANGELOG.md", LOG)
    put(repo, "changelog.d/3-a.fixed.md", body(3))
    assert gather(repo) == 2
    assert "no committed starting point" in capsys.readouterr().err


def _dirty(repo, kind):
    entry = "changelog.d/3-a.fixed.md"
    if kind == "changed":
        put(repo, entry, body(3, "edited"))
    elif kind == "deleted":
        (repo / entry).unlink()
    elif kind in ("untracked", "ignored"):
        if kind == "ignored":
            (repo / ".git/info/exclude").write_text("changelog.d/4-b.fixed.md\n")
        put(repo, "changelog.d/4-b.fixed.md", body(4))
    elif kind == "changelog":
        put(repo, "CHANGELOG.md", LOG + "\n")
    else:  # staged: distinct content in the index while the working file equals HEAD
        put(repo, entry, body(3, "staged"))
        sh(repo, "add", entry)
        put(repo, entry, body(3))


@pytest.mark.parametrize("kind", ["changed", "deleted", "untracked", "ignored", "changelog", "staged"])
def test_every_input_must_equal_head_in_the_folder_and_in_the_index(tmp_path, capsys, kind):
    repo = make(tmp_path, base({"changelog.d/3-a.fixed.md": body(3)}))
    _dirty(repo, kind)
    before = snap(repo)
    assert gather(repo) == 2
    err = capsys.readouterr().err
    assert "uncommitted" in err and "git restore" not in err and snap(repo) == before


@pytest.mark.parametrize("a, b", [("285-a.fixed.md", "285-b.fixed.md"), ("285-a.fixed.md", "286-b.added.md")])
@EOLS
def test_identical_pending_bodies_are_refused_whatever_their_names_sections_or_line_endings(
    tmp_path, capsys, a, b, eol
):
    repo = make(tmp_path, base({"changelog.d/" + a: body(7), "changelog.d/" + b: body(7).replace("\n", eol)}))
    before = snap(repo)
    assert gather(repo, "3.0.0") == 2
    err = capsys.readouterr().err
    assert a in err and b in err and snap(repo) == before


@pytest.mark.parametrize("other", ["- **Entry 7 (#7).** other words\n", body(7).rstrip("\n"), body(7, "te  xt")])
def test_bodies_that_share_a_headline_or_differ_by_a_final_newline_or_a_space_are_all_recorded(tmp_path, other):
    repo = make(tmp_path, base({"changelog.d/285-a.fixed.md": body(7), "changelog.d/285-b.fixed.md": other}))
    assert gather(repo, "3.0.0") == 0
    assert [p.name for p in (repo / "changelog.d").iterdir()] == ["README.md"]


# ---- gather: failures and recovery (tests 7 to 10, 12) ----


def test_a_failed_replace_leaves_everything_as_it_was(tmp_path, monkeypatch):
    repo = make(tmp_path, base({"changelog.d/3-a.fixed.md": body(3)}))
    before = snap(repo)

    def boom(*args):
        raise OSError("disk full")

    monkeypatch.setattr(tool.os, "replace", boom)
    assert gather(repo) == 1
    assert snap(repo) == before and not (repo / "CHANGELOG.md.tmp").exists()


@pytest.mark.parametrize("fail_replace", [False, True])
def test_a_temporary_file_that_is_already_there_is_refused_and_never_touched(
    tmp_path, monkeypatch, capsys, fail_replace
):
    repo = make(tmp_path, base({"changelog.d/3-a.fixed.md": body(3)}))
    (repo / "CHANGELOG.md.tmp").write_bytes(b"someone else's text")
    before = snap(repo)
    if fail_replace:
        monkeypatch.setattr(tool.os, "replace", lambda *args: (_ for _ in ()).throw(OSError("disk full")))
    assert gather(repo) == 1
    assert ".tmp" in capsys.readouterr().err and snap(repo) == before
    assert (repo / "CHANGELOG.md.tmp").read_bytes() == b"someone else's text"


def test_repeated_unreleased_subsections_keep_every_old_entry_in_order(tmp_path):
    extra = "- **Old (#1).** old\n\n### Fixed\n\n- **Mid (#8).** mid\n\n### Added\n\n- **Again (#9).** again\n"
    repo = make(
        tmp_path,
        base({"CHANGELOG.md": LOG.replace("- **Old (#1).** old\n", extra), "changelog.d/3-a.added.md": body(3)}),
    )
    assert gather(repo) == 0
    log = (repo / "CHANGELOG.md").read_text()
    texts = ["- **Old (#1).** old", "- **Again (#9).** again", body(3).strip(), "- **Mid (#8).** mid"]
    assert all(log.count(text) == 1 for text in texts)
    assert [log.index(text) for text in texts] == sorted(log.index(text) for text in texts)


def _interrupted(tmp_path, monkeypatch, name="repo"):
    repo = make(tmp_path, base({"changelog.d/3-a.fixed.md": body(3), "changelog.d/4-b.fixed.md": body(4)}), name)
    real = Path.unlink

    def flaky(self, *args, **kwargs):
        if self.name.startswith("4-b"):
            raise OSError("locked")
        return real(self, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", flaky)
    assert gather(repo) == 3
    monkeypatch.setattr(Path, "unlink", real)
    return repo


def test_a_failed_deletion_after_the_replace_exits_3_and_names_the_files_and_the_recovery(
    tmp_path, monkeypatch, capsys
):
    repo = _interrupted(tmp_path, monkeypatch)
    err = capsys.readouterr().err
    assert "partial" in err and "4-b.fixed.md" in err and tool.RECOVER in err and "3-a.fixed.md" not in err
    assert "## [2.0.0]" in (repo / "CHANGELOG.md").read_text()


@pytest.mark.parametrize("version", ["2.0.0", "2.1.0"])
def test_a_rerun_straight_after_a_partial_result_is_refused_without_a_second_record(tmp_path, monkeypatch, version):
    repo = _interrupted(tmp_path, monkeypatch)
    before = snap(repo)
    assert gather(repo, version) == 2
    assert snap(repo) == before and (repo / "CHANGELOG.md").read_text().count(body(4).strip()) == 1


def test_the_printed_recovery_then_a_rerun_equals_an_uninterrupted_run(tmp_path, monkeypatch):
    hurt = _interrupted(tmp_path, monkeypatch, "hurt")
    sh(hurt, *tool.RECOVER.split()[1:])
    assert gather(hurt) == 0
    clean = make(tmp_path, base({"changelog.d/3-a.fixed.md": body(3), "changelog.d/4-b.fixed.md": body(4)}), "clean")
    assert gather(clean) == 0
    assert snap(hurt) == snap(clean)


def test_an_entry_merged_before_the_cut_is_recorded_once_and_one_merged_after_stays_pending(tmp_path):
    repo = make(tmp_path, base({"changelog.d/3-a.fixed.md": body(3)}))
    sh(repo, "switch", "-q", "-c", "late")
    put(repo, "changelog.d/4-b.fixed.md", body(4))
    commit(repo)
    sh(repo, "switch", "-q", "-c", "before-cut", "main")
    sh(repo, "merge", "-q", "--no-edit", "late")
    assert gather(repo) == 0
    log = (repo / "CHANGELOG.md").read_text()
    assert log.count(body(3).strip()) == 1 and log.count(body(4).strip()) == 1
    commit(repo)
    sh(repo, "switch", "-q", "-c", "after-cut", "main")
    assert gather(repo) == 0
    commit(repo)
    sh(repo, "merge", "-q", "--no-edit", "late")
    assert body(4).strip() not in (repo / "CHANGELOG.md").read_text() and (repo / "changelog.d/4-b.fixed.md").exists()
    assert gather(repo) == 2  # the same version again is refused


# ---- check (tests 14 to 18) ----


def pr(tmp_path, head_files, base_files=None):
    repo = make(tmp_path, base_files or base())
    merge_base = sh(repo, "rev-parse", "HEAD")
    sh(repo, "switch", "-q", "-c", "feat")
    for rel, data in head_files.items():
        put(repo, rel, data)
    return repo, merge_base, commit(repo)


def check(repo, merge_base, head, *extra):
    return tool.main(["check", "--base", merge_base, "--head", head, *extra], repo=repo)


NEUTRAL = {"x.txt": "1"}
LABEL = ["--label", "no changelog"]


@EOLS
def test_a_new_entry_with_an_existing_pending_body_fails_check(tmp_path, capsys, eol):
    original = "changelog.d/5-a.fixed.md"
    duplicate = "changelog.d/6-b.added.md"
    repo, merge_base, head = pr(tmp_path, {duplicate: body(5).replace("\n", eol)}, base({original: body(5)}))
    assert check(repo, merge_base, head) == 1
    err = capsys.readouterr().err
    assert original in err and duplicate in err


@pytest.mark.parametrize(
    "files, extra, code",
    [
        ({"changelog.d/5-a.fixed.md": body(5)}, [], 0),
        (NEUTRAL, LABEL, 0),
        (NEUTRAL, [], 1),
        ({"changelog.d/5-a.bogus.md": body(5)}, [], 1),
        ({"changelog.d/5-a.fixed.md": "no bullet\n"}, LABEL, 1),
    ],
)
def test_an_entry_or_the_label_passes_and_neither_or_a_bad_entry_fails(tmp_path, capsys, files, extra, code):
    repo, merge_base, head = pr(tmp_path, files)
    assert check(repo, merge_base, head, *extra) == code
    assert code == 0 or "changelog" in capsys.readouterr().err


def test_a_valid_new_release_passes_without_an_entry(tmp_path):
    repo = make(tmp_path, base({"changelog.d/3-a.fixed.md": body(3)}))
    merge_base = sh(repo, "rev-parse", "HEAD")
    sh(repo, "switch", "-q", "-c", "release")
    assert gather(repo) == 0
    assert check(repo, merge_base, commit(repo)) == 0


@pytest.mark.parametrize(
    "log, word",
    [
        (LOG.replace("## [1.0.0]", LOG[LOG.index("## [1.0.0]") :] + "\n## [1.0.0]", 1), "more than once"),
        (LOG.replace("shipped", "altered"), "released part"),
        (
            LOG.replace("## [1.0.0]", "## [1.0.0] - 2026-02-02\n\n- **Dup (#9).** dup\n\n## [1.0.0]", 1),
            "more than once",
        ),
    ],
)
def test_released_history_is_checked_even_with_the_label(tmp_path, capsys, log, word):
    repo, merge_base, head = pr(tmp_path, {"CHANGELOG.md": log})
    assert check(repo, merge_base, head, *LABEL) == 1
    assert word in capsys.readouterr().err


@EOLS
def test_a_released_heading_cannot_be_hidden_inside_another_line(tmp_path, capsys, eol):
    old = LOG.replace("\n", eol)
    changed = old.replace("## [1.0.0]", "### [1.0.0]", 1)
    assert tool.spacing_problem(changed.encode()) is None
    repo, merge_base, head = pr(tmp_path, {"CHANGELOG.md": changed}, base({"CHANGELOG.md": old}))
    assert check(repo, merge_base, head) == 1
    assert "released part" in capsys.readouterr().err


def test_released_tail_at_file_start_and_empty_old_tail_are_allowed():
    tail = b"## [1.0.0] - 2026-01-01\n\nold\n"
    assert tool.history_problem(tail, tail) is None
    assert tool.history_problem(b"no release yet\n", b"new content\n") is None


ODD = ["##  [1.0.0]", "##\t[1.0.0]", "   ## [1.0.0]", "##[1.0.0]", "    ## [1.0.0]"]
EXAMPLES = ["```markdown\n   ## [2.0.0]\n```", "~~~\n   ## [2.0.0]\n~~~", "<!--\n   ## [2.0.0]\n-->"]


@pytest.mark.parametrize("snippet", ODD + EXAMPLES)
def test_a_version_like_heading_with_other_spacing_is_refused_by_check_and_gather(tmp_path, capsys, snippet):
    """Other spacing, and an example in a fence or a comment, are refused in both commands, never silently passed."""
    log = LOG.replace("## [1.0.0]", snippet + "\n\n## [1.0.0]", 1)
    repo, merge_base, head = pr(tmp_path, {"CHANGELOG.md": log})
    assert check(repo, merge_base, head, *LABEL) == 1 and "spacing not supported" in capsys.readouterr().err
    other = make(tmp_path, base({"CHANGELOG.md": log, "changelog.d/5-a.fixed.md": body(5)}), "gather")
    before = snap(other)
    assert gather(other, "2.0.0") == 2 and "spacing not supported" in capsys.readouterr().err and snap(other) == before


@EOLS
def test_an_entry_whose_text_is_already_in_the_changelog_fails_even_with_the_label(tmp_path, capsys, eol):
    repo, merge_base, head = pr(tmp_path, {"changelog.d/5-a.fixed.md": "- **Old (#1).** old\n".replace("\n", eol)})
    assert check(repo, merge_base, head, *LABEL) == 1
    assert "already in CHANGELOG.md" in capsys.readouterr().err


def test_a_pull_request_that_is_not_a_release_must_not_edit_unreleased(tmp_path, capsys):
    changed = LOG.replace("- **Old (#1).** old\n", "- **Old (#1).** old\n\n- **New (#3).** new\n")
    repo, merge_base, head = pr(tmp_path, {"CHANGELOG.md": changed, "changelog.d/5-a.fixed.md": body(5)})
    assert check(repo, merge_base, head) == 1
    assert "[Unreleased] was changed" in capsys.readouterr().err


def test_old_style_entry_merged_cleanly_into_new_release_is_refused(tmp_path, capsys):
    repo = make(tmp_path, base({"changelog.d/9-a.fixed.md": body(9)}))
    sh(repo, "switch", "-q", "-c", "old-style")
    new_entry = "- **Late (#3).** late\n"
    put(repo, "CHANGELOG.md", LOG.replace("- **Old (#1).** old\n", "- **Old (#1).** old\n" + new_entry))
    commit(repo, "old-style entry")
    sh(repo, "switch", "-q", "main")
    assert gather(repo) == 0
    release_head = commit(repo, "cut release")
    sh(repo, "switch", "-q", "old-style")
    sh(repo, "merge", "--no-edit", "main")  # This is a real clean merge, not a fabricated changelog.
    head = sh(repo, "rev-parse", "HEAD")
    log = (repo / "CHANGELOG.md").read_text(encoding="utf-8")
    assert log.index("## [2.0.0]") < log.index(new_entry) < log.index("## [1.0.0]")
    assert check(repo, release_head, head, *LABEL) == 1
    assert "released part" in capsys.readouterr().err


def test_the_check_reads_labels_and_ids_only_from_the_event_file(tmp_path, monkeypatch):
    repo, merge_base, head = pr(tmp_path, NEUTRAL)
    hostile = '$(touch pwned) `touch pwned2` "; echo x'
    event = {
        "pull_request": {
            "base": {"sha": merge_base, "ref": hostile},
            "head": {"sha": head, "ref": hostile},
            "title": hostile,
            "labels": [{"name": "no changelog"}],
        }
    }
    (tmp_path / "event.json").write_text(json.dumps(event))
    monkeypatch.setenv("GITHUB_EVENT_PATH", str(tmp_path / "event.json"))
    seen, real = [], subprocess.run
    monkeypatch.setattr(tool.subprocess, "run", lambda argv, **kw: seen.append(argv) or real(argv, **kw))
    assert tool.main(["check"], repo=repo) == 0
    assert seen and all(hostile not in " ".join(argv) for argv in seen) and not list(repo.glob("pwned*"))


# ---- the exemption for a stale entry-only head (tests 19a to 19d) ----

READERS = {
    "scripts/changelog_tool.py": "t = 2\n",
    "scripts/ci_scope.py": "scope = 2\n",
    "tests/test_x.py": 'open("changelog.d")\n',
    "tests/helpers.py": "def helper(): pass\n",
    "tests/test_basename.py": 'read("285-original.fixed.md")\n',
}  # a reader that names only the file


def stale(tmp_path, master, text=None, name="285-original.fixed.md", head_files=None):
    files = base({"tests/test_x.py": "x\n", "scripts/ci_scope.py": "s\n", "scripts/changelog_tool.py": "t\n"})
    repo, merge_base, head = pr(tmp_path, head_files or {"changelog.d/" + name: text or body(285)}, files)
    sh(repo, "switch", "-q", "main")
    for rel, data in master.items():
        put(repo, rel, data)
    commit(repo, "master moves on")
    return repo, merge_base, head


def released(text):
    return LOG.replace("## [1.0.0]", "## [1.1.0] - 2026-02-01\n\n### Fixed\n\n" + text + "\n## [1.0.0]")


def test_an_entry_only_head_left_behind_by_an_unrelated_release_has_no_interaction(tmp_path, capsys):
    repo, merge_base, head = stale(tmp_path, {"CHANGELOG.md": released(body(9))})
    assert check(repo, merge_base, head, "--against", "main") == 0
    assert "no interaction" in capsys.readouterr().out


def test_a_reader_renamed_out_of_tests_on_master_denies_the_exemption(tmp_path, capsys):
    repo, merge_base, head = stale(tmp_path, {"x.txt": "1"})
    (repo / "archived").mkdir()
    sh(repo, "mv", "tests/test_x.py", "archived/reader.py")
    commit(repo, "move reader")
    assert check(repo, merge_base, head, "--against", "main") == 1
    assert "tests/test_x.py" in capsys.readouterr().err


def test_a_reader_renamed_into_entry_directory_in_the_head_denies_the_exemption(tmp_path, capsys):
    repo, merge_base, _ = pr(
        tmp_path, {"changelog.d/7-entry.fixed.md": body(7)}, base({"tests/test_x.py": body(6)})
    )
    sh(repo, "mv", "tests/test_x.py", "changelog.d/6-reader.fixed.md")
    head = commit(repo, "move reader")
    sh(repo, "switch", "-q", "main")
    put(repo, "x.txt", "1")
    commit(repo, "master moves on")
    assert check(repo, merge_base, head, "--against", "main") == 1
    assert "head changes more" in capsys.readouterr().err


def test_a_head_that_changes_a_released_section_never_gets_the_exemption(tmp_path):
    repo, merge_base, head = stale(tmp_path, {"x.txt": "1"}, head_files={"CHANGELOG.md": LOG.replace("shipped", "x")})
    assert check(repo, merge_base, head, "--against", "main") == 1


@EOLS
def test_identical_text_newly_released_on_master_denies_the_exemption(tmp_path, capsys, eol):
    repo, merge_base, head = stale(tmp_path, {"CHANGELOG.md": released(body(285))}, body(285).replace("\n", eol))
    assert check(repo, merge_base, head, "--against", "main") == 1
    err = capsys.readouterr().err
    assert "285-original.fixed.md" in err and "released on master" in err


@pytest.mark.parametrize("path", sorted(READERS))
def test_a_changed_test_helper_reader_or_rule_denies_the_exemption_and_is_named(tmp_path, capsys, path):
    repo, merge_base, head = stale(tmp_path, {path: READERS[path]})
    assert check(repo, merge_base, head, "--against", "main") == 1
    assert path in capsys.readouterr().err


@pytest.mark.parametrize("text, code", [(body(285), 1), ("- **Entry 285 (#285).** other words\n", 0)])
@EOLS
def test_a_pending_entry_renamed_on_master_is_found_by_body_and_a_shared_headline_is_not(
    tmp_path, capsys, eol, text, code
):
    repo, merge_base, head = stale(tmp_path, {"changelog.d/285-renamed.fixed.md": text.replace("\n", eol)})
    assert check(repo, merge_base, head, "--against", "main") == code
    err = capsys.readouterr().err
    assert code == 0 or ("285-original.fixed.md" in err and "285-renamed.fixed.md" in err)
