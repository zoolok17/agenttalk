"""The project-setup wizard, slice 1 (existing code): `docs/PROJECT-SETUP-WIZARD.md`.

The page is a procedure an assistant follows; these tests treat it as the program. They read its wording contract,
its templates and its marked PowerShell blocks out of the text and RUN the blocks on throwaway Git repositories: the
shared hand-over (byte preservation, ignored-name collisions, a crash between each change and its journal entry,
rerun, refusals), the target-rules record and the confirm check. Needs PowerShell 7 (`pwsh`) for the blocks.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
DOC = REPO / "docs" / "PROJECT-SETUP-WIZARD.md"
BRIEF = REPO / "docs" / "LEAD-SETUP-BRIEF.md"
PWSH = shutil.which("pwsh")
needs_pwsh = pytest.mark.skipif(PWSH is None, reason="the hand-over blocks need PowerShell 7 (pwsh)")
MAP = "docs/profile/PROJECT-PROFILE.md"
PRIVACY = ("Your code is read by the AI assistant you use, and the company that provides it processes the code under "
           "its own terms. agenttalk itself publishes nothing.")


def _text() -> str:
    return DOC.read_text(encoding="utf-8")


def _flat(text: str) -> str:
    return " ".join(re.sub(r"(?m)^> ?", "", text).split())


def _block(name: str) -> str:
    match = re.search(rf"<!-- project-setup:{re.escape(name)} -->\n```[a-z]*\n(.*?)\n```", _text(), re.S)
    assert match, f"the page has no {name} block"
    return match.group(1)


# ------------------------------------------------------------------ the wording contract and the templates


def test_the_page_opens_plainly_and_pins_the_promises_the_design_makes() -> None:
    text = _text()
    assert text.split("\n", 1)[1].lstrip().startswith("**In plain words:**")
    flat = _flat(text)
    # privacy: said before the first project file is read, and again when the person is told
    bare = flat.replace("**", "")
    assert bare.index(PRIVACY) < bare.index("Scan. Passive reading") and bare.count(PRIVACY) >= 2
    assert "Nothing of the project is read before the person says to continue" in flat
    assert "Agents will **not** rearrange your existing code because of this map" in flat
    assert "not applicable: <true reason>" in flat and 'never say "none, deliberately"' in flat
    assert "An unknown access policy is an open question" in flat and "that exposure only" in flat
    assert "Only an area marked `confirmed`" not in flat  # no second format: rows keep #998's status words
    for item in ("a fresh session that did not draft, design or advise on the map", "strongest model tier",
                 "review_independence=same-vendor", "reread by another vendor when one is available",
                 "explicit recorded approval"):
        assert item in flat, item
    assert "Strict-mode Claude seats are not supported by this hand-over" in flat and "step 10a" in flat
    # the map route ends explicitly, and says what the delivered revision is
    assert "For an existing project the delivered revision is the approved revision" in flat
    assert "does not fall through to the hand-over" in flat
    assert "Java and Python are the languages the map covers" in flat and "one starter in this release" in flat


def test_every_template_is_a_block_and_the_map_template_has_the_x_rows_and_the_998_columns() -> None:
    for name in ("template-map", "template-reader-brief", "template-answers", "template-route-note",
                 "template-approval", "template-journal"):
        assert _block(name).strip(), name
    rows = {m.group(1): m.group(0) for m in re.finditer(r"^\| (X[123]) \|.*$", _block("template-map"), re.M)}
    assert set(rows) == {"X1", "X2", "X3"}
    for row in rows.values():  # every row starts as `inferred`, with a source, as #998 says
        cells = [c.strip() for c in row.strip("|").split("|")]
        assert cells[-2] == "inferred" and cells[-1], row
    assert "who may see or change what" in _flat(_block("template-map")).lower()
    assert json.loads(_block("template-journal"))["schema"] == 1
    assert "no expected outcome" in _flat(_block("template-reader-brief")).lower()


def test_the_pointers_reach_the_page_the_same_way_as_the_brief() -> None:
    guide = BRIEF.read_text(encoding="utf-8").split("<!-- wizard:guide -->", 1)[1].split("```\n", 2)[1]
    assert "docs/PROJECT-SETUP-WIZARD.md" in guide
    assert "docs/PROJECT-SETUP-WIZARD.md" in (REPO / "README.md").read_text(encoding="utf-8")
    for skill in ("skills/claude/agenttalk.lead.md", "skills/codex/agenttalk-lead/SKILL.md"):
        text = (REPO / "src" / "agenttalk" / skill).read_text(encoding="utf-8")
        assert "`docs/PROJECT-SETUP-WIZARD.md`" in text.split("## Lead documents", 1)[1].split("\n## ", 1)[0]
    # the first-team wizard's own steps are untouched apart from that one guide line
    assert "project set-up (a later wizard)" not in BRIEF.read_text(encoding="utf-8")


# ------------------------------------------------------------------ a world to run the blocks in


class World:
    """A project, a team's seat folder as the first-team wizard (W8) leaves it, a scratch folder and a Git setup."""

    def __init__(self, root: Path, kind: str, tracked: tuple[str, ...] = (), global_ignore: tuple[str, ...] = (),
                 extra: dict[str, bytes] | None = None, mode: str = "auto") -> None:
        self.root, self.kind, self.mode = root, kind, mode
        self.orig = "CLAUDE.md" if kind == "claude" else "AGENTS.md"
        self.team = "CLAUDE.local.md" if kind == "claude" else "AGENTS.override.md"
        config = root / "gitconfig"
        lines = ("[user]\n name = Test Person\n email = test@example.invalid\n[init]\n defaultBranch = main\n"
                 "[gc]\n auto = 0\n[maintenance]\n auto = false\n")  # no background clean-up writing into a seat's .git
        if global_ignore:
            (root / "global-ignore").write_text("\n".join(global_ignore) + "\n", encoding="utf-8")
            lines += f"[core]\n excludesFile = {(root / 'global-ignore').as_posix()}\n"
        config.write_text(lines, encoding="utf-8")
        self.env = {k: v for k, v in os.environ.items() if not k.upper().startswith(("GIT_", "AGENTTALK_"))}
        self.env.update(GIT_CONFIG_GLOBAL=str(config), GIT_CONFIG_NOSYSTEM="1", GIT_TERMINAL_PROMPT="0",
                        GIT_AUTHOR_DATE="2026-01-01T00:00:00Z", GIT_COMMITTER_DATE="2026-01-01T00:00:00Z")
        self.source, self.seat, self.scratch = root / "project", root / "team" / "seats" / "builder-1", root / "scratch"
        self.source.mkdir()
        self.scratch.mkdir()
        files = {MAP: _block("template-map").encode(), "src/app.txt": b"app\n"}
        files.update({name: f"project's {name}\r\n\xff no final newline".encode("latin-1") for name in tracked})
        files.update(extra or {})
        self.git(self.source, "init", "-q")
        self.commit(files)
        self.sha = self.head(self.source)
        self.map_blob = self.git(self.source, "rev-parse", f"{self.sha}:{MAP}")
        # What W8 writes: the seat block of W13 as the instruction file (here with CRLF and a non-ASCII letter, to
        # prove bytes are kept), and, for a Codex seat only, an empty repository.
        block = BRIEF.read_text(encoding="utf-8").split("<!-- wizard:seat-block -->\n```markdown\n", 1)[1]
        self.w8 = (block.split("\n```", 1)[0] + "\nCafé: team rules\n").replace("\n", "\r\n").encode("utf-8")
        self.seat.mkdir(parents=True)
        (self.seat / self.orig).write_bytes(self.w8)
        if kind == "codex":
            self.git(self.seat, "init", "-q")

    def git(self, cwd: Path, *args: str) -> str:
        done = subprocess.run(["git", "-C", str(cwd), *args], env=self.env, capture_output=True, text=True)
        assert done.returncode == 0, f"git {args}: {done.stderr}"
        return done.stdout.strip()

    def head(self, cwd: Path) -> str:
        return self.git(cwd, "rev-parse", "HEAD")

    def commit(self, files: dict[str, bytes], message: str = "work") -> str:
        for name, data in files.items():
            path = self.source / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
        self.git(self.source, "add", "-A", "-f")
        self.git(self.source, "commit", "-q", "-m", message)
        return self.head(self.source)

    def run(self, stop: str = "", stopped: bool = True, **override: str) -> subprocess.CompletedProcess:
        values = {"Seat": self.seat, "Kind": self.kind, "Source": self.source, "Delivered": self.sha,
                  "Approved": self.sha, "MapBlob": self.map_blob, "Scratch": self.scratch,
                  "Git": shutil.which("git"), "ClaudeMode": self.mode, **override}
        argv = [PWSH, "-NoProfile", "-NonInteractive", "-File", str(script(self.root))]
        for key, value in values.items():
            argv += [f"-{key}", str(value)]
        if stop:
            argv += ["-StopAfter", stop]
        argv += ["-SeatsStopped"] if stopped else []
        return subprocess.run(argv, env=self.env, capture_output=True, text=True, timeout=180)

    def files(self, folder: Path, skip_git: bool = False) -> dict[str, bytes]:
        found = {}
        for path in sorted(folder.rglob("*")):
            relative = path.relative_to(folder).as_posix()
            if path.is_file() and not (skip_git and relative.startswith(".git/")):
                found[relative] = path.read_bytes()
        return found

    def snapshot(self) -> tuple:
        return self.files(self.seat), self.files(self.scratch)

    def final_state(self) -> dict:
        """What must be the same however the run was interrupted: the files, the exclude line, HEAD, the saved team
        bytes and the .done record (the journal is a log of what happened and may differ)."""
        tree = self.files(self.seat, skip_git=True)
        exclude = (self.seat / ".git" / "info" / "exclude")
        return {"tree": tree, "exclude": exclude.read_text(encoding="utf-8") if exclude.exists() else None,
                "head": self.head(self.seat),
                "scratch": {k: v for k, v in self.files(self.scratch).items() if not k.endswith(".json")}}


_SCRIPTS: dict[str, Path] = {}


def script(root: Path, name: str = "handover") -> Path:
    key = f"{root.parent}-{name}"
    if key not in _SCRIPTS:
        path = root.parent / f"{name}.ps1"
        path.write_text(_block(name), encoding="utf-8")
        _SCRIPTS[key] = path
    return _SCRIPTS[key]


@pytest.fixture
def make(tmp_path_factory):
    def build(kind: str, **kwargs) -> World:
        root = tmp_path_factory.mktemp("w")
        world = World(root, kind, **kwargs)
        script(root)
        return world
    return build


def _ok(done: subprocess.CompletedProcess) -> str:
    assert done.returncode == 0, f"exit {done.returncode}\n{done.stdout}\n{done.stderr}"
    return done.stdout


def _crash(world: World, point: str) -> None:
    done = world.run(stop=point)
    assert done.returncode == 99, f"{point}: exit {done.returncode}\n{done.stdout}\n{done.stderr}"


def _changed_keys(before: tuple, after: tuple) -> list[str]:
    """The files (seat, then scratch) that were added, removed or changed between two snapshots."""
    return [f"{place}:{key}" for place, old, new in zip(("seat", "scratch"), before, after, strict=True)
            for key in sorted(old.keys() | new.keys()) if old.get(key) != new.get(key)]


def test_a_refusal_comparison_names_the_file_that_differs() -> None:
    assert _changed_keys(({"a": b"1", ".git/index": b"x"}, {}), ({"a": b"1", ".git/index": b"y"}, {"n": b""})) == [
        "seat:.git/index", "scratch:n"]
    assert _changed_keys(({"a": b"1"}, {}), ({"a": b"1"}, {})) == []


def _unguarded_git_calls(text: str) -> list[str]:
    """Every line that runs Git, in any spelling, without the guarded arguments or the read-only switch."""
    import re

    calls = [line.strip() for line in text.splitlines() if re.search(r"&\s*(\$Git|git)\b", line)]
    return [line for line in calls if "@Base" not in line and "--no-optional-locks" not in line]


def test_the_scan_for_unguarded_git_calls_sees_every_spelling() -> None:
    for line in ("& $Git -c core.x=1 -C $R log", "& $Git ls-files", "& git status", "&$Git -C $R diff"):
        assert _unguarded_git_calls(line) == [line], line
    assert _unguarded_git_calls("& $Git @Base -C $R log\n& $Git --no-optional-locks -C $R cat-file") == []


def test_every_direct_git_call_in_the_page_is_read_only_or_goes_through_the_guarded_arguments() -> None:
    """A read-only Git command may still refresh .git/index; --no-optional-locks stops that (found on macOS)."""
    page = (Path(__file__).parent.parent / "docs" / "PROJECT-SETUP-WIZARD.md").read_text(encoding="utf-8")
    assert not _unguarded_git_calls(page), _unguarded_git_calls(page)


# The page's code blocks must not compare strings by culture rules (they ignore case, NUL and soft hyphen). A comparison
# on a line is allowed only when removing the allowed forms below leaves no such operator.
_LENIENT = re.compile(
    r"\s-[ic]?(eq|ne|in|notin|like|notlike|contains|notcontains)\b|(?<!\[)\bswitch\b|-Unique\b", re.I
)
_NUMERIC_LEFT = (
    r"(\$(LASTEXITCODE|Code|Exit|Major)|\$P\.ExitCode|\$Head\[\d\]|\.(Count|Length|w8_length)|-band\s+\d+\))"
)
_NUMBER = _NUMERIC_LEFT + r"\s+-(eq|ne|gt|lt|ge|le)\s+(-?\d+\b|\$\w+\.(Length|Count))"
_ALLOWED = {
    "a number: the left side is an exit code, a count, a length or a byte, never a string": _NUMBER,
    "the test hook, a value only a test passes": r"\$StopAfter\s+-(eq|ne)\s+(\$Point|'[\w-]+')",
    "the page's own state words": r"(\$State|\(Observe\))\s+-(eq|ne|in)\s+'\w+'(,\s*'\w+')*",
    "a parameter checked by ValidateSet": r"\$(Stage|Kind)\s+-(eq|ne|in)\s+'[a-z]+'(,\s*'[a-z]+')*",
    "Git's own object type word": r"\$Kind\s+-ne\s+'blob'",
}


def _lenient_comparisons(text: str) -> list[str]:
    found, inside = [], False
    for line in text.splitlines():
        if line.startswith("```"):
            inside = not inside
        elif inside:
            rest = re.sub(r"(^|\s)#.*$", "", line)  # a comment says things in words
            for pattern in _ALLOWED.values():
                rest = re.sub(pattern, "", rest, flags=re.I)
            if _LENIENT.search(rest):
                found.append(line.strip())
    return found


def test_the_scan_for_lenient_comparisons_sees_each_operator_and_allows_only_the_listed_forms() -> None:
    def scan(line: str) -> list[str]:
        return _lenient_comparisons(f"```\n{line}\n```")

    for line in ("$A -eq $B", "$A -ne 'x'", "$A -in 'a', 'b'", "$A -notin $L", "$A -like 'x*'", "$A -notlike 'x*'",
                 "$L -contains $A", "$L -ccontains $A", "$A -ieq $B", "switch ($A) { }", "$L | Sort-Object -Unique",
                 "$Cells[-2] -ne 'confirmed'", "$V['Database'] -notin 'none', 'H2'", "if ($F -eq 'x') { }",
                 "$V['Database'] -In 'none', 'H2'", "$A -NOTIN $L", "$A -Eq $B", "$A -iEq $B", "$A -cEq $B",
                 "Switch ($A) { }", "$L | Sort-Object -UNIQUE", "if ($Path -eq 0) { }", "if ($Name -ne 1) { }"):
        assert scan(line) == [line], line
    for line in ("if ($Code -ne 0) { }", "$Up.Count -ne 1", "$A.Length -eq $B.Length", "$StopAfter -eq $Point",
                 "$State -in 'S0', 'S1'", "$Kind -eq 'claude'", "[switch]$SeatsStopped"):
        assert scan(line) == [], line


def test_the_page_compares_no_string_by_culture_rules() -> None:
    page = (Path(__file__).parent.parent / "docs" / "PROJECT-SETUP-WIZARD.md").read_text(encoding="utf-8")
    assert not _lenient_comparisons(page), _lenient_comparisons(page)


def _refused(world: World, done: subprocess.CompletedProcess, before: tuple, words: str) -> None:
    assert done.returncode == 2, f"exit {done.returncode}\n{done.stdout}\n{done.stderr}"
    assert "REFUSED" in done.stderr and words in done.stderr, done.stderr
    changed = _changed_keys(before, world.snapshot())
    assert not changed, f"a refusal must change nothing, but these files differ: {changed}"


CASES = [("claude", ()), ("claude", ("CLAUDE.md", "AGENTS.md")), ("codex", ()), ("codex", ("CLAUDE.md", "AGENTS.md"))]
IDS = ["claude-tracks-nothing", "claude-tracks-both", "codex-tracks-nothing", "codex-tracks-both"]


def _expected_team_file(world: World) -> bytes:
    if world.kind == "codex" and "AGENTS.md" in world.tracked_names():
        project = world.git_bytes(f"{world.sha}:AGENTS.md")
        return (world.w8 + f"\n<!-- agenttalk project-setup: project rules from revision {world.sha} (begin) -->\n"
                .encode() + project + b"\n<!-- agenttalk project-setup: end of project rules -->\n")
    return world.w8


def _tracked_names(self: World) -> set[str]:
    return set(self.git(self.source, "ls-tree", "-r", "--name-only", self.sha).splitlines())


def _git_bytes(self: World, spec: str) -> bytes:
    return subprocess.run(["git", "-C", str(self.source), "cat-file", "blob", spec], env=self.env,
                          capture_output=True, check=True).stdout


World.tracked_names, World.git_bytes = _tracked_names, _git_bytes


# ------------------------------------------------------------------ the shared hand-over


@needs_pwsh
@pytest.mark.parametrize(("kind", "tracked"), CASES, ids=IDS)
def test_handover_gives_each_seat_both_rule_sets_byte_for_byte_and_a_rerun_has_nothing_to_do(make, kind, tracked):
    world = make(kind, tracked=tracked)
    _ok(world.run())
    seat = world.files(world.seat, skip_git=True)
    assert seat[world.team] == _expected_team_file(world)
    for name in tracked:  # the project's own files arrive exactly as committed (Codex's AGENTS.md too)
        assert seat[name] == world.git_bytes(f"{world.sha}:{name}")
    assert (world.orig in seat) == (world.orig in tracked)
    assert world.head(world.seat) == world.sha
    assert subprocess.run(["git", "-C", str(world.seat), "symbolic-ref", "-q", "HEAD"], env=world.env).returncode != 0
    assert world.git(world.seat, "status", "--porcelain") == ""  # the hidden team file shows no line
    assert world.team in (world.seat / ".git" / "info" / "exclude").read_text(encoding="utf-8").splitlines()
    assert (world.scratch / "handover-builder-1.w8").read_bytes() == world.w8
    before = world.snapshot()
    assert "nothing to do" in _ok(world.run()).lower()
    assert world.snapshot() == before


@needs_pwsh
@pytest.mark.parametrize("kind", ["claude", "codex"])
def test_a_global_ignore_rule_over_the_team_file_hides_nothing_from_the_checks(make, kind):
    world = make(kind, global_ignore=("CLAUDE.local.md", "AGENTS.override.md"))
    _ok(world.run())
    assert world.files(world.seat, skip_git=True)[world.team] == world.w8


IGNORE_ALL = ("CLAUDE.local.md", "AGENTS.override.md", "*.compose")


@needs_pwsh
@pytest.mark.parametrize(("kind", "reserved"), [("claude", "CLAUDE.local.md"), ("claude", "claude.LOCAL.md"),
                                                ("codex", "AGENTS.override.md"), ("codex", "AGENTS.override.md."),
                                                ("codex", "AGENTS.override.md.compose")])
@pytest.mark.parametrize("ignore", [(), IGNORE_ALL], ids=["plain", "global-ignore"])
def test_a_reserved_name_in_the_delivered_tree_is_refused_at_step_0_with_nothing_moved(make, kind, reserved, ignore):
    world = make(kind, extra={reserved: b"the project's own file"}, global_ignore=ignore)
    before = world.snapshot()
    _refused(world, world.run(), before, "reserved name")
    assert not list(world.scratch.iterdir())


@needs_pwsh
@pytest.mark.parametrize("kind", ["claude", "codex"])
def test_an_ignored_name_that_the_checkout_would_overwrite_is_refused_and_kept(make, kind):
    world = make(kind, extra={"notes.txt": b"project notes"}, global_ignore=("notes.txt",))
    (world.seat / "notes.txt").write_bytes(b"the seat's own ignored notes")
    before = world.snapshot()
    _refused(world, world.run(), before, "notes.txt")
    # step 0 saw it first; the checkout line itself also refuses (it carries --no-overwrite-ignore):
    line = next(ln for ln in _block("handover").splitlines() if "checkout" in ln and "--detach" in ln)
    assert "--no-overwrite-ignore" in line
    done = subprocess.run(["git", "-C", str(world.seat), "init", "-q"], env=world.env, capture_output=True)
    world.git(world.seat, "fetch", "-q", str(world.source), world.sha)
    outcome = subprocess.run(["git", "-C", str(world.seat), "checkout", "--detach", "--no-overwrite-ignore", world.sha],
                             env=world.env, capture_output=True, text=True)
    assert done.returncode == 0 and outcome.returncode != 0
    assert (world.seat / "notes.txt").read_bytes() == b"the seat's own ignored notes"


POINTS = ["backup-claimed", "backup", "journal-part", "journal", "rename", "fetch", "checkout", "exclude", "done"]


def _points(kind: str, tracked: tuple) -> list[str]:
    return (["init"] if kind == "claude" else []) + POINTS[:5] + ["fetch", "checkout", "exclude"] + (
        ["compose-claimed", "compose-written", "compose"] if kind == "codex" and tracked else []) + ["done"]


@needs_pwsh
@pytest.mark.parametrize(("kind", "tracked"), CASES, ids=IDS)
def test_a_crash_after_each_change_and_before_its_journal_entry_resumes_to_the_same_final_state(make, kind, tracked):
    control = make(kind, tracked=tracked)
    _ok(control.run())
    expected = control.final_state()
    for point in _points(kind, tracked):
        world = make(kind, tracked=tracked)
        crashed = world.run(stop=point)
        assert crashed.returncode == 99, f"{point}: exit {crashed.returncode}\n{crashed.stdout}\n{crashed.stderr}"
        _ok(world.run())
        assert world.final_state() == expected, point
        assert "nothing to do" in _ok(world.run()).lower(), point


@needs_pwsh
def test_a_leftover_of_the_wizards_own_that_is_cut_short_is_rewritten_and_any_other_is_not_touched(make):
    world = make("codex", tracked=("AGENTS.md",))
    _crash(world, "compose-written")
    compose = world.seat / "AGENTS.override.md.compose"
    full = compose.read_bytes()
    compose.write_bytes(full[: len(full) // 2])  # cut short mid-write: still a byte prefix of what is written
    _ok(world.run())
    assert not compose.exists()
    assert world.files(world.seat, skip_git=True)[world.team] == _expected_team_file(world)
    other = make("codex", tracked=("AGENTS.md",))
    _crash(other, "compose-written")
    # unexplained: not ours to rewrite
    (other.seat / "AGENTS.override.md.compose").write_bytes(b"somebody else's draft")
    before = other.snapshot()
    _refused(other, other.run(), before, ".compose")


@needs_pwsh
@pytest.mark.parametrize("kind", ["claude", "codex"])
@pytest.mark.parametrize("planted", ["empty", "prefix", "other"])
def test_a_backup_temporary_file_the_wizard_never_claimed_is_refused_and_one_it_claimed_is_resumed(make, kind, planted):
    world = make(kind)
    data = {"empty": b"", "prefix": world.w8[:19], "other": b"not the team bytes"}[planted]
    (world.scratch / "handover-builder-1.w8.new").write_bytes(data)  # there before the wizard ever ran
    before = world.snapshot()
    _refused(world, world.run(), before, ".w8.new")
    claimed = make(kind)
    _crash(claimed, "backup-claimed")  # the wizard's own claim, then cut short mid-write
    (claimed.scratch / "handover-builder-1.w8.new").write_bytes(claimed.w8[:5])
    _ok(claimed.run())
    assert (claimed.scratch / "handover-builder-1.w8").read_bytes() == claimed.w8


@needs_pwsh
def test_a_completion_record_with_no_journal_is_somebody_elses_and_is_not_replaced(make):
    world = make("claude")
    (world.scratch / "handover-builder-1.done").write_bytes(b"someone else's record")
    before = world.snapshot()
    _refused(world, world.run(), before, "without a journal")


def _refusal_cases():
    def extra_file(w):
        (w.seat / "scratch.tmp").write_bytes(b"x")

    def seat_changed(w):  # the team bytes were saved by a first, interrupted run; then the file changed
        _crash(w, "backup")
        (w.seat / w.orig).write_bytes(w.w8 + b"edited")

    def both_names(w):
        (w.seat / w.team).write_bytes(w.w8)

    return [("extra file at the start", None, extra_file, "scratch.tmp"),
            ("a repository on a Claude seat", "claude", lambda w: w.git(w.seat, "init", "-q"), "repository"),
            ("team file edited", None, seat_changed, "team file"),
            ("both names present", None, both_names, "both")]


@needs_pwsh
@pytest.mark.parametrize(("label", "only", "damage", "words"), _refusal_cases(), ids=[c[0] for c in _refusal_cases()])
@pytest.mark.parametrize("kind", ["claude", "codex"])
def test_a_seat_that_is_not_what_w8_leaves_is_refused_without_change(make, kind, label, only, damage, words):
    if only and only != kind:
        pytest.skip("applies to the other kind")
    world = make(kind)
    damage(world)
    before = world.snapshot()
    _refused(world, world.run(), before, words)


def _extra_file(w: World) -> None:
    (w.seat / "src").mkdir(exist_ok=True)
    (w.seat / "src" / "new.txt").write_bytes(b"x")


def _seat_commit(w: World) -> None:
    (w.seat / "src" / "app.txt").write_bytes(b"committed by the seat")
    w.git(w.seat, "commit", "-aqm", "seat")


@needs_pwsh
@pytest.mark.parametrize("kind", ["claude", "codex"])
@pytest.mark.parametrize("stop", ["rename", "checkout", "exclude", "done"])
def test_every_recovery_state_checks_the_team_bytes_the_head_and_the_inventory(make, kind, stop):
    """The same checks run in every state, also the one a hidden file would pass in `git status`."""
    def damaged(change):
        world = make(kind, tracked=("AGENTS.md",))
        _crash(world, stop)
        change(world)
        before = world.snapshot()
        return world, before, world.run()

    world, before, done = damaged(lambda w: (w.seat / w.team).write_bytes(w.w8 + b"!"))  # hidden: no status line
    _refused(world, done, before, "team file")
    world, before, done = damaged(_extra_file)
    _refused(world, done, before, "src/new.txt" if stop != "rename" else "src")
    if stop in ("checkout", "exclude", "done"):
        world, before, done = damaged(lambda w: (w.seat / "src" / "app.txt").write_bytes(b"dirty"))
        _refused(world, done, before, "src/app.txt")
        world, before, done = damaged(_seat_commit)
        _refused(world, done, before, "HEAD")


@needs_pwsh
def test_a_finished_record_is_not_trusted_when_the_seat_has_changed_and_another_revision_waits_for_a_work_order(make):
    world = make("claude")
    _ok(world.run())
    newer = world.commit({"src/app.txt": b"newer\n"}, "newer")
    before = world.snapshot()
    _refused(world, world.run(Delivered=newer, Approved=newer, MapBlob=world.map_blob), before, "work order")
    (world.seat / world.team).write_bytes(world.w8 + b"x")
    _refused(world, world.run(), world.snapshot(), "team file")  # .done exists; it is read again and fails


def _damaged_index(world: World) -> None:
    (world.seat / ".git" / "index").write_bytes(b"interrupted index write")


@needs_pwsh
@pytest.mark.parametrize("kind", ["claude", "codex"])
def test_a_folder_check_that_fails_is_a_refusal_never_a_clean_folder(make, kind):
    world = make(kind, tracked=("AGENTS.md",))
    _ok(world.run())
    _damaged_index(world)  # `git status` now exits 128 with nothing printed
    before = world.snapshot()
    done = world.run()
    _refused(world, done, before, "git exit")
    assert "nothing to do" not in done.stdout.lower() and "verified" not in done.stdout.lower()
    if kind == "codex":  # an initial seat: the file-list query fails too, and nothing may move first
        initial = make(kind, tracked=("AGENTS.md",))
        _damaged_index(initial)
        before = initial.snapshot()
        _refused(initial, initial.run(), before, "git exit")
        assert (initial.seat / initial.orig).read_bytes() == initial.w8 and not (initial.seat / initial.team).exists()


@needs_pwsh
def test_a_temporary_file_the_wizard_never_claimed_is_refused_and_one_it_claimed_is_resumed(make):
    for leftover, content in (("handover-builder-1.json.new", b"someone else's notes"),
                              ("handover-builder-1.done.new", b"someone else's notes")):
        world = make("claude")
        (world.scratch / leftover).write_bytes(content)
        before = world.snapshot()
        _refused(world, world.run(), before, leftover)
    for content in (b"", "match"):  # empty, or a byte prefix of what the wizard would write: still never claimed
        world = make("codex", tracked=("AGENTS.md",))
        _crash(world, "exclude")  # stopped before the wizard claimed the composition name
        data = _expected_team_file(world)[:12] if content == "match" else content
        (world.seat / "AGENTS.override.md.compose").write_bytes(data)
        before = world.snapshot()
        _refused(world, world.run(), before, ".compose")
        assert (world.seat / "AGENTS.override.md.compose").read_bytes() == data


@needs_pwsh
def test_a_journal_write_cut_short_midway_resumes_with_both_rule_sets_intact(make):
    world = make("claude")
    _crash(world, "journal-part")
    cut = world.scratch / "handover-builder-1.json.new"
    assert 0 < len(cut.read_bytes()) < 100 and (world.seat / world.orig).read_bytes() == world.w8
    _ok(world.run())
    assert world.files(world.seat, skip_git=True)[world.team] == world.w8
    assert json.loads((world.scratch / "handover-builder-1.json").read_text(encoding="utf-8"))["steps"]


@needs_pwsh
@pytest.mark.parametrize("what", ["not-descendant", "other-map", "profile-changed", "bad-sha"])
def test_a_delivered_revision_that_does_not_follow_from_the_approved_one_is_refused(make, what):
    world = make("claude")
    other = world.commit({"src/app.txt": b"more\n"}, "second")
    world.git(world.source, "checkout", "-q", "--orphan", "lonely")
    (world.source / "x.txt").write_text("x")
    world.git(world.source, "add", "x.txt")
    world.git(world.source, "commit", "-qm", "unrelated")
    lonely = world.head(world.source)
    changed = world.commit({MAP: _block("template-map").encode() + b"\nchanged\n"}, "map")
    overrides = {"not-descendant": {"Delivered": lonely}, "other-map": {"Delivered": changed, "Approved": changed},
                 "profile-changed": {"Delivered": changed, "Approved": other}, "bad-sha": {"Delivered": "0" * 40}}[what]
    before = world.snapshot()
    done = world.run(**overrides)
    assert done.returncode == 2 and "REFUSED" in done.stderr and world.snapshot() == before


@needs_pwsh
@pytest.mark.parametrize("mode", ["dontAsk", "plan", "default", ""])
def test_a_strict_or_unconfirmed_claude_mode_stops_before_any_change_and_names_the_manual_route(make, mode):
    world = make("claude", mode=mode)
    before = world.snapshot()
    _refused(world, world.run(), before, "step 10a")
    codex = make("codex", mode=mode)  # the mode concerns Claude seats only
    _ok(codex.run())
    unstopped = make("claude")
    before = unstopped.snapshot()
    _refused(unstopped, unstopped.run(stopped=False), before, "stopped")


# ------------------------------------------------------------------ the target-rules record and the confirm check


def _repo_without_profile(tmp_path: Path) -> World:
    world = World(tmp_path, "claude")
    world.git(world.source, "rm", "-rq", "docs")
    world.git(world.source, "commit", "-qm", "no profile and no choices file")
    return world


def _record(world: World, text: str, requirement: str = "the owner's rule") -> str:
    path = script(world.root, "target-rule")
    argv = [PWSH, "-NoProfile", "-NonInteractive", "-File", str(path), "-Repo", str(world.source), "-Git",
            shutil.which("git"), "-Text", text, "-Requirement", requirement, "-Words", "yes, that is the rule"]
    return _ok(subprocess.run(argv, env=world.env, capture_output=True, text=True, timeout=120)).strip()


@needs_pwsh
def test_a_target_rule_in_a_repository_with_no_profile_creates_the_record_with_who_text_and_pin(tmp_path):
    world = _repo_without_profile(tmp_path)
    assert not (world.source / "docs").exists()
    first = _record(world, "New services go under app/services and never import app/web.")
    match = re.fullmatch(r"T1 blob ([0-9a-f]{40}) commit ([0-9a-f]{40})", first)
    assert match, first
    blob, commit = match.groups()
    assert world.git(world.source, "rev-parse", f"{commit}:docs/profile/CHOICES.md") == blob
    record = (world.source / "docs/profile/CHOICES.md").read_text(encoding="utf-8")
    for fragment in ("## T1", "New services go under app/services and never import app/web.",
                     "Test Person <test@example.invalid>", "yes, that is the rule", "the owner's rule"):
        assert fragment in record, fragment
    assert world.git(world.source, "show", "--name-only", "--format=", commit) == "docs/profile/CHOICES.md"
    second = _record(world, "Every new service has its own folder.")  # a new entry, a new pin, the first kept
    assert second.startswith("T2 blob ") and second.split()[2] != blob
    assert "## T1" in (world.source / "docs/profile/CHOICES.md").read_text(encoding="utf-8")


def _map_with(row: str, extra_rows: str = "") -> bytes:
    text = _block("template-map")
    x1 = "| X1 | who may see or change what | callers may read their own data only | confirmed | observed |"
    text = re.sub(r"^\| X1 \|.*$", x1, text, flags=re.M)
    return (text + "\n" + row + "\n" + extra_rows).encode()


def _check(world: World) -> subprocess.CompletedProcess:
    argv = [PWSH, "-NoProfile", "-NonInteractive", "-File", str(script(world.root, "confirm-check")),
            "-Repo", str(world.source), "-Git", shutil.which("git")]
    return subprocess.run(argv, env=world.env, capture_output=True, text=True, timeout=120)


@needs_pwsh
def test_a_target_row_with_no_record_cannot_be_confirmed_and_one_with_its_pin_can(tmp_path):
    world = _repo_without_profile(tmp_path)
    pin = _record(world, "Services never import the web layer.").split()[2]
    target = "| P1 | a new service | goes under app/services | confirmed | target: T1 blob {} |"
    for row, ok in ((target.format(pin), True), (target.format("0" * 40), False),
                    ("| P1 | a new service | goes under app/services | confirmed | target |", False),
                    (target.format(pin).replace("T1", "T9"), False),
                    ("| P1 | a new service | goes under app/services | inferred | target |", True)):
        world.commit({MAP: _map_with(row)}, "map")
        done = _check(world)
        assert (done.returncode == 0) is ok, f"{row}\n{done.stdout}\n{done.stderr}"
        assert ok or "cannot be confirmed" in done.stderr


NONE_X1 = "| X1 | who may see or change what | none, deliberately | confirmed | observed |"


@needs_pwsh
@pytest.mark.parametrize("x1", [NONE_X1, None])
def test_a_map_cannot_be_confirmed_without_its_x_rows_or_with_none_deliberately_for_access(tmp_path, x1):
    world = _repo_without_profile(tmp_path)
    text = _block("template-map")
    text = re.sub(r"^\| X1 \|.*$", x1 or "", text, flags=re.M)
    text = re.sub(r"^\| X[23] \|.*$", "", text, flags=re.M) if x1 is None else text
    world.commit({MAP: (text + "\n| P1 | a thing | here | confirmed | observed |\n").encode()}, "map")
    done = _check(world)
    assert done.returncode == 2 and "cannot be confirmed" in done.stderr and "X1" in done.stderr


@needs_pwsh
def test_the_target_rule_commit_runs_none_of_the_projects_hooks(tmp_path):
    world = _repo_without_profile(tmp_path)
    seen = tmp_path / "hooks-ran"
    for hook in ("post-commit", "prepare-commit-msg", "post-index-change"):
        path = world.source / ".git" / "hooks" / hook
        path.write_text(f"#!/bin/sh\necho {hook} >> '{seen.as_posix()}'\n", encoding="utf-8", newline="\n")
        path.chmod(0o755)
    assert _record(world, "New services go under app/services.").startswith("T1 blob ")
    assert not seen.exists(), seen.read_text(encoding="utf-8")
