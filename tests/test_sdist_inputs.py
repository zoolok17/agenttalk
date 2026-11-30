"""A shipped test may only need repository files that the source package (sdist) ships, or that are listed in
tests/_repo_only.py with a reason and a skip (#925). Inside an unpacked sdist this passes by construction.

Detected reference forms: a string constant, or a chain of `/` with string constants (`REPO / "scripts" / "x.py"`),
that names an existing file in the checkout, relative to the repository root. Folders are not detected (a name like
"design" is often a folder a test makes for itself); tests/_repo_only.py lists the few folder inputs by hand.
Not detected: names built at run time (f-strings, variables, os.path.join), absolute paths, imports through
sys.path, and helper modules not named test_*.py (conftest.py guards its own read of scripts/ci_scope.py). A name a
test only writes into its own temporary folder is not an input, unless the checkout has an unshipped file of that
name; then list it in tests/_repo_only.py or rename the generated file."""

from __future__ import annotations

import ast
import os
import re
from pathlib import Path

import pytest

import _repo_only
from _repo_only import FORBIDDEN_IN_SDIST, REPO_ONLY, missing_reason

REPO = Path(__file__).resolve().parents[1]


def _include() -> list[str]:
    tomllib = pytest.importorskip("tomllib")  # Python 3.11+
    pyproject = tomllib.loads((REPO / "pyproject.toml").read_text(encoding="utf-8"))
    return [entry.strip("/") for entry in pyproject["tool"]["hatch"]["build"]["targets"]["sdist"]["include"]]


def _ships(path: str, include: list[str]) -> bool:
    return path == "LICENSE" or any(path == entry or path.startswith(entry + "/") for entry in include)


def _exists(repo: Path, path: str) -> bool:
    """Whether the path exists with exactly this spelling (a case-blind disk would match 'readme.md')."""
    here = repo
    for part in path.split("/"):
        if part not in os.listdir(here):
            return False
        here = here / part
    return True


def _candidates(tree: ast.AST) -> set[str]:
    found = {node.value for node in ast.walk(tree) if isinstance(node, ast.Constant) and isinstance(node.value, str)}
    inner = {id(n.left) for n in ast.walk(tree) if isinstance(n, ast.BinOp) and isinstance(n.op, ast.Div)}
    for node in ast.walk(tree):
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Div) and id(node) not in inner:
            parts, cur = [], node
            while isinstance(cur, ast.BinOp) and isinstance(cur.op, ast.Div):
                parts.append(cur.right)
                cur = cur.left
            parts.append(cur)
            names = [p.value.strip("/\\") for p in reversed(parts)
                     if isinstance(p, ast.Constant) and isinstance(p.value, str)]
            found.add("/".join(names))
    return found


def find_inputs(repo: Path, include: list[str]) -> dict[str, set[str]]:
    """{repository path a test names that the package does not ship: the test modules that name it}."""
    inputs: dict[str, set[str]] = {}
    for test in sorted((repo / "tests").rglob("test_*.py")):
        for text in _candidates(ast.parse(test.read_text(encoding="utf-8"))):
            path = text.replace("\\", "/")
            path = path[2:] if path.startswith("./") else path
            if (not path or "\n" in path or len(path) > 200 or re.match(r"([A-Za-z]:)?/", path)
                    or ".." in path.split("/")
                    or path.split("/")[0] in ("tests", "src", ".git") or _ships(path, include)):
                continue
            if not _exists(repo, path):
                continue
            if (repo / path).is_file():
                inputs.setdefault(path, set()).add(test.stem)
    return inputs


def unlisted(inputs: dict[str, set[str]], table: dict[str, dict]) -> list[str]:
    """Inputs that are neither shipped nor listed for the test module that names them."""
    def listed(path: str, module: str) -> bool:
        return any(_repo_only._covers(entry, path) and module in (*row["modules"], *row["in_test"])
                   for entry, row in table.items())
    return sorted(f"{path} (named in {module}.py)" for path, modules in inputs.items()
                  for module in sorted(modules) if not listed(path, module))


def test_every_repository_file_a_shipped_test_needs_ships_or_is_listed_with_a_skip() -> None:
    missing = unlisted(find_inputs(REPO, _include()), REPO_ONLY)
    assert missing == [], (
        "a shipped test names a repository file the source package does not ship. Add the file to "
        "[tool.hatch.build.targets.sdist] include in pyproject.toml, or, if it must stay out of the package, list it "
        f"in tests/_repo_only.py with a reason so the test skips when it is absent: {missing}")


def test_forbidden_files_stay_out_of_the_package_whatever_the_list_says() -> None:
    include = _include()
    assert [path for path in FORBIDDEN_IN_SDIST if _ships(path, include)] == []
    assert set(FORBIDDEN_IN_SDIST) <= set(REPO_ONLY), "a forbidden file's tests need the skip too"


CHECKOUT_ONLY = pytest.mark.skipif(not (REPO / ".git").exists(), reason="the listed files exist only in a checkout")


@CHECKOUT_ONLY
def test_the_repo_only_list_matches_the_tests_and_the_package() -> None:
    include = _include()
    for path, row in REPO_ONLY.items():
        assert row["reason"].strip(), path
        assert (REPO / path).exists(), f"{path} is listed but is not in the checkout"
        assert not _ships(path, include), f"{path} ships, so it needs no entry in tests/_repo_only.py"
        for module in (*row["modules"], *row["in_test"]):
            assert (REPO / "tests" / f"{module}.py").is_file(), f"{module}.py is listed under {path} but does not exist"
        for module in row["in_test"]:
            source = (REPO / "tests" / f"{module}.py").read_text(encoding="utf-8")
            assert "pytest.skip(" in source, f"{module}.py lists an in-test skip but has none"


@CHECKOUT_ONLY
def test_nothing_is_skipped_in_a_checkout() -> None:
    assert [m for row in REPO_ONLY.values() for m in row["modules"] if missing_reason(m) is not None] == []


# The acceptance examples, on a scratch repository: a planted omission is found; an approved one gives a reasoned skip.
def _scratch(tmp_path: Path, files: dict[str, str]) -> Path:
    for name, text in files.items():
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_text(text, encoding="utf-8")
    return tmp_path


COLLECTION_IMPORT = ('import importlib.util\nfrom pathlib import Path\n'
                     'SPEC = importlib.util.spec_from_file_location(\n'
                     '    "tool", Path(__file__).parents[1] / "scripts" / "tool.py")\n')


def test_a_script_a_test_module_imports_while_collecting_is_found(tmp_path: Path) -> None:
    repo = _scratch(tmp_path, {"tests/test_a.py": COLLECTION_IMPORT, "scripts/tool.py": "X = 1\n"})
    assert find_inputs(repo, ["/tests"]) == {"scripts/tool.py": {"test_a"}}


def test_an_input_that_is_not_a_document_is_found(tmp_path: Path) -> None:
    repo = _scratch(tmp_path, {"tests/test_a.py": 'open("data\\\\rules.json")\n', "data/rules.json": "{}"})
    assert find_inputs(repo, ["/tests"]) == {"data/rules.json": {"test_a"}}


def test_an_unknown_omission_fails_and_a_listed_one_does_not(tmp_path: Path) -> None:
    repo = _scratch(tmp_path, {"tests/test_a.py": COLLECTION_IMPORT, "scripts/tool.py": "X = 1\n"})
    inputs = find_inputs(repo, ["/tests"])
    assert unlisted(inputs, {}) == ["scripts/tool.py (named in test_a.py)"]
    assert unlisted(inputs, {"scripts/tool.py": {"reason": "r", "modules": ("test_a",), "in_test": ()}}) == []
    assert unlisted(inputs, {"scripts/tool.py": {"reason": "r", "modules": ("test_b",), "in_test": ()}}) != []


def test_a_listed_absence_gives_a_reasoned_skip_and_leaves_the_package_alone(tmp_path: Path) -> None:
    table = {"scripts/tool.py": {"reason": "a repository tool", "modules": ("test_a",), "in_test": ()}}
    include = ["/tests"]
    assert missing_reason("test_a", tmp_path, table) == "scripts/tool.py is not in this tree: a repository tool"
    assert missing_reason("test_b", tmp_path, table) is None
    _scratch(tmp_path, {"scripts/tool.py": "X = 1\n"})
    assert missing_reason("test_a", tmp_path, table) is None  # a checkout keeps the test active
    assert include == ["/tests"]


def test_a_file_a_test_writes_itself_is_not_an_input(tmp_path: Path) -> None:
    code = 'def t(tmp):\n    (tmp / "scripts" / "helper.ps1").write_text("x")\n'
    repo = _scratch(tmp_path, {"tests/test_a.py": code})
    assert find_inputs(repo, ["/tests"]) == {}


def test_a_spelling_that_differs_only_in_case_is_not_an_input(tmp_path: Path) -> None:
    repo = _scratch(tmp_path, {"tests/test_a.py": 'x = "readme.md"\n', "README.md": "x"})
    assert find_inputs(repo, ["/tests"]) == {}
