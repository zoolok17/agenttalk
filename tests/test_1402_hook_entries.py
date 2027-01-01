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
    assert f"malformed hooks part hooks.{event}[0]" in output.out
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
    assert "malformed hooks part hooks.PostToolUse[0]" in output.out
    assert path.read_bytes() == original


@pytest.mark.parametrize("codex", [False, True], ids=["claude", "codex"])
@pytest.mark.parametrize("hooks", [None, "bad", [], 42])
def test_install_activity_hook_refuses_damaged_hooks_container(tmp_path, capsys, codex, hooks):
    root = tmp_path / "team"
    Store(root).init(["lead"])
    path = root / (".codex/hooks.json" if codex else ".claude/settings.json")
    path.parent.mkdir()
    original = json.dumps({"hooks": hooks}).encode()
    path.write_bytes(original)
    args = ["--root", str(root), "supervise", "--install-activity-hook"]
    if codex:
        args.append("--codex-only")

    assert cli.main(args) == 1
    output = capsys.readouterr()
    assert str(path) in output.out + output.err
    assert "malformed hooks part hooks)" in output.out
    assert path.read_bytes() == original


@pytest.mark.parametrize(
    "codex,event", [(False, "PostToolUse"), (False, "PreCompact"), (False, "SessionStart"), (True, "PostToolUse")]
)
@pytest.mark.parametrize("value", [None, "bad", {}, 42])
def test_install_activity_hook_refuses_damaged_event(tmp_path, capsys, codex, event, value):
    root = tmp_path / "team"
    Store(root).init(["lead"])
    path = root / (".codex/hooks.json" if codex else ".claude/settings.json")
    path.parent.mkdir()
    original = json.dumps({"hooks": {event: value}}).encode()
    path.write_bytes(original)
    args = ["--root", str(root), "supervise", "--install-activity-hook"]
    if codex:
        args.append("--codex-only")

    assert cli.main(args) == 1
    output = capsys.readouterr()
    assert str(path) in output.out + output.err
    assert f"malformed hooks part hooks.{event})" in output.out
    assert path.read_bytes() == original


def test_the_next_step_is_printed_only_when_a_hook_is_there(tmp_path, capsys):
    Store(tmp_path).init(["lead", "dev"])
    settings = tmp_path / ".claude" / "settings.json"
    settings.parent.mkdir(exist_ok=True)
    settings.write_text('{"hooks": []}', encoding="utf-8")
    args = ["--root", str(tmp_path), "supervise", "--install-activity-hook"]
    assert cli.main(args) == 1
    assert "Now set activity_hook=true" not in capsys.readouterr().out
    settings.write_text("{}", encoding="utf-8")
    for _ in ("installed", "already"):
        assert cli.main(args) == 0
        assert "Now set activity_hook=true" in capsys.readouterr().out
