"""A send cannot overwrite an unindexed message file on an ID collision."""

import pytest

from agenttalk import store as store_module
from test_1069_tagged_reask import _team


@pytest.mark.parametrize("fallback", [False, True])
def test_send_preserves_existing_invalid_file_on_id_collision(tmp_path, monkeypatch, fallback):
    store = _team(tmp_path)
    message_id = "20261216-123456-123456-abcd"
    original = b"{broken"
    path = store.messages_dir / f"{message_id}.json"
    path.write_bytes(original)
    monkeypatch.setattr(store_module, "_new_id", lambda: message_id)
    replace = store_module.os.replace

    def deny_pending_rename(src, dst):
        if str(src).endswith(".pending"):
            raise PermissionError("injected rename failure")
        return replace(src, dst)

    if fallback:
        monkeypatch.setattr(store_module.os, "replace", deny_pending_rename)
    with pytest.raises(ValueError, match="already exists"):
        store.send(sender="lead", recipient="alpha", body="new message")
    assert path.read_bytes() == original
