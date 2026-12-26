import pytest

from agenttalk import cli
from agenttalk.store import Store


@pytest.mark.parametrize("command", ["reply", "send", "send-id"])
def test_withdrawn_approval_refuses_before_evidence(tmp_path, capsys, command):
    store = Store(tmp_path)
    store.init(["lead", "reviewer"])
    store.set_role("lead", "lead")
    request = store.send(
        sender="lead", recipient="reviewer", kind="review-request", body="read", meta={"request_id": "rq-1365"}
    )
    assert (
        cli.main(["--root", str(tmp_path), "rescind", "--from", "lead", "--to-request", "rq-1365", "-m", "withdrawn"])
        == 0
    )
    capsys.readouterr()
    target = (
        ["reply", "--from", "reviewer", "--to-id", request.id]
        if command == "reply"
        else [
            "send",
            "--from",
            "reviewer",
            "--to",
            "lead",
            "--meta",
            "request_id=rq-1365" if command == "send" else f"in_reply_to={request.id}",
        ]
    )
    result = cli.main(
        ["--root", str(tmp_path), *target, "--kind", "review-result", "--meta", "status=approved", "-m", "approved"]
    )
    error = capsys.readouterr().err
    assert result == 3
    assert "rescind" in error.lower()
    assert "risk_class" not in error
    assert not [m for m in store.messages_for("lead") if m.kind == "review-result"]


def test_open_review_still_requires_approval_evidence(tmp_path, capsys):
    store = Store(tmp_path)
    store.init(["lead", "reviewer"])
    store.set_role("lead", "lead")
    request = store.send(
        sender="lead", recipient="reviewer", kind="review-request", body="read", meta={"request_id": "rq-open"}
    )
    result = cli.main(
        [
            "--root",
            str(tmp_path),
            "reply",
            "--from",
            "reviewer",
            "--to-id",
            request.id,
            "--kind",
            "review-result",
            "--meta",
            "status=approved",
            "-m",
            "approved",
        ]
    )
    assert result == 2
    assert "risk_class" in capsys.readouterr().err
    assert not [m for m in store.messages_for("lead") if m.kind == "review-result"]
