"""Repository files that shipped tests read, import or run but the source package (sdist) does not ship (#925).

Each entry names the file or folder, why it stays out of the package, and the test modules that need it. A module in
`modules` is not imported when the file is absent AND the tree is an unpacked sdist (it has the PKG-INFO file the
build adds, which a checkout never has): it is replaced by one skipped test that states the reason, so a collection-time
import or read cannot fail. In a checkout a missing file stays a visible error. A module in `in_test` skips inside its
own test, which `tests/test_sdist_inputs.py` checks it does.

An input that is missing from the package and not listed here fails `tests/test_sdist_inputs.py`: either ship it
(`[tool.hatch.build.targets.sdist] include` in pyproject.toml) or, if it must stay out, list it here with a reason."""

from __future__ import annotations

from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]

# Files that must never be in the package, whatever REPO_ONLY says (checked in tests/test_sdist_inputs.py). Tests that
# only generate a file of this name are not listed in REPO_ONLY: they do not need the repository copy.
FORBIDDEN_IN_SDIST = ("scripts/client-reference-denylist.json",)

REPO_ONLY: dict[str, dict] = {
    ".github/workflows": {
        "reason": "the CI workflow files are repository settings, not part of the package",
        "modules": ("test_ci_download_retries", "test_ci_upload_retry", "test_dev_gate_trial",
                    "test_dev_gate_workflows"),
        "in_test": (),
    },
    "scripts/ci_scope.py": {
        "reason": "the CI scope script is a repository tool, not part of the package",
        "modules": ("test_dev_gate_workflows",),
        "in_test": (),
    },
    "scripts/client_reference_tripwire.py": {
        "reason": "the client-reference check ships only in the repository, with its list of forbidden words",
        "modules": ("test_client_reference_tripwire",),
        "in_test": (),
    },
    "scripts/githooks/pre-commit": {
        "reason": "the client-reference check ships only in the repository",
        "modules": ("test_client_reference_tripwire",),
        "in_test": (),
    },
    "dev-gate-experiment.json": {
        "reason": "the dev-gate experiment contract is a repository file, not part of the package",
        "modules": ("test_dev_gate_experiment",),
        "in_test": ("test_gateway_port_guard",),
    },
    "locks/3.12": {
        "reason": "the pinned dev-gate dependency locks are repository files, not part of the package",
        "modules": (),
        "in_test": ("test_dev_gate_experiment",),
    },
    "design/console-v2/tokens/themes.json": {
        "reason": "the design hand-off is a repository file, not part of the package",
        "modules": (),
        "in_test": ("test_console2_web",),
    },
}


def _covers(entry: str, path: str) -> bool:
    return path == entry or path.startswith(entry + "/")


def in_unpacked_package(repo: Path = REPO) -> bool:
    """True only for a tree unpacked from the source package: the build writes PKG-INFO there, a checkout has none."""
    return (repo / "PKG-INFO").is_file()


def missing_reason(module: str, repo: Path = REPO, table: dict[str, dict] | None = None) -> str | None:
    """Why this test module cannot run here (an unpacked package lacks a listed input), or None when it can."""
    if not in_unpacked_package(repo):
        return None
    for path, entry in (REPO_ONLY if table is None else table).items():
        if module in entry["modules"] and not (repo / path).exists():
            return f"{path} is not in this tree: {entry['reason']}"
    return None


class _NoteModule(pytest.File):
    def collect(self):
        yield _Note.from_parent(self, name="repository-only inputs are absent")


class _Note(pytest.Item):
    def runtest(self) -> None:
        pytest.skip(missing_reason(self.path.stem) or "repository-only inputs are absent")


def pytest_pycollect_makemodule(module_path: Path, parent):
    """Replace a module whose repository-only input is absent, before pytest imports it."""
    if missing_reason(module_path.stem) is not None:
        return _NoteModule.from_parent(parent, path=module_path)
    return None
