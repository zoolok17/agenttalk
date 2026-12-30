import json
from pathlib import Path

import pytest

from agenttalk import cli, close, git_index_safety
from agenttalk.comprehension import scan_pipeline
from agenttalk.store import Store


def test_point13_status_says_when_scan_folder_not_recorded(tmp_path, monkeypatch, capsys):
    payload = {
        "scan_id": "old",
        "status": "complete",
        "problem_count": 0,
        "boundary_count": 0,
        "degraded_by": [],
        "artifact_integrity_hint": "ok",
        "scan_json_integrity": {"state": "verified"},
    }
    monkeypatch.setattr(scan_pipeline, "get_status", lambda root, run_id=None: payload.copy())
    assert cli.main(["--root", str(tmp_path), "comprehension", "status"]) == 0
    out = capsys.readouterr().out
    assert "scanned folder: not recorded" in out
    assert str(tmp_path) not in out
    assert cli.main(["--root", str(tmp_path), "comprehension", "status", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["scanned_folder"] is None


def test_point14_status_names_unreadable_health_without_affecting_raw_reader(tmp_path, monkeypatch, capsys):
    store = Store(tmp_path)
    store.init(["alpha"])
    store.write_health("alpha", {"state": "running"})
    target = store.health_path("alpha")
    original = Path.read_text

    def read_text(path, *args, **kwargs):
        if path == target:
            raise PermissionError("private details")
        return original(path, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", read_text)
    assert store.read_health_raw("alpha") is None
    assert cli.main(["--root", str(tmp_path), "status"]) == 0
    output = capsys.readouterr().out
    assert "health record unreadable" in output
    assert "private details" not in output
    assert cli.main(["--root", str(tmp_path), "status", "--json"]) == 0
    health = json.loads(capsys.readouterr().out)["agents"][0]["health"]
    assert "health_unreadable" in health["warnings"]
    assert "health_missing" not in health["warnings"]
    assert health["reason_code"] == "health_unreadable"


@pytest.mark.parametrize("reason", [git_index_safety.UNKNOWN, git_index_safety.SUBMODULE_NOT_CLEAN])
def test_point15_unverifiable_index_is_not_called_dirty(tmp_path, monkeypatch, capsys, reason):
    store = Store(tmp_path)
    store.init(["lead"])
    store.set_role("lead", "lead")
    monkeypatch.setattr(cli, "_resolve_revision", lambda root, ref: ("a" * 40, "sha"))
    monkeypatch.setattr(cli, "_close_clean_detail", lambda root: (False, reason))
    monkeypatch.setattr(cli, "_print_index_recovery", lambda *args, **kwargs: None)
    assert (
        cli.main(
            [
                "--root",
                str(tmp_path),
                "close",
                "open",
                "--id",
                "c",
                "--from",
                "lead",
                "--scope",
                "release",
                "--revision",
                "a" * 40,
                "--non-lane-isolation-not-asserted",
            ]
        )
        == 0
    )
    out = capsys.readouterr().out
    assert "could not verify clean" in out
    assert "dirty" not in out
    assert close.load_close(store, "c")["revision_clean"] is False
