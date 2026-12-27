"""A request file whose name is no valid request ID is moved aside even when it cannot be read (#1343, #1187).

A request with a valid name stays when it cannot be read: it may be good work. A wrong name never is, and the
request ID written inside the file cannot be checked without reading it.
"""
from pathlib import Path

from agenttalk import cli, doctor
from agenttalk.store import Store


def test_unreadable_file_with_a_wrong_name_is_moved_aside(tmp_path, capsys, monkeypatch):
    store = Store(tmp_path / "store")
    store.init(["lead", "worker"])
    store.intents_active_dir.mkdir(parents=True, exist_ok=True)
    path = store.intents_active_dir / "not a request id.json"
    path.write_bytes(b"{}")
    real_read = Path.read_bytes

    def refuse_this_file(self):
        if self == path:
            raise PermissionError(13, "Permission denied")
        return real_read(self)

    monkeypatch.setattr(Path, "read_bytes", refuse_this_file)
    assert cli.main(["--root", str(store.root), "supervise", "--drain-intents", "--max-per-tick", "0"]) == 0
    shown = capsys.readouterr()

    assert '"quarantined_invalid": 1' in shown.out
    assert "unreadable_intent" not in shown.out and "quarantine_failed" not in shown.out
    assert shown.err == ""  # no "may be in use" line: nothing will be tried again
    folder = store.control_audit_dir / "intents-invalid"
    moved = [p for p in folder.glob("*.json") if not p.name.endswith(".meta.json")]
    assert not path.exists() and [p.read_bytes() for p in moved] == [b"{}"]
    check = doctor._check_invalid_requests(store)
    assert (check.status, check.details, check.fix) == (
        "warn", f"1 damaged dashboard request file(s) lie in {folder}",
        "Open them if you want to know what they were, then delete them.")
