import json

from agenttalk import cli
from agenttalk.store import Store


def test_same_request_from_two_askers_keeps_separate_attention(tmp_path, capsys):
    store = Store(tmp_path)
    store.init(["alice", "bob", "liaison"])
    store.set_role("liaison", "lead")
    store.set_operator_facing("liaison")
    root = ["--root", str(tmp_path)]
    for asker in ("alice", "bob"):
        assert (
            cli.main(
                [
                    *root,
                    "send",
                    "--from",
                    asker,
                    "--to",
                    "liaison",
                    "--kind",
                    "question",
                    "--subject",
                    "Deploy?",
                    "--meta",
                    "request_id=q-1",
                    "--meta",
                    "needs_operator=true",
                    "-m",
                    f"Question from {asker}",
                    "--quiet",
                ]
            )
            == 0
        )
    questions = store.valid_messages()
    assert len(questions) == 2

    def items():
        capsys.readouterr()
        assert cli.main([*root, "attention", "--json"]) == 0
        return [item for item in json.loads(capsys.readouterr().out)["items"] if item["source"] == "needs_operator"]

    shown = items()
    assert len(shown) == 2
    alice = next(item for item in shown if item["requester"] == "alice")
    bob = next(item for item in shown if item["requester"] == "bob")
    assert alice["item_id"] != bob["item_id"]
    assert (
        cli.main(
            [
                *root,
                "attention",
                "defer",
                "--from",
                "liaison",
                "--item",
                alice["item_id"],
                "--until",
                "2099-01-01T00:00:00Z",
                "--reason",
                "later",
            ]
        )
        == 0
    )
    assert len(store.valid_messages()) == 2
    assert [item["requester"] for item in items()] == ["bob"]
    assert (
        cli.main(
            [
                *root,
                "relay",
                "operator-answer",
                "--from",
                "liaison",
                "--to-request",
                "q-1",
                "--to-id",
                questions[1].id,
                "-m",
                "Yes",
                "--quiet",
            ]
        )
        == 0
    )
    assert len(store.valid_messages()) == 3
    assert items() == []
    capsys.readouterr()
    assert cli.main([*root, "attention", "--include-deferred", "--json"]) == 0
    remaining = [item for item in json.loads(capsys.readouterr().out)["items"] if item["source"] == "needs_operator"]
    assert [(item["requester"], item["state"]) for item in remaining] == [("alice", "deferred")]


def test_answer_first_asker_leaves_second_visible(tmp_path, capsys):
    store = Store(tmp_path)
    store.init(["alice", "bob", "liaison"])
    store.set_role("liaison", "lead")
    store.set_operator_facing("liaison")
    root = ["--root", str(tmp_path)]
    for asker in ("alice", "bob"):
        assert (
            cli.main(
                [
                    *root,
                    "send",
                    "--from",
                    asker,
                    "--to",
                    "liaison",
                    "--kind",
                    "question",
                    "--subject",
                    "Deploy?",
                    "--meta",
                    "request_id=q-1",
                    "--meta",
                    "needs_operator=true",
                    "-m",
                    f"Question from {asker}",
                    "--quiet",
                ]
            )
            == 0
        )
    questions = store.valid_messages()
    assert len(questions) == 2
    assert (
        cli.main(
            [
                *root,
                "relay",
                "operator-answer",
                "--from",
                "liaison",
                "--to-request",
                "q-1",
                "--to-id",
                questions[0].id,
                "-m",
                "Yes",
                "--quiet",
            ]
        )
        == 0
    )
    assert len(store.valid_messages()) == 3
    capsys.readouterr()
    assert cli.main([*root, "attention", "--json"]) == 0
    remaining = [item for item in json.loads(capsys.readouterr().out)["items"] if item["source"] == "needs_operator"]
    assert [item["requester"] for item in remaining] == ["bob"]
