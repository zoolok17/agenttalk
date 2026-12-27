from pathlib import Path

import pytest

from agenttalk import cli
from agenttalk.store import Store


@pytest.mark.parametrize("liaison", [False, True])
@pytest.mark.parametrize("as_json", [False, True])
def test_doctor_reports_unreadable_messages_and_continues(tmp_path, monkeypatch, capsys, liaison, as_json):
    store = Store(tmp_path)
    store.init(["lead", "worker"])
    if liaison:
        store.set_operator_facing("lead")
    iterdir = Path.iterdir
    denied = []

    def refuse_listing(self):
        if self == store.messages_dir:
            denied.append(self)
            raise PermissionError(13, "Permission denied", str(self))
        return iterdir(self)

    monkeypatch.setattr(Path, "iterdir", refuse_listing)
    result = cli.main(["--root", str(tmp_path), "doctor", *(["--json"] if as_json else [])])
    output = capsys.readouterr().out
    assert denied
    assert result == 2
    assert "store_hygiene" in output and "messages" in output.lower()
    assert "read" in output.lower() and ("permission" in output.lower() or "rights" in output.lower())
    assert "hmac" in output and "init" in output
