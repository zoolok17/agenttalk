import pytest

from agenttalk import cli
from agenttalk import printed_commands as pc
from agenttalk.store import Store


EVIDENCE = [
    "--meta",
    "status=approved",
    "--meta",
    "risk_class=quality",
    "--meta",
    "release_blocker=no",
    "--meta",
    "tests_referenced=tests",
    "--meta",
    "tests_executed=tests",
    "--meta",
    "residual_risk=minimal",
    "--meta",
    "evidence=tests",
]


def test_normal_approval_history_reads_match_base(tmp_path, monkeypatch):
    store = Store(tmp_path)
    store.init(["lead", "reviewer"])
    store.set_role("lead", "lead")
    request = store.send(
        sender="lead", recipient="reviewer", kind="review-request", body="read", meta={"request_id": "rq-count"}
    )
    reads = []
    original = Store.valid_messages

    def counted(self, *args, **kwargs):
        reads.append(1)
        return original(self, *args, **kwargs)

    monkeypatch.setattr(Store, "valid_messages", counted)
    assert (
        cli.main(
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
                *EVIDENCE,
                "-m",
                "approved",
            ]
        )
        == 0
    )
    assert len(reads) == 3  # 1ebe97b4: the same public reply path reads history three times


@pytest.mark.parametrize("command", ["reply", "send", "send-id"])
@pytest.mark.parametrize(
    ("status", "extra"),
    [
        ("approved", []),
        ("approved", EVIDENCE[2:]),
        ("rejected", []),
        ("needs-info", []),
    ],
)
def test_withdrawn_review_refuses_with_full_details(tmp_path, capsys, command, status, extra):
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
    rescind = next(m for m in store.messages_for("reviewer") if m.kind == "rescind")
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
        [
            "--root",
            str(tmp_path),
            *target,
            "--kind",
            "review-result",
            "--meta",
            f"status={status}",
            *extra,
            "-m",
            "response",
        ]
    )
    error = capsys.readouterr().err
    assert result == 3
    assert f"request rq-1365 was rescinded by lead at {pc.meta_text(rescind.ts)}; nothing was published" in error
    assert "risk_class" not in error
    assert not [m for m in store.messages_for("lead") if m.kind == "review-result"]


def test_plain_reply_to_withdrawn_review_still_goes_through(tmp_path):
    store = Store(tmp_path)
    store.init(["lead", "reviewer"])
    store.set_role("lead", "lead")
    request = store.send(
        sender="lead", recipient="reviewer", kind="review-request", body="read", meta={"request_id": "rq-plain"}
    )
    assert cli.main(["--root", str(tmp_path), "rescind", "--from", "lead", "--to-request", "rq-plain"]) == 0
    assert (
        cli.main(
            [
                "--root",
                str(tmp_path),
                "reply",
                "--from",
                "reviewer",
                "--to-id",
                request.id,
                "--kind",
                "message",
                "-m",
                "noted",
            ]
        )
        == 0
    )
    assert any(m.body == "noted" for m in store.messages_for("lead"))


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
