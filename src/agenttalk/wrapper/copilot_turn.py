"""One safe start of GitHub Copilot CLI (1.0.129) for the wrapper. Windows only: the start runs in a Windows job.

A :class:`CopilotStart` gives its start a new, empty settings folder (nothing the user once approved for Copilot
counts), an environment without the names that widen its rights, and a job that ends every program it started. The
working folder is never marked as trusted: Copilot then skips the project's own hooks and tool servers.
"""

from __future__ import annotations

import contextlib
import json
import shutil
import sys
import threading
import time
import uuid
from collections.abc import Iterator, Mapping
from pathlib import Path

from agenttalk import git_job

from . import run

MAX_TURN_SECONDS = 1800.0
TOOLS = "view,grep,glob,create,edit,apply_patch"  # no shell, no web, no agents

# The one list of what Copilot may take over from the environment. Every other name of these two groups is dropped,
# also one that a later version adds: some approve tools, run project hooks or name another settings folder.
_GROUPS = ("COPILOT_", "GITHUB_COPILOT_")
_KEPT = frozenset({
    "COPILOT_GITHUB_TOKEN", "COPILOT_GH_HOST", "COPILOT_MODEL",  # login and model
    "COPILOT_CACHE_HOME", "COPILOT_SYSTEM_PROXY", "COPILOT_PROXY_KERBEROS", "COPILOT_PAC_EVALUATION_TIMEOUT_MS",
    # These only limit Copilot, so dropping them would widen the start.
    "COPILOT_OFFLINE", "COPILOT_AUTO_UPDATE", "COPILOT_ALLOW_PROCESS_SPAWN", "COPILOT_TELEMETRY_DISABLED",
    "COPILOT_CLI_POLICY_HELPER_FAILURE_MODE",
})  # fmt: skip
_KEPT_GROUP = "COPILOT_PROVIDER_"  # the user's own model provider

_NO_LOGIN = "Error: No authentication information found."
NO_LOGIN_HELP = ("GitHub Copilot CLI found no login: run `copilot login` in a terminal, or set COPILOT_GITHUB_TOKEN if "
                 "your login is kept as plain text in your own settings folder, then start again")  # fmt: skip


def refused_environment(env: Mapping[str, str]) -> str:
    """Why this environment must not start Copilot, or ""."""
    if env.get("COPILOT_ALLOW_ALL", "").strip().lower() in ("true", "1", "yes", "on", "y"):
        return "COPILOT_ALLOW_ALL is set, which approves every tool: remove it from the environment, then start again"
    return ""


def child_env(env: Mapping[str, str], home: Path) -> dict[str, str]:
    kept = {name: value for name, value in env.items()
            if not name.upper().startswith(_GROUPS) or name.upper() in _KEPT
            or name.upper().startswith(_KEPT_GROUP)}  # fmt: skip
    return {**kept, "COPILOT_HOME": str(home)}


def refused_draft(draft: Path) -> str:
    """Why Copilot's write rule cannot name this file, or ""."""
    bad = next((char for char in str(draft) if char in "()"), None)
    if bad is None:
        return ""
    return (f"the path {draft} contains {bad!r}, and Copilot's rule for the one file it may write cannot hold "
            "that character: rename the folder, or use a project folder without it, then start again")  # fmt: skip


def launch_args(draft: Path, session_id: str) -> list[str]:
    """The options of a start that may read the project and write exactly `draft`. The prompt goes to stdin."""
    rule = draft.as_posix().replace("[", "[[]")  # the rule is a pattern, and "[" would open a group in it
    return ["--output-format", "json", "--session-id", session_id, f"--available-tools={TOOLS}", "--no-ask-user",
            f"--allow-tool=write({rule})", "--disallow-temp-dir", "--disable-builtin-mcps"]  # fmt: skip


class CopilotStart:
    """One start: call it as the drive's ``spawn``, then always call :meth:`finish`. Not to be used twice."""

    def __init__(self, store, agent: str, *, max_seconds: float = MAX_TURN_SECONDS, **stream_options) -> None:
        self._store, self._agent, self._options = store, agent, stream_options
        self._home = store.state_dir / "copilot-home" / agent / uuid.uuid4().hex
        self._timer = threading.Timer(max_seconds, self._stop)
        self._timer.daemon = True
        self._job: git_job.GitJob | None = None
        self._made_home = self._login_error = self._no_model_call = False
        self.problem = ""  # a set-up problem: the turn did not take place, and the user has to do something
        self.gone = True  # nothing of this start is alive any more; False also when that is not known

    def __call__(self, argv: list[str], stdin_text: str | None) -> run._ProcStream:
        try:
            self._home.mkdir(parents=True)
            self._made_home = True
        except OSError as exc:
            self.problem = f"could not make a settings folder for Copilot: {exc}"
            raise
        env = child_env(run._child_env(self._store.root, agent=self._agent), self._home)
        return _CopilotStream(self, argv, stdin_text, child_env=env, **self._options)

    def finish(self) -> bool:
        """End what is left of the start and remove its settings folder. False: something may still be running, so
        there must be no new try, and the folder stays."""
        self._timer.cancel()
        if self._timer.ident is not None:
            self._timer.join()  # it must not use the job once that is closed
        if self._job is not None:
            self._job.stop()
            self.gone = self._job.count_after_stop(git_job.Deadline()) == 0  # None: could not be counted
            self._job.close()
            self._job = None
        if self._login_error and self._no_model_call:
            self.problem = NO_LOGIN_HELP
        if self.gone and self._made_home:
            for _ in range(20):  # Windows may count a program as ended a moment before it lets go of its files
                shutil.rmtree(self._home, ignore_errors=True)
                if not self._home.exists():
                    break
                time.sleep(0.1)
            else:
                print(f"agenttalk wrap: could not remove Copilot's settings folder {self._home}", file=sys.stderr)
        return self.gone

    def _stop(self) -> None:
        if self._job is not None:
            self._job.stop()

    def _popen(self, argv: list[str], **kwargs):
        self.gone = False  # before the call: an interruption in it may leave a running program and no job here
        try:
            proc, self._job = git_job.start_in_job(argv, **kwargs)
        except OSError as exc:  # start_in_job promises that the program never ran, unless it was interrupted
            self.gone = not isinstance(exc, InterruptedError)
            self.problem = f"could not start GitHub Copilot CLI: {exc}"
            raise
        if self._job is None:  # it runs, but what it starts could not be ended
            with contextlib.suppress(Exception):
                proc.kill()
                proc.communicate(timeout=5)
            self.problem = "Windows refused the job that GitHub Copilot CLI has to run in, so it was stopped"
            raise OSError(self.problem)
        self._timer.start()
        return proc

    def _note(self, line: str) -> None:
        if line.strip() == _NO_LOGIN:
            self._login_error = True
        elif '"result"' in line:
            with contextlib.suppress(ValueError):
                event = json.loads(line)
                if isinstance(event, dict) and event.get("type") == "result":
                    usage = event.get("usage") if isinstance(event.get("usage"), dict) else {}
                    numbers = [event.get("exitCode"), usage.get("premiumRequests"), usage.get("totalApiDurationMs")]
                    self._no_model_call = numbers == [1, 0, 0] and not any(isinstance(n, bool) for n in numbers)


class _CopilotStream(run._ProcStream):
    def __init__(self, start: CopilotStart, *args, **kwargs) -> None:
        self._start = start
        super().__init__(*args, **kwargs)

    def _popen(self, argv: list[str], **kwargs):
        return self._start._popen(argv, **kwargs)

    def __iter__(self) -> Iterator[str]:
        with contextlib.closing(super().__iter__()) as lines:
            for line in lines:
                self._start._note(line)
                yield line
