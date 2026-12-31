"""#1024 part 1: the activity hook installer and doctor's hook check can target another settings file.

Test contract (the maintainers' decision, 2026-12-10): ``--settings-file PATH`` on
``agenttalk supervise --install-activity-hook`` and on ``agenttalk doctor``.

- PATH is the Claude settings file to merge into (installer) or to inspect (doctor), instead of
  the project's ``.claude/settings.json``. A relative PATH is taken from the current folder, like
  the other path options of ``supervise`` (``--dir``, ``--home``, ``--report-file``).
- With the option, the installer neither reads nor writes ``.claude/settings.json``, so an empty or
  read-only placeholder there no longer blocks it. The target is created if absent and merged if
  present; every other key keeps its value and its place.
- ``--settings-file`` cannot be combined with ``--codex-only`` (it names a Claude file).
- doctor's hook check names the file it checked, for the default file too, and only reads it.
- Without the option nothing changes: the installer writes ``.claude/settings.json`` as today.

The #823 caution: the option never asks a seat to be able to write its own settings. The installer is
run once, by the person setting up the team; doctor only reads the file.
"""

from __future__ import annotations

import json
import os
import shlex
import stat
from pathlib import Path

import pytest

from agenttalk import cli
from agenttalk.store import Store

MANAGED_EVENTS = ("PostToolUse", "PreCompact", "SessionStart")
LOCAL = Path(".claude") / "settings.local.json"
NAMED = "seat-one-settings.json"


def _team(root: Path) -> Store:
    store = Store(root)
    store.init(["lead", "worker"])
    return store


def _install(root: Path, *extra: str) -> int:
    return cli.main(["--root", str(root), "supervise", "--install-activity-hook", *extra])


def _managed_hooks(path: Path) -> dict:
    hooks = json.loads(path.read_text(encoding="utf-8"))["hooks"]
    return {event: hooks[event] for event in MANAGED_EVENTS}


def _read_only(path: Path) -> None:
    os.chmod(path, stat.S_IREAD)


def _writable(path: Path) -> None:
    os.chmod(path, stat.S_IREAD | stat.S_IWRITE)


def _default_hooks(tmp_path: Path) -> dict:
    """What today's default install writes, from a twin store (the paired positive)."""
    twin = tmp_path / "twin"
    _team(twin)
    assert _install(twin) == 0
    return _managed_hooks(twin / ".claude" / "settings.json")


# ------------------------------------------------------------------ installer: the new target


def test_install_into_settings_local_creates_it_when_absent(tmp_path, monkeypatch) -> None:
    root = tmp_path / "project"
    _team(root)
    monkeypatch.chdir(root)

    assert _install(root, "--settings-file", str(LOCAL)) == 0

    assert _managed_hooks(root / LOCAL) == _default_hooks(tmp_path)
    assert not (root / ".claude" / "settings.json").exists()


def test_install_into_settings_local_merges_and_keeps_other_keys(tmp_path, monkeypatch) -> None:
    root = tmp_path / "project"
    _team(root)
    monkeypatch.chdir(root)
    local = root / LOCAL
    local.parent.mkdir(parents=True)
    before = {
        "permissions": {"allow": ["Bash(git status)"], "deny": []},
        "hooks": {"PreToolUse": [{"matcher": "*", "hooks": [{"type": "command", "command": "echo pre"}]}]},
        "env": {"GREETING": "café"},
        "model": "opus",
    }
    local.write_text(json.dumps(before), encoding="utf-8")

    assert _install(root, "--settings-file", str(LOCAL)) == 0

    after = json.loads(local.read_text(encoding="utf-8"))
    others = [key for key in before if key != "hooks"]
    assert [key for key in after if key != "hooks"] == others  # same keys, same order
    for key in others:
        assert json.dumps(after[key]) == json.dumps(before[key])  # same value, same inner order
    assert after["hooks"]["PreToolUse"] == before["hooks"]["PreToolUse"]
    assert {event: after["hooks"][event] for event in MANAGED_EVENTS} == _default_hooks(tmp_path)


def test_install_into_a_named_path(tmp_path) -> None:
    root = tmp_path / "project"
    _team(root)
    named = tmp_path / "seat-one" / "config" / NAMED

    assert _install(root, "--settings-file", str(named)) == 0

    assert _managed_hooks(named) == _default_hooks(tmp_path)
    assert not (root / ".claude").exists()


def test_reinstall_into_settings_local_is_idempotent(tmp_path, monkeypatch) -> None:
    root = tmp_path / "project"
    _team(root)
    monkeypatch.chdir(root)
    assert _install(root, "--settings-file", str(LOCAL)) == 0
    first = (root / LOCAL).read_bytes()

    assert _install(root, "--settings-file", str(LOCAL)) == 0

    assert (root / LOCAL).read_bytes() == first


@pytest.mark.parametrize("placeholder", ["empty", "empty-read-only"])
def test_placeholder_settings_json_does_not_block_the_local_target(tmp_path, monkeypatch, capsys, placeholder) -> None:
    root = tmp_path / "project"
    _team(root)
    monkeypatch.chdir(root)
    settings = root / ".claude" / "settings.json"
    settings.parent.mkdir(parents=True)
    settings.write_bytes(b"")
    if placeholder == "empty-read-only":
        _read_only(settings)
    try:
        assert _install(root, "--settings-file", str(LOCAL)) == 0
    finally:
        _writable(settings)

    assert _managed_hooks(root / LOCAL) == _default_hooks(tmp_path)
    assert settings.read_bytes() == b""
    assert "skipped" not in capsys.readouterr().out


def test_settings_file_cannot_be_combined_with_codex_only(tmp_path, capsys) -> None:
    root = tmp_path / "project"
    _team(root)
    named = tmp_path / NAMED

    assert _install(root, "--codex-only", "--settings-file", str(named)) == 2

    assert "cannot be combined" in capsys.readouterr().err
    assert not named.exists()
    assert not (root / ".codex" / "hooks.json").exists()


# ------------------------------------------------------------------ installer: controls (green today)


def test_control_default_install_writes_settings_json_as_today(tmp_path, capsys) -> None:
    root = tmp_path / "project"
    _team(root)

    assert _install(root) == 0

    settings = root / ".claude" / "settings.json"
    assert set(_managed_hooks(settings)) == set(MANAGED_EVENTS)
    assert not (root / LOCAL).exists()
    out = capsys.readouterr().out
    assert f"installed: {settings} [PostToolUse]" in out
    first = settings.read_bytes()
    assert _install(root) == 0  # idempotent re-install
    assert settings.read_bytes() == first


@pytest.mark.parametrize("placeholder", ["empty", "empty-read-only"])
def test_control_default_install_is_blocked_by_a_placeholder_today(tmp_path, capsys, placeholder) -> None:
    """The problem #1024 reports: the default install skips the placeholder. Since #1365 it also exits 1."""
    root = tmp_path / "project"
    _team(root)
    settings = root / ".claude" / "settings.json"
    settings.parent.mkdir(parents=True)
    settings.write_bytes(b"")
    if placeholder == "empty-read-only":
        _read_only(settings)
    try:
        assert _install(root) == 1
    finally:
        _writable(settings)

    assert settings.read_bytes() == b""
    printed = capsys.readouterr()
    assert f"skipped (unreadable - merge by hand): {settings} [PostToolUse]" in printed.out
    assert (f"repair {settings}, which cannot be read as settings, or name another file with --settings-file; "
            "then run the command again (exit 1).") in printed.err


# ------------------------------------------------------------------ doctor's hook check


def _stale_liaison(root: Path) -> Store:
    store = _team(root)
    store.set_operator_facing("lead")
    (store.state_dir / "lead.heartbeat").write_text("2026-01-01T00:00:00Z", encoding="utf-8")
    return store


def _write_post_tool_hook(path: Path, command: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(
            {
                "hooks": {
                    "PostToolUse": [
                        {"matcher": "*", "hooks": [{"type": "command", "command": command}]},
                    ]
                }
            }
        ),
        encoding="utf-8",
    )


def _doctor_hook_check(root: Path, capsys, *extra: str) -> dict:
    capsys.readouterr()
    # The overall result also depends on this machine's other checks (installed skills, git), as in test_doctor.py.
    assert cli.main(["--root", str(root), "doctor", "--json", *extra]) in (0, 2)
    report = json.loads(capsys.readouterr().out)
    (check,) = [check for check in report["checks"] if check["name"] == "operator_facing"]
    return check


def _target(kind: str, tmp_path: Path, root: Path) -> tuple[list[str], Path, str]:
    """(extra doctor arguments, the file doctor must check, the name its report must carry)."""
    if kind == "default":
        return [], root / ".claude" / "settings.json", "settings.json"
    if kind == "local":
        return ["--settings-file", str(LOCAL)], root / LOCAL, "settings.local.json"
    named = tmp_path / "seat-one" / NAMED
    return ["--settings-file", str(named)], named, NAMED


@pytest.mark.parametrize("kind", ["default", "local", "named"])
def test_doctor_names_the_file_it_checked(tmp_path, monkeypatch, capsys, kind) -> None:
    root = tmp_path / "project"
    _stale_liaison(root)
    monkeypatch.chdir(root)
    extra, _checked, name = _target(kind, tmp_path, root)

    check = _doctor_hook_check(root, capsys, *extra)

    assert check["status"] == "warn"
    assert "no Claude activity heartbeat hook is installed" in check["details"]
    assert name in check["details"]
    if kind != "default":
        assert ".claude/settings.json" not in check["details"].replace("\\", "/")
        assert "--settings-file" in check["fix"]


@pytest.mark.parametrize(
    "named",
    [LOCAL, Path("my settings") / "seat one.json", Path("o'brien") / "seat.json"],
    ids=["folder", "space", "apostrophe"],
)
def test_the_fix_doctor_prints_for_a_named_file_can_be_pasted(tmp_path, monkeypatch, capsys, named) -> None:
    # On Windows str(named) holds backslashes, which the fix used to show as a placeholder.
    root = tmp_path / "project"
    _stale_liaison(root)
    monkeypatch.chdir(root)

    fix = _doctor_hook_check(root, capsys, "--settings-file", str(named))["fix"]

    if "'" in str(named):  # cannot be quoted for both PowerShell and bash
        assert "--settings-file <p>  (not a ready command: <p> is " in fix
        return
    assert "not a ready command" not in fix, fix
    command = fix.split("`")[1]
    words = shlex.split(command)  # reads the single-quoted word as bash and PowerShell do
    assert words[:2] == ["agenttalk", "supervise"] and words[-1] == str(named), command
    assert cli.main(["--root", str(root), *words[1:]]) == 0
    assert (root / named).exists()


@pytest.mark.parametrize("kind", ["local", "named"])
def test_doctor_finds_the_hook_in_the_named_file(tmp_path, monkeypatch, capsys, kind) -> None:
    root = tmp_path / "project"
    _stale_liaison(root)
    monkeypatch.chdir(root)
    extra, checked, name = _target(kind, tmp_path, root)
    _write_post_tool_hook(checked, "agenttalk heartbeat --hook --fallback-for lead")

    check = _doctor_hook_check(root, capsys, *extra)

    assert "fallback hook is installed" in check["details"]
    assert name in check["details"]


def test_doctor_local_check_is_not_blocked_by_a_placeholder_and_only_reads(tmp_path, monkeypatch, capsys) -> None:
    root = tmp_path / "project"
    _stale_liaison(root)
    monkeypatch.chdir(root)
    settings = root / ".claude" / "settings.json"
    settings.parent.mkdir(parents=True)
    settings.write_bytes(b"")
    local = root / LOCAL
    _write_post_tool_hook(local, "agenttalk heartbeat --hook --fallback-for lead")
    before = local.read_bytes()
    _read_only(settings)
    _read_only(local)
    try:
        check = _doctor_hook_check(root, capsys, "--settings-file", str(LOCAL))
    finally:
        _writable(settings)
        _writable(local)

    assert "unreadable" not in check["details"]
    assert "fallback hook is installed" in check["details"]
    assert local.read_bytes() == before
    assert settings.read_bytes() == b""


def test_doctor_unreadable_named_file_is_named(tmp_path, monkeypatch, capsys) -> None:
    root = tmp_path / "project"
    _stale_liaison(root)
    monkeypatch.chdir(root)
    (root / LOCAL).parent.mkdir(parents=True)
    (root / LOCAL).write_text("{not json", encoding="utf-8")

    check = _doctor_hook_check(root, capsys, "--settings-file", str(LOCAL))

    assert "is unreadable" in check["details"]
    assert "settings.local.json" in check["details"]
    assert ".claude/settings.json" not in check["details"].replace("\\", "/")


# ------------------------------------------------------------------ doctor: control (green today)


def test_control_default_doctor_hook_result_is_unchanged(tmp_path, capsys) -> None:
    root = tmp_path / "project"
    _stale_liaison(root)
    _write_post_tool_hook(root / ".claude" / "settings.json", "agenttalk heartbeat --hook")

    check = _doctor_hook_check(root, capsys)

    assert check["status"] == "warn"
    assert "neutral Claude activity heartbeat hook needs AGENTTALK_SELF" in check["details"]
    assert "AGENTTALK_SELF" in check["fix"] and "--interactive-for lead" in check["fix"]


# ------------------------------------------------------------------ a linked target (review, P2)
# The option writes exactly the file named. A file that has another name too (a hard link) or is a symbolic link
# would change another file if it were written in place, so it is skipped and every name keeps its bytes.

ORIGINAL_BYTES = b'{\n  "permissions": {"allow": []}\n}\n'


def _symlink_or_skip(target: Path, link: Path) -> None:
    try:
        os.symlink(target, link)
    except (OSError, NotImplementedError) as exc:
        pytest.skip(
            f"this machine cannot make a symbolic link here ({exc.__class__.__name__}): Windows needs "
            "Developer Mode or the symbolic-link privilege"
        )


def test_a_hard_linked_target_is_skipped_and_both_names_keep_their_bytes(tmp_path, capsys) -> None:
    root = tmp_path / "project"
    _team(root)
    original = tmp_path / "shared" / "original.json"
    original.parent.mkdir()
    original.write_bytes(ORIGINAL_BYTES)
    linked = tmp_path / "linked.json"
    os.link(original, linked)

    assert _install(root, "--settings-file", str(linked)) == 0

    out = capsys.readouterr().out
    assert f"skipped (linked file - 2 names share it; merge by hand): {linked} [PostToolUse]" in out
    assert original.read_bytes() == ORIGINAL_BYTES and linked.read_bytes() == ORIGINAL_BYTES
    assert not (root / ".claude" / "settings.json").exists()


@pytest.mark.parametrize("target_exists", [True, False], ids=["to-a-file", "dangling"])
def test_a_symbolic_link_target_is_skipped_and_its_target_is_untouched(tmp_path, capsys, target_exists) -> None:
    root = tmp_path / "project"
    _team(root)
    original = tmp_path / "shared" / "original.json"
    original.parent.mkdir()
    if target_exists:
        original.write_bytes(ORIGINAL_BYTES)
    linked = tmp_path / "linked.json"
    _symlink_or_skip(original, linked)

    assert _install(root, "--settings-file", str(linked)) == 0

    out = capsys.readouterr().out
    assert (
        f"skipped (linked file - a symbolic link; name the real file or merge by hand): {linked} [PostToolUse]" in out
    )
    assert os.path.islink(linked)
    if target_exists:
        assert original.read_bytes() == ORIGINAL_BYTES
    else:
        assert not original.exists()
    assert not (root / ".claude" / "settings.json").exists()


def test_a_single_name_target_is_still_merged(tmp_path) -> None:
    # the control for the two tests above: an ordinary file with one name is merged as before
    root = tmp_path / "project"
    _team(root)
    named = tmp_path / "named.json"
    named.write_bytes(ORIGINAL_BYTES)

    assert _install(root, "--settings-file", str(named)) == 0

    merged = json.loads(named.read_text(encoding="utf-8"))
    assert merged["permissions"] == {"allow": []} and set(MANAGED_EVENTS) <= set(merged["hooks"])


def _fake_lstat_for(monkeypatch, path: Path, answer) -> None:
    """``os.lstat`` answers ``answer`` (a result, or an error to raise) for ``path`` only; every other path is real."""
    real = os.lstat

    def lstat(candidate, *args, **kwargs):
        if Path(candidate) == path:
            if isinstance(answer, BaseException):
                raise answer
            return answer
        return real(candidate, *args, **kwargs)

    monkeypatch.setattr(os, "lstat", lstat)


@pytest.mark.parametrize("kind", ["symbolic-link-mode", "windows-junction-tag", "unreadable-link-check"])
def test_a_link_reported_by_the_system_is_skipped_on_every_machine(tmp_path, capsys, monkeypatch, kind) -> None:
    # the symbolic-link tests above skip where links cannot be made; this one runs the same check on a faked answer
    root = tmp_path / "project"
    _team(root)
    named = tmp_path / "named.json"
    named.write_bytes(ORIGINAL_BYTES)
    fields = (0, 0, 0, 1, 0, 0, len(ORIGINAL_BYTES), 0, 0, 0)
    if kind == "symbolic-link-mode":
        answer = os.stat_result((stat.S_IFLNK | 0o777, *fields[1:]))
        expected = "skipped (linked file - a symbolic link; name the real file or merge by hand)"
    elif kind == "windows-junction-tag":
        if os.name != "nt":
            pytest.skip("only Windows reports a reparse tag")
        answer = os.stat_result(
            (stat.S_IFREG | 0o666, *fields[1:]), {"st_reparse_tag": stat.IO_REPARSE_TAG_MOUNT_POINT}
        )
        expected = "skipped (linked file - a symbolic link; name the real file or merge by hand)"
    else:
        answer = PermissionError(13, "Access is denied")
        expected = "skipped (linked file - cannot be checked for links (Access is denied); merge by hand)"
    _fake_lstat_for(monkeypatch, named, answer)

    assert _install(root, "--settings-file", str(named)) == 0

    assert f"{expected}: {named} [PostToolUse]" in capsys.readouterr().out
    assert named.read_bytes() == ORIGINAL_BYTES
