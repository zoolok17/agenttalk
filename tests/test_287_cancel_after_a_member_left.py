"""#287 (part): a cancelled group request reaches everybody who is still in the team."""

import pytest

from agenttalk import cli
from agenttalk import store as store_mod
from agenttalk.store import Store

RID = "g-1"
SEATS = ["lead", "alpha", "beta", "gamma"]


def run(root, *args):
    try:
        return cli.main(["--root", str(root), *args])
    except SystemExit as exc:
        return int(exc.code or 0)


def team(root, kind="question"):
    store = Store(root)
    store.init(SEATS)
    store.set_role("lead", "lead")
    assert run(root, "broadcast", "--from", "lead", "--all", "--kind", kind,
               "--meta", f"request_id={RID}", "-m", "work", "--force", "--quiet") == 0
    return store


def cancel(root):
    return run(root, "rescind", "--from", "lead", "--to-request", RID, "--quiet")


def told(store):
    return sorted(m.recipient for m in store.valid_messages() if m.kind == "rescind")


@pytest.mark.parametrize("kind", ["question", "task"])
@pytest.mark.parametrize("gone", ["alpha", "beta", "gamma"])
def test_everybody_still_in_the_team_is_told(tmp_path, capsys, kind, gone):
    store = team(tmp_path, kind)
    store.retire_agent(gone)
    capsys.readouterr()

    assert cancel(tmp_path) == 0

    assert told(store) == sorted({"alpha", "beta", "gamma"} - {gone})
    assert f"not told, because they have left the team: {gone}." in capsys.readouterr().err


def test_a_second_run_does_the_same_and_does_not_call_the_absent_member_delivered(tmp_path, capsys):
    store = team(tmp_path)
    store.retire_agent("alpha")
    assert cancel(tmp_path) == 0
    capsys.readouterr()

    assert cancel(tmp_path) == 0

    err = capsys.readouterr().err
    assert "already superseded" in err and "missing copies" not in err
    assert told(store) == ["beta", "beta", "gamma", "gamma"]


@pytest.mark.parametrize("gone", [["alpha", "beta", "gamma"], ["gamma", "beta", "alpha"]])
def test_when_nobody_can_be_told_it_fails_as_before(tmp_path, capsys, gone):
    store = team(tmp_path)
    for name in gone:
        store.retire_agent(name)
    capsys.readouterr()

    assert cancel(tmp_path) != 0

    assert told(store) == []
    assert "left the team" not in capsys.readouterr().err


def asked_back(root):
    store = team(root)
    assert run(root, "reply", "--from", "alpha", "--to-request", RID, "--kind", "question", "-m", "which?",
               "--quiet") == 0
    return store


def test_after_a_question_back_the_cancellers_own_copy_does_not_count_as_telling_somebody(tmp_path):
    store = asked_back(tmp_path)
    for name in ("alpha", "beta", "gamma"):
        store.retire_agent(name)

    assert cancel(tmp_path) != 0

    assert told(store) == []


def test_after_a_question_back_those_still_in_the_team_are_told(tmp_path):
    store = asked_back(tmp_path)
    store.retire_agent("alpha")

    assert cancel(tmp_path) == 0

    assert told(store) == ["beta", "gamma", "lead"]  # the canceller's own copy, as before


@pytest.mark.parametrize("gone", [["alpha", "beta", "gamma"], ["alpha"]], ids=["all", "one"])
def test_a_question_asked_back_halfway_through_the_send_keeps_the_cancellers_copy_last(tmp_path, monkeypatch, gone):
    store = Store(tmp_path)
    store.init(SEATS)
    store.set_role("lead", "lead")
    real, calls = Store.send, []

    def send(self, **kwargs):
        calls.append(kwargs)
        if len(calls) == 2:
            raise OSError("disk full (injected)")
        return real(self, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(Store, "send", send)
        assert run(tmp_path, "broadcast", "--from", "lead", "--all", "--kind", "question",
                   "--meta", f"request_id={RID}", "-m", "work", "--quiet") == 5
    batch = store.valid_messages()[0].meta["broadcast_id"]
    assert run(tmp_path, "reply", "--from", "alpha", "--to-request", RID, "--kind", "question", "-m", "?",
               "--quiet") == 0
    assert run(tmp_path, "broadcast", "--from", "lead", "--resume", batch, "--quiet") == 0
    for name in gone:
        store.retire_agent(name)
    everybody = len(gone) == 3

    assert (cancel(tmp_path) != 0) == everybody

    assert told(store) == ([] if everybody else ["beta", "gamma", "lead"])


def test_a_busy_store_after_a_skipped_member_lists_only_those_really_told(tmp_path, capsys, monkeypatch):
    store = team(tmp_path)
    store.retire_agent("alpha")
    real = Store.send

    def busy_for_gamma(self, **kwargs):
        if kwargs["recipient"] == "gamma":
            raise store_mod.LockContention("busy")
        return real(self, **kwargs)

    monkeypatch.setattr(Store, "send", busy_for_gamma)
    capsys.readouterr()

    assert cancel(tmp_path) == 2

    err = capsys.readouterr().err
    assert "delivered=[beta]" in err and "missed=[gamma]" in err


def test_another_refusal_still_stops_the_command(tmp_path, capsys, monkeypatch):
    store = team(tmp_path)
    real = Store.send

    def refuse_beta(self, **kwargs):
        if kwargs["recipient"] == "beta":
            raise ValueError("something else")
        return real(self, **kwargs)

    monkeypatch.setattr(Store, "send", refuse_beta)

    assert cancel(tmp_path) != 0

    assert told(store) == ["alpha"]
