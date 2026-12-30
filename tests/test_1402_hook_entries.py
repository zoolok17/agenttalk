import json

import pytest

from agenttalk import cli
from agenttalk.store import Store


@pytest.mark.parametrize("event", ["PostToolUse", "PreCompact", "SessionStart"])
@pytest.mark.parametrize(
    "entry",
    [
        None,
        "broken",
        42,
        [],
        {"hooks": None},
        {"hooks": "broken"},
        {"hooks": 42},
        {"hooks": {}},
        {"hooks": ["broken"]},
        {"hooks": [[]]},
    ],
)
def test_install_activity_hook_refuses_damaged_entries(tmp_path, capsys, event, entry):
    root = tmp_path / "team"
    Store(root).init(["lead"])
    path = tmp_path / "settings.json"
    original = json.dumps({"hooks": {event: [entry]}, "other": "keep"}).encode()
    path.write_bytes(original)

    result = cli.main(["--root", str(root), "supervise", "--install-activity-hook", "--settings-file", str(path)])

    output = capsys.readouterr()
    assert result == 1
    assert str(path) in output.out + output.err
    assert event in output.out + output.err
    assert path.read_bytes() == original


def test_install_activity_hook_refuses_damaged_codex_entry(tmp_path, capsys):
    root = tmp_path / "team"
    Store(root).init(["lead"])
    path = root / ".codex" / "hooks.json"
    path.parent.mkdir()
    original = b'{"hooks":{"PostToolUse":[{"hooks":null}]}}'
    path.write_bytes(original)

    result = cli.main(["--root", str(root), "supervise", "--install-activity-hook", "--codex-only"])

    output = capsys.readouterr()
    assert result == 1
    assert str(path) in output.out + output.err
    assert "PostToolUse" in output.out + output.err
    assert path.read_bytes() == original
