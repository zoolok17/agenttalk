"""The small points found while trying the next version (#1363)."""

from __future__ import annotations

import json
import os
import re
import shlex
import shutil
import subprocess

import pytest

from agenttalk import assurance, cli, web
from agenttalk.store import Store
from agenttalk.wrapper import recv_api
from test_1342_cards_notices import _protected_team, _run
from test_1342_first_three import failing_notice


def test_the_failing_notice_still_helps_after_the_message_was_put_aside(tmp_path, capsys):
    store, message, body = failing_notice(tmp_path, disposed=False)
    store.dead_letter("beta", recv_api.next_record(store, "beta"), reason="failed",
                      failure_class="poison_eligible", at="2026-12-26T00:00:00Z")
    capsys.readouterr()
    assert "If that file is gone" in body
    command = re.search(r"agenttalk (dead-letter list --agent beta)", body)[1].split()
    assert _run(tmp_path, *command) == 0
    assert message.id in capsys.readouterr().out


def test_a_folder_that_is_not_a_project_counts_nothing_it_cannot_list(tmp_path):
    answer = web.build_attention(web.RootDescriptor(Store(tmp_path), "not a project"))
    assert answer["count"] == 0 and answer["items"] == [] and not answer.get("active_count")
    assert "not initialized" in answer["errors"][0]


@pytest.mark.parametrize("reason", ["agent is stuck", "config repaired: run 2"])
def test_a_refused_restart_shows_the_whole_command_with_the_reason(tmp_path, capsys, reason):
    store = _protected_team(tmp_path)
    capsys.readouterr()
    assert _run(tmp_path, "request-restart", "--for", "chief", "--from", "lead", "--reason", reason) == 2
    err = capsys.readouterr().err.strip()
    argv = shlex.split(err.split("Run: agenttalk ")[1])
    assert _run(tmp_path, *argv) == 0
    assert store.read_restart_request("chief")["reason"] == reason


def test_a_reason_that_cannot_be_pasted_is_said_in_plain_words(tmp_path, capsys):
    _protected_team(tmp_path)
    capsys.readouterr()
    assert _run(tmp_path, "request-restart", "--for", "chief", "--from", "lead", "--reason", 'say "no" & go') == 2
    err = capsys.readouterr().err.strip()
    assert "Your reason is not in this command" in err and "\\u00" not in err and "<reason>" not in err
    assert err.endswith("--force-protected")


@pytest.mark.skipif(os.name != "nt" or not shutil.which("powershell"), reason="Windows PowerShell only")
@pytest.mark.parametrize("folder", ["a b", "ab"])
def test_the_run_by_hand_line_runs_in_powershell(tmp_path, folder):
    tool = tmp_path / folder / "tool.cmd"
    tool.parent.mkdir()
    tool.write_text("@echo ran %1\n", encoding="ascii")
    line = assurance._unsaved("ended", "", [str(tool), "detect"]).split("run by hand: ")[1].strip()
    done = subprocess.run(["powershell", "-NoProfile", "-Command", line], capture_output=True, text=True, timeout=120)
    assert done.stdout.strip() == "ran detect", done.stderr


@pytest.mark.parametrize("count", [3, 100])
def test_doctor_names_three_waiting_questions_and_counts_the_rest(tmp_path, capsys, monkeypatch, count):
    from agenttalk.wrapper.obligations import DetectionCommitGate

    Store(tmp_path).init(["beta"])
    waiting = [{"request_id": f"q-{n}", "requester": "alpha", "reason": "not proven"} for n in range(count)]
    real = DetectionCommitGate.status
    monkeypatch.setattr(DetectionCommitGate, "status",
                        lambda gate: {**real(gate), "status": "BLOCKED", "stuck_questions": waiting})
    capsys.readouterr()
    cli.main(["--root", str(tmp_path), "doctor", "--json"])
    (check,) = [c for c in json.loads(capsys.readouterr().out)["checks"] if c["name"] == "wrapped_commit_gate"]
    assert check["details"].count("stopped at question") == 3
    assert (f"and {count - 3} more waiting questions: agenttalk doctor --json" in check["details"]) is (count > 3)
    assert len(check["data"]["agents"][0]["stuck_questions"]) == count


def test_the_group_advice_shows_how_to_make_one(tmp_path, capsys):
    Store(tmp_path).init(["lead", "beta", "gamma"])
    capsys.readouterr()
    assert _run(tmp_path, "send", "--from", "lead", "--to", "beta", "--to", "gamma", "-m", "x") == 2
    err = capsys.readouterr().err
    command = re.search(r"Make a group first with: agenttalk (roster set-group NAME AGENT,AGENT)", err)[1]
    assert _run(tmp_path, *command.replace("NAME", "devs").replace("AGENT,AGENT", "beta,gamma").split()) == 0
