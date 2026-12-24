"""A shared request number must not let compaction archive another open job."""

import itertools
from datetime import datetime, timezone

import pytest

from agenttalk import cli
from agenttalk.store import Store

WORK = ("question", "task", "review-request", "proposal")
FINALS = {"question": ("message", {}), "task": ("task-response", {"status": "done"}),
          "review-request": ("review-result", {"status": "rejected"}),
          "proposal": ("proposal-response", {"status": "accepted"})}
RID = "shared-1305"


def _build(tmp_path, shape, kinds):
    store = Store(tmp_path)
    store.init(["alice", "bob", "carol"])
    old = store.send(sender="alice", recipient="bob", kind="note", body="unrelated old")
    pairs = {"one_to_two": [("alice", "bob"), ("alice", "carol")],
             "two_to_one": [("alice", "carol"), ("bob", "carol")],
             "same_pair": [("alice", "bob"), ("alice", "bob")]}[shape]
    work = [store.send(sender=a, recipient=b, kind=kind, body=f"work {index}", meta={"request_id": RID})
            for index, ((a, b), kind) in enumerate(zip(pairs, kinds, strict=True))]
    return store, old, work


def _answer(store, work):
    kind, extra = FINALS[work.kind]
    return store.send(sender=work.recipient, recipient=work.sender, kind=kind, body="finished",
                      meta={"request_id": RID, "in_reply_to": work.id, **extra})


def _compact(store):
    tail = store.send(sender="alice", recipient="bob", kind="note", body="new tail")
    for name in store.load_config()["agents"]:
        store.set_cursor(name, tail.id)
    result = cli._run_compaction(store, store.load_config(), keep_count=0, keep_age_days=0, dry_run=False,
                                 now=datetime(2100, 1, 1, tzinfo=timezone.utc))
    return {m["id"] for m in result["archived"]}


@pytest.mark.parametrize("kind1,kind2", list(itertools.product(WORK, repeat=2)))
@pytest.mark.parametrize("shape", ["one_to_two", "two_to_one"])
@pytest.mark.parametrize("finished", [0, 1], ids=["first_finished", "second_finished"])
def test_open_piece_remains_live_while_other_piece_finishes(tmp_path, kind1, kind2, shape, finished):
    store, old, work = _build(tmp_path, shape, (kind1, kind2))
    answer = _answer(store, work[finished])
    archived = _compact(store)
    assert old.id in archived
    assert not ({w.id for w in work} | {answer.id}) & archived
    live = {m.id for m in Store(tmp_path).valid_messages()}
    assert {w.id for w in work} | {answer.id} <= live


@pytest.mark.parametrize("shape", ["one_to_two", "two_to_one", "same_pair"])
@pytest.mark.parametrize("finished", [0, 1], ids=["first_finished", "second_finished"])
def test_same_kind_work_is_released_only_after_both_answers(tmp_path, shape, finished):
    store, old, work = _build(tmp_path, shape, ("task", "task"))
    _answer(store, work[finished])
    archived = _compact(store)
    assert old.id in archived
    if shape == "same_pair" and finished == 1:
        assert {w.id for w in work} <= archived
        return
    assert not {w.id for w in work} & archived
    _answer(store, work[1 - finished])
    archived = _compact(store)
    assert {w.id for w in work} <= archived


@pytest.mark.parametrize("kind1,kind2", list(itertools.product(WORK, repeat=2)))
@pytest.mark.parametrize("shape", ["one_to_two", "two_to_one"])
def test_fully_answered_distinct_pairs_can_be_archived(tmp_path, shape, kind1, kind2):
    store, old, work = _build(tmp_path, shape, (kind1, kind2))
    answers = [_answer(store, item) for item in work]
    archived = _compact(store)
    assert {old.id, *(item.id for item in work), *(item.id for item in answers)} <= archived


def test_unanchored_answer_closes_two_overlapping_tasks(tmp_path):
    store, old, work = _build(tmp_path, "same_pair", ("task", "task"))
    store.send(sender="bob", recipient="alice", kind="task-response", body="done",
               meta={"request_id": RID, "status": "done"})
    archived = _compact(store)
    assert {old.id, *(m.id for m in work)} <= archived


def test_sequential_unanchored_later_answer_closes_both(tmp_path):
    store = Store(tmp_path)
    store.init(["alice", "bob", "carol"])
    work = []
    for index in range(2):
        work.append(store.send(sender="alice", recipient="bob", kind="task", body=str(index), meta={"request_id": RID}))
        store.send(sender="bob", recipient="alice", kind="task-response", body="done",
                   meta={"request_id": RID, "status": "done"})
    archived = _compact(store)
    assert {m.id for m in work} <= archived


def test_open_shared_work_keeps_its_earlier_anchor_chain(tmp_path):
    store = Store(tmp_path)
    store.init(["alice", "bob", "carol"])
    unrelated = store.send(sender="alice", recipient="bob", kind="note", body="unrelated")
    origin = store.send(sender="alice", recipient="bob", kind="note", body="context")
    first = store.send(sender="alice", recipient="bob", kind="task", body="one",
                       meta={"request_id": RID, "in_reply_to": origin.id})
    second = store.send(sender="alice", recipient="carol", kind="task", body="two", meta={"request_id": RID})
    _answer(store, first)
    archived = _compact(store)
    assert unrelated.id in archived
    assert not ({origin.id, first.id, second.id} & archived)
    details = {}
    _, _, components = cli._compute_keep_floor(store, store.load_config(), keep_count=0, keep_age_days=0,
                                                now=datetime(2100, 1, 1, tzinfo=timezone.utc), details=details)
    assert any(row.get("request") == RID and row.get("kind") == "open" for row in cli._held_back(details, components))


def test_later_shared_work_reopens_after_manual_close(tmp_path):
    store = Store(tmp_path)
    store.init(["alice", "bob", "carol"])
    old = store.send(sender="alice", recipient="bob", kind="note", body="unrelated")
    first = store.send(sender="alice", recipient="bob", kind="task", body="one", meta={"request_id": RID})
    for name in store.load_config()["agents"]:
        store.close_thread(name, RID, seen_msg_id=first.id, reason="done")
    second = store.send(sender="alice", recipient="carol", kind="task", body="two", meta={"request_id": RID})
    archived = _compact(store)
    assert old.id in archived and not ({first.id, second.id} & archived)


@pytest.mark.parametrize("kind1,kind2", list(itertools.product(WORK, repeat=2)))
@pytest.mark.parametrize("shape", ["one_to_two", "two_to_one"])
def test_work_opened_after_first_answer_stays_live(tmp_path, shape, kind1, kind2):
    store = Store(tmp_path)
    store.init(["alice", "bob", "carol"])
    old = store.send(sender="alice", recipient="bob", kind="note", body="unrelated")
    pairs = {"one_to_two": [("alice", "bob"), ("alice", "carol")],
             "two_to_one": [("alice", "carol"), ("bob", "carol")]}[shape]
    first = store.send(sender=pairs[0][0], recipient=pairs[0][1], kind=kind1, body="one", meta={"request_id": RID})
    _answer(store, first)
    second = store.send(sender=pairs[1][0], recipient=pairs[1][1], kind=kind2, body="two", meta={"request_id": RID})
    archived = _compact(store)
    assert old.id in archived and not ({first.id, second.id} & archived)


@pytest.mark.parametrize("broadcast_kind", ["question", "task"])
def test_broadcast_and_other_work_share_a_number_safely(tmp_path, broadcast_kind):
    store = Store(tmp_path)
    store.init(["alice", "bob", "carol"])
    old = store.send(sender="alice", recipient="bob", kind="note", body="unrelated")
    copies = [store.send(sender="alice", recipient=recipient, kind=broadcast_kind, body="broadcast",
                         meta={"request_id": RID, "broadcast_id": "broadcast-1305", "audience": "pair"})
              for recipient in ("bob", "carol")]
    other = store.send(sender="bob", recipient="carol", kind="proposal", body="other", meta={"request_id": RID})
    _answer(store, copies[0])
    _answer(store, other)
    archived = _compact(store)
    assert old.id in archived and not ({m.id for m in [*copies, other]} & archived)
    _answer(store, copies[1])
    archived = _compact(store)
    assert {m.id for m in [*copies, other]} <= archived


@pytest.mark.parametrize("shape", ["one_to_two", "two_to_one"])
def test_retained_open_item_can_be_answered_by_its_id(tmp_path, shape, capsys):
    from agenttalk import threads

    store, _, work = _build(tmp_path, shape, ("task", "review-request"))
    _answer(store, work[0])

    def rows():
        return [(row.opener_kind, row.opener_sender, row.opener_recipient, row.state)
                for row in threads.derive_threads(store.valid_messages(), agent=work[1].recipient, cursor="\uffff")
                if row.request_id == RID]

    before = rows()
    assert not any(kind == "review-request" and state == "owed-inbound" for kind, _, _, state in before)
    _compact(store)
    assert rows() == before
    code = cli.main(["--root", str(tmp_path), "reply", "--from", work[1].recipient, "--to-id", work[1].id,
                     "--kind", "review-result", "--meta", "status=rejected", "--meta", "verdict=FIX",
                     "-m", "reviewed", "--quiet"])
    assert code == 0, capsys.readouterr().err
    assert any(m.meta.get("in_reply_to") == work[1].id and m.body == "reviewed" for m in store.valid_messages())


def test_answer_anchored_to_a_different_asker_does_not_close_open_question(tmp_path):
    store, old, work = _build(tmp_path, "two_to_one", ("question", "question"))
    _answer(store, work[1])
    store.send(sender="carol", recipient="alice", kind="message", body="misdirected",
               meta={"request_id": RID, "in_reply_to": work[1].id})
    archived = _compact(store)
    assert old.id in archived and not ({m.id for m in work} & archived)


def test_answer_to_later_different_kind_does_not_close_open_question(tmp_path):
    store, old, work = _build(tmp_path, "same_pair", ("question", "task"))
    _answer(store, work[1])
    archived = _compact(store)
    assert old.id in archived and not ({m.id for m in work} & archived)


def test_finished_review_with_anchored_followup_can_be_archived(tmp_path):
    store, old, work = _build(tmp_path, "one_to_two", ("review-request", "task"))
    question = store.send(sender="bob", recipient="alice", kind="review-result", body="details?",
                          meta={"request_id": RID, "in_reply_to": work[0].id, "status": "needs-info"})
    followup = store.send(sender="alice", recipient="bob", kind="message", body="details",
                          meta={"request_id": RID, "in_reply_to": question.id})
    store.send(sender="bob", recipient="alice", kind="review-result", body="done",
               meta={"request_id": RID, "in_reply_to": followup.id, "status": "rejected"})
    _answer(store, work[1])
    archived = _compact(store)
    assert {old.id, *(m.id for m in work)} <= archived


def test_answer_anchored_to_another_answers_chain_does_not_close_open_question(tmp_path):
    store, old, work = _build(tmp_path, "two_to_one", ("question", "question"))
    answer = _answer(store, work[1])
    store.send(sender="carol", recipient="alice", kind="message", body="misdirected",
               meta={"request_id": RID, "in_reply_to": answer.id})
    archived = _compact(store)
    assert old.id in archived and not ({m.id for m in work} & archived)


def test_unanchored_later_answer_closes_after_anchored_first_answer(tmp_path):
    store = Store(tmp_path)
    store.init(["alice", "bob", "carol"])
    first = store.send(sender="alice", recipient="bob", kind="task", body="one", meta={"request_id": RID})
    _answer(store, first)
    second = store.send(sender="alice", recipient="bob", kind="task", body="two", meta={"request_id": RID})
    store.send(sender="bob", recipient="alice", kind="task-response", body="done",
               meta={"request_id": RID, "status": "done"})
    assert {first.id, second.id} <= _compact(store)


def test_unanchored_duplicate_after_later_task_counts_as_its_answer(tmp_path):
    store = Store(tmp_path)
    store.init(["alice", "bob", "carol"])
    first = store.send(sender="alice", recipient="bob", kind="task", body="one", meta={"request_id": RID})
    _answer(store, first)
    second = store.send(sender="alice", recipient="bob", kind="task", body="two", meta={"request_id": RID})
    store.send(sender="bob", recipient="alice", kind="task-response", body="duplicate first answer",
               meta={"request_id": RID, "status": "done"})
    assert second.id in _compact(store)


def test_manual_closures_are_read_once_per_agent(tmp_path, monkeypatch):
    store, _, work = _build(tmp_path, "one_to_two", ("task", "task"))
    _answer(store, work[0])
    calls = []
    original = cli._closed_rids

    def counted(store, agent):
        calls.append(agent)
        return original(store, agent)

    monkeypatch.setattr(cli, "_closed_rids", counted)
    _compact(store)
    assert sorted(calls) == sorted(store.load_config()["agents"])


def test_sequential_tasks_can_be_archived_when_later_answer_names_its_opener(tmp_path):
    store = Store(tmp_path)
    store.init(["alice", "bob", "carol"])
    first = store.send(sender="alice", recipient="bob", kind="task", body="one", meta={"request_id": RID})
    store.send(sender="bob", recipient="alice", kind="task-response", body="done",
               meta={"request_id": RID, "status": "done"})
    second = store.send(sender="alice", recipient="bob", kind="task", body="two", meta={"request_id": RID})
    _answer(store, second)
    assert {first.id, second.id} <= _compact(store)
