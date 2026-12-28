"""GitHub Copilot CLI (1.0.129) for the wrapper: one safe start, and the one question it answers.

Windows only: each start runs in a Windows job.

A :class:`CopilotStart` gives its start a new, empty settings folder (nothing the user once approved for Copilot
counts), an environment without the names that widen its rights, and a job that ends every program it started. The
working folder is never marked as trusted: Copilot then skips the project's own hooks and tool servers.

:func:`answer_question` lets Copilot write its answer into one file and sends that file. Copilot itself sends nothing.
"""

from __future__ import annotations

import contextlib
import json
import os
import shutil
import threading
import time
import uuid
from collections.abc import Iterator, Mapping
from pathlib import Path

from agenttalk import git_job, lesson_context, reply_transport

from . import loop, missing_answer, recv_api, run, session
from .obligations import POLICY_ENV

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
    # The user's own model provider: every name in `copilot help environment` except _KEY_COMMAND.
    *("COPILOT_PROVIDER_" + name for name in (
        "BASE_URL", "TYPE", "API_KEY", "BEARER_TOKEN", "WIRE_API", "TRANSPORT", "AZURE_API_VERSION", "MODEL_ID",
        "WIRE_MODEL", "MAX_PROMPT_TOKENS", "MAX_OUTPUT_TOKENS", "VISION", "HEADERS")),
})  # fmt: skip
_KEY_COMMAND = "COPILOT_PROVIDER_API_KEY_COMMAND"  # Copilot runs it in a shell before each request

_NO_LOGIN = "Error: No authentication information found."
NO_LOGIN_HELP = ("GitHub Copilot CLI found no login: run `copilot login` in a terminal, or set COPILOT_GITHUB_TOKEN if "
                 "your login is kept as plain text in your own settings folder, then start again")  # fmt: skip


def refused_environment(env: Mapping[str, str]) -> str:
    """Why this environment must not start Copilot, or ""."""
    env = {name.upper(): value for name, value in env.items()}
    if env.get(_KEY_COMMAND):
        return (f"{_KEY_COMMAND} is set, which runs a shell command for each request: remove it and set "
                "COPILOT_PROVIDER_API_KEY to the key itself, then start again")  # fmt: skip
    if env.get("COPILOT_ALLOW_ALL", "").strip().lower() in ("true", "1", "yes", "on", "y"):
        return "COPILOT_ALLOW_ALL is set, which approves every tool: remove it from the environment, then start again"
    return ""


def child_env(env: Mapping[str, str], home: Path) -> dict[str, str]:
    kept = {name: value for name, value in env.items()
            if not name.upper().startswith(_GROUPS) or name.upper() in _KEPT}  # fmt: skip
    return {**kept, "COPILOT_HOME": str(home)}


def refused_draft(draft: Path) -> str:
    """Why Copilot's write rule cannot name this file, or ""."""
    if not draft.is_absolute():
        return (f"the path {draft} is not a full path, and Copilot could then also write other files whose path ends "
                "the same way")  # fmt: skip
    bad = next((char for char in str(draft) if char in "()"), None)
    if bad is None:
        return ""
    return (f"the path {draft} contains {bad!r}, and Copilot's rule for the one file it may write cannot hold "
            "that character: rename the folder, or use a project folder without it, then start again")  # fmt: skip


def launch_args(draft: Path, session_id: str) -> list[str]:
    """The options of a start that may read the project and write exactly `draft`. The prompt goes to stdin."""
    rule = draft.as_posix().replace("[", "[[]")  # the rule is a pattern, and "[" would open a group in it
    # --sync-session=off: otherwise Copilot may copy the conversation to the history of the user's GitHub account, and
    # the new settings folder hides a "remoteExport": false of the user.
    return ["--output-format", "json", "--session-id", session_id, f"--available-tools={TOOLS}", "--no-ask-user",
            f"--allow-tool=write({rule})", "--disallow-temp-dir", "--disable-builtin-mcps",
            "--sync-session=off"]  # fmt: skip


def _say(text: str) -> None:
    """For every warning: one that cannot be written must not take the place of an interruption."""
    missing_answer.log_line(f"agenttalk wrap: {text}")


class CopilotStart:
    """One start: call it as the drive's ``spawn``, then always call :meth:`finish`. Not to be used twice."""

    def __init__(self, store, agent: str, *, max_seconds: float = MAX_TURN_SECONDS, **stream_options) -> None:
        self._store, self._agent, self._options = store, agent, stream_options
        self._home = store.state_dir / "copilot-home" / agent / uuid.uuid4().hex
        self._timer = threading.Timer(max_seconds, self._time_up)
        self._timer.daemon = True
        self._proc = None
        self._job: git_job.GitJob | None = None
        self._made: os.stat_result | None = None  # which folder this start made and has not removed yet
        self._used = self._login_error = self.too_long = False
        self._no_model_call: list[bool] = []  # one for each result line
        self.problem = ""  # a set-up problem: the turn did not take place, and the user has to do something
        self.gone = True  # nothing of this start is alive any more; False also when that is not known

    def __call__(self, argv: list[str], stdin_text: str | None) -> run._ProcStream:
        if self._used:
            raise RuntimeError("a CopilotStart is for one start only")
        self._used = True
        try:
            self._home.mkdir(parents=True)
            self._made = os.lstat(self._home)
        except OSError as exc:
            self.problem = f"could not make a settings folder for Copilot: {exc}"
            raise
        env = child_env(run._child_env(self._store.root, agent=self._agent), self._home)
        return _CopilotStream(self, argv, stdin_text, child_env=env, **self._options)

    def finish(self) -> bool:
        """End what is left of the start and remove its settings folder. False: something may still be running, so
        there must be no new try, and the folder stays."""
        self._used = True
        self._stop()  # first, so that an interruption of the wait below leaves nothing running
        self._timer.cancel()
        if self._timer.ident is not None:
            self._timer.join()  # it must not use the job once that is closed
        if self._job is not None:
            self.gone = self._job.count_after_stop(git_job.Deadline()) == 0  # None: could not be counted
            job, self._job = self._job, None  # first, so that an interrupted close is not taken for a refused stop
            job.close()
        if self._login_error and self._no_model_call and all(self._no_model_call):
            self.problem = NO_LOGIN_HELP
        if self.gone and self._made:
            self._remove_home()
        elif self._made:
            _say(f"GitHub Copilot CLI may still be running, so this folder of it stays: {self._home}")
        return self.gone

    def _remove_home(self) -> None:
        for _ in range(20):  # Windows may count a program as ended a moment before it lets go of its files
            try:
                if not os.path.samestat(os.lstat(self._home), self._made):
                    break
                shutil.rmtree(self._home, ignore_errors=True)
                os.lstat(self._home)
            except FileNotFoundError:
                self._made = None
                return
            except OSError:  # it cannot be read just now, so it is not touched either
                pass
            time.sleep(0.1)
        _say(f"folder stays, not removable or not this start's own: {self._home}")

    def _time_up(self) -> None:
        self.too_long = True
        self._stop()

    def _stop(self) -> None:
        stopped = False
        try:
            for _ in range(4):
                if stopped := self._job is None or self._job.stop():
                    return
                time.sleep(0.2)
        finally:  # the last try, also when Ctrl+C ended the ones above
            if self._job is None:  # nothing was started, or an interruption came before the job was here
                self._kill()
            elif not stopped and not self._job.stop():
                self._kill()
                _say("Windows refused to stop GitHub Copilot CLI with all it started; agenttalk tried to end the "
                     "program itself, and something it started may still run")  # fmt: skip

    def _kill(self) -> None:
        if self._proc is not None:
            with contextlib.suppress(Exception):
                self._proc.kill()

    def _popen(self, argv: list[str], **kwargs):
        self.gone = False  # before the call: an interruption in it may leave a running program and no job here
        self.problem = "the start of GitHub Copilot CLI was interrupted, and it may still run"
        try:
            self._proc, self._job = git_job.start_in_job(argv, **kwargs)
        except OSError as exc:  # start_in_job promises that the program never ran, unless it was interrupted
            self.gone = not isinstance(exc, InterruptedError)
            self.problem = f"could not start GitHub Copilot CLI: {exc}"
            raise
        if self._job is None:  # it runs, but what it starts could not be ended
            with contextlib.suppress(Exception):
                self._proc.kill()
                self._proc.communicate(timeout=5)
            self.problem = ("Windows refused the job that GitHub Copilot CLI has to run in; agenttalk tried to end it, "
                            "and something it started may still run")  # fmt: skip
            raise OSError(self.problem)
        self.problem = ""
        self._timer.start()
        return self._proc

    def _note(self, line: str) -> None:
        if line.strip() == _NO_LOGIN:
            self._login_error = True
        elif '"result"' in line:
            with contextlib.suppress(ValueError):
                event = json.loads(line)
                if isinstance(event, dict) and event.get("type") == "result":
                    usage = event.get("usage") if isinstance(event.get("usage"), dict) else {}
                    numbers = [event.get("exitCode"), usage.get("premiumRequests"), usage.get("totalApiDurationMs")]
                    self._no_model_call.append(numbers == [1, 0, 0] and not any(isinstance(n, bool) for n in numbers))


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


_PROMPT = """You are {agent}. {sender} asks you the question below.

Write your whole answer into exactly this file: {draft}
The text of that file is sent as your answer when you finish; what you only say here reaches nobody. You can read this
project. You cannot run commands, write any other file, or send anything yourself.
{lessons}
Subject: {subject}

{body}
"""


def _refused_start(max_attempts: int) -> str:
    if os.name != "nt":
        return "GitHub Copilot CLI is supported on Windows only"
    if max_attempts < 1:
        return ("the limit of attempts must be 1 or more with GitHub Copilot CLI (--dead-letter-max-attempts, or "
                "dead_letter.max_attempts in supervisor.json)")
    if os.environ.get(POLICY_ENV):
        return f"{POLICY_ENV} is set, and answers checked under that policy are not supported with GitHub Copilot CLI"
    return refused_environment(os.environ)


def answer_question(store, agent: str, request_id: str, state, argv: list[str], **options) -> tuple[int, str]:
    """Answer the question on `request_id`; gives the exit code and its reason.

    The question leaves the queue only when an answer to it is stored, when its request is closed, or when the
    attempts are used up. In every other case it stays there for the next start."""
    if why := _refused_start(options["max_attempts"]):
        _say(why)
        return 2, "copilot_start_refused"
    try:
        return _answer(store, agent, request_id, state, argv, **options)
    except KeyboardInterrupt:
        _say("interrupted. If no answer was sent yet, the question stays in the queue, and a started attempt counts")
        raise
    except OSError as exc:  # nothing is started when the attempt or the ID could not be saved
        _say(f"stopped, because agenttalk's own files could not be read or written: {exc}")
        return 1, "copilot_store_error"


def _answer(store, agent, request_id, state, argv, *, max_wall: float, max_attempts: int, stream_options=None,
            sleep=time.sleep, **drive_options) -> tuple[int, str]:  # fmt: skip
    deadline = time.monotonic() + max_wall  # for the question to arrive; the turns have their own limits
    while True:
        store.write_heartbeat(agent)
        env = recv_api.poll(store, agent, scoped_request_id=request_id)
        record, scoped = env["record"], env["scoped"]
        if record and _answered(store, agent, record):
            return 0, "answered"
        if scoped["closed"] or scoped["superseded"]:
            if record:
                recv_api.commit(store, agent, record)
            _say(f"request {request_id} is closed, so nothing was started")
            return 1, "one_shot_request_not_driven"
        if record is None:
            if time.monotonic() >= deadline:
                _say(f"no question arrived on request {request_id}")
                return 1, "one_shot_request_not_driven"
            sleep(2)
            continue
        # _with_reply_draft hides a folder that cannot be made, and the question would look like no plain one.
        reply_transport.reply_draft_dir(store, agent).mkdir(parents=True, exist_ok=True)
        offered = loop._with_reply_draft(store, agent, record) if record["kind"] == "question" else record
        if "reply_draft" not in offered:
            _say(f"GitHub Copilot CLI answers plain questions only; this {record['kind']} stays in the queue")
            return 2, "copilot_message_refused"
        attempt_id = uuid.uuid4().hex[:12]
        # A new name for each attempt: a Copilot that a crashed wrapper left running cannot write into a new answer.
        draft = Path(offered["reply_draft"]["path"]).with_suffix(f".{attempt_id}.md")
        offered["reply_draft"] = {"path": str(draft)}
        if why := refused_draft(draft):
            _say(why)
            return 2, "copilot_start_refused"
        before = store.attempt_record(agent, record["id"])
        tried = (before or {}).get("attempts_started") or 0
        if tried >= max_attempts:
            _say(f"no answer after {tried} attempts, so the question is set aside")
            # The notice waits some seconds. Until it is through, the question stays, so Ctrl+C loses nothing.
            missing_answer.notify(store, agent, record, gate=None, told=None, sleep=sleep)
            # Not store.dead_letter: it moves the cursor of the whole inbox, past other unread messages.
            recv_api.commit(store, agent, record)
            store.clear_attempt(agent, record["id"])
            return 1, "copilot_attempts_used"
        session.reset_conversation(state, str(uuid.uuid4()))
        session.save_session(store, agent, state)
        store.record_attempt_start(agent, record, attempt_id=attempt_id, at=loop._iso_now())
        outcome, start = _one_turn(store, agent, record, draft, state, argv, stream_options or {}, drive_options)
        if start.problem and not outcome.ok:
            _say(f"{start.problem}. The question stays in the queue")
            store.clear_attempt(agent, record["id"])  # no turn took place, so no attempt is used
            if before:
                ledger = store.dead_letter_attempts(agent)
                ledger["messages"][record["id"]] = before
                store._write_attempts(agent, ledger)
            return 1, "copilot_set_up_problem"
        if outcome.ok and start.gone and loop._deliver_reply_draft(store, agent, offered) == "reply_unsent":
            _say("the answer could not be sent and was kept; the question stays in the queue")
            return 1, "reply_unsent"
        if _answered(store, agent, record):
            return 0, "answered"
        if not start.gone:
            _say("a program of this turn may still be running, so nothing was sent and no new attempt starts. The "
                 f"question stays in the queue. If Copilot wrote an answer, it is in {draft}")
            return 1, "copilot_still_running"
        why = "it took too long and was stopped" if start.too_long else outcome.summary or "the answer file is missing"
        _say(f"attempt {tried + 1} of {max_attempts} gave no answer: {why}")
        if tried + 1 < max_attempts:
            sleep(5 * (tried + 1))


def _answered(store, agent: str, record: dict) -> bool:
    """Whether an answer is stored, whoever sent it and however the turn ended. If so, the question is done."""
    if not reply_transport.landed_reply_exists(store, agent=agent, record=record):
        return False
    recv_api.commit(store, agent, record)
    store.clear_attempt(agent, record["id"])
    return True


def _one_turn(store, agent, record, draft, state, argv, stream_options, drive_options):
    lessons = lesson_context.render_prompt_section(lesson_context.select_for_record(store, record))
    prompt = _PROMPT.format(agent=agent, sender=record["from"], draft=draft, subject=record.get("subject") or "",
                            body=record["body"], lessons=f"\n{lessons}\n" if lessons else "")  # fmt: skip
    start = CopilotStart(store, agent, **stream_options)
    # The drive's own prompt tells an agent to run agenttalk commands, which Copilot must not do here.
    drive = run.make_drive(
        store, agent, "copilot", state, argv, **drive_options,
        spawn=lambda command, _prompt: start([*command, *launch_args(draft, state.conversation_id)], prompt),
    )  # fmt: skip
    try:
        return drive(record), start
    finally:
        start.finish()
