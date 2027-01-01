"""Run standalone Node test files that no other Python test invokes by name."""

import os
from pathlib import Path
import shutil
import subprocess
import sys

import pytest

TESTS = Path(__file__).resolve().parent
PYTHON_TESTS = [
    p
    for p in TESTS.rglob("*.py")
    if p != Path(__file__).resolve() and (p.name.startswith("test_") or p.name.endswith("_test.py"))
]
REFERENCES = "\n".join(p.read_text(encoding="utf-8", errors="replace") for p in PYTHON_TESTS)


def _unnamed(scripts, references):
    """In double quotes, so that a longer file name does not count."""
    return [p for p in scripts if f'"{p.name}"' not in references]


UNNAMED = _unnamed(sorted(TESTS.glob("*.test.mjs")), REFERENCES)


@pytest.mark.parametrize("script", UNNAMED, ids=lambda p: p.name)
def test_standalone_node_file(script, tmp_path):
    node = shutil.which("node")
    if node is None:
        pytest.skip("node is required for the standalone page tests")
    env = os.environ.copy()
    env["HOLD_1398_PY"] = sys.executable
    env["PYTHONPATH"] = str(TESTS.parent / "src") + os.pathsep + env.get("PYTHONPATH", "")
    env["TEMP"] = env["TMP"] = str(tmp_path)
    result = subprocess.run(
        [node, "--test", str(script)],
        cwd=TESTS.parent,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=120,
    )
    assert result.returncode == 0, result.stdout + result.stderr


def test_runner_skips_when_node_is_missing(monkeypatch, tmp_path):
    monkeypatch.setattr(shutil, "which", lambda _: None)
    with pytest.raises(pytest.skip.Exception):
        test_standalone_node_file(TESTS / "example.test.mjs", tmp_path)


def test_a_longer_file_name_does_not_name_a_shorter_one():
    script = TESTS / "page.test.mjs"
    assert _unnamed([script], 'run("other_page.test.mjs")') == [script]
    assert _unnamed([script], 'run("page.test.mjs")') == []
