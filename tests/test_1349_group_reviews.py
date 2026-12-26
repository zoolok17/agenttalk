"""A group review has one live obligation per delivered reviewer."""

import pytest

from agenttalk import cli, lead_relay, threads, web
from agenttalk.store import Store


@pytest.fixture
def reviews(tmp_path, capsys):
    store = Store(tmp_path)
    store.init(["alice", "bob", "carol"])
    store.set_role("alice", "lead")
    assert cli.main(["--root", str(tmp_path), "roster", "set-group", "crew", "bob,carol"]) == 0
    assert cli.main(["--root", str(tmp_path), "broadcast", "--from", "alice", "--to-group", "crew",
                     "--kind", "review-request", "--meta", "request_id=review-1349", "-m", "Please review",
                     "--quiet"]) == 0
    capsys.readouterr()
    copies = [m for m in store.valid_messages() if m.kind == "review-request"]
    assert sorted(m.recipient for m in copies) == ["bob", "carol"]
    return store


def rows(store, agent):
    return [t for t in threads.derive_threads(store.valid_messages(), agent=agent, cursor="")
            if t.request_id == "review-1349"]


def test_both_reviewers_owe_their_own_copy(reviews):
    assert all(m.meta.get("owed_by") == "each" for m in reviews.valid_messages())
    for agent in ("bob", "carol"):
        assert len([t for t in rows(reviews, agent) if t.state == "owed-inbound"]) == 1


def test_sender_names_both_reviewers(reviews):
    row, = rows(reviews, "alice")
    assert row.is_broadcast and row.audience == ["bob", "carol"]
    assert row.pending == ["bob", "carol"]


def test_one_review_does_not_discharge_the_other(reviews):
    reviews.send(sender="bob", recipient="alice", kind="review-result", body="reviewed",
                 meta={"request_id": "review-1349", "status": "approved"})
    assert rows(reviews, "bob")[0].state == "closed"
    assert rows(reviews, "carol")[0].state == "owed-inbound"
    assert rows(reviews, "alice")[0].pending == ["carol"]


def test_relay_result_waits_for_last_reviewer_and_keeps_declaration(reviews):
    reviews.add_agent("dave")
    declaration = reviews.send(sender="dave", recipient="alice", body="waiting",
                               meta={"waiting_on": "review-1349"})
    reviews.send(sender="bob", recipient="alice", kind="review-result", body="approved",
                 meta={"request_id": "review-1349", "status": "approved"})
    assert "review-1349" not in threads.terminal_responses(reviews.valid_messages(), "alice")
    last = reviews.send(sender="carol", recipient="alice", kind="review-result", body="approved",
                        meta={"request_id": "review-1349", "status": "approved"})
    messages = reviews.valid_messages()
    assert threads.terminal_responses(messages, "alice")["review-1349"][1].id == last.id
    assert lead_relay.protected_floor(messages) <= declaration.id
    assert cli._compute_keep_floor(reviews, reviews.load_config(), keep_count=0, keep_age_days=0)[0] <= declaration.id


def test_removed_member_still_owes_and_retired_member_is_excused(reviews):
    reviews.set_group("crew", ["bob"])
    assert rows(reviews, "alice")[0].pending == ["bob", "carol"]
    reviews.retire_agent("carol")
    messages = reviews.valid_messages()
    (row,) = [r for r in threads.derive_threads(messages, agent="alice", cursor="", retired={"carol"})
              if r.request_id == "review-1349"]
    assert row.pending == ["bob"]


def test_needs_info_moves_only_one_review_back_to_sender(reviews):
    reviews.send(sender="bob", recipient="alice", kind="review-result", body="more detail",
                 meta={"request_id": "review-1349", "status": "needs-info"})
    assert rows(reviews, "bob")[0].state == "open-outbound"
    assert rows(reviews, "carol")[0].state == "owed-inbound"


def test_rescind_closes_both_reviewers(reviews):
    assert cli.main(["--root", str(reviews.root), "rescind", "--from", "alice", "--to-request", "review-1349",
                     "-m", "stop", "--quiet"]) == 0
    assert all(rows(reviews, person)[0].state == "closed-superseded" for person in ("bob", "carol"))


def test_dashboard_shows_group_progress(reviews):
    answer = reviews.send(sender="bob", recipient="alice", kind="review-result", body="approved",
                          meta={"request_id": "review-1349", "status": "approved"})
    reviews.advance_cursor("alice", answer.id)
    (root,) = web.build_state([web.RootDescriptor(store=reviews, label="root")])["roots"]
    (row,) = [r for r in root["threads"] if r["request_id"] == "review-1349"]
    assert row["is_broadcast"] and row["pending"] == ["carol"]


def test_broadcast_forces_mark_and_resume_preserves_it(tmp_path, monkeypatch):
    store = Store(tmp_path)
    store.init(["alice", "bob", "carol"])
    store.set_role("alice", "lead")
    real_send = Store.send
    calls = []

    def fail_second(self, **kwargs):
        calls.append(kwargs["recipient"])
        if len(calls) == 2:
            raise OSError("injected partial fanout")
        return real_send(self, **kwargs)

    with monkeypatch.context() as change:
        change.setattr(Store, "send", fail_second)
        assert cli.main(["--root", str(tmp_path), "broadcast", "--from", "alice", "--all", "--kind",
                         "review-request", "--meta", "request_id=resume-1349", "--meta", "owed_by=wrong",
                         "-m", "review", "--quiet"]) == 5
    assert cli.main(["--root", str(tmp_path), "broadcast", "--from", "alice", "--resume", "resume-1349",
                     "--quiet"]) == 0
    messages = store.valid_messages()
    assert len(messages) == 2 and all(m.meta.get("owed_by") == "each" for m in messages)


@pytest.mark.parametrize("kind", ["note", "question"])
def test_mark_on_other_kind_does_not_turn_it_into_a_review(tmp_path, kind):
    store = Store(tmp_path)
    store.init(["alice", "bob", "carol"])
    assert cli.main(["--root", str(tmp_path), "broadcast", "--from", "alice", "--all", "--kind", kind,
                     "--meta", "owed_by=each", "-m", "note", "--quiet"]) == 0
    assert not threads._task_copies(store.valid_messages())
