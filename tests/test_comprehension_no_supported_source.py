"""#496: a run that parsed no supported source file must not say plain ``complete``.

The run is ``degraded``, with the one new reason ``no_supported_source``, only when BOTH hold:

  * zero supported source files were parsed (``.java`` today; ``pom.xml`` / ``web.xml`` descriptors are not source),
  * at least one unsupported, code-bearing file was selected (for example ``.py``).

Java plus Python helper scripts stays ``complete``. No new status value; a published degraded run still exits 0.
One added count, ``supported_source_files_parsed``, in ``status`` and in ``report`` ``counts``. One plain text line
with scan, status and report (on stderr for report, so the printed report stays JSON), and one sentence in the
scan help that says what ``complete`` means.
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

from agenttalk import cli
from agenttalk.comprehension import scan_pipeline
from agenttalk.comprehension import worker as workermod

REASON = "no_supported_source"
NOTE_START = "No supported source files were parsed"
NOTE_RULE = "fixed list of programming languages and code file types"


@pytest.fixture(autouse=True)
def _inprocess_worker(monkeypatch):
    monkeypatch.setattr(
        scan_pipeline.worker,
        "run_sanitized_worker",
        lambda root, relative_paths, **_kwargs: workermod.process_paths(root, relative_paths),
    )


@pytest.fixture(autouse=True)
def _no_agent_identity(monkeypatch):
    monkeypatch.delenv("AGENTTALK_SELF", raising=False)


def _repo(root: Path, files: dict[str, str]) -> Path:
    subprocess.run(["git", "-C", str(root), "init", "-q"], check=True)  # noqa: S603,S607  # nosec B603 B607
    subprocess.run(  # noqa: S603,S607  # nosec B603 B607
        ["git", "-C", str(root), "config", "user.email", "t@t"], check=True
    )
    subprocess.run(  # noqa: S603,S607  # nosec B603 B607
        ["git", "-C", str(root), "config", "user.name", "t"], check=True
    )
    (root / ".gitignore").write_text(".agenttalk/\n", encoding="utf-8")
    for name, text in files.items():
        target = root / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")
    return root


PY = "def main():\n    print(1)\n"
JAVA = "package p;\nclass App {\n  public static void main(String[] args) {}\n}\n"
POM = (
    '<project xmlns="http://maven.apache.org/POM/4.0.0"><modelVersion>4.0.0</modelVersion>'
    "<groupId>g</groupId><artifactId>a</artifactId><version>1</version></project>\n"
)

PYTHON_ONLY = {"app.py": PY}
JAVA_ONLY = {"src/main/java/p/App.java": JAVA}
JAVA_PLUS_PY_HELPER = {"src/main/java/p/App.java": JAVA, "scripts/release.py": PY}
PYTHON_PLUS_POM = {"app.py": PY, "pom.xml": POM}
SQL_ONLY = {"db/schema.sql": "create table t (id int);\n"}
DOCS_ONLY = {"README.md": "# hello\n"}
TOOLING_ONLY = {"Dockerfile": "FROM scratch\n", "ci.yml": "a: 1\n"}
# Not code, or tooling by choice (see worker._UNSUPPORTED_SOURCE_EXTENSIONS): stays complete.
LICENSE_README_UNKNOWN = {"LICENSE": "MIT\n", "README.md": "# x\n", "data.xyz": "1 2 3\n"}
SHELL_AND_MAKE_DEPS = {"build.sh": "echo hi\n", "deploy.ps1": "Write-Host hi\n", "main.d": "main.o: main.c\n"}
ELIXIR_ONLY = {"main.ex": "defmodule Main do\n  def hello, do: :world\nend\n"}
HASKELL_ONLY = {"Main.hs": 'main :: IO ()\nmain = putStrLn "hi"\n'}
REAL_TS_ONLY = {"src/index.ts": "export function hello(name: string): string {\n  return name;\n}\n"}
def _run(argv: list[str], root: Path) -> int:
    return cli.main(["--root", str(root), *argv])


def _json(argv: list[str], root: Path, capsys) -> dict:
    capsys.readouterr()
    assert _run(argv, root) == 0
    return json.loads(capsys.readouterr().out)


def _text(argv: list[str], root: Path, capsys) -> str:
    capsys.readouterr()
    assert _run(argv, root) == 0
    return capsys.readouterr().out


def _scan_then_status(root: Path, capsys) -> dict:
    _text(["comprehension", "scan"], root, capsys)
    return _json(["comprehension", "status", "--json"], root, capsys)


# ------------------------------------------------------- green today: the facts of the report


def test_python_only_repo_has_nothing_parsed_and_one_unsupported_language_warning(
    tmp_path: Path,
    capsys,
) -> None:
    """Green before and after: the numbers that show nothing was understood."""
    _repo(tmp_path, PYTHON_ONLY)
    scan = _json(["comprehension", "scan", "--json"], tmp_path, capsys)
    report = _json(["comprehension", "report"], tmp_path, capsys)
    counts = report["counts"]
    assert counts["units"] == 2  # file units are discovery evidence, not parsed code
    assert counts["features"] == 0
    assert counts["dependencies"] == 0
    assert counts["entry_points"] == 0
    warnings = [p for p in report["problems"] if p["reason_code"] == "unsupported_language"]
    assert [p["path"] for p in warnings] == ["app.py"]
    assert scan["scan_id"] == report["scan_id"]


# ------------------------------------------------------- the reproduction (red on master)


def test_python_only_scan_json_is_degraded_and_names_the_reason(tmp_path: Path, capsys) -> None:
    _repo(tmp_path, PYTHON_ONLY)
    scan = _json(["comprehension", "scan", "--json"], tmp_path, capsys)
    assert scan["status"] == "degraded", f"scan --json: {scan}"
    status = _json(["comprehension", "status", "--json"], tmp_path, capsys)
    assert status["degraded_by"] == [REASON], f"status --json: {status}"  # the reason, where it was


def test_the_json_outputs_add_only_the_allowed_count_and_no_note_or_new_degraded_by(
    tmp_path: Path,
    capsys,
) -> None:
    """The challenge's reshape allowed one additive field (the parsed-source count) and one plain
    TEXT line. So no --json output carries a `note` key, and `scan --json` keeps its own
    keys (no `degraded_by`); status and report already had `degraded_by` and keep it as it was."""
    _repo(tmp_path, PYTHON_ONLY)
    scan = _json(["comprehension", "scan", "--json"], tmp_path, capsys)
    assert scan["status"] == "degraded"  # the reason fired, so the keys would be there if added
    assert set(scan) == {"scan_id", "status", "run_dir", "root"}, f"scan --json: {scan}"
    status = _json(["comprehension", "status", "--json"], tmp_path, capsys)
    report = _json(["comprehension", "report"], tmp_path, capsys)
    validation = _json(["comprehension", "validate", "--json"], tmp_path, capsys)
    for name, payload in (("status --json", status), ("report", report), ("validate --json", validation)):
        assert "note" not in payload, f"{name}: {payload}"  # (the run-level problem record keeps its detail)
    assert status["degraded_by"] == [REASON] and report["degraded_by"] == [REASON]  # existing keys
    assert status["supported_source_files_parsed"] == 0  # the one allowed field
    assert report["counts"]["supported_source_files_parsed"] == 0


def test_python_only_scan_human_output_says_degraded_with_one_plain_line(
    tmp_path: Path,
    capsys,
) -> None:
    _repo(tmp_path, PYTHON_ONLY)
    out = _text(["comprehension", "scan"], tmp_path, capsys)
    assert "status:  degraded" in out, f"scan printed:\n{out}"
    assert out.count(NOTE_START) == 1, f"scan printed:\n{out}"
    assert NOTE_RULE in out, f"scan printed:\n{out}"


def test_python_only_status_human_and_json(tmp_path: Path, capsys) -> None:
    _repo(tmp_path, PYTHON_ONLY)
    status = _scan_then_status(tmp_path, capsys)
    assert status["status"] == "degraded", f"status --json: {status['status']}"
    assert status["degraded_by"] == [REASON]
    assert status["supported_source_files_parsed"] == 0
    assert "note" not in status  # the plain line is text only
    assert status["problem_count"] == 2  # the per-file warning stays; the run-level problem joins it
    assert [r["status"] for r in status["run_summaries"]] == ["degraded"]
    out = _text(["comprehension", "status"], tmp_path, capsys)
    assert "status:   degraded" in out, f"status printed:\n{out}"
    assert f"degraded_by: {REASON}" in out
    assert out.count(NOTE_START) == 1, f"status printed:\n{out}"


def test_python_only_report_json_carries_reason_count_and_a_problem_record(
    tmp_path: Path,
    capsys,
) -> None:
    _repo(tmp_path, PYTHON_ONLY)
    _text(["comprehension", "scan"], tmp_path, capsys)
    assert _run(["comprehension", "report"], tmp_path) == 0
    printed = capsys.readouterr()
    assert printed.err.count(NOTE_START) == 1, printed.err
    report = json.loads(printed.out)
    assert _run(["comprehension", "report", "--json"], tmp_path) == 0
    assert capsys.readouterr().err == ""
    assert report["status"] == "degraded", f"report status: {report['status']}"
    assert report["degraded_by"] == [REASON]
    assert report["counts"]["supported_source_files_parsed"] == 0
    assert report["counts"]["units"] == 2  # existing key unchanged, next to the new one
    assert "note" not in report  # the plain line is text only; report prints JSON
    codes = sorted(p["reason_code"] for p in report["problems"])
    assert codes == [REASON, "unsupported_language"], f"report problems: {codes}"


def test_python_only_stored_run_index_and_validation_agree(tmp_path: Path, capsys) -> None:
    _repo(tmp_path, PYTHON_ONLY)
    scan = _json(["comprehension", "scan", "--json"], tmp_path, capsys)
    run_dir = Path(scan["run_dir"])
    stored = json.loads((run_dir / "scan.json").read_text(encoding="utf-8"))
    assert stored["status"] == "degraded", f"stored scan.json status: {stored['status']}"
    assert stored["degraded_by"] == [REASON]
    assert stored["problem_count"] == 2
    assert stored["supported_source_files_parsed"] == 0
    problems = json.loads((run_dir / "problems.json").read_text(encoding="utf-8"))["problems"]
    assert REASON in {p["reason_code"] for p in problems}, "no problem record backs the reason"
    validation = _json(["comprehension", "validate", "--json"], tmp_path, capsys)
    assert validation["valid"] is True, f"validate: {validation}"


def test_python_plus_maven_descriptor_is_degraded(tmp_path: Path, capsys) -> None:
    """A pom.xml is a descriptor the adapter reads, not source: it does not count as parsed."""
    _repo(tmp_path, PYTHON_PLUS_POM)
    status = _scan_then_status(tmp_path, capsys)
    assert status["status"] == "degraded"
    assert REASON in status["degraded_by"]
    assert status["supported_source_files_parsed"] == 0


def test_sql_only_stays_degraded_and_now_also_says_no_supported_source(
    tmp_path: Path,
    capsys,
) -> None:
    _repo(tmp_path, SQL_ONLY)
    status = _scan_then_status(tmp_path, capsys)
    assert status["status"] == "degraded"
    assert status["degraded_by"] == [REASON, "unsupported_language"]


def test_scan_help_defines_complete_in_one_sentence(capsys) -> None:
    with pytest.raises(SystemExit):
        cli.main(["comprehension", "scan", "--help"])
    text = " ".join(capsys.readouterr().out.split())
    assert "complete means" in text, text
    assert "fixed list of programming languages and code file types" in text, text
    assert "not on that list does not count" in text, text
    assert REASON in text, text


@pytest.mark.parametrize(
    "files",
    [ELIXIR_ONLY, HASKELL_ONLY, REAL_TS_ONLY],
    ids=[
        "elixir",
        "haskell",
        "typescript",
    ],
)
def test_other_unsupported_languages_are_degraded_too(tmp_path: Path, capsys, files) -> None:
    """codex-rev's #496 finding: a repository of only `main.ex` was reported complete."""
    _repo(tmp_path, files)
    scan = _json(["comprehension", "scan", "--json"], tmp_path, capsys)
    assert scan["status"] == "degraded", f"scan --json: {scan}"
    status = _json(["comprehension", "status", "--json"], tmp_path, capsys)
    assert status["degraded_by"] == [REASON]
    assert status["supported_source_files_parsed"] == 0


def _counts_as_code(name: str) -> bool:
    return workermod.is_unsupported_code_path(name)


@pytest.mark.parametrize(
    "name",
    [
        "a.ex",
        "a.exs",
        "a.erl",
        "a.hrl",
        "a.kts",
        "a.fs",
        "a.fsx",
        "a.fsi",
        "a.vb",
        "a.m",
        "a.mm",
        "a.hs",
        "a.lhs",
        "a.ml",
        "a.mli",
        "a.clj",
        "a.cljs",
        "a.cljc",
        "a.jl",
        "a.r",
        "a.R",
        "a.zig",
        "a.nim",
        "a.cr",
        "a.f90",
        "a.f95",
        "a.f03",
        "a.f08",
        "a.adb",
        "a.ads",
        "a.pas",
        "a.pm",
        "a.pl",
        "a.elm",
        "a.rkt",
        "a.scm",
        "a.ss",
        "a.lisp",
        "a.lsp",
        "a.el",
        "a.v",
        "a.vala",
        "a.sol",
        "a.py",
        "a.ts",
        "a.rs",
        "dir/Deep.EX",
    ],
)
def test_listed_language_files_count_as_unsupported_code(name: str) -> None:
    assert _counts_as_code(name), name


@pytest.mark.parametrize(
    "name",
    [
        "LICENSE",
        "README.md",
        "data.xyz",
        "build.sh",
        "run.bash",
        "deploy.ps1",
        "go.bat",
        "main.d",
        "Makefile",
        "app.yml",
        "Dockerfile",
        "notes.txt",
        "x.ex.md",
    ],
)
def test_other_file_types_do_not_count_as_unsupported_code(name: str) -> None:
    assert not _counts_as_code(name), name


def test_a_translation_file_alone_counts_as_code_the_known_limit(tmp_path: Path, capsys) -> None:
    """Only the name is read: a Qt translation shares ``.ts`` with TypeScript. The run says why it is degraded."""
    _repo(tmp_path, {"translations/fr.ts": '<?xml version="1.0"?><!DOCTYPE TS><TS version="2.1"/>'})
    assert _scan_then_status(tmp_path, capsys)["degraded_by"] == [REASON]


def test_a_java_file_that_cannot_be_read_keeps_its_own_reason(tmp_path: Path, capsys, monkeypatch) -> None:
    _repo(tmp_path, JAVA_ONLY)
    read = Path.read_bytes

    def refuse(path):
        if path.name == "App.java":
            raise PermissionError("denied")
        return read(path)

    monkeypatch.setattr(Path, "read_bytes", refuse)
    status = _scan_then_status(tmp_path, capsys)
    assert status["status"] == "degraded"
    assert REASON not in status["degraded_by"] and status["degraded_by"]
    assert status["supported_source_files_parsed"] == 0


@pytest.mark.parametrize("files", [PYTHON_ONLY, JAVA_PLUS_PY_HELPER], ids=["python-only", "with-java"])
def test_a_python_file_warning_says_only_that_it_cannot_be_read(tmp_path: Path, capsys, files) -> None:
    """Whether the run degrades is the run's answer: one file's warning must not contradict it."""
    _repo(tmp_path, files)
    _json(["comprehension", "scan", "--json"], tmp_path, capsys)
    report = _json(["comprehension", "report"], tmp_path, capsys)
    [warning] = [p for p in report["problems"] if p["reason_code"] == "unsupported_language"]
    assert warning["detail"] == "no bundled adapter recognizes this file's language"


@pytest.mark.parametrize("name", ["app.py", "page.jsp"])
def test_a_code_file_that_cannot_be_read_still_explains_the_run(tmp_path: Path, capsys, monkeypatch, name) -> None:
    """The read error replaces the language warning; the run still read none of the code."""
    _repo(tmp_path, {name: "x = 1\n"})
    read = Path.read_bytes

    def refuse(path):
        if path.name == name and sys._getframe(1).f_code.co_name == "process_paths":
            raise PermissionError("denied")
        return read(path)

    monkeypatch.setattr(Path, "read_bytes", refuse)
    status = _scan_then_status(tmp_path, capsys)
    assert status["status"] == "degraded"
    assert set(status["degraded_by"]) == {REASON, "parse_failed"}, status
    assert NOTE_START in _text(["comprehension", "status"], tmp_path, capsys)


def test_xml_that_is_code_by_its_content_counts(tmp_path: Path, capsys) -> None:
    """No file name says so: the worker's finding about the XML root is what tells."""
    _repo(tmp_path, {"beans.xml": '<?xml version="1.0"?><beans><bean id="a" class="x.Y"/></beans>'})
    assert REASON in _scan_then_status(tmp_path, capsys)["degraded_by"]


# ------------------------------------------------------- controls: must stay as they are


@pytest.mark.parametrize(
    ("files", "parsed"),
    [
        (JAVA_ONLY, 1),
        (JAVA_PLUS_PY_HELPER, 1),  # a Python helper in a Java repository stays non-degrading
        (DOCS_ONLY, 0),  # nothing code-bearing was selected
        (TOOLING_ONLY, 0),  # tooling and config files are not code-bearing
        (LICENSE_README_UNKNOWN, 0),  # a file type not on the list does not count
        (SHELL_AND_MAKE_DEPS, 0),  # shell scripts and make .d files are tooling, by decision
        ({}, 0),  # an empty repository
    ],
    ids=[
        "java",
        "java-plus-python-helper",
        "docs-only",
        "tooling-only",
        "license-readme-unknown",
        "shell-and-make-deps",
        "empty",
    ],
)
def test_control_runs_stay_complete_and_quiet(tmp_path: Path, capsys, files, parsed) -> None:
    _repo(tmp_path, files)
    scan = _json(["comprehension", "scan", "--json"], tmp_path, capsys)
    assert scan["status"] == "complete", f"scan --json: {scan}"
    assert "degraded_by" not in scan and "note" not in scan, f"scan --json: {scan}"
    status = _json(["comprehension", "status", "--json"], tmp_path, capsys)
    assert status["degraded_by"] == []
    assert "note" not in status
    assert status["supported_source_files_parsed"] == parsed
    report = _json(["comprehension", "report"], tmp_path, capsys)
    assert "note" not in report
    assert report["counts"]["supported_source_files_parsed"] == parsed
    out = _text(["comprehension", "scan"], tmp_path, capsys)
    assert "status:  complete" in out and NOTE_START not in out


def test_a_run_written_before_this_change_has_no_count_and_none_is_invented() -> None:
    """scan.json of an older run lacks the count: readers omit the key, never guess a number."""
    assert scan_pipeline._parsed_source_count({"status": "complete"}) == {}
    assert scan_pipeline._parsed_source_count({"supported_source_files_parsed": 3}) == {
        "supported_source_files_parsed": 3}
