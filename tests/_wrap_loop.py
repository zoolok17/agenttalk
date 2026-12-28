"""Start an ordinary Codex worker with a test drive and a finite number of polls."""

from functools import partial

import pytest

from agenttalk import cli
from agenttalk.wrapper import loop, run, turn_watchdog


def run_wrapped_loop(store, agent, drive, *, request_id=None, max_polls=5):
    """Return wrap's exit code. Supply request_id for one request, or omit it for continuous mode."""
    if not isinstance(max_polls, int) or max_polls < 1:
        raise ValueError("Choose a positive number of polls.")
    watchdog = turn_watchdog.resolve_turn_watchdog({}, {}, default_enabled=request_id is None)
    with pytest.MonkeyPatch.context() as patch:
        patch.setenv("CODEX_HOME", str(store.root / "test-home"))
        patch.setattr(run, "make_drive", lambda *args, **kwargs: drive)
        patch.setattr(loop, "run_loop", partial(loop.run_loop, max_polls=max_polls, sleep=lambda _: None))
        return cli._wrap_loop_mode(
            store, agent, cli="codex", base_argv=["codex"], sender=agent, min_interval=0, render=False,
            one_shot_request_id=request_id, noninfra_sub_ceiling=40, turn_watchdog=watchdog,
        )
