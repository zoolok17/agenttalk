"""Old direct loop calls may disappear. New ones need the stored-reply check or an explanation."""

import ast
import io
import tokenize
from pathlib import Path

TESTS = Path(__file__).resolve().parent
EXISTING = {
    "golden_off_scenarios.py": 1, "golden_stop_retries_scenarios.py": 1, "golden_usage_limit_run.py": 1,
    "test_1015_rescinded_reply.py": 2, "test_1019_missing_answer_notice.py": 15, "test_1019_told_once.py": 1,
    "test_1041_unsent_draft_guards.py": 1, "test_1076_maintainer_changes.py": 2, "test_1076_setaside.py": 1,
    "test_1076_warning_recovery.py": 3, "test_1104_rescinded_resend.py": 3, "test_1126_proof_health.py": 6,
    "test_1227_busy_files.py": 4, "test_1282_repeat_settles.py": 1, "test_1284_printed_reply.py": 1,
    "test_1302_kept_draft.py": 2, "test_1314_stopped_agent_visible.py": 1, "test_1316_refused_reply_behind_cd.py": 1,
    "test_1351_record_cases.py": 1, "test_1359_restart_advice.py": 1, "test_1368_withdrawn_turn.py": 6,
    "test_challenge_skill.py": 1, "test_conversation_reading.py": 4, "test_dead_letter.py": 3,
    "test_e2e_lifecycle.py": 1, "test_ephemeral_reviewers.py": 1, "test_lead_loop_wp2.py": 3,
    "test_lead_loop_wp3.py": 4, "test_lead_relay_restart.py": 1, "test_lead_routine.py": 2, "test_parked_release.py": 1,
    "test_provider_wait_compat.py": 1, "test_provider_wait_loop.py": 3, "test_reply_draft_delivery.py": 35,
    "test_session_fresh_request.py": 10, "test_stub_agent_canary.py": 2, "test_supervisor.py": 2,
    "test_task_done_draft_1015.py": 15, "test_turn_events_consume.py": 1, "test_turn_events_hooks.py": 2,
    "test_turn_watchdog.py": 1, "test_usage_park_journal.py": 1, "test_usage_park_loop.py": 4,
    "test_usage_park_supervisor.py": 1, "test_wrapper_loop.py": 60, "test_wrapper_runtime.py": 7,
}


def _unchecked(source, name):
    tree = ast.parse(source, filename=name)
    names = {n.asname or n.name for n in ast.walk(tree) if isinstance(n, ast.alias) and n.name == "run_loop"}
    if name != "test_ci_download_retries.py":  # Its local run_loop tests downloads.
        names.add("run_loop")
    comments = {t.start[0]: t.string for t in tokenize.generate_tokens(io.StringIO(source).readline)
                if t.type == tokenize.COMMENT}
    for call in ast.walk(tree):
        if not isinstance(call, ast.Call):
            continue
        if not (isinstance(call.func, ast.Name) and call.func.id in names
                or isinstance(call.func, ast.Attribute) and call.func.attr == "run_loop"):
            continue
        if any(k.arg == "commit_gate" and not (isinstance(k.value, ast.Constant) and k.value.value is None)
               for k in call.keywords):
            continue
        if not comments.get(call.lineno, "").partition("# no-gate:")[2].strip():
            yield call.lineno


def test_new_calls_use_the_wrapper_check():
    remaining = EXISTING.copy()
    for path in TESTS.rglob("*.py"):
        name = path.relative_to(TESTS).as_posix()
        source = path.read_text(encoding="utf-8")
        if "run_loop" not in source:
            continue
        lines = list(_unchecked(source, name))
        allowed = remaining.pop(name, 0)
        assert len(lines) <= allowed, (f"{name} lines {lines}: use run_wrapped_loop from _wrap_loop or explain "
                                       "why the check must be absent with '# no-gate: reason' on the call line.")
        assert len(lines) == allowed, f"Lower the count for {name} in EXISTING to {len(lines)}."
    assert not remaining, f"Remove obsolete counts from EXISTING for {sorted(remaining)}."
