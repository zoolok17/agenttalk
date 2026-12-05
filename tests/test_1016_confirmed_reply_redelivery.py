"""A confirmed reply should prevent a repeated wrapper turn (#1016)."""

from agenttalk import cli, threads
from agenttalk.store import Store
from agenttalk.wrapper import loop
from agenttalk.wrapper.obligations import DetectionCommitGate


def test_1016_task_reply_anchored_to_a_nudge_is_not_redelivered(tmp_path, monkeypatch):
    monkeypatch.delenv("AGENTTALK_COMMIT_GATE_POLICY", raising=False)
    store = Store(tmp_path)
    store.init(["alpha", "beta"])
    inbound = store.send(
        sender="alpha", recipient="beta", kind="task", body="Do the work.", meta={"request_id": "rq-1016"}
    )
    gate = DetectionCommitGate.from_environment(store, "beta", fence="wrapper-test")
    seen = []
    confirmed = []
    nudges = []

    def drive(record):
        seen.append((record["id"], record["cursor"]["before"], record["cursor"]["after"]))
        if len(seen) == 1:
            nudge = store.send(
                sender="alpha", recipient="beta", kind="message", body="Any update?", meta={"request_id": "rq-1016"}
            )
            nudges.append(nudge.id)
            exit_code = cli.main(
                [
                    "--root",
                    str(tmp_path),
                    "reply",
                    "--from",
                    "beta",
                    "--to-request",
                    "rq-1016",
                    "--kind",
                    "task-response",
                    "--meta",
                    "status=done",
                    "--meta",
                    "verdict=done",
                    "--message",
                    "done",
                    "--quiet",
                ]
            )
            assert exit_code == 0
            replies = [m for m in store.valid_messages() if m.sender == "beta" and m.kind == "task-response"]
            assert len(replies) == 1 and replies[0].meta.get("in_reply_to") == inbound.id != nudge.id
            assert replies[0].meta.get("request_id") == "rq-1016"
            rows = threads.derive_threads(store.valid_messages(), agent="beta", cursor="", closed_rids=set())
            thread = next(row for row in rows if row.request_id == "rq-1016")
            assert thread.state == "closed"
            confirmed.append(replies[0].id)
            return loop.DriveOutcome(
                ok=False, failure_class=loop.CLASS_INFRA, summary="injected failure after confirmed reply"
            )
        return loop.DriveOutcome(ok=True)

    loop.run_loop(store, "beta", drive, commit_gate=gate, sleep=lambda _: None, max_polls=2)
    assert len(confirmed) == 1
    assert seen[0] == (inbound.id, "", inbound.id)
    assert len(seen) in (1, 2)
    if len(seen) == 2:
        assert seen[1] == (nudges[0], inbound.id, nudges[0])
