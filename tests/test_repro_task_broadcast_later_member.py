"""A task broadcast must open an actionable thread for every recipient."""

import json

from agenttalk import cli
from agenttalk.store import Store


def run(root, *args):
    try:
        return cli.main(["--root", str(root), *args])
    except SystemExit as exc:
        return int(exc.code or 0)


def exercise(tmp_path, capsys, kind):
    store = Store(tmp_path)
    store.init(["lead", "alpha", "beta"])
    store.set_role("lead", "lead")
    for seat in ("alpha", "beta"):
        store.write_health(seat, {"state": "running", "agenttalk_version": "0.88.0"})
    rid = "broadcast-example"
    assert run(tmp_path, "broadcast", "--from", "lead", "--all", "--kind", kind,
               "--meta", f"request_id={rid}", "-m", "work") == 0
    capsys.readouterr()
    checks = {}
    threads = {}
    for seat in ("lead", "alpha", "beta"):
        checks[seat] = run(tmp_path, "check", "--for", seat, "--to-request", rid)
        capsys.readouterr()
        assert run(tmp_path, "threads", "--for", seat, "--json") == 0
        threads[seat] = json.loads(capsys.readouterr().out)["threads"]
    assert checks == {"lead": 0, "alpha": 0, "beta": 0}, f"broadcast checks: {checks}"
    for seat in ("alpha", "beta"):
        assert any(t["request_id"] == rid and t["state"] == "owed-inbound"
                   for t in threads[seat]), f"{seat} must owe the {kind} thread"


def test_task_broadcast_opens_thread_for_both_recipients(tmp_path, capsys):
    exercise(tmp_path, capsys, "task")


def test_question_broadcast_control(tmp_path, capsys):
    exercise(tmp_path, capsys, "question")
