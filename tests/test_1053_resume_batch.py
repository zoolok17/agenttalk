"""#1053: `broadcast --resume <id>` works on the right batch when one request id carries two broadcasts.

A batch is the copies under the id with the same sender and kind (#1043's own key). Resume picks the one live
(not rescinded) incomplete batch; with more than one it refuses (exit 2) and sends nothing. Each case runs the real
CLI in a throwaway store and stops a broadcast partway the way #1043's tests do: the n-th copy is not written.
"""

import json
from dataclasses import replace

import pytest

from agenttalk import cli
from agenttalk.store import Store

RID = "x-1053"
TWO = (
    f"agenttalk broadcast: request {RID} has 2 incomplete batches "
    "(task from lead, missing beta; review-request from lead, missing beta)"
    " - resume cannot tell which you mean. Nothing was sent; send the missing copies again under a new request id.\n"
)
CANCELLED = "agenttalk broadcast: this batch was cancelled; new work needs a new request.\n"


def run(store, *args):
    try:
        return cli.main(["--root", str(store.root), *args])
    except SystemExit as exc:
        return int(exc.code or 0)


@pytest.fixture
def store(tmp_path):
    team = Store(tmp_path)
    team.init(["lead", "alpha", "beta", "liaison"])
    team.set_role("lead", "lead")
    team.set_operator_facing("liaison")
    for seat in ("alpha", "beta"):
        team.set_role(seat, "builder")
        team.write_health(seat, {"state": "running", "agenttalk_version": "0.88.0"})
    return team


def broadcast(store, monkeypatch, kind, *, sender="lead", stop_after_alpha=False):
    """A broadcast of `kind` under the one request id to alpha and beta; stopped after alpha's copy if asked."""
    real, calls = Store.send, []

    def send(self, **kwargs):
        calls.append(kwargs["recipient"])
        if stop_after_alpha and len(calls) == 2:
            raise OSError("disk full (injected)")
        return real(self, **kwargs)

    with monkeypatch.context() as partial:
        partial.setattr(Store, "send", send)
        code = run(
            store,
            "broadcast",
            "--from",
            sender,
            "--to-role",
            "builder",
            "--kind",
            kind,
            "--meta",
            f"request_id={RID}",
            "-m",
            f"{kind} work",
            "--quiet",
        )
    assert code == (5 if stop_after_alpha else 0)


def copies(store, kind):
    return sorted(m.recipient for m in store.valid_messages() if m.kind == kind and m.meta.get("request_id") == RID)


def rescind(store, sender="lead"):
    assert run(store, "rescind", "--from", sender, "--to-request", RID, "-m", "stop", "--quiet") == 0


def resume(store, *flags, sender="lead"):
    return run(store, "broadcast", "--from", sender, "--resume", RID, *flags)


# ------------------------------------------------------------------ red until #1053 is fixed
def test_the_review_batch_after_a_cancelled_complete_task_batch_is_resumed(store, monkeypatch, capsys):
    """The issue's case: today "complete - nothing to resume" (exit 0), and beta's review copy is never sent."""
    broadcast(store, monkeypatch, "task")
    rescind(store)
    broadcast(store, monkeypatch, "review-request", stop_after_alpha=True)
    capsys.readouterr()
    assert resume(store, "--quiet") == 0
    assert copies(store, "review-request") == ["alpha", "beta"]
    assert copies(store, "task") == ["alpha", "beta"]  # no task copy added


def test_the_review_batch_is_resumed_when_the_cancelled_task_batch_is_partial_too(store, monkeypatch, capsys):
    """Today the oldest copy decides: the cancelled task batch is chosen and #1043 refuses it (exit 3)."""
    broadcast(store, monkeypatch, "task", stop_after_alpha=True)
    rescind(store)
    broadcast(store, monkeypatch, "review-request", stop_after_alpha=True)
    capsys.readouterr()
    assert resume(store, "--quiet") == 0
    assert copies(store, "review-request") == ["alpha", "beta"]
    assert copies(store, "task") == ["alpha"]


def test_two_live_incomplete_batches_are_refused_and_nothing_is_sent(store, monkeypatch, capsys):
    """Today the oldest (task) batch is resumed without a word about the review batch."""
    broadcast(store, monkeypatch, "task", stop_after_alpha=True)
    broadcast(store, monkeypatch, "review-request", stop_after_alpha=True)
    capsys.readouterr()
    assert resume(store, "--json") == 2
    assert capsys.readouterr() == ("", TWO)  # empty stdout even with --json
    assert (copies(store, "task"), copies(store, "review-request")) == (["alpha"], ["alpha"])


# ------------------------------------------------------------------ guards: green today, green after
def test_a_single_partial_batch_is_resumed_as_before(store, monkeypatch, capsys):
    broadcast(store, monkeypatch, "task", stop_after_alpha=True)
    capsys.readouterr()
    assert resume(store) == 0
    assert capsys.readouterr().out == f"(batch {RID} resumed: 1 missing copy sent: beta)\n"
    assert copies(store, "task") == ["alpha", "beta"]


def test_a_cancelled_only_batch_is_still_refused_with_exit_3(store, monkeypatch, capsys):
    broadcast(store, monkeypatch, "task", stop_after_alpha=True)
    rescind(store)
    capsys.readouterr()
    assert resume(store, "--json") == 3
    assert capsys.readouterr() == ("", CANCELLED)
    assert copies(store, "task") == ["alpha"]


def test_another_senders_batch_keeps_the_broadcaster_only_refusal(store, monkeypatch, capsys):
    broadcast(store, monkeypatch, "task", sender="liaison", stop_after_alpha=True)
    capsys.readouterr()
    assert resume(store) == 2
    assert "only the broadcaster ('liaison') may resume batch" in capsys.readouterr().err
    assert copies(store, "task") == ["alpha"]


def test_another_senders_selected_batch_cannot_be_resumed_as_own(store, monkeypatch, capsys):
    broadcast(store, monkeypatch, "task")
    broadcast(store, monkeypatch, "review-request", sender="liaison", stop_after_alpha=True)
    capsys.readouterr()
    assert resume(store) == 2
    assert "only the broadcaster ('liaison') may resume batch" in capsys.readouterr().err
    assert copies(store, "review-request") == ["alpha"]


def test_only_newest_complete_batch_is_reported_in_json(store, monkeypatch, capsys):
    broadcast(store, monkeypatch, "task")
    store.set_role("beta", "other")
    broadcast(store, monkeypatch, "review-request")
    capsys.readouterr()
    assert resume(store, "--json") == 0
    assert '"delivered": [\n    "alpha"\n  ]' in capsys.readouterr().out


def test_cancelled_opener_now_refuses_resending_an_earlier_cancelled_question(store, monkeypatch, capsys):
    """A deliberate exit 3 replaces the old resend of a cancelled question."""
    broadcast(store, monkeypatch, "question", stop_after_alpha=True)
    broadcast(store, monkeypatch, "task", stop_after_alpha=True)
    rescind(store)
    capsys.readouterr()
    assert resume(store, "--json") == 3
    assert capsys.readouterr() == ("", CANCELLED)
    assert copies(store, "task") == ["alpha"]


def test_replacement_copies_with_the_same_sender_and_kind_are_one_batch(store, monkeypatch, capsys):
    store.add_agent("gamma", role="builder")
    store.write_health("gamma", {"state": "running", "agenttalk_version": "0.88.0"})
    broadcast(store, monkeypatch, "task", stop_after_alpha=True)
    history = store.valid_messages()
    first = next(m for m in history if m.kind == "task" and m.meta.get("request_id") == RID)
    first = replace(first, meta={**first.meta, "supersedes": "rq-original"})
    history = [first if m.id == first.id else m for m in history]
    history.append(replace(first, id=first.id + "-copy", recipient="beta"))
    sent = []

    def send(_store, **kwargs):
        sent.append(kwargs)
        return replace(first, recipient=kwargs["recipient"])

    monkeypatch.setattr(Store, "valid_messages", lambda _store: history)
    monkeypatch.setattr(Store, "send", send)
    capsys.readouterr()
    assert resume(store, "--json") == 0
    assert [item["recipient"] for item in sent] == ["gamma"]
    assert sent[0]["meta"]["supersedes"] == "rq-original"


@pytest.mark.parametrize("as_json", [False, True])
def test_complete_live_batch_wins_over_cancelled_partial_batch(store, monkeypatch, capsys, as_json):
    broadcast(store, monkeypatch, "task", stop_after_alpha=True)
    rescind(store)
    broadcast(store, monkeypatch, "review-request")
    capsys.readouterr()
    assert resume(store, *(["--json"] if as_json else [])) == 0
    output = capsys.readouterr()
    assert output.err == ""
    if as_json:
        assert json.loads(output.out) == {"batch_id": RID, "delivered": ["alpha", "beta"], "missed": []}
    else:
        assert output.out == f"(batch {RID} complete - nothing to resume)\n"
    assert copies(store, "task") == ["alpha"]
    assert copies(store, "review-request") == ["alpha", "beta"]


def test_same_kind_from_two_senders_is_two_incomplete_batches(store, monkeypatch, capsys):
    broadcast(store, monkeypatch, "task", stop_after_alpha=True)
    broadcast(store, monkeypatch, "task", sender="liaison", stop_after_alpha=True)
    capsys.readouterr()
    assert resume(store, "--json") == 2
    out = capsys.readouterr()
    assert out.out == ""
    assert out.err == (
        f"agenttalk broadcast: request {RID} has 2 incomplete batches "
        "(task from lead, missing beta; task from liaison, missing beta)"
        " - resume cannot tell which you mean. Nothing was sent; "
        "send the missing copies again under a new request id.\n"
    )
    assert copies(store, "task") == ["alpha", "alpha"]


def test_rescind_after_first_copy_cancels_batch_even_if_later_copy_exists(store, monkeypatch, capsys):
    store.add_agent("gamma", role="builder")
    store.write_health("gamma", {"state": "running", "agenttalk_version": "0.88.0"})
    broadcast(store, monkeypatch, "question", stop_after_alpha=True)
    rescind(store)
    broadcast(store, monkeypatch, "review-request", stop_after_alpha=True)
    history = store.valid_messages()
    first = next(m for m in history if m.kind == "question" and m.meta.get("request_id") == RID)
    cancel = next(m for m in history if m.kind == "rescind")
    later = replace(first, id=cancel.id + "z", recipient="beta")
    history = sorted([*history, later], key=lambda message: message.id)
    sent = []
    monkeypatch.setattr(Store, "valid_messages", lambda _store: history)
    monkeypatch.setattr(Store, "send", lambda _store, **kwargs: sent.append(kwargs) or later)
    capsys.readouterr()
    assert resume(store, "--json") == 0
    assert [item["kind"] for item in sent] == ["review-request", "review-request"]
    assert [item["recipient"] for item in sent] == ["beta", "gamma"]


def test_real_incomplete_batch_resumes_when_another_has_only_retired_recipients(store, monkeypatch, capsys):
    broadcast(store, monkeypatch, "task", stop_after_alpha=True)
    store.retire_agent("beta")
    store.add_agent("gamma", role="builder")
    store.write_health("gamma", {"state": "running", "agenttalk_version": "0.88.0"})
    broadcast(store, monkeypatch, "review-request", stop_after_alpha=True)
    capsys.readouterr()
    assert resume(store, "--json") == 0
    assert copies(store, "review-request") == ["alpha", "gamma"]
    assert copies(store, "task") == ["alpha"]


def test_requester_can_resume_own_batch_after_another_senders_complete_batch(store, monkeypatch, capsys):
    broadcast(store, monkeypatch, "task", sender="liaison")
    broadcast(store, monkeypatch, "review-request", stop_after_alpha=True)
    capsys.readouterr()
    assert resume(store, "--quiet") == 0
    assert copies(store, "review-request") == ["alpha", "beta"]
    assert copies(store, "task") == ["alpha", "beta"]


def test_only_retired_remainder_keeps_the_dropped_manifest(store, monkeypatch, capsys):
    broadcast(store, monkeypatch, "task", stop_after_alpha=True)
    store.retire_agent("beta")
    capsys.readouterr()
    assert resume(store, "--json") == 0
    assert json.loads(capsys.readouterr().out) == {
        "batch_id": RID,
        "delivered": ["alpha"],
        "missed": [],
        "dropped": ["beta"],
    }


def test_complete_live_batch_precedes_cancelled_partial_question(store, monkeypatch, capsys):
    broadcast(store, monkeypatch, "question", stop_after_alpha=True)
    rescind(store)
    broadcast(store, monkeypatch, "review-request")
    capsys.readouterr()
    assert resume(store, "--json") == 0
    assert json.loads(capsys.readouterr().out) == {"batch_id": RID, "delivered": ["alpha", "beta"], "missed": []}
    assert copies(store, "question") == ["alpha"]
