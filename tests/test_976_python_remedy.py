import subprocess
from types import SimpleNamespace

import pytest

from agenttalk import supervisor


@pytest.mark.parametrize("failure", ["missing", "timeout", "nonzero"])
def test_python_probe_failure_names_interpreter_and_working_python(store, monkeypatch, failure):
    package = store.root / "src" / "agenttalk"
    package.mkdir(parents=True)
    (package / "__init__.py").touch()
    (package / "__main__.py").touch()
    python = "chosen-python"

    def run(*args, **kwargs):
        if failure == "missing":
            raise OSError("missing")
        if failure == "timeout":
            raise subprocess.TimeoutExpired(python, 10)
        return SimpleNamespace(returncode=2, stdout="")

    monkeypatch.setattr(supervisor.subprocess, "run", run)
    with pytest.raises(supervisor.ArtifactValidationError) as error:
        supervisor._require_source_checkout(store, python)
    message = str(error.value)
    assert python in message and "python -m agenttalk supervise --init --force --source-checkout" in message
    assert "working Python" in message and "--python" not in message
    assert "omit --source-checkout" not in message
