"""The project-setup wizard, slice 2 (a new project, the Java starter): `docs/PROJECT-SETUP-WIZARD.md`.

Like slice 1, the page is the program: these tests read its marked blocks and RUN them. The bootstrap block
(plan, init, propose, approve, starter) runs on throwaway folders and Git setups; the starter template is written and
checked by the page's own blocks, and the hand-over of slice 1 then gives it to each seat. Tests that need a JDK,
Maven and the network (the starter's build, the negative check) run only with AGENTTALK_TEST_BUILD_TOOLS=1; all
others need only PowerShell 7 and Git.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest
from test_project_setup_wizard import MAP, PWSH, World, _block, _flat, _ok, _text, needs_pwsh

BUILD_TOOLS = os.environ.get("AGENTTALK_TEST_BUILD_TOOLS") == "1"
JAVA_HOME = Path(os.environ.get("AGENTTALK_TEST_JAVA_HOME") or "unset-AGENTTALK_TEST_JAVA_HOME")  # no machine default
MAVEN = Path(os.environ.get("AGENTTALK_TEST_MAVEN") or "unset-AGENTTALK_TEST_MAVEN")
needs_build_tools = pytest.mark.skipif(
    not (BUILD_TOOLS and JAVA_HOME.is_dir() and MAVEN.is_file()),
    reason=(
        "needs a JDK 17+, Maven and the network: set AGENTTALK_TEST_BUILD_TOOLS=1 "
        "(paths: AGENTTALK_TEST_JAVA_HOME, AGENTTALK_TEST_MAVEN)"
    ),
)
NO_STARTER = "There is no starter for this stack yet; nothing was substituted."
SMALLER = ["spotless", "archunit", "junit"]
CHOICES = "docs/profile/CHOICES.md"


# ---------- the wording contract, the six groups


def test_the_page_covers_a_new_project_and_pins_the_promises_the_design_makes() -> None:
    flat = _flat(_text())
    assert "A new project" in flat and "no starter in this release" not in flat
    for words in (
        "accept all defaults",
        "never answers the checks question",
        NO_STARTER,
        "This starter does not support <choice>; nothing was substituted.",
        "The default is never written instead of a confirmed choice",
        "`<approved>` is the commit that holds the confirmed map",
        "outside the team folder and the seat folders",
        "Maven fetches",
        "your own Maven folder is untouched",
        "never globally",
        "never as an agent",
        "Installing is never done by the wizard",
        "fails as a missing tool, not as a broken rule",
    ):
        assert words in flat, words
    # the map-only branch ends there: it never reaches the hand-over with an undefined delivered revision
    assert "does not fall through to the hand-over" in flat and "no delivered revision" in flat
    for table_row in ("Java 17 or newer", "Spotless", "ArchUnit", "JUnit 5", "A JDK 17 or newer", "Not configured"):
        assert table_row in _text(), table_row


def test_the_choices_record_has_the_six_groups_with_proposals_and_leaves_the_checks_question_open() -> None:
    record = _block("template-choices")
    groups = re.findall(r"(?m)^## (C\d) (.+)$", record)
    assert [g[0] for g in groups] == ["C1", "C2", "C3", "C4", "C5", "C6"]
    assert [g[1].lower() for g in groups] == [
        "stack",
        "organisation",
        "split",
        "reader-based style",
        "checking tools",
        "testing policy",
    ]
    assert "- Checks answer: unanswered" in record  # "accept all defaults" cannot fill this in
    assert _values(record)["Chosen"] == "spotless, archunit, junit"
    assert "dependency-check" in _values(record)["Not configured"] and "secrets" in _values(record)["Not configured"]


def test_the_starter_template_writes_both_layouts_with_the_rule_named_by_its_map_row() -> None:
    template = _block("starter-java")
    files = re.findall(r"(?m)^@@ file: (.+)$", template)
    assert {"pom.xml", ".gitignore", ".gitattributes"} <= set(files)
    assert any("{{area_dir}}service/GreetingService.java" in f for f in files) and "StructureRulesTest" in template
    assert "D1: the service layer may not use the web layer" in template  # the rule's id is its map row's id
    assert "<lineEndings>UNIX</lineEndings>" in template and "forbidden-import" in template
    assert "Python" not in template  # one stack in this release


def _values(record: str) -> dict[str, str]:
    return {m.group(1): m.group(2).strip() for m in re.finditer(r"(?m)^- ([A-Za-z ]+): (.*)$", record)}


# ---------- a world for the bootstrap block


class New:
    """An empty place to start a project in: a Git setup, a scratch folder and the bootstrap block."""

    def __init__(self, root: Path, person: bool = True) -> None:
        self.root, self.scratch, self.folder, self.team = root, root / "scratch", root / "my-project", root / "team"
        self.scratch.mkdir()
        (self.team / "seats" / "builder-1").mkdir(parents=True)
        self.config = root / "gitconfig"
        if person:
            self.config.write_text(
                "[user]\n name = Test Person\n email = test@example.invalid\n[init]\n defaultBranch = main\n",
                encoding="utf-8",
            )
        self.env = {k: v for k, v in os.environ.items() if not k.upper().startswith(("GIT_", "AGENTTALK_"))}
        self.env.update(GIT_CONFIG_GLOBAL=str(self.config), GIT_CONFIG_NOSYSTEM="1", GIT_TERMINAL_PROMPT="0")
        self.script = root / "new-project.ps1"
        self.script.write_text(_block("new-project"), encoding="utf-8")
        self.template = root / "starter-java.txt"
        self.template.write_text(_block("starter-java"), encoding="utf-8")

    def np(self, stage: str, stop: str = "", **params: str) -> subprocess.CompletedProcess:
        values = {
            "Stage": stage,
            "Folder": self.folder,
            "Scratch": self.scratch,
            "Git": shutil.which("git"),
            "Team": self.team,
            "Template": self.template,
            **params,
        }
        argv = [PWSH, "-NoProfile", "-NonInteractive", "-File", str(self.script)]
        for key, value in values.items():
            if value is not None:
                argv += [f"-{key}", str(value)]
        if stop:
            argv += ["-StopAfter", stop]
        return subprocess.run(argv, env=self.env, capture_output=True, text=True, timeout=180)

    def spy(self, fail: str = "") -> Path:
        """A stand-in for git that logs every call, and fails any call that names `fail`."""
        log, cmd = self.root / "git-calls.log", self.root / "spygit.cmd"
        lines = ["@echo off", f'echo %*>> "{log}"']
        lines += [f'for %%a in (%*) do if "%%a"=="{fail}" exit /b 128'] if fail else []
        cmd.write_text("\r\n".join([*lines, f'"{shutil.which("git")}" %*']) + "\r\n", encoding="utf-8")
        return cmd

    def git(self, *args: str) -> str:
        done = subprocess.run(["git", "-C", str(self.folder), *args], env=self.env, capture_output=True, text=True)
        assert done.returncode == 0, f"git {args}: {done.stderr}"
        return done.stdout.strip()

    def write(self, name: str, text: str) -> None:
        path = self.folder / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8", newline="\n")

    def draft(self, **change: str) -> None:
        """The assistant's part: the choices record (the proposals, with the person's changes) and the map."""
        record = _block("template-choices")
        for old, new in change.items():
            line = old.replace("_", " ")
            assert f"- {line}:" in record, line
            record = re.sub(rf"(?m)^- {re.escape(line)}: .*$", f"- {line}: {new}", record)
        self.write(CHOICES, record + "\n")
        self.write(MAP, self.map("inferred"))

    @staticmethod
    def map(status: str) -> str:
        row = (
            f"| D1 | the service layer may not import the web layer | {status} | "
            "choice: C2 blob <choices-blob>; wrong if a service imports a web class |"
        )
        text = re.sub(r"(?m)^\| D1 \|.*$", lambda _m: row, _block("template-map"))
        return text.replace("| inferred |", f"| {status} |") + "\n"  # every row, as the maintainer confirms them

    def approval(self, proposed: str, independence: str = "same-vendor") -> None:
        self.write(
            "docs/profile/APPROVAL.md",
            f"# Approval of the project map\n- Proposed commit: {proposed}\n"
            "- Confirmed by (named maintainer): Test Person, 2026-12-09\n"
            "- Second reader's result: all rows hold\n- The person's words: \"yes\"\n"
            f"- review_independence: {independence}\n",
        )

    def start(self, **change: str) -> str:
        """init, draft and propose; returns the proposed commit."""
        _ok(self.np("init"))
        self.draft(**change)
        out = _ok(self.np("propose"))
        return re.search(r"proposed ([0-9a-f]{40})", out).group(1)

    def confirm(self, proposed: str) -> str:
        self.write(MAP, self.map("confirmed").replace("<choices-blob>", self.git("rev-parse", f"{proposed}:{CHOICES}")))
        self.approval(proposed)
        return re.search(r"approved ([0-9a-f]{40})", _ok(self.np("approve", Proposed=proposed))).group(1)

    def deliver(self, **change: str) -> tuple[str, str]:
        approved = self.confirm(self.start(**change))
        out = _ok(self.np("starter", Approved=approved))
        return approved, re.search(r"delivered ([0-9a-f]{40})", out).group(1)

    def tree(self, rev: str) -> list[str]:
        return self.git("ls-tree", "-r", "--name-only", rev).splitlines()


@pytest.fixture
def new(tmp_path_factory):
    return New(tmp_path_factory.mktemp("n"))


needs_windows = pytest.mark.skipif(os.name != "nt", reason="the git stand-in is a .cmd file")


def _refused(done: subprocess.CompletedProcess, words: str, code: int = 2) -> None:
    assert done.returncode == code, f"exit {done.returncode}\n{done.stdout}\n{done.stderr}"
    assert words in done.stderr, done.stderr


# ---------- the plan, the folder and the identity (8.2 steps 1 to 3)


@needs_pwsh
def test_a_declined_plan_changes_nothing_and_the_plan_names_what_it_will_do(new):
    out = _ok(new.np("plan", Maven="C:/tools/mvn.cmd", JavaHome="C:/jdk"))
    for words in (
        "docs/profile/CHOICES.md",
        "docs/profile/APPROVAL.md",
        "pom.xml",
        "git init",
        "-Dmaven.repo.local",
        str(new.scratch / "m2"),
        "target",
        "C:/tools/mvn.cmd",
        "download",
        "Nothing is installed",
    ):
        assert words in out, words
    assert not new.folder.exists() and list(new.scratch.iterdir()) == [], "a plan is only read and shown"


@needs_pwsh
@pytest.mark.parametrize("where", ["non-empty", "in-team", "seat", "team-inside"])
def test_a_folder_that_is_not_empty_or_is_in_the_team_is_refused_and_nothing_is_written(new, where):
    if where == "non-empty":
        new.folder.mkdir()
        (new.folder / "notes.txt").write_text("mine", encoding="utf-8")
    elif where == "in-team":
        new.folder = new.team / "my-project"
    elif where == "seat":
        new.folder = new.team / "seats" / "builder-1" / "project"
    else:
        new.folder = new.root
    before = sorted(p.relative_to(new.root).as_posix() for p in new.root.rglob("*") if ".git" not in p.parts)
    _refused(new.np("init"), "folder")
    assert before == sorted(p.relative_to(new.root).as_posix() for p in new.root.rglob("*") if ".git" not in p.parts)
    assert not (new.folder / ".git").exists() and not any(new.scratch.iterdir())


@needs_pwsh
def test_the_identity_is_the_persons_own_or_set_for_this_repository_only_never_an_agent(tmp_path_factory):
    bare = New(tmp_path_factory.mktemp("n"), person=False)  # no Git name or email anywhere
    _refused(bare.np("init"), "name and email")
    assert not bare.folder.exists(), "nothing is created before the identity is known"
    for agent in ("Claude", "codex-bot", "agenttalk"):
        _refused(bare.np("init", Name=agent, Email="p@example.invalid"), "agent")
    _ok(bare.np("init", Name="Pat Doe", Email="pat@example.invalid"))
    assert bare.git("config", "--local", "user.name") == "Pat Doe"
    assert not bare.config.exists(), "the person's global Git configuration is never written"
    # the person's configuration is used when it exists, and nothing is added to the repository
    own = New(tmp_path_factory.mktemp("n"))
    _ok(own.np("init"))
    assert (
        subprocess.run(
            ["git", "-C", str(own.folder), "config", "--local", "user.name"], capture_output=True, env=own.env
        ).returncode
        == 1
    )


# ---------- the checks question and the unsupported choices (2.7)


@needs_pwsh
def test_accept_all_defaults_stops_at_the_checks_question_until_it_gets_its_own_yes(new):
    _ok(new.np("init"))
    new.draft()  # every proposal as written: the question is not answered
    _refused(new.np("propose"), "accept all defaults does not answer the checks question")
    assert (
        subprocess.run(["git", "-C", str(new.folder), "rev-parse", "HEAD"], capture_output=True, env=new.env).returncode
        != 0
    )
    new.draft(Checks_answer="smaller set")
    proposed = re.search(r"proposed ([0-9a-f]{40})", _ok(new.np("propose"))).group(1)
    record = _values(new.git("show", f"{proposed}:{CHOICES}"))
    assert record["Checks answer"] == "smaller set" and record["Chosen"] == record["Configured"] == ", ".join(SMALLER)


@needs_pwsh
@pytest.mark.parametrize(
    ("change", "choice"),
    [
        ({"Build": "Gradle"}, "Gradle"),
        ({"Database": "PostgreSQL"}, "PostgreSQL"),
        ({"Framework": "Quarkus"}, "Quarkus"),
        ({"Split": "separate services"}, "separate services"),
        ({"Tests": "TestNG"}, "TestNG"),
        ({"Organisation": "functions only"}, "functions only"),
    ],
    ids=lambda v: v if isinstance(v, str) else None,
)
def test_a_confirmed_choice_the_starter_does_not_support_is_refused_plainly_and_no_default_is_written(
    new, change, choice
):
    approved = new.confirm(new.start(Checks_answer="smaller set", **change))
    done = new.np("starter", Approved=approved)
    _refused(done, f"This starter does not support {choice}; nothing was substituted.", code=5)
    assert new.git("rev-parse", "HEAD") == approved and new.tree("HEAD") == sorted(new.tree("HEAD"))
    assert not any(p for p in new.tree("HEAD") if not p.startswith("docs/profile/")), "no starter, no default"
    assert not (new.folder / "pom.xml").exists()


@needs_pwsh
@pytest.mark.parametrize(
    ("change", "what"),
    [
        ({"Language": "Python", "Framework": "FastAPI", "Build": "pyproject.toml", "Tests": "pytest"}, "python"),
        ({"Checks_answer": "full set"}, "full set"),
    ],
)
def test_a_python_choice_or_the_full_check_set_ends_with_the_map_and_the_choices_and_the_fixed_sentence(
    new, change, what
):
    change = {"Checks_answer": "smaller set", **change}
    approved = new.confirm(new.start(**change))
    done = new.np("starter", Approved=approved)
    _refused(done, NO_STARTER, code=5)
    assert "delivered" not in done.stdout + done.stderr.replace("no delivered revision", ""), (
        "there is no delivered revision"
    )
    assert new.git("rev-parse", "HEAD") == approved
    assert sorted(new.tree("HEAD")) == sorted(["docs/profile/APPROVAL.md", CHOICES, MAP])


# ---------- the order: confirmation before code, approved and delivered


@needs_pwsh
def test_nothing_but_the_profile_exists_until_the_person_has_confirmed_and_the_starter_refuses_before(new):
    proposed = new.start(Checks_answer="smaller set")
    assert sorted(new.tree(proposed)) == sorted([CHOICES, MAP]), "the proposed commit holds no code"
    assert f"choice: C2 blob {new.git('rev-parse', f'{proposed}:{CHOICES}')}" in new.git("show", f"{proposed}:{MAP}")
    _refused(new.np("starter", Approved=proposed), "not approved")
    new.write(MAP, new.map("confirmed").replace("<choices-blob>", "0" * 40))
    _refused(new.np("approve", Proposed=proposed), "APPROVAL.md")  # no approval record yet
    new.approval(proposed, independence="")
    _refused(new.np("approve", Proposed=proposed), "review_independence")
    new.approval("f" * 40)
    _refused(new.np("approve", Proposed=proposed), "proposed commit")
    assert new.git("rev-parse", "HEAD") == proposed and not (new.folder / "pom.xml").exists()


@needs_pwsh
def test_code_written_before_the_person_confirmed_stops_the_proposal(new):
    _ok(new.np("init"))
    new.draft(Checks_answer="smaller set")
    new.write("src/main/java/App.java", "class App {}")
    _refused(new.np("propose"), "before the person has confirmed anything")
    assert (
        subprocess.run(["git", "-C", str(new.folder), "rev-parse", "HEAD"], capture_output=True, env=new.env).returncode
        != 0
    )


@needs_pwsh
@pytest.mark.parametrize("organisation", ["function-first", "layers-only"])
def test_the_starter_descends_from_the_approval_with_the_same_map_and_nothing_changed_in_the_profile(new, organisation):
    approved, delivered = new.deliver(Checks_answer="smaller set", Organisation=organisation)
    assert approved != delivered and new.git("rev-parse", "HEAD") == delivered
    subprocess.run(["git", "-C", str(new.folder), "merge-base", "--is-ancestor", approved, delivered], check=True)
    assert new.git("rev-parse", f"{approved}:{MAP}") == new.git("rev-parse", f"{delivered}:{MAP}")
    assert new.git("diff", "--name-only", approved, delivered, "--", "docs/profile") == ""
    assert "docs/profile/APPROVAL.md" in new.tree(approved) and not any(p == "pom.xml" for p in new.tree(approved))
    assert new.git("rev-list", "--parents", "-n", "1", delivered).split()[1] == approved, (
        "one commit on top of the approval"
    )
    layout = "app/greeting/service/" if organisation == "function-first" else "app/service/"
    assert any(layout in p for p in new.tree(delivered)) and "pom.xml" in new.tree(delivered)
    assert {new.git("log", "-1", "--format=%an <%ae>", rev) for rev in (approved, delivered)} == {
        "Test Person <test@example.invalid>"
    }
    assert new.git("status", "--porcelain") == ""
    assert "nothing to do" in _ok(new.np("starter", Approved=approved)), "a rerun finds the starter in place"


@needs_pwsh
def test_a_run_cut_short_resumes_and_a_leftover_that_is_not_the_wizards_own_is_refused(new):
    done = new.np("init", stop="init")
    assert done.returncode == 99 and (new.folder / ".git").exists()
    _ok(new.np("init"))  # the folder holds the wizard's own work, recorded before it was made: resume
    new.draft(Checks_answer="smaller set")
    proposed = re.search(r"proposed ([0-9a-f]{40})", _ok(new.np("propose"))).group(1)
    approved = new.confirm(proposed)
    assert new.np("starter", stop="starter-written", Approved=approved).returncode == 99
    assert (new.folder / "pom.xml").exists() and new.git("rev-parse", "HEAD") == approved
    (new.folder / "pom.xml").write_text("someone else's", encoding="utf-8")
    _refused(new.np("starter", Approved=approved), "pom.xml")
    (new.folder / "pom.xml").unlink()
    delivered = re.search(r"delivered ([0-9a-f]{40})", _ok(new.np("starter", Approved=approved))).group(1)
    assert new.git("rev-parse", "HEAD") == delivered and new.git("status", "--porcelain") == ""


@needs_pwsh
@pytest.mark.parametrize("kind", ["claude", "codex"])
def test_every_seat_holds_the_starter_the_same_map_and_the_delivered_revision(tmp_path_factory, kind):
    new = New(tmp_path_factory.mktemp("n"))
    approved, delivered = new.deliver(Checks_answer="smaller set")
    world = World(tmp_path_factory.mktemp("w"), kind)
    world.source, world.sha, world.map_blob = new.folder, delivered, new.git("rev-parse", f"{delivered}:{MAP}")
    from test_project_setup_wizard import script

    script(world.root)
    out = _ok(world.run(Approved=approved))
    assert delivered in out
    assert world.head(world.seat) == delivered and world.git(world.seat, "rev-parse", f"HEAD:{MAP}") == world.map_blob
    for path in new.tree(delivered):
        assert (world.seat / path).is_file(), path
    assert (world.seat / world.team).read_bytes() == world.w8, "the team's rules are kept next to the project"


# ---------- the checks of the starter, the negative check, the missing tool


def _starter_project(tmp_path_factory, organisation: str = "function-first"):
    new = New(tmp_path_factory.mktemp("n"))
    new.deliver(Checks_answer="smaller set", Organisation=organisation)
    check = new.root / "starter-check.ps1"
    check.write_text(_block("starter-check"), encoding="utf-8")
    return new, check


def _check(new: New, check: Path, negative: bool = False, maven: Path = MAVEN, java: Path = JAVA_HOME, wait: int = 900):
    argv = [
        PWSH,
        "-NoProfile",
        "-NonInteractive",
        "-File",
        str(check),
        "-Project",
        str(new.folder),
        "-Maven",
        str(maven),
        "-JavaHome",
        str(java),
        "-Repo",
        str(m2()),
        "-Scratch",
        str(new.scratch),
    ]
    return subprocess.run(
        argv + (["-Negative"] if negative else []), env=new.env, capture_output=True, text=True, timeout=wait
    )


_M2: list[Path] = []


def m2() -> Path:
    """One Maven repository for the whole run, in a scratch folder, never the person's own."""
    if not _M2:
        base = Path(os.environ.get("AGENTTALK_SCRATCH") or Path(__file__).resolve().parents[1] / ".pytest_cache")
        _M2.append(base / "project-setup-m2")
    return _M2[0]


@needs_pwsh
@pytest.mark.parametrize("what", ["no-jdk", "no-maven", "no-jdk-here", "no-maven-here", "no-jdk-drive"])
def test_a_missing_tool_is_reported_as_a_missing_tool_not_as_a_broken_rule(tmp_path_factory, what):
    new, check = _starter_project(tmp_path_factory)
    here = tmp_path_factory.mktemp("none")  # a place that exists, holding nothing: the same on every OS
    java = {"no-jdk": Path("C:/no/such/jdk"), "no-jdk-here": here / "jdk", "no-jdk-drive": Path("Q:/no/such/jdk")}.get(
        what, JAVA_HOME
    )
    maven = here / ("mvn.cmd" if os.name == "nt" else "mvn") if what == "no-maven-here" else Path("C:/no/such/mvn.cmd")
    if what in ("no-maven", "no-maven-here") and not JAVA_HOME.is_dir():
        pytest.skip("a real JDK is needed to reach the Maven check (AGENTTALK_TEST_JAVA_HOME)")
    done = _check(new, check, negative=True, maven=maven, java=java)
    assert (
        done.returncode == 4
        and "MISSING TOOL" in done.stderr
        and ("Maven" if "maven" in what else "JDK") in done.stderr
    )
    assert "D1" not in done.stdout + done.stderr, "a missing tool must never look like a rule failure"
    assert not (new.folder / "target").exists()


@needs_build_tools
@pytest.mark.parametrize("organisation", ["function-first", "layers-only"])
def test_the_configured_checks_pass_and_equal_the_choices_record_and_the_negative_fixture_fails_for_its_rule(
    tmp_path_factory, organisation
):
    new, check = _starter_project(tmp_path_factory, organisation)
    done = _check(new, check)
    assert done.returncode == 0, f"{done.stdout}\n{done.stderr}"
    ran = re.findall(r"(?m)^RAN: (\w+)", done.stdout)
    pom = (new.folder / "pom.xml").read_text(encoding="utf-8")
    configured = [
        name
        for name, marker in (
            ("spotless", "spotless-maven-plugin"),
            ("archunit", "archunit-junit5"),
            ("junit", "spring-boot-starter-test"),
        )
        if marker in pom
    ]
    record = _values(new.git("show", f"HEAD:{CHOICES}"))
    assert ran == configured == SMALLER == record["Configured"].split(", ") == record["Chosen"].split(", ")
    assert new.git("status", "--porcelain") == "", "the build writes only the ignored target folder"
    negative = _check(new, check, negative=True)
    assert negative.returncode == 0, f"{negative.stdout}\n{negative.stderr}"
    assert (
        "failed for rule D1" in negative.stdout and "D1: the service layer may not use the web layer" in negative.stdout
    )
    assert any(p.startswith("fixtures/") and "BadService" in p for p in new.tree("HEAD")) and not any(
        p.startswith("src/") and "Bad" in p for p in new.tree("HEAD")
    )
    assert new.git("status", "--porcelain") == ""
    again = _check(new, check)  # the negative run left nothing behind that would break the normal one
    assert again.returncode == 0, again.stdout


@needs_build_tools
def test_a_negative_check_that_passes_or_fails_for_another_reason_is_not_reported_as_the_rule_working(tmp_path_factory):
    new, check = _starter_project(tmp_path_factory, "layers-only")
    fixture = (
        new.folder
        / "fixtures"
        / "forbidden-import"
        / "java"
        / "com"
        / "example"
        / "app"
        / "fixture"
        / "service"
        / "BadService.java"
    )
    fixture.write_text(
        fixture.read_text(encoding="utf-8") + "\nthis is not java\n", encoding="utf-8"
    )  # fails to compile: not for D1
    other = _check(new, check, negative=True)
    assert other.returncode == 7 and "ANOTHER REASON" in other.stderr and "failed for rule" not in other.stdout
    fixture.write_text(
        "package com.example.app.fixture.service;\n\npublic class BadService {}\n", encoding="utf-8"
    )  # no import: the rule never fires
    passed = _check(new, check, negative=True)
    assert passed.returncode == 6 and "DID NOT FAIL" in passed.stderr


# ---------- fix round 1: the decision, failed observations, identity, recovery, plan mode, the solo route


def _row_inferred(n: New, blob: str) -> None:
    n.write(MAP, re.sub(r"(?m)^(\| X1 \|.*)\| confirmed \|", r"\1| inferred |", (n.folder / MAP).read_text("utf-8")))


def _no_line(start: str):
    def cut(n: New, blob: str) -> None:
        text = (n.folder / "docs/profile/APPROVAL.md").read_text("utf-8")
        n.write("docs/profile/APPROVAL.md", "\n".join(ln for ln in text.splitlines() if not ln.startswith(start)))

    return cut


def _choices_changed(n: New, blob: str) -> None:
    n.write(CHOICES, (n.folder / CHOICES).read_text("utf-8").replace("Reader level: 1", "Reader level: 3"))


def _answer_cleared(n: New, blob: str) -> None:  # the pin follows the file, so only the answer is wrong
    n.write(
        CHOICES,
        (n.folder / CHOICES).read_text("utf-8").replace("Checks answer: smaller set", "Checks answer: unanswered"),
    )
    n.write(MAP, (n.folder / MAP).read_text("utf-8").replace(blob, n.git("hash-object", "--", str(n.folder / CHOICES))))


def _no_x_rows(n: New, blob: str) -> None:
    text = (n.folder / MAP).read_text("utf-8")
    n.write(MAP, "\n".join(ln for ln in text.splitlines() if not re.match(r"\| X\d \|", ln)) + "\n")


def _placeholder_left(n: New, blob: str) -> None:
    n.write(MAP, (n.folder / MAP).read_text("utf-8") + "\nleft over: choice: <choices-blob>\n")


def _other_proposal(n: New, blob: str) -> None:
    text = (n.folder / "docs/profile/APPROVAL.md").read_text("utf-8")
    n.write("docs/profile/APPROVAL.md", re.sub(r"[0-9a-f]{40}", "a" * 40, text))


@needs_pwsh
@pytest.mark.parametrize(
    ("change", "words"),
    [
        (_row_inferred, "not confirmed"),
        (_no_line("- Confirmed by"), "maintainer with a date"),
        (_no_line("- Second reader"), "second reader"),
        (_no_line("- The person"), "words of the person"),
        (_choices_changed, "choices changed after they were proposed"),
        (_answer_cleared, "checks question has no answer"),
        (_no_line("- review_independence"), "no review_independence"),
        (_no_x_rows, "has no row X"),
        (_other_proposal, "proposed commit"),
        (_no_line("- Proposed commit"), "proposed commit"),
        (_placeholder_left, "placeholder"),
    ],
    ids=[
        "row-inferred",
        "no-maintainer",
        "no-reader-result",
        "no-words",
        "choices-changed",
        "answer-cleared",
        "no-independence",
        "no-x-rows",
        "other-proposal",
        "no-proposal-line",
        "placeholder-left",
    ],
)
def test_approve_and_the_starter_each_refuse_an_incomplete_or_changed_decision(new, change, words):
    proposed = new.start(Checks_answer="smaller set")
    blob = new.git("rev-parse", f"{proposed}:{CHOICES}")
    new.write(MAP, new.map("confirmed").replace("<choices-blob>", blob))
    new.approval(proposed)
    change(new, blob)
    _refused(new.np("approve", Proposed=proposed), words)
    assert new.git("rev-parse", "HEAD") == proposed
    new.git("add", "docs/profile")  # the same decision committed by hand: the starter must not trust it either
    new.git("commit", "-qm", "by hand")
    _refused(new.np("starter", Approved=new.git("rev-parse", "HEAD")), words)
    assert not (new.folder / "pom.xml").exists()


@needs_pwsh
@needs_windows
def test_a_failed_git_observation_stops_the_starter_instead_of_authorizing_a_write(new):
    approved = new.confirm(new.start(Checks_answer="smaller set"))
    (new.folder / "notes.txt").write_text("mine", encoding="utf-8")
    _refused(new.np("starter", Approved=approved, Git=new.spy(fail="status")), "git exit 128")
    assert new.git("rev-parse", "HEAD") == approved and not (new.folder / "pom.xml").exists()


@needs_pwsh
@needs_windows
def test_plan_mode_starts_no_program_at_all(new):
    out = _ok(new.np("plan", Git=new.spy()))
    assert "nothing has been written or run yet" in out
    assert not (new.root / "git-calls.log").exists(), "not even a Git version or configuration query before the yes"
    _ok(new.np("init", Git=new.spy()))
    assert (new.root / "git-calls.log").exists(), "the Git reads happen at init, after the yes"


@needs_pwsh
def test_the_identity_in_effect_is_checked_never_set_empty_and_a_repeat_init_keeps_the_persons_own(tmp_path_factory):
    agent = New(tmp_path_factory.mktemp("n"), person=False)
    agent.config.write_text("[user]\n name = codex-bot\n email = bot@example.invalid\n", encoding="utf-8")
    _refused(agent.np("init"), "agent")  # inherited, not given: still refused
    assert not agent.folder.exists()
    stray = New(tmp_path_factory.mktemp("n"), person=False)  # a valid identity local to the scratch folder only
    subprocess.run(["git", "-C", str(stray.scratch), "init", "-q"], env=stray.env, check=True)
    for key, value in (("user.name", "Scratch Person"), ("user.email", "s@example.invalid")):
        subprocess.run(["git", "-C", str(stray.scratch), "config", key, value], env=stray.env, check=True)
    _refused(stray.np("init"), "name and email")
    assert not stray.folder.exists(), "no empty identity is set, no folder is made"
    own = New(tmp_path_factory.mktemp("n"), person=False)
    _ok(own.np("init", Name="Pat Doe", Email="pat@example.invalid"))
    assert "Pat Doe" in _ok(own.np("init")), "the identity saved locally the first time is accepted again"


@needs_pwsh
def test_a_stage_cut_short_after_its_commit_resumes_and_later_edits_are_refused_not_adopted(new):
    _ok(new.np("init"))
    new.draft(Checks_answer="smaller set")
    assert new.np("propose", stop="proposed").returncode == 99
    proposed = re.search(r"proposed ([0-9a-f]{40})", _ok(new.np("propose"))).group(1)
    assert proposed == new.git("rev-parse", "HEAD")
    new.write(MAP, new.map("confirmed").replace("<choices-blob>", new.git("rev-parse", f"{proposed}:{CHOICES}")))
    new.approval(proposed)
    assert new.np("approve", stop="approved", Proposed=proposed).returncode == 99
    approved = re.search(r"approved ([0-9a-f]{40})", _ok(new.np("approve", Proposed=proposed))).group(1)
    assert approved == new.git("rev-parse", "HEAD")
    assert new.np("starter", stop="committed", Approved=approved).returncode == 99
    assert "nothing to do" in _ok(new.np("starter", Approved=approved))
    (new.folder / MAP).write_text("an uncommitted correction", encoding="utf-8")
    _refused(new.np("starter", Approved=approved), "changes since")
    new.git("checkout", "--", MAP)
    (new.folder / "pom.xml").write_text("edited by someone", encoding="utf-8")
    new.git("commit", "-qam", "an extra commit")
    _refused(new.np("starter", Approved=approved), "not adopted")


@needs_pwsh
def test_a_starter_file_cut_short_midway_never_reaches_its_place_and_the_run_resumes(new):
    approved = new.confirm(new.start(Checks_answer="smaller set"))
    assert new.np("starter", stop="starter-part", Approved=approved).returncode == 99
    assert not (new.folder / "pom.xml").exists() and new.git("rev-parse", "HEAD") == approved
    assert "delivered" in _ok(new.np("starter", Approved=approved))
    assert (
        "</project>" in (new.folder / "pom.xml").read_text(encoding="utf-8") and new.git("status", "--porcelain") == ""
    )


@needs_pwsh
def test_a_supported_java_choice_without_a_team_still_gets_its_starter_and_skips_only_the_seats(new):
    new.team = None
    approved, delivered = new.deliver(Checks_answer="smaller set")
    assert approved != delivered and "pom.xml" in new.tree(delivered)
    flat = _flat(_text())
    assert "ends after step 7 of section 10 only when there is no starter" in flat
    assert "A supported Java choice without a team is not that case" in flat and "skips seat preparation" in flat


# ---------- fix round 2: the named proposal, every Git exit, the staging claim, Git's words


@needs_pwsh
def test_choices_changed_with_the_map_repinned_to_match_are_refused_against_the_named_proposal(new):
    proposed = new.start(Organisation="function-first", Checks_answer="smaller set")
    new.write(CHOICES, (new.folder / CHOICES).read_text("utf-8").replace("function-first", "layers-only"))
    repinned = new.git("hash-object", "--", str(new.folder / CHOICES))
    assert repinned != new.git("rev-parse", f"{proposed}:{CHOICES}")
    new.write(MAP, new.map("confirmed").replace("<choices-blob>", repinned))  # records agree with each other
    new.approval(proposed)
    _refused(new.np("approve", Proposed=proposed), "ask for a new proposal")
    new.git("add", "docs/profile")
    new.git("commit", "-qm", "by hand")
    _refused(new.np("starter", Approved=new.git("rev-parse", "HEAD")), "ask for a new proposal")
    assert not (new.folder / "pom.xml").exists()


@needs_pwsh
@needs_windows
def test_a_failed_hash_of_the_choices_stops_the_proposal_before_any_commit(new):
    _ok(new.np("init"))
    new.draft(Checks_answer="smaller set")
    _refused(new.np("propose", Git=new.spy(fail="hash-object")), "git exit 128")
    assert "<choices-blob>" in (new.folder / MAP).read_text("utf-8")
    assert (
        subprocess.run(["git", "-C", str(new.folder), "rev-parse", "--verify", "-q", "HEAD"], env=new.env).returncode
        == 1
    )


@needs_pwsh
def test_the_staging_folder_is_claimed_before_use_and_only_what_the_run_recorded_is_removed(new):
    approved = new.confirm(new.start(Checks_answer="smaller set"))
    stage = new.folder / ".git" / "wizard-stage"
    stage.mkdir()
    (stage / "note.txt").write_text("somebody else's", encoding="utf-8")
    _refused(new.np("starter", Approved=approved), "never claimed")
    assert (stage / "note.txt").exists() and not (new.folder / "pom.xml").exists()
    (stage / "note.txt").unlink()
    stage.rmdir()
    assert new.np("starter", stop="starter-part", Approved=approved).returncode == 99  # the real cut-short write
    assert (stage / "pom.xml").stat().st_size == 40
    (stage / "note.txt").write_text("somebody else's", encoding="utf-8")
    _refused(new.np("starter", Approved=approved), "did not record")
    assert (stage / "note.txt").exists() and (stage / "pom.xml").exists(), "kept, not cleared"
    (stage / "note.txt").unlink()
    assert "delivered" in _ok(new.np("starter", Approved=approved))
    assert not stage.exists() and new.git("status", "--porcelain") == ""


@needs_pwsh
@needs_windows
def test_the_not_inside_another_repository_check_asks_git_for_its_untranslated_words(tmp_path_factory):
    new, other = New(tmp_path_factory.mktemp("n")), New(tmp_path_factory.mktemp("n"))
    cmd = new.root / "germangit.cmd"
    real, seen = shutil.which("git"), new.root / "env-seen.log"
    for key in ("LC_ALL", "LANGUAGE"):
        new.env.pop(key, None)
    lines = [
        "@echo off",
        'echo %*| findstr /c:"--show-toplevel" >nul',
        "if errorlevel 1 goto real",
        'if "%LC_ALL%"=="C" if "%LANGUAGE%"=="C" goto real',
        "echo fatal: Kein Git-Repository (oder irgendein Elternverzeichnis) 1>&2",
        "exit /b 128",
        ":real",
        f'echo [%LC_ALL%][%LANGUAGE%]>> "{seen}"',
        f'"{real}" %*',
    ]
    cmd.write_text("\r\n".join(lines) + "\r\n", encoding="utf-8")
    _ok(new.np("init", Git=cmd))
    calls = seen.read_text().splitlines()  # the first line is the one check, the rest ran without them
    assert calls[0] == "[C][C]" and all(line == "[][]" for line in calls[1:]) and len(calls) > 1, calls
    always = new.root / "always.cmd"  # Git's words that are not the known ones: still refused, nothing started
    always.write_text("@echo off\r\necho fatal: Kein Git-Repository 1>&2\r\nexit /b 128\r\n", encoding="utf-8")
    _refused(other.np("init", Git=always), "could not say")
    assert not other.folder.exists()


@needs_pwsh
def test_approve_refuses_an_approval_that_names_another_commit_than_the_one_it_was_given(new):
    proposed = new.start(Checks_answer="smaller set")
    new.write("docs/profile/NOTE.md", "a note")
    new.git("add", "docs/profile")
    new.git("commit", "-qm", "a later commit on the proposal")
    later = new.git("rev-parse", "HEAD")
    new.write(MAP, new.map("confirmed").replace("<choices-blob>", new.git("rev-parse", f"{proposed}:{CHOICES}")))
    new.approval(proposed)  # names the proposal, approve is told the later commit
    _refused(new.np("approve", Proposed=later), "does not name the proposed commit")


def _cut_short(new: New) -> tuple[str, Path, Path]:
    """A starter run cut short midway: the approved commit, its staging folder and its claim marker."""
    approved = new.confirm(new.start(Checks_answer="smaller set"))
    assert new.np("starter", stop="starter-part", Approved=approved).returncode == 99
    (marker,) = new.scratch.glob("starter-stage*.claim")
    return approved, new.folder / ".git" / "wizard-stage", marker


@needs_pwsh
@pytest.mark.parametrize(
    "entry", ["../outside.txt", "ABSOLUTE", "../wizard-stage-evil/victim.txt"]
)  # the last: a sibling that shares the name's start
def test_a_claim_marker_that_lists_a_path_outside_the_staging_folder_deletes_nothing(new, entry):
    approved, stage, marker = _cut_short(new)
    outside = Path(os.path.normpath(stage / entry)) if entry != "ABSOLUTE" else new.root / "absolute-outside.txt"
    outside.parent.mkdir(exist_ok=True)
    outside.write_text("not the wizard's", encoding="utf-8")
    listed = entry if entry != "ABSOLUTE" else str(outside)
    marker.write_text("\n".join([*marker.read_text("utf-8").splitlines(), listed]), encoding="utf-8")
    _refused(new.np("starter", Approved=approved), "not inside")
    assert outside.exists() and (stage / "pom.xml").exists() and marker.exists()


@needs_pwsh
def test_a_claim_marker_that_names_another_folder_is_refused_and_kept(new):
    approved, stage, marker = _cut_short(new)
    lines = marker.read_text("utf-8").splitlines()
    marker.write_text("\n".join(["/somebody/elses/project", *lines[1:]]), encoding="utf-8")
    _refused(new.np("starter", Approved=approved), "does not name")
    assert marker.exists() and (stage / "pom.xml").exists()


@needs_pwsh
def test_two_projects_sharing_one_scratch_folder_never_touch_each_others_marker_or_staging(tmp_path_factory):
    first, second = New(tmp_path_factory.mktemp("n")), New(tmp_path_factory.mktemp("n"))
    second.scratch = first.scratch  # one scratch folder for both
    approved, stage, marker = _cut_short(first)
    before = (marker.read_text("utf-8"), (stage / "pom.xml").read_bytes())
    _approved, delivered = second.deliver(Checks_answer="smaller set")
    assert delivered and "pom.xml" in second.tree(delivered)
    assert (marker.read_text("utf-8"), (stage / "pom.xml").read_bytes()) == before
    assert len(list(first.scratch.glob("starter-stage*.claim"))) == 1


@needs_pwsh
def test_a_leftover_claim_marker_of_another_folder_is_never_removed_even_without_a_staging_folder(new):
    approved, stage, marker = _cut_short(new)
    shutil.rmtree(stage)
    marker.write_text(
        "\n".join(["/somebody/elses/project", *marker.read_text("utf-8").splitlines()[1:]]), encoding="utf-8"
    )
    _refused(new.np("starter", Approved=approved), "does not name")
    assert marker.exists()


# ---------- fix round 4: the actual approval template, corrections, Maven's failure settings, hooks


def _filled_template(proposed: str, independence: str) -> str:
    """The page's own template-approval block with every placeholder filled in, as the page tells an assistant to."""
    text = _block("template-approval")
    for old, value in (
        ("<the 40-character id of the proposal the person read>", proposed),
        ("<name>, <date>", "Test Person, 2026-12-09"),
        ("<id>", "abc"),
        ("<sha>", "def"),
        ("<holds / half-right / wrong per row, or the file of it>", "all rows hold"),
        ("<what they wrote when confirming>", "yes"),
        ("<another-vendor | same-vendor>", independence),
        ("<yes, quoted>", '"yes"'),
    ):
        assert old in text, old
        text = text.replace(old, value)
    assert not re.search(r"<[a-z]", text), "a placeholder is left"
    return text + "\n"


@needs_pwsh
@pytest.mark.parametrize("independence", ["another-vendor", "same-vendor"])
def test_a_filled_in_copy_of_the_pages_own_approval_template_passes_approve_and_the_starter(new, independence):
    proposed = new.start(Checks_answer="smaller set")
    new.write(MAP, new.map("confirmed").replace("<choices-blob>", new.git("rev-parse", f"{proposed}:{CHOICES}")))
    new.write("docs/profile/APPROVAL.md", _filled_template(proposed, independence))
    approved = re.search(r"approved ([0-9a-f]{40})", _ok(new.np("approve", Proposed=proposed))).group(1)
    assert "delivered" in _ok(new.np("starter", Approved=approved))


@needs_build_tools
def test_an_inherited_fail_never_setting_cannot_fake_a_pass_on_a_broken_starter(tmp_path_factory):
    new, check = _starter_project(tmp_path_factory)
    (new.folder / "pom.xml").write_text("<project>", encoding="utf-8")  # Maven cannot even read it
    new.env["MAVEN_ARGS"] = "-fn"  # "never fail the build": Maven exits 0 on any project result
    done = _check(new, check)
    assert done.returncode == 1 and "configured check failed" in done.stderr, f"{done.stdout}\n{done.stderr}"
    assert "checks passed" not in done.stdout


@needs_build_tools  # the JDK is real: only the Maven step is a stand-in
@needs_windows
def test_a_build_that_exits_zero_without_running_every_configured_check_is_not_a_pass(tmp_path_factory):
    new, check = _starter_project(tmp_path_factory)
    quiet = new.root / "quiet-mvn.cmd"
    quiet.write_text("@echo off\r\necho BUILD SUCCESS\r\nexit /b 0\r\n", encoding="utf-8")
    done = _check(new, check, maven=quiet, java=JAVA_HOME)
    assert done.returncode == 1 and "spotless" in done.stderr and "did not run" in done.stderr, done.stderr
    assert "checks passed" not in done.stdout


@needs_pwsh
def test_a_changed_choice_can_be_proposed_again_and_only_the_newest_proposal_can_be_approved(new):
    first = new.start(Checks_answer="smaller set")
    new.write(CHOICES, (new.folder / CHOICES).read_text("utf-8").replace("Reader level: 1", "Reader level: 3"))
    second = re.search(r"proposed ([0-9a-f]{40})", _ok(new.np("propose"))).group(1)
    assert second != first and new.git("rev-parse", "HEAD") == second and new.git("rev-parse", "HEAD~1") == first
    blob = new.git("rev-parse", f"{second}:{CHOICES}")
    assert blob != new.git("rev-parse", f"{first}:{CHOICES}")
    assert set(re.findall(r"choice: C\d+ blob ([0-9a-f]{40})", new.git("show", f"{second}:{MAP}"))) == {blob}
    assert new.git("status", "--porcelain") == ""
    new.write(MAP, new.map("confirmed").replace("<choices-blob>", blob))
    new.approval(first)  # the read of the OLD proposal
    assert new.np("approve", Proposed=first).returncode == 2  # the old id: HEAD is not that proposal
    _refused(new.np("approve", Proposed=second), "does not name the proposed commit")
    new.approval(second)
    assert "approved" in _ok(new.np("approve", Proposed=second))


@needs_pwsh
def test_a_correction_with_any_other_file_changed_is_still_refused(new):
    new.start(Checks_answer="smaller set")
    new.write(CHOICES, (new.folder / CHOICES).read_text("utf-8").replace("Reader level: 1", "Reader level: 3"))
    (new.folder / "notes.txt").write_text("not a record", encoding="utf-8")
    _refused(new.np("propose"), "outside")
    assert (
        subprocess.run(["git", "-C", str(new.folder), "rev-parse", "--verify", "-q", "HEAD~1"], env=new.env).returncode
        == 1
    ), "no corrected proposal was committed"


@needs_pwsh
def test_a_proposal_cannot_be_redone_once_the_folder_holds_an_approval(new):
    new.confirm(new.start(Checks_answer="smaller set"))
    new.write(CHOICES, (new.folder / CHOICES).read_text("utf-8").replace("Reader level: 1", "Reader level: 3"))
    _refused(new.np("propose"), "not the wizard's own proposal")


def _link(link: Path, target: Path) -> None:
    """A directory link that reaches `target`: a junction on Windows (no privilege needed), a symlink elsewhere."""
    if os.name == "nt":
        done = subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(target)], capture_output=True, text=True)
        made = done.returncode == 0
    else:
        try:
            os.symlink(target, link, target_is_directory=True)
            made = True
        except OSError:
            made = False
    if not made:
        pytest.skip("a directory link cannot be made on this machine (no privilege or no support)")


@needs_pwsh
@pytest.mark.parametrize("hidden", [False, True])  # a hidden link is only seen when the listing asks for hidden items
def test_a_link_inside_the_staging_folder_never_gets_a_file_outside_it_deleted(new, hidden):
    approved, stage, marker = _cut_short(new)
    away = new.root / "away"
    away.mkdir()
    (away / "victim.txt").write_text("not the wizard's", encoding="utf-8")
    name = ".lnk" if hidden and os.name != "nt" else "lnk"
    _link(stage / name, away)
    if hidden and os.name == "nt":
        subprocess.run(["attrib", "+h", "/L", str(stage / name)], check=True, capture_output=True)
    marker.write_text("\n".join([*marker.read_text("utf-8").splitlines(), f"{name}/victim.txt"]), encoding="utf-8")
    _refused(new.np("starter", Approved=approved), "link")
    assert (away / "victim.txt").exists() and marker.exists() and (stage / "pom.xml").exists()


@needs_pwsh
def test_a_staging_folder_that_is_itself_a_link_never_gets_the_files_behind_it_deleted(new):
    approved, stage, marker = _cut_short(new)
    away = new.root / "away"
    away.mkdir()
    for name in marker.read_text("utf-8").splitlines()[1:]:  # files named exactly like the marker's entries
        (away / name).parent.mkdir(parents=True, exist_ok=True)
        (away / name).write_text("not the wizard's", encoding="utf-8")
    shutil.rmtree(stage)
    _link(stage, away)
    _refused(new.np("starter", Approved=approved), "link")
    assert marker.exists() and all((away / n).exists() for n in marker.read_text("utf-8").splitlines()[1:])


@needs_pwsh
def test_the_marker_names_its_folder_in_exactly_the_files_own_case_where_names_are_case_sensitive(new):
    approved, stage, marker = _cut_short(new)
    lines = marker.read_text("utf-8").splitlines()
    marker.write_text("\n".join([lines[0].swapcase(), *lines[1:]]), encoding="utf-8")
    done = new.np("starter", Approved=approved)
    if os.name == "nt":  # case-insensitive names: the same folder in other letters is the same folder
        assert "delivered" in _ok(done)
    else:
        _refused(done, "does not name")
        assert marker.exists()


# ---------- fix round 6: identity and content are compared ordinally (-eq and -ne ignore case, NUL and soft hyphen)

_LOOKALIKES = {
    "case": lambda text: text.swapcase(),
    "soft-hyphen": lambda text: text.replace("<project", "<pro\u00adject", 1),
}


def _record(new: New, folder: str) -> None:
    (new.scratch / "new-project.json").write_text(json.dumps({"schema": 1, "folder": folder}), encoding="utf-8")


@needs_pwsh
@pytest.mark.parametrize("how", _LOOKALIKES)
def test_a_committed_starter_file_that_only_looks_like_the_starters_is_not_adopted(new, how):
    if how == "soft-hyphen" and os.name == "nt":
        pytest.skip(
            "Windows decodes Git's text in another code page, so a hidden character shows; only UTF-8 systems hide it"
        )
    approved = new.confirm(new.start(Checks_answer="smaller set"))
    assert new.np("starter", stop="committed", Approved=approved).returncode == 99
    pom = new.folder / "pom.xml"
    pom.write_text(_LOOKALIKES[how](pom.read_text("utf-8")), encoding="utf-8", newline="\n")
    new.git("commit", "-q", "--amend", "-a", "--no-edit")
    head = new.git("rev-parse", "HEAD")
    _refused(new.np("starter", Approved=approved), "not adopted")
    assert new.git("rev-parse", "HEAD") == head and pom.exists()


@needs_pwsh
@pytest.mark.parametrize("how", _LOOKALIKES)
def test_an_existing_file_that_only_looks_like_the_starters_is_kept_not_replaced(new, how):
    approved = new.confirm(new.start(Checks_answer="smaller set"))
    assert new.np("starter", stop="committed", Approved=approved).returncode == 99
    pom = new.folder / "pom.xml"
    own = pom.read_bytes().decode("utf-8")
    new.git("reset", "-q", "--hard", approved)  # the starter is gone; the person's own file takes its place
    pom.write_bytes(_LOOKALIKES[how](own).encode("utf-8"))
    before = pom.read_bytes()
    assert before != own.encode("utf-8")
    _refused(new.np("starter", Approved=approved), "already exists")
    assert pom.read_bytes() == before


@needs_pwsh
def test_a_record_naming_the_folder_with_a_soft_hyphen_inserted_is_not_this_wizards_own(new):
    _ok(new.np("init"))
    _record(new, str(new.folder).replace("my-project", "my-pro\u00adject"))
    _refused(new.np("plan"), "not empty")


@needs_pwsh
def test_a_record_naming_the_folder_in_other_letters_is_its_own_only_where_names_ignore_case(new):
    _ok(new.np("init"))
    _record(new, str(new.folder).replace("my-project", "MY-PROJECT"))
    done = new.np("plan")
    if os.name == "nt":  # case-insensitive names: the same folder in other letters is the same folder
        _ok(done)
    else:
        _refused(done, "not empty")


# ---------- fix round 7: a tool path that is no program, and a clean-up that fails halfway


def _fake_jdk(root: Path, kind: str) -> Path:
    """A JDK folder whose java is a folder or a text file: it exists, and it is no program."""
    java = root / "jdk" / "bin" / ("java.exe" if os.name == "nt" else "java")
    java.parent.mkdir(parents=True)
    java.mkdir() if kind == "folder" else java.write_text("not a program", encoding="utf-8")
    return root / "jdk"


@needs_pwsh
@pytest.mark.parametrize("kind", ["folder", "text"])
def test_a_java_that_is_a_folder_or_no_program_is_a_missing_tool(tmp_path_factory, kind):
    new, check = _starter_project(tmp_path_factory)
    try:  # a bounded wait: a start that never ends fails here, in two minutes, and says so
        done = _check(new, check, negative=True, java=_fake_jdk(tmp_path_factory.mktemp("none"), kind), wait=120)
    except subprocess.TimeoutExpired:
        pytest.fail("the check did not finish in 120 s: a java that is no program must be refused, not started")
    assert done.returncode == 4 and "MISSING TOOL" in done.stderr and "JDK" in done.stderr
    if kind == "text":  # refused before it is run, so nothing is handed to the system to open
        assert "is not a program" in done.stderr, done.stderr


@needs_pwsh
@pytest.mark.parametrize("kind", ["folder", "not-executable", "failing-build"])
def test_a_maven_that_is_a_folder_is_missing_but_one_whose_build_fails_is_exit_1(tmp_path_factory, kind):
    if not JAVA_HOME.is_dir():
        pytest.skip("a real JDK is needed to reach the Maven check (AGENTTALK_TEST_JAVA_HOME)")
    new, check = _starter_project(tmp_path_factory)
    here = tmp_path_factory.mktemp("none")
    maven = here / ("mvn.cmd" if os.name == "nt" and kind == "failing-build" else "mvn")
    if kind == "folder":
        maven.mkdir()
    elif kind == "not-executable":  # a plain file with no extension cannot be started, on any system
        maven.write_text("not a program", encoding="utf-8")
    else:  # a stand-in that starts and fails, as a broken build does
        maven.write_text("@exit /b 1\n" if os.name == "nt" else "#!/bin/sh\nexit 1\n", encoding="utf-8")
        maven.chmod(0o755)
    done = _check(new, check, maven=maven)
    if kind != "failing-build":
        assert done.returncode == 4 and "MISSING TOOL" in done.stderr and "Maven" in done.stderr
    else:
        assert done.returncode == 1 and "A configured check failed" in done.stderr and "MISSING" not in done.stderr


@needs_pwsh
def test_a_clean_up_that_fails_halfway_says_what_it_removed_keeps_its_marker_and_recovers(new):
    approved, stage, marker = _cut_short(new)
    gone, stuck = "first.txt", "sub/second.txt"  # a file that goes, then one that cannot
    (stage / "sub").mkdir()
    for name in (gone, stuck):
        (stage / name).write_text("staged", encoding="utf-8")
    marker.write_text("\n".join([*marker.read_text("utf-8").splitlines(), gone, stuck]), encoding="utf-8")
    victim = stage / stuck
    if os.name == "nt":
        held = open(victim, "rb")  # an open file cannot be deleted on Windows
    else:
        if os.geteuid() == 0:
            pytest.skip("a read-only folder does not stop the superuser")
        victim.parent.chmod(0o555)
    try:
        done = new.np("starter", Approved=approved)
        assert done.returncode == 3 and "Could not remove" in done.stderr and stuck in done.stderr, done.stderr
        assert f"Removed: pom.xml, {gone}" in done.stderr
        assert marker.exists() and victim.exists() and not (stage / gone).exists()
    finally:
        if os.name == "nt":
            held.close()
        else:
            victim.parent.chmod(0o755)
    assert "delivered" in _ok(new.np("starter", Approved=approved)) and not marker.exists()


# ---------- fix round 8: the propose-stage path checks are exact too


@needs_pwsh
def test_a_folder_that_only_looks_like_docs_profile_does_not_pass_the_propose_check(new):
    _ok(new.np("init"))
    new.draft(Checks_answer="smaller set")
    new.write("do\u00adcs/profile/other.md", "not the wizard's")
    _refused(new.np("propose"), "before the person has confirmed anything")


@needs_pwsh
def test_a_proposal_followed_by_a_commit_of_a_file_whose_name_only_differs_in_case_is_not_the_wizards_own(new):
    _ok(new.np("init"))
    new.draft(Checks_answer="smaller set")
    _ok(new.np("propose"))
    blob = new.git("hash-object", "-w", CHOICES)
    new.git(
        "-c", "core.ignorecase=false", "update-index", "--add", "--cacheinfo", f"100644,{blob},docs/profile/choices.md"
    )
    new.git("commit", "-q", "-m", "a second file whose name differs only in case")
    _refused(new.np("propose"), "not the wizard's own proposal")


@needs_pwsh
def test_an_unlisted_file_that_only_looks_like_a_listed_one_is_refused_before_anything_is_deleted(new):
    approved, stage, marker = _cut_short(new)
    stray = stage / "po\u00adm.xml"  # a soft hyphen: invisible, and equal to "pom.xml" by culture rules
    stray.write_text("somebody else's", encoding="utf-8")
    done = new.np("starter", Approved=approved)
    _refused(done, "did not record")
    # the invisible character is spelled out, so no console encoding can change the name
    assert "po<U+00AD>m.xml" in done.stderr, done.stderr
    assert (stage / "pom.xml").exists() and stray.exists() and marker.exists(), "nothing deleted, marker kept"


@needs_pwsh
@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("Database", "H\u00ad2"),
        ("Organisation", "layers\u00ad-only"),
        ("Language", "Ja\u00adva"),
        ("Framework", "Spring\u00ad Boot"),
        ("Build", "Ma\u00adven"),
        ("Tests", "JUnit\u00ad 5"),
        ("Split", "one\u00ad program"),
        ("Chosen", "spotless, archunit, jun\u00adit"),
    ],
    ids=lambda v: v.split("\u00ad")[0] if isinstance(v, str) else None,
)
def test_a_look_alike_of_a_supported_choice_is_refused_not_taken_for_the_supported_one(new, field, value):
    approved = new.confirm(new.start(Checks_answer="smaller set", **{field: value}))
    done = new.np("starter", Approved=approved)
    assert done.returncode == 5 and "does not support" in done.stderr, (done.returncode, done.stderr)
    assert new.git("rev-parse", "HEAD") == approved and not (new.folder / "pom.xml").exists(), "nothing delivered"
