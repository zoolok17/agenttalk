"""#1342, "Cards and notices for a person": the commands that a card or a notice gives work when copied."""

import re

from agenttalk import cli
from agenttalk.store import Store


def _team(tmp_path) -> Store:
    store = Store(tmp_path)
    store.init(["lead", "beta"])
    store.set_operator_facing("lead")
    return store


def _run(tmp_path, *argv: str) -> int:
    try:
        return cli.main(["--root", str(tmp_path), *argv])
    except SystemExit as refused:  # a command refused before it starts
        return refused.code


def _rec_line(tmp_path, capsys) -> str:
    """The advice printed under the hold's card, before the next card."""
    capsys.readouterr()
    assert _run(tmp_path, "attention", "--for", "lead") == 0
    lines = capsys.readouterr().out.splitlines()
    card = next(i for i, line in enumerate(lines) if "config-blocked hold: beta" in line)
    under = []
    for line in lines[card + 1 :]:
        if line.startswith("  [") or not line.startswith("     "):
            break
        under.append(line)
    return next((line for line in under if line.strip().startswith("rec:")), "")


# part 2: a hold with no question left still says what frees the agent


def test_a_compliance_breaker_hold_names_the_reset_and_following_it_clears_the_card(tmp_path, capsys):
    store = _team(tmp_path)
    store.write_config_blocked_hold("beta", summary="owed_action_compliance_breaker")

    rec = _rec_line(tmp_path, capsys)

    found = re.search(r"agenttalk (commit-gate --for beta reset --from <lead> --reason <why>)", rec)
    assert found, rec
    command = found[1]
    argv = command.replace("<lead>", "lead").replace("<why>", "repaired").split()
    assert _run(tmp_path, *argv) == 0
    capsys.readouterr()
    assert _run(tmp_path, "attention", "--for", "lead") == 0
    assert "config-blocked hold: beta" not in capsys.readouterr().out


def test_another_hold_says_to_repair_it_and_start_the_agent_again(tmp_path, capsys):
    store = _team(tmp_path)
    store.write_config_blocked_hold("beta", summary="python not found")

    rec = _rec_line(tmp_path, capsys)

    found = re.search(r"agenttalk (request-restart --for beta --from <lead>)", rec)
    assert found and "commit-gate" not in rec and "Repair what it names" in rec, rec
    command = found[1]
    assert _run(tmp_path, *command.replace("<lead>", "lead").split()) == 0
    assert store.read_config_blocked_hold("beta")  # restarting is what clears it; nothing is deleted here
