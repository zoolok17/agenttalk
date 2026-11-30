"""A shipped test may only need repository files that the source package (sdist) ships, or that are listed in
tests/_repo_only.py with a reason and a skip (#925). Inside an unpacked sdist this passes by construction.

Detected reference forms (an existing file in the checkout, relative to the repository root), each positively
anchored there: a `/` chain that starts at `__file__`, or at a name bound from it in the same function or at module
level (`REPO / "scripts" / "x.py"`), followed by string constants; and a string given to open(), Path(), run_path()
or a subprocess argument list whose first part is a top-level repository folder (scripts/, docs/, .github/ ...). A bare
file name, or a chain that starts at tmp_path or any other name, is data the test generates, not an input, even when
the repository has a file of that name. A name bound to the repository in one function is not a root in another,
and a name bound anywhere in a function (assignment, parameter, loop or with target) hides an outer root of that name
there. Not handled: global and nonlocal declarations, comprehension scopes, and other scoping edge cases.
Not detected: names built at run time (f-strings, variables, os.path.join), absolute paths, folders (a name like
"design" is often a folder a test makes for itself; tests/_repo_only.py lists the few folder inputs by hand), imports
through sys.path, a repository file read through a bare name, and helper modules not named test_*.py (conftest.py
guards its own read of scripts/ci_scope.py)."""

from __future__ import annotations

import ast
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

import _repo_only
from _repo_only import FORBIDDEN_IN_SDIST, REPO_ONLY, in_unpacked_package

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


def _mentions(node: ast.AST, roots: set[str]) -> bool:
    return any(isinstance(n, ast.Name) and (n.id == "__file__" or n.id in roots) for n in ast.walk(node))


def _own(scope: ast.AST) -> list[ast.AST]:
    """The nodes of one scope: a function's body without the functions nested in it."""
    found, stack = [], list(ast.iter_child_nodes(scope))
    while stack:
        node = stack.pop()
        found.append(node)
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
            stack.extend(ast.iter_child_nodes(node))
    return found


def _is_text(node: ast.AST) -> bool:
    return isinstance(node, ast.Constant) and isinstance(node.value, str)


def _references(tree: ast.AST, folders: set[str]) -> set[str]:
    """Paths the test reads from the repository, each positively anchored there: a `/` chain that starts at __file__
    or at a name bound from it in the same function (or the module), followed by string constants; or a string given
    to open(), Path(), run_path() or a subprocess list whose first part is a top-level repository folder (`folders`).
    A bare file name, or a chain that starts at tmp_path or another name, is data the test generates."""
    found: set[str] = set()

    def anchored(text: str) -> bool:
        return text.replace("\\", "/").removeprefix("./").split("/")[0] in folders

    def scan(scope: ast.AST, inherited: set[str]) -> None:
        nodes = _own(scope)
        local = {n.id for n in nodes if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Store)}
        if isinstance(scope, (ast.FunctionDef, ast.AsyncFunctionDef)):
            local |= {a.arg for a in ast.walk(scope.args) if isinstance(a, ast.arg)}
        roots = set(inherited) - local  # a name bound anywhere in the function is local, so it hides an outer root
        grown = True
        while grown:  # a name bound from __file__ (or from another root) is a root; repeat until nothing is new
            grown = False
            for n in nodes:
                if isinstance(n, ast.Assign) and _mentions(n.value, roots):
                    for target in n.targets:
                        if isinstance(target, ast.Name) and target.id not in roots:
                            roots.add(target.id)
                            grown = True
        inner = {id(n.left) for n in nodes if isinstance(n, ast.BinOp) and isinstance(n.op, ast.Div)}
        for node in nodes:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                scan(node, roots)
            elif isinstance(node, ast.BinOp) and isinstance(node.op, ast.Div) and id(node) not in inner:
                parts, cur = [], node
                while isinstance(cur, ast.BinOp) and isinstance(cur.op, ast.Div):
                    parts.append(cur.right)
                    cur = cur.left
                head = []
                if (isinstance(cur, ast.Call) and isinstance(cur.func, ast.Name) and cur.func.id == "Path"
                        and cur.args and all(_is_text(a) for a in cur.args) and anchored(cur.args[0].value)):
                    head = [a.value for a in cur.args]  # Path("scripts") / "x.py", relative to where the tests run
                elif not _mentions(cur, roots):
                    continue
                tail = []
                for part in reversed(parts):  # only the run of string constants right after the start counts
                    if not _is_text(part):
                        break
                    tail.append(part.value)
                found.add("/".join(name.strip("/\\") for name in head + tail))
            elif isinstance(node, ast.Call):
                name = node.func.id if isinstance(node.func, ast.Name) else getattr(node.func, "attr", "")
                if name in ("open", "Path", "run_path") and node.args and _is_text(node.args[0]):
                    if anchored(node.args[0].value):
                        found.add(node.args[0].value)
                elif (name in ("run", "Popen", "check_call", "check_output", "call") and node.args
                      and isinstance(node.args[0], (ast.List, ast.Tuple))):
                    found.update(e.value for e in node.args[0].elts if _is_text(e) and anchored(e.value))

    scan(tree, set())
    return found


def find_inputs(repo: Path, include: list[str]) -> dict[str, set[str]]:
    """{repository path a test names that the package does not ship: the test modules that name it}."""
    inputs: dict[str, set[str]] = {}
    folders = {p.name for p in repo.iterdir() if p.is_dir()} - {"tests", "src", ".git"}
    for test in sorted((repo / "tests").rglob("test_*.py")):
        for text in _references(ast.parse(test.read_text(encoding="utf-8")), folders):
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
    assert [path for path in FORBIDDEN_IN_SDIST if _ships(path, _include())] == []


CHECKOUT_ONLY = pytest.mark.skipif(in_unpacked_package(), reason="the listed files exist only in a checkout")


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


# The acceptance examples, on a scratch repository: a planted omission is found; an approved one gives a reasoned skip.
def _scratch(tmp_path: Path, files: dict[str, str]) -> Path:
    for name, text in files.items():
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_text(text, encoding="utf-8")
    return tmp_path


COLLECTION_IMPORT = ('import importlib.util\nfrom pathlib import Path\n'
                     'SPEC = importlib.util.spec_from_file_location(\n'
                     '    "tool", Path(__file__).parents[1] / "scripts" / "tool.py")\n')
COLLECTING_MODULE = (COLLECTION_IMPORT + 'SPEC.loader.exec_module(importlib.util.module_from_spec(SPEC))\n\n\n'
                     'def test_x():\n    pass\n')
LISTED = {"scripts/tool.py": {"reason": "a repository tool", "modules": ("test_a",), "in_test": ()}}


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
    assert unlisted(inputs, LISTED) == []
    assert unlisted(inputs, {"scripts/tool.py": {**LISTED["scripts/tool.py"], "modules": ("test_b",)}}) != []


def test_a_file_a_test_generates_is_not_an_input_even_when_the_repository_has_one_of_that_name(tmp_path: Path) -> None:
    code = ('def t(tmp_path, checkout):\n    (tmp_path / "dev-gate-experiment.json").write_text("x")\n'
            '    (checkout / "scripts" / "tool.py").write_text("x")\n')
    repo = _scratch(tmp_path, {"tests/test_a.py": code, "dev-gate-experiment.json": "{}", "scripts/tool.py": "X"})
    assert find_inputs(repo, ["/tests"]) == {}


def test_a_name_that_differs_only_in_case_is_not_an_input(tmp_path: Path) -> None:
    repo = _scratch(tmp_path, {"tests/test_a.py": 'open("readme.md")\n', "README.md": "x"})
    assert find_inputs(repo, ["/tests"]) == {}


GENERATED = {
    "a Path inside a tmp_path join": (
        'def test_g(tmp_path):\n    (tmp_path / Path("dev-gate-experiment.json")).write_text("{}")\n'),
    "a bare Path after a change into tmp_path": (
        'def test_g(tmp_path, monkeypatch):\n    monkeypatch.chdir(tmp_path)\n'
        '    Path("dev-gate-experiment.json").write_text("{}")\n'),
    "the same name bound to the repository in one function and to tmp_path in another": (
        'from pathlib import Path\n\n\ndef helper():\n    root = Path(__file__).parents[1]\n    return root\n\n\n'
        'def test_g(tmp_path):\n    root = tmp_path\n    (root / "dev-gate-experiment.json").write_text("{}")\n'),
    "a local name that hides a module-level repository root": (
        'from pathlib import Path\n\nroot = Path(__file__).parents[1]\n\n\n'
        'def test_g(tmp_path):\n    root = tmp_path\n    (root / "dev-gate-experiment.json").write_text("{}")\n'),
    "a parameter that hides a module-level repository root": (
        'from pathlib import Path\n\nroot = Path(__file__).parents[1]\n\n\n'
        'def test_g(root):\n    (root / "dev-gate-experiment.json").write_text("{}")\n'),
}


@pytest.mark.parametrize("code", GENERATED.values(), ids=GENERATED.keys())
def test_generated_files_are_not_inputs_even_with_the_repository_copy_present(tmp_path: Path, code: str) -> None:
    repo = _scratch(tmp_path, {"tests/test_a.py": code, "dev-gate-experiment.json": "{}"})
    assert find_inputs(repo, ["/tests"]) == {}


def test_a_script_loaded_from_the_repository_and_a_docs_file_opened_from_it_are_inputs(tmp_path: Path) -> None:
    code = ('from pathlib import Path\nHERE = Path(__file__).resolve().parents[1]\n'
            'SCRIPT = HERE / "scripts" / "drift_baseline.py"\n\n\n'
            'def test_d():\n    root = Path(__file__).parents[1]\n    (root / "docs" / "DESIGN.md").read_text()\n')
    repo = _scratch(tmp_path, {"tests/test_a.py": code, "scripts/drift_baseline.py": "X = 1\n", "docs/DESIGN.md": "x"})
    assert find_inputs(repo, ["/tests"]) == {"scripts/drift_baseline.py": {"test_a"}, "docs/DESIGN.md": {"test_a"}}


# The skip, through real pytest collection in a scratch tree that has its own copy of the hook.
def _collect(tmp_path: Path, *, unpacked: bool, script: bool) -> subprocess.CompletedProcess:
    table = f"\nREPO_ONLY = {LISTED!r}\n"
    files = {"tests/_repo_only.py": Path(_repo_only.__file__).read_text(encoding="utf-8") + table,
             "tests/conftest.py": "from _repo_only import pytest_pycollect_makemodule  # noqa: F401\n",
             "tests/test_a.py": COLLECTING_MODULE}
    if unpacked:
        files["PKG-INFO"] = "Metadata-Version: 2.1\n"
    if script:
        files["scripts/tool.py"] = "X = 1\n"
    _scratch(tmp_path, files)
    return subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "-rs", "tests"],
                          cwd=tmp_path, capture_output=True, text=True, timeout=120)


def test_in_a_checkout_a_missing_listed_file_is_still_a_collection_error(tmp_path: Path) -> None:
    result = _collect(tmp_path, unpacked=False, script=False)
    assert result.returncode == 2 and "1 error" in result.stdout, result.stdout


def test_in_an_unpacked_package_a_missing_listed_file_is_a_reasoned_skip(tmp_path: Path) -> None:
    result = _collect(tmp_path, unpacked=True, script=False)
    assert result.returncode == 0 and "1 skipped" in result.stdout, result.stdout
    assert "scripts/tool.py is not in this tree: a repository tool" in result.stdout


def test_with_the_file_present_the_module_runs_in_either_tree(tmp_path: Path) -> None:
    for unpacked in (False, True):
        result = _collect(tmp_path / str(unpacked), unpacked=unpacked, script=True)
        assert result.returncode == 0 and "1 passed" in result.stdout, result.stdout
