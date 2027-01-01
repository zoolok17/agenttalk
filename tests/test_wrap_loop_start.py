"""Keep the test worker in step with the options that reach run_loop through the real command."""

import pytest

from _wrap_loop import run_wrapped_loop
from agenttalk import cli
from agenttalk.wrapper import loop, obligations, run


# Both paths share the launcher. Require a decision even when it adds an option to both.
OPTIONS = set("""
    max_turns only_request_id max_wall k_poison k_escalate k_interrupted heartbeat_interval
    interruption_redrive_seconds interruption_budget_seconds infra_exhaust_after_seconds
    infra_exhaust_min_attempts noninfra_sub_ceiling on_dead_letter on_escalate heartbeat pre_commit
    manage_waiting cadence guard_cadence on_health_idle on_proof_warning on_health_parked
    on_health_contention on_one_shot_contention on_one_shot_unsent on_contention_persisting
    on_runtime_idle on_idle_poll on_runtime_dead_letter capacity_refresh wrapper_generation
    commit_gate on_message_disposed usage_limit_park prepare_head
""".split())


@pytest.mark.parametrize("request_id", [None, "one"])
def test_helper_matches_wrap(store, monkeypatch, request_id):
    launches = []

    def drive(record):
        return True

    def capture(bus, agent, model, **options):
        assert model is drive
        launches.append(options)
        return 1

    monkeypatch.delenv(obligations.POLICY_ENV, raising=False)
    monkeypatch.setattr(run, "preflight_launch_runtime", lambda argv, *args: run.LaunchPreflightResult(argv))
    monkeypatch.setattr(run, "make_drive", lambda *args, **kwargs: drive)
    monkeypatch.setattr(loop, "run_loop", capture)
    mode = ["--one-shot", "--to-request", request_id] if request_id else []
    assert cli.main(["--root", str(store.root), "wrap", "--for", "beta", "--cli", "codex",
                     "--loop", *mode, "--", "codex"]) == 0
    monkeypatch.setattr(run, "make_drive", lambda *args, **kwargs: pytest.fail("The helper needs its own stand-in."))
    assert run_wrapped_loop(store, "beta", drive, request_id=request_id, max_polls=2) == 0

    actual, helper = launches
    assert helper.pop("max_polls") == 2
    assert callable(helper.pop("sleep"))
    for options in launches:
        assert set(options) == OPTIONS
        gate = options.pop("commit_gate")
        assert isinstance(gate, obligations.DetectionCommitGate)
        assert gate.fence and gate.fence == options.pop("wrapper_generation")
        assert gate.policy == obligations.PolicySnapshot.inactive(agent="beta")
        assert options["noninfra_sub_ceiling"] == 40
        for key, value in options.items():
            if callable(value):
                options[key] = value.__name__
    assert actual == helper


@pytest.mark.parametrize("request_id", [None, "second"])
def test_worker_drives_only_selected_messages(store, request_id):
    seen = []
    for key in ("first", "second"):
        store.send(sender="alpha", recipient="beta", body=key, meta={"request_id": key})

    def drive(record):
        seen.append(record["body"])
        return True

    assert run_wrapped_loop(store, "beta", drive, request_id=request_id, max_polls=3) == 0
    assert seen == (["second"] if request_id else ["first", "second"])
