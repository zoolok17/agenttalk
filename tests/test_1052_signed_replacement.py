"""A signed replacement broadcast reaches every member."""

from agenttalk import cli, signing
from agenttalk.store import Store


def test_signed_replacement_broadcast_reaches_both_members(tmp_path, monkeypatch):
    monkeypatch.setenv("AGENTTALK_HMAC_KEY_FILE", str(tmp_path / "signing.key"))
    store = Store(tmp_path)
    store.init(["lead", "alpha", "beta"])
    store.set_role("lead", "lead")
    for seat in ("alpha", "beta"):
        store.write_health(seat, {"state": "running", "agenttalk_version": "0.104.0"})
    signing.init_key(store.project_id())
    assert store.signing_enforced()
    store.send(sender="lead", recipient="alpha", kind="task", body="old",
               meta={"request_id": "old-task", "work_item": "example"})

    result = cli.main([
        "--root", str(tmp_path), "broadcast", "--from", "lead", "--all", "--kind", "task",
        "--meta", "request_id=new-task", "--meta", "supersedes=old-task",
        "--meta", "work_item=example", "-m", "replacement", "--quiet",
    ])

    copies = [m for m in store.valid_messages() if m.meta.get("request_id") == "new-task"]
    assert result == 0, f"replacement returned {result}; delivered {[m.recipient for m in copies]}"
    assert sorted(m.recipient for m in copies) == ["alpha", "beta"]
    assert all(m.meta.get("signature") and m.meta.get("signature_alg") == "hmac-sha256" for m in copies)
