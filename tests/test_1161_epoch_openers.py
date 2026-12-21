"""The epoch gate must consider all openers visible to the checking member."""

import json

import pytest

from agenttalk import cli
from agenttalk.store import Store


@pytest.fixture
def team(tmp_path):
    store = Store(tmp_path)
    store.init(["alice", "bob", "carol", "dave"])
    return store


def barrier(store):
    return store.send(
        sender="alice",
        recipient="alice",
        kind="message",
        body="barrier",
        meta={"barrier": {"version": 1, "scope": "global", "type": "release"}},
    ).id


def question(store, sender, recipient, epoch, rid="r-shared"):
    message = store.send(
        sender=sender,
        recipient=recipient,
        kind="question",
        body=sender,
        meta={"request_id": rid, "epoch_at_send": epoch},
    )
    if epoch == "absent":
        path = store.messages_dir / f"{message.id}.json"
        data = json.loads(path.read_text(encoding="utf-8"))
        del data["meta"]["epoch_at_send"]
        path.write_text(json.dumps(data), encoding="utf-8")
    return message


def check(store, agent, capsys, *, as_json=True):
    args = ["--root", str(store.root), "check", "--for", agent, "--to-request", "r-shared", "--epoch"]
    if as_json:
        args.append("--json")
    result = cli.main(args)
    output = capsys.readouterr().out
    return result, json.loads(output) if as_json else output


@pytest.mark.parametrize("order", [("alice", "bob"), ("bob", "alice")])
@pytest.mark.parametrize("stale", [None, "absent"])
@pytest.mark.parametrize("as_json", [False, True])
def test_any_shared_question_stale_blocks_both_delivery_orders(team, capsys, order, stale, as_json):
    current = barrier(team)
    for sender in order:
        question(team, sender, "carol", current if sender == "alice" else stale)
    code, result = check(team, "carol", capsys, as_json=as_json)
    state = "unknown-pre-epoch" if stale == "absent" else "previous-epoch"
    assert code == 3  # Even Alice's current question is blocked when Bob's shares its ID.
    if as_json:
        assert result["epoch"] == {"state": state, "current_epoch": current}
    else:
        assert ("pre-epoch" if stale == "absent" else "previous-epoch") in result


@pytest.mark.parametrize(
    "state, expected, code",
    [
        ("no-barrier", "current", 0),
        ("current", "current", 0),
        ("null", "previous-epoch", 3),
        ("older", "previous-epoch", 3),
        ("absent", "unknown-pre-epoch", 3),
    ],
)
@pytest.mark.parametrize("as_json", [False, True])
def test_single_question_keeps_epoch_contract(team, capsys, state, expected, code, as_json):
    old = barrier(team) if state == "older" else None
    current = None if state == "no-barrier" else barrier(team)
    epoch = {"no-barrier": None, "current": current, "null": None, "older": old, "absent": "absent"}[state]
    question(team, "alice", "carol", epoch)
    got, result = check(team, "carol", capsys, as_json=as_json)
    assert got == code
    if as_json:
        assert result == {
            "request_id": "r-shared",
            "state": "current",
            "rescind": None,
            "epoch": {"state": expected, "current_epoch": current},
        }
    else:
        if expected == "current":
            text = f"current     r-shared\n  epoch: current ({current or 'no barrier'})\n"
        elif expected == "previous-epoch":
            text = (
                f"previous-epoch  r-shared\n  this request predates the current global epoch ({current}) "
                "— do NOT act on it; re-ask under the current barrier for irreversible actions.\n"
            )
        else:
            text = (
                "pre-epoch   r-shared\n  this opener predates epochs (no epoch_at_send) and a "
                f"barrier exists ({current}) — do NOT act; re-ask under the current barrier "
                "for irreversible actions.\n"
            )
        assert result == text


def test_asker_can_check_their_own_question(team, capsys):
    current = barrier(team)
    question(team, "alice", "carol", current)
    assert check(team, "alice", capsys)[0] == 0
    question(team, "alice", "carol", None)
    assert check(team, "alice", capsys)[0] == 3


def test_another_askers_stale_question_does_not_block_asker(team, capsys):
    current = barrier(team)
    question(team, "alice", "carol", current)
    question(team, "bob", "carol", None)
    assert check(team, "alice", capsys)[0] == 0
    assert check(team, "carol", capsys)[0] == 3


def test_missing_stamp_takes_precedence_over_null(team, capsys):
    current = barrier(team)
    question(team, "alice", "carol", None)
    question(team, "bob", "carol", "absent")
    code, result = check(team, "carol", capsys)
    assert code == 3 and result["epoch"] == {"state": "unknown-pre-epoch", "current_epoch": current}


def test_all_current_shared_questions_pass(team, capsys):
    current = barrier(team)
    question(team, "alice", "carol", current)
    question(team, "bob", "carol", current)
    code, result = check(team, "carol", capsys)
    assert code == 0 and result["epoch"] == {"state": "current", "current_epoch": current}


def test_no_matching_participant_falls_back_to_all_openers(team):
    current = barrier(team)
    question(team, "alice", "carol", current)
    question(team, "bob", "carol", None)
    assert cli._epoch_verdict(team, "r-shared", "dave") == ("previous-epoch", current, 3)


def test_broadcast_sender_considers_each_fanout_copy(team, capsys):
    current = barrier(team)
    assert (
        cli.main(
            [
                "--root",
                str(team.root),
                "broadcast",
                "--from",
                "alice",
                "--all",
                "--kind",
                "question",
                "--meta",
                "request_id=r-shared",
                "-m",
                "question",
                "--quiet",
            ]
        )
        == 0
    )
    copies = [m for m in team.valid_messages() if (m.meta or {}).get("request_id") == "r-shared"]
    stale = next(m for m in copies if m.recipient == "carol")
    path = team.messages_dir / f"{stale.id}.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    data["meta"]["epoch_at_send"] = None
    path.write_text(json.dumps(data), encoding="utf-8")
    capsys.readouterr()
    code, result = check(team, "alice", capsys)
    assert code == 3 and result["epoch"] == {"state": "previous-epoch", "current_epoch": current}
    assert check(team, "bob", capsys)[0] == 0
