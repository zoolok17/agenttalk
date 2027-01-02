"""#1427. Exercise cleanup in a new project, including both default folders."""

import json
import tempfile
from pathlib import Path

import pytest

from agenttalk import cli, janitor, scratch
from test_janitor import _init_repo


@pytest.fixture
def project(tmp_path, monkeypatch):
    repo = tmp_path.resolve() / "project"
    _init_repo(repo)
    (repo / ".agenttalk").mkdir()
    (repo.parent / "atk-scratch").mkdir()
    temp = repo.parent / "temp"
    temp.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(temp))
    monkeypatch.chdir(repo.parent)
    (repo / ".review-old").mkdir()
    (repo / ".review-old.zip").write_bytes(b"draft")
    return repo


def _cleanup(repo, capsys, error=None, warning=None):
    code = cli.main(["--root", str(repo), "janitor", "--apply"])
    out, err = capsys.readouterr()
    folder, file = repo / ".review-old", repo / ".review-old.zip"
    if error:
        assert folder.is_dir() and file.read_bytes() == b"draft", (code, out, err)
        assert code == 2 and not out and error in err and "Nothing was removed." in err, err
        return err
    assert code == 0 and not err, (out, err)
    assert folder.exists() == (warning == "repo_dir_families")
    assert file.exists() == (warning == "repo_file_families")
    if warning:
        assert f"scratch.{warning}" in out and '["my-project-*"]' in out
    return out


SETTINGS = {
    "root": "work", "tmp_root": "temp", "keep_days": 0, "tmp_keep_days": 30,
    "repo_dir_families": [".review-*"], "repo_file_families": ["*.zip"], "tmp_families": ["batch-*"],
    "foreign": ["shared"], "default_branches": ["stable"],
}


@pytest.mark.parametrize("settings,error,example,warning", [
    ({}, None, None, None),
    (dict.fromkeys(SETTINGS), None, None, "tmp_families"),
    (SETTINGS, None, None, None),
    ({"_" + key: False for key in SETTINGS}, None, None, None),
    *[({key + "x": None}, "scratch." + key + "x", "Check the spelling", None) for key in SETTINGS],
    *[({key: value}, "scratch." + key, '"D:/work"', None)
      for key in ("root", "tmp_root") for value in (False, 1, [], "", "  ")],
    *[({key: value}, "scratch." + key, "3", None)
      for key in ("keep_days", "tmp_keep_days") for value in ("30", True, False, -1, 1.5)],
    *[({key: "bad"}, "scratch." + key, '["', None) for key in ("foreign", "default_branches")],
    *[({key: "bad"}, None, None, key) for key in ("tmp_families", "repo_dir_families", "repo_file_families")],
    *[(value, "scratch", '"D:/work"', None) for value in ([], False, 0, "", " ")],
    ("work", None, None, None),
    (None, None, None, None),
    ({"tmp_rot": "temp"}, "scratch.tmp_rot", "start a comment name with _", None),
    ({"bad\nname": 1}, r"scratch.bad\x0aname", "Check the spelling", None),
])
def test_scratch_settings(project, capsys, settings, error, example, warning):
    config = project / ".agenttalk/config.json"
    config.write_text(json.dumps({"scratch": settings}), encoding="utf-8")
    output = _cleanup(project, capsys, error, warning)
    if error:
        assert example in output
    elif settings == SETTINGS:
        cfg = janitor.JanitorConfig.load(project, check_roots=True)
        assert (cfg.keep_days, cfg.tmp_keep_days) == (0, 30)
        assert cfg.scratch_root == project.parent / "work" and cfg.tmp_root == project.parent / "temp"
    elif settings == "work":
        assert str(project.parent / "work") in output


@pytest.mark.parametrize("content", [
    b"{", b"\xff", b"[]", pytest.param(b"[" * 2500 + b"]" * 2500, id="deep"), b"denied", None, b"{}",
])
def test_config_file(project, capsys, monkeypatch, content):
    config = project / ".agenttalk/config.json"
    if content is not None:
        config.write_bytes(content)
    if content == b"denied":
        read = Path.read_text

        def denied(path, *args, **kwargs):
            if path == config:
                raise PermissionError("denied")
            return read(path, *args, **kwargs)

        monkeypatch.setattr(Path, "read_text", denied)
    assert scratch.resolve_scratch_root(project) == project.parent / "atk-scratch"
    assert scratch.resolve_keep_days(project) == scratch.DEFAULT_KEEP_DAYS
    _cleanup(project, capsys, None if content in (None, b"{}") else ".agenttalk/config.json")


@pytest.mark.parametrize("flags", [[], ["--release-report"], ["--release", "checkout"]])
def test_invalid_setting_stops_before_listing(project, capsys, monkeypatch, flags):
    (project / ".agenttalk/config.json").write_text('{"scratch":{"tmp_rot":"temp"}}', encoding="utf-8")
    monkeypatch.setattr(janitor, "_strict_listing", lambda *_: pytest.fail("already listing checkouts"))
    assert cli.main(["--root", str(project), "janitor", *flags]) == 2
    assert "scratch.tmp_rot" in capsys.readouterr().err
