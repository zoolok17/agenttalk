"""#351: a planned try after a usage limit that was never used comes back when the same limit does.

Real wrapper loop, fake model streams and a fake clock (the helpers of ``test_usage_park_loop``).
"""

from __future__ import annotations

import pytest

from agenttalk.wrapper import usage_park as park
from test_usage_park_loop import (
    CASE1_RESET, CASE1_WAKE, T0, Clock, Spawner, case1, failed_turn, go, ledger, make_store, parked_run,
)

LIMITS = {"attempts": 50}       # the ordinary errors in between never dispose of the message here


def limit_with_reset(reset):
    events = case1()
    events[1]["rate_limit_info"]["resetsAt"] = reset
    events[1]["rate_limit_info"]["unifiedWindows"]["five_hour"]["resetsAt"] = reset
    return events


def run_on(store, spawner, at, *, polls, generation):
    go(store, spawner, Clock(at), polls=polls, generation=generation, k_escalate=LIMITS["attempts"], k_poison=0)


def error_then_limit(tmp_path, *, error_at, limit_at, reset):
    """Parked on a limit; restarted, the start try meets an ordinary error; the next try meets a limit."""
    store, _ = parked_run(tmp_path)
    failing = Spawner(failed_turn())
    run_on(store, failing, error_at, polls=1, generation="g2")
    assert failing.calls == 1 and "park_state" not in ledger(store)
    limited = Spawner(limit_with_reset(reset))
    run_on(store, limited, limit_at, polls=1, generation="g2")
    assert limited.calls == 1 and ledger(store)["park_state"] == "parked"
    return store, limited


def test_the_whole_sequence_of_the_issue_ends_with_the_seat_trying_again_by_itself(tmp_path):
    store, limited = error_then_limit(tmp_path, error_at=T0 + 100, limit_at=T0 + 200, reset=CASE1_RESET)
    assert park.unused_wake(ledger(store)) == CASE1_WAKE and ledger(store)["reset_epoch"] == CASE1_RESET
    run_on(store, limited, CASE1_WAKE - 500, polls=5, generation="g2")
    assert limited.calls == 1                                                   # not before its time
    run_on(store, limited, CASE1_WAKE, polls=10, generation="g2")
    assert limited.calls == 2 and ledger(store)["probed_wake_epoch"] == CASE1_WAKE
    run_on(store, limited, CASE1_WAKE + 99999, polls=20, generation="g2")
    assert limited.calls == 2                                                   # once, never again


BEFORE, AFTER = T0 + 100, CASE1_WAKE + 100          # the restart and its error: before or after the planned try
LATER, EARLIER, PASSED = CASE1_RESET + 18000, CASE1_RESET - 600, T0 - 600


@pytest.mark.parametrize("error_at,limit_at,reset,wake", [
    # the planned try was not used
    pytest.param(BEFORE, BEFORE + 100, CASE1_RESET, CASE1_WAKE, id="unused-same-time"),
    pytest.param(BEFORE, BEFORE + 100, LATER, LATER + 30, id="unused-later-time"),
    pytest.param(BEFORE, BEFORE + 100, EARLIER, CASE1_WAKE, id="unused-earlier-time"),
    pytest.param(BEFORE, BEFORE + 100, PASSED, CASE1_WAKE, id="unused-passed-time"),
    pytest.param(BEFORE, CASE1_RESET + 5, CASE1_RESET, CASE1_WAKE, id="unused-inside-the-margin"),
    pytest.param(BEFORE, CASE1_WAKE, CASE1_RESET, None, id="unused-but-its-time-is-now-past"),
    # the planned try was used (the restart came after its time, so that start try consumed it)
    pytest.param(AFTER, AFTER + 100, CASE1_RESET, None, id="used-same-time"),
    pytest.param(AFTER, AFTER + 100, LATER, LATER + 30, id="used-later-time"),
    pytest.param(AFTER, AFTER + 100, EARLIER, None, id="used-earlier-time"),
    pytest.param(AFTER, T0 + 200, CASE1_RESET, None, id="used-and-the-clock-went-back"),
])
def test_what_is_planned_when_the_limit_comes_back(tmp_path, error_at, limit_at, reset, wake):
    store, _ = error_then_limit(tmp_path, error_at=error_at, limit_at=limit_at, reset=reset)
    assert park.unused_wake(ledger(store)) == wake
    assert "quota_wake_epoch" not in ledger(store)


def test_restarting_again_and_again_adds_no_timed_tries(tmp_path):
    store, limited = error_then_limit(tmp_path, error_at=T0 + 100, limit_at=T0 + 200, reset=CASE1_RESET)
    for number in range(3, 6):              # three more restarts, each ending the wait with an ordinary error
        run_on(store, Spawner(failed_turn()), T0 + 300 * number, polls=1, generation=f"g{number}")
        run_on(store, limited, T0 + 300 * number + 100, polls=1, generation=f"g{number}")
        assert park.unused_wake(ledger(store)) == CASE1_WAKE
    calls = limited.calls
    for at in (CASE1_WAKE, CASE1_WAKE + 3600, CASE1_WAKE + 86400):
        run_on(store, limited, at, polls=20, generation="g5")
    assert limited.calls == calls + 1


def test_the_timed_try_meeting_an_ordinary_error_is_not_planned_again(tmp_path):
    store, _ = parked_run(tmp_path)
    run_on(store, Spawner(failed_turn()), CASE1_WAKE, polls=1, generation="g1")        # the planned try itself
    limited = Spawner(case1())
    run_on(store, limited, CASE1_WAKE + 100, polls=10, generation="g1")
    assert limited.calls == 1 and park.unused_wake(ledger(store)) is None


def test_an_older_readers_file_without_the_field_behaves_as_before():
    rec = {"last_reset_epoch": CASE1_RESET}             # an ended park with nothing set aside
    park.apply_limit_result(rec, at="2026-09-09T00:00:00Z", generation="g", window="five_hour",
                            reset_epoch=CASE1_RESET, now_epoch=T0)
    assert "wake_epoch" not in rec


@pytest.mark.parametrize("damaged", ["1788948030", True, CASE1_WAKE + 1, -1])
def test_a_damaged_set_aside_time_plans_nothing(damaged):
    rec = {"last_reset_epoch": CASE1_RESET, "quota_wake_epoch": damaged}
    park.apply_limit_result(rec, at="2026-09-09T00:00:00Z", generation="g", window="five_hour",
                            reset_epoch=CASE1_RESET, now_epoch=T0)
    assert "wake_epoch" not in rec and "quota_wake_epoch" not in rec


# ------------------------------------------------------------------ switched off: nothing set aside survives


def run_switched_off(store, step, at):
    spawner = Spawner(step)
    go(store, spawner, Clock(at), polls=1, generation="off", park_on=False, k_escalate=LIMITS["attempts"], k_poison=0)
    assert spawner.calls == 1 and "quota_wake_epoch" not in ledger(store)


def limit_again(store, at):
    run_on(store, Spawner(case1()), at, polls=1, generation="g3")
    assert ledger(store)["park_state"] == "parked"
    return park.unused_wake(ledger(store))


def test_switched_off_after_an_ordinary_error_had_already_ended_the_wait(tmp_path):
    store, _ = parked_run(tmp_path)
    run_on(store, Spawner(failed_turn()), T0 + 100, polls=1, generation="g2")
    assert ledger(store)["quota_wake_epoch"] == CASE1_WAKE                    # set aside
    run_switched_off(store, failed_turn(), T0 + 200)
    assert limit_again(store, T0 + 300) is None


def test_switched_off_from_the_start_sets_nothing_aside(tmp_path):
    store = make_store(tmp_path)
    run_switched_off(store, case1(), T0)
    run_switched_off(store, failed_turn(), T0 + 100)
    assert limit_again(store, T0 + 200) == CASE1_WAKE                         # an ordinary first limit


def test_switched_off_during_an_active_wait_forgets_its_try(tmp_path):
    store, _ = parked_run(tmp_path)
    run_switched_off(store, failed_turn(), T0 + 100)
    assert "park_state" not in ledger(store)
    assert limit_again(store, T0 + 200) is None
