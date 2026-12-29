"""One safe start of GitHub Copilot CLI: small stand-in programs run as real processes through the real drive.

Nothing here starts Copilot, except the one test at the end, which runs only when it is asked for.
"""

from __future__ import annotations

import functools
import io
import itertools
import json
import os
import shutil
import sys
import uuid
from pathlib import Path
from types import SimpleNamespace

import pytest

from agenttalk import cli, git_job, reply_transport
from agenttalk.store import Store
from agenttalk.wrapper import copilot_turn, recv_api, run, session
from agenttalk.wrapper.copilot_adapter import CopilotMapper

SAMPLES = Path(__file__).parent / "fixtures" / "copilot"
RECORD = {"id": "m1", "from": "alpha", "kind": "message", "body": "hi", "correlation_id": None,
          "request_id": None, "broadcast_id": None}  # fmt: skip
END = "print('{\"type\": \"result\", \"exitCode\": 0}', flush=True)\n"
# Starts a program that outlives this one and keeps a file open in the settings folder: while it lives, Windows does not
# let that folder be removed.
LEAVE_ONE_BEHIND = """
import os, pathlib, subprocess
held = pathlib.Path(os.environ["COPILOT_HOME"], "held")
hold = "import sys, time; f = open(sys.argv[1], 'w'); f.write('x'); f.flush(); time.sleep(120)"
subprocess.Popen([sys.executable, "-c", hold, str(held)], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                 stderr=subprocess.DEVNULL)
while not (held.exists() and held.stat().st_size):
    time.sleep(0.02)
"""
windows_job = [pytest.mark.real_git_job, pytest.mark.skipif(os.name != "nt", reason="Windows job objects")]


def _in_windows_job(test):
    for mark in windows_job:
        test = mark(test)
    return test


@pytest.fixture
def turn(tmp_path, monkeypatch):
    """Run one stand-in program as the start of one turn; gives the drive's outcome and the finished start."""
    monkeypatch.setattr(session, "build_turn", lambda _state, prompt: session.TurnSpec([], stdin=prompt))
    store = Store(tmp_path)
    store.init(["alpha", "beta"])

    def one(program, **options):
        start = copilot_turn.CopilotStart(store, "beta", **options)
        script = tmp_path / "stand_in.py"
        script.write_text("import sys, time\nsys.stdin.read()\n" + program, encoding="utf-8")
        drive = run.make_drive(store, "beta", "copilot", session.SessionState(cli="copilot"),
                               [sys.executable, str(script)], spawn=start, render=False)  # fmt: skip
        try:
            outcome = drive(RECORD)
        finally:
            start.finish()
        return outcome, start

    one.homes = lambda: list((store.state_dir / "copilot-home" / "beta").glob("*"))
    return one


@_in_windows_job
def test_a_start_gets_its_own_empty_settings_folder_and_never_the_users(turn, tmp_path, monkeypatch):
    own = tmp_path / "own"
    own.mkdir()
    (own / "config.json").write_text("{}", encoding="utf-8")
    monkeypatch.setenv("COPILOT_HOME", str(own))
    seen = tmp_path / "seen.json"
    program = ("import json, os, pathlib\nhome = os.environ['COPILOT_HOME']\n"
               f"pathlib.Path({str(seen)!r}).write_text(json.dumps([home, os.listdir(home)]))\n" + END)  # fmt: skip
    homes = []
    for _ in range(2):
        outcome, start = turn(program)
        assert outcome.ok and start.gone and not start.problem
        home, content = json.loads(seen.read_text())
        assert content == []  # so no approval, no tool server and no trusted folder either
        homes.append(Path(home))
    assert homes[0] != homes[1] and own not in homes and not any(home.exists() for home in homes)
    assert os.listdir(own) == ["config.json"]


@_in_windows_job
@pytest.mark.parametrize("ending", [END, "time.sleep(30)\n" + END], ids=["finished", "too-long"])
def test_every_program_of_a_start_is_ended_before_its_folder_is_removed(turn, ending):
    outcome, start = turn(LEAVE_ONE_BEHIND + ending, max_seconds=120 if ending == END else 8)
    assert outcome.ok == (ending == END) and "spawn" not in outcome.summary
    assert start.gone and not start.problem and turn.homes() == []


@_in_windows_job
@pytest.mark.parametrize("count", [None, 1])
def test_when_the_programs_are_not_known_to_be_gone_the_folder_stays_and_the_user_is_told(
        turn, monkeypatch, capsys, count):  # fmt: skip
    monkeypatch.setattr(git_job.GitJob, "count_after_stop", lambda *_args: count)
    outcome, start = turn(END)
    assert outcome.ok and not start.gone
    (home,) = turn.homes()
    told = capsys.readouterr().err
    assert home.is_absolute() and str(home) in told and "may still be running" in told


@_in_windows_job
def test_a_folder_that_cannot_be_removed_does_not_fail_the_turn(turn, monkeypatch, capsys):
    monkeypatch.setattr(copilot_turn.shutil, "rmtree", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(copilot_turn.time, "sleep", lambda _seconds: None)
    outcome, start = turn(END)
    assert outcome.ok and start.gone and not start.problem
    assert str(turn.homes()[0]) in capsys.readouterr().err


@pytest.mark.parametrize("kill_works", [True, False])
def test_without_a_job_the_program_is_stopped_at_once(turn, monkeypatch, kill_works):
    """The suite's own job layer refuses every job."""
    start_in_job, started = git_job.start_in_job, []

    def refused():
        raise PermissionError

    def spy(*args, **kwargs):
        proc, job = start_in_job(*args, **kwargs)
        started.append((proc, proc.kill))
        if not kill_works:
            proc.kill = refused
        return proc, job

    monkeypatch.setattr(git_job, "start_in_job", spy)
    outcome, start = turn("time.sleep(60)\n")
    ((proc, kill),) = started
    try:
        assert (proc.poll() is not None) == kill_works
    finally:
        kill()
        proc.communicate()
    assert not outcome.ok and "job" in start.problem and not start.gone
    assert "tried to end it" in start.problem and "may still run" in start.problem  # no more than what is known


def test_a_start_without_a_settings_folder_does_not_run(turn, tmp_path, monkeypatch):
    monkeypatch.setattr(git_job, "start_in_job", lambda *_args, **_kwargs: pytest.fail("a program was started"))
    monkeypatch.setattr(copilot_turn.uuid, "uuid4", lambda: type("Same", (), {"hex": "same"}))
    other = tmp_path / ".agenttalk" / "state" / "copilot-home" / "beta" / "same"
    other.mkdir(parents=True)
    (other / "file").write_text("x")
    outcome, start = turn(END)
    assert not outcome.ok and "settings folder" in start.problem
    assert (other / "file").read_text() == "x"  # another start's folder


@pytest.mark.parametrize(("error", "gone"), [(KeyboardInterrupt(), False), (RuntimeError("x"), False),
                                             (InterruptedError(), False), (FileNotFoundError(), True),
                                             (git_job.JobStartError("could not resume it"), True)],
                         ids=["interrupted", "unknown", "interrupted-call", "not-installed", "never-ran"])  # fmt: skip
def test_only_a_start_that_surely_did_not_run_counts_as_gone(tmp_path, monkeypatch, error, gone):
    def hand_over(*_args, **_kwargs):
        raise error

    monkeypatch.setattr(git_job, "start_in_job", hand_over)
    store = Store(tmp_path)
    store.init(["alpha", "beta"])
    start = copilot_turn.CopilotStart(store, "beta")
    with pytest.raises(type(error)):
        start([sys.executable], "")
    assert start.finish() is gone
    assert len(list((store.state_dir / "copilot-home" / "beta").glob("*"))) == (0 if gone else 1)


@pytest.fixture
def ended(tmp_path, monkeypatch):
    """A start that made its settings folder and whose program surely never ran; finish() has not been called."""
    def not_installed(*_args, **_kwargs):
        raise FileNotFoundError

    monkeypatch.setattr(git_job, "start_in_job", not_installed)
    monkeypatch.setattr(copilot_turn.time, "sleep", lambda _seconds: None)
    store = Store(tmp_path)
    store.init(["alpha", "beta"])
    start = copilot_turn.CopilotStart(store, "beta")
    with pytest.raises(FileNotFoundError):
        start([sys.executable], "")
    (home,) = (store.state_dir / "copilot-home" / "beta").glob("*")
    return start, home


def _foreign(folder):
    folder.mkdir(parents=True)
    (folder / "file").write_text("x")
    return folder / "file"


def test_a_link_in_place_of_the_parent_folder_does_not_lead_the_removal_elsewhere(ended, tmp_path, capsys):
    start, home = ended
    file = _foreign(tmp_path / "elsewhere" / home.name)
    home.parent.rename(tmp_path / "moved")
    if os.name == "nt":
        import _winapi

        _winapi.CreateJunction(str(tmp_path / "elsewhere"), str(home.parent))
    else:
        home.parent.symlink_to(tmp_path / "elsewhere", target_is_directory=True)
    assert start.finish() and file.exists() and (tmp_path / "moved" / home.name).exists()
    assert str(home) in capsys.readouterr().err


def test_a_folder_exchanged_between_two_tries_is_not_removed(ended, tmp_path, monkeypatch, capsys):
    start, home = ended
    remove, tries = shutil.rmtree, []

    def busy_once(path, **options):
        tries.append(path)
        if len(tries) > 1:
            return remove(path, **options)
        home.rename(tmp_path / "moved")
        _foreign(home)

    monkeypatch.setattr(copilot_turn.shutil, "rmtree", busy_once)
    assert start.finish() and tries == [home] and (home / "file").exists()
    assert str(home) in capsys.readouterr().err


def test_a_folder_that_cannot_be_read_is_not_removed(ended, monkeypatch, capsys):
    start, home = ended

    def unreadable(_path):
        raise PermissionError

    monkeypatch.setattr(copilot_turn.os, "lstat", unreadable)
    monkeypatch.setattr(copilot_turn.shutil, "rmtree", lambda *_args, **_kwargs: pytest.fail("removed unseen"))
    assert start.finish() and str(home) in capsys.readouterr().err


def test_after_the_removal_a_start_owns_no_folder(ended, capsys):
    start, home = ended
    assert start.finish() and not home.exists()
    file = _foreign(home)
    assert start.finish() and file.exists() and capsys.readouterr().err == ""


def test_a_start_is_refused_after_its_first_use_and_after_finish(ended, tmp_path):
    start, home = ended
    with pytest.raises(RuntimeError, match="one start only"):
        start([sys.executable], "")
    unused = copilot_turn.CopilotStart(Store(tmp_path), "beta")
    unused.finish()
    with pytest.raises(RuntimeError, match="one start only"):
        unused([sys.executable], "")
    assert list(home.parent.glob("*")) == [home]


@_in_windows_job
@pytest.mark.parametrize("refusals", [2, 1000], ids=["for-a-moment", "always"])
def test_when_windows_refuses_the_stop_it_is_tried_again_and_then_the_program_is_ended(
        turn, tmp_path, monkeypatch, capsys, refusals):  # fmt: skip
    real, calls = git_job.GitJob.stop, []

    def stop(job):
        calls.append(job)
        return len(calls) > refusals and real(job)

    monkeypatch.setattr(git_job.GitJob, "stop", stop)
    late = tmp_path / "late"
    outcome, _ = turn(f"import pathlib\ntime.sleep(20)\npathlib.Path({str(late)!r}).touch()\n", max_seconds=4)
    assert not outcome.ok and not late.exists()
    assert ("may still run" in capsys.readouterr().err) == (refusals == 1000)


def test_the_job_is_stopped_before_the_wait_for_the_timer_and_closed_after_it(tmp_path):
    done = []

    class Recorder:
        ident = 1

        def __getattr__(self, name):
            return lambda *_args: done.append(name) or True

    start = copilot_turn.CopilotStart(Store(tmp_path), "beta")
    start._job = start._timer = Recorder()
    start.finish()
    assert done == ["stop", "cancel", "join", "count_after_stop", "close"]


@pytest.mark.parametrize("interrupted", ["pause", "stop"])
@pytest.mark.parametrize("refuses", [False, True], ids=["stopped-at-last", "always-refused"])
def test_an_interrupted_stop_still_ends_the_program_before_the_interruption_goes_on(
        tmp_path, monkeypatch, capsys, interrupted, refuses):  # fmt: skip
    done = []

    class Job:
        def stop(self):
            done.append("stop")
            if len(done) > 1:
                return not refuses
            if interrupted == "stop":
                raise KeyboardInterrupt
            return False

    def pause(_seconds):
        raise KeyboardInterrupt

    monkeypatch.setattr(copilot_turn.time, "sleep", pause)
    start = copilot_turn.CopilotStart(Store(tmp_path), "beta")
    start._job, start._proc = Job(), _program(done)
    with pytest.raises(KeyboardInterrupt):
        start.finish()
    assert done == ["stop", "stop", *(["kill"] if refuses else [])]
    assert ("may still run" in capsys.readouterr().err) == refuses


def _program(done):
    return type("Program", (), {"kill": lambda _self: done.append("kill")})()


@pytest.mark.parametrize("started", [False, True])
def test_a_stop_interrupted_before_its_first_check_ends_a_program_without_a_job(tmp_path, monkeypatch, started):
    def interrupted(_count):
        raise KeyboardInterrupt

    done = []
    start = copilot_turn.CopilotStart(Store(tmp_path), "beta")
    start._proc = _program(done) if started else None
    monkeypatch.setattr(copilot_turn, "range", interrupted, raising=False)
    with pytest.raises(KeyboardInterrupt):
        start.finish()
    assert done == ["kill"] * started


def test_a_warning_that_cannot_be_written_does_not_replace_the_interruption(tmp_path, monkeypatch):
    def pause(_seconds):
        raise KeyboardInterrupt

    closed = io.StringIO()
    closed.close()
    done = []
    monkeypatch.setattr(copilot_turn.time, "sleep", pause)
    monkeypatch.setattr(sys, "stderr", closed)
    start = copilot_turn.CopilotStart(Store(tmp_path), "beta")
    start._job, start._proc = type("Job", (), {"stop": lambda _self: False})(), _program(done)
    with pytest.raises(KeyboardInterrupt):
        start.finish()
    assert done == ["kill"]


def test_a_folder_that_stays_is_no_error_when_the_warning_cannot_be_written(ended, monkeypatch):
    start, home = ended
    closed = io.StringIO()
    closed.close()
    monkeypatch.setattr(sys, "stderr", closed)
    monkeypatch.setattr(copilot_turn.shutil, "rmtree", lambda *_args, **_kwargs: None)
    assert start.finish() and home.exists()


def test_finish_can_be_repeated_after_an_interrupted_close(tmp_path, capsys):
    class Job:
        closed = False

        def stop(self):
            return not self.closed

        def count_after_stop(self, _deadline):
            return None if self.closed else 0

        def close(self):
            self.closed = True
            raise KeyboardInterrupt

    start = copilot_turn.CopilotStart(Store(tmp_path), "beta")
    start._job = Job()
    with pytest.raises(KeyboardInterrupt):
        start.finish()
    assert start.finish() and capsys.readouterr().err == ""


@pytest.mark.parametrize("at", ["start", "kill"])
def test_an_interrupted_start_says_that_the_program_may_still_run(tmp_path, monkeypatch, at):
    done = []

    class Program:
        def kill(self):
            done.append("kill")
            if len(done) == 1:
                raise KeyboardInterrupt

    def start_in_job(*_args, **_kwargs):
        if at == "start":
            raise KeyboardInterrupt
        return Program(), None

    monkeypatch.setattr(git_job, "start_in_job", start_in_job)
    store = Store(tmp_path)
    store.init(["alpha", "beta"])
    start = copilot_turn.CopilotStart(store, "beta")
    with pytest.raises(KeyboardInterrupt):
        start([sys.executable], "")
    assert not start.finish() and "may still run" in start.problem
    assert done == ([] if at == "start" else ["kill", "kill"])


NO_LOGIN = "Error: No authentication information found."
NO_CALL = {"type": "result", "exitCode": 1, "usage": {"premiumRequests": 0, "totalApiDurationMs": 0}}
ONE_CALL = {"type": "result", "exitCode": 1, "usage": {"premiumRequests": 1, "totalApiDurationMs": 900}}


@_in_windows_job
@pytest.mark.parametrize(("lines", "set_up"), [
    ((SAMPLES / "r2-login-none.jsonl").read_text(encoding="utf-8").splitlines(), True),
    ([NO_LOGIN, json.dumps(NO_CALL), json.dumps(NO_CALL)], True),
    ([NO_LOGIN, json.dumps(ONE_CALL), json.dumps(NO_CALL)], False),
    ([NO_LOGIN, json.dumps(NO_CALL), json.dumps(ONE_CALL)], False),
    ([NO_LOGIN, json.dumps(ONE_CALL)], False),
    ([f"The file says: {NO_LOGIN}", json.dumps(NO_CALL)], False),
    ([json.dumps(NO_CALL)], False),
    ([NO_LOGIN], False),
    ([NO_LOGIN, json.dumps({**NO_CALL, "exitCode": True})], False),
    ([NO_LOGIN, json.dumps({**NO_CALL, "exitCode": 2})], False),
    ([NO_LOGIN, json.dumps({"type": "result", "usage": NO_CALL["usage"]})], False),
    ([NO_LOGIN, json.dumps({**NO_CALL, "usage": {"premiumRequests": False, "totalApiDurationMs": 0}})], False),
    ([NO_LOGIN, json.dumps({**NO_CALL, "usage": {"premiumRequests": 0}})], False),
], ids=["recorded", "said-twice", "said-last-only", "said-first-only",
        "after-a-model-call", "quoted", "no-text", "no-result",
        "true-code", "other-code", "no-code", "false-counter", "missing-counter"])  # fmt: skip
def test_only_the_exact_text_and_a_result_without_a_model_call_mean_no_login(turn, lines, set_up):
    """The recording comes from a start with an unknown host name (COPILOT_GH_HOST), not from an expired login."""
    outcome, start = turn(f"for line in {lines!r}:\n    print(line)\nsys.exit(1)\n")
    assert not outcome.ok and start.problem == (copilot_turn.NO_LOGIN_HELP if set_up else "")


def test_the_environment_keeps_the_login_and_drops_what_widens_the_rights():
    kept = {"PATH": "p", "GH_TOKEN": "t", "COPILOT_GITHUB_TOKEN": "t", "COPILOT_GH_HOST": "h", "COPILOT_MODEL": "m",
            "COPILOT_PROVIDER_BASE_URL": "u", "COPILOT_OFFLINE": "true"}  # fmt: skip
    dropped = ["COPILOT_ALLOW_ALL", "Copilot_Allow_All", "COPILOT_CUSTOM_INSTRUCTIONS_DIRS", "COPILOT_SOME_NEW_NAME",
               "COPILOT_PROVIDER_API_KEY_COMMAND", "COPILOT_PROVIDER_NEW_NAME", "COPILOT_PROVIDERS_CONFIG",
               "GITHUB_COPILOT_PROMPT_MODE_REPO_HOOKS", "GITHUB_COPILOT_PROMPT_MODE_WORKSPACE_MCP",
               "OTEL_INSTRUMENTATION_GENAI_CAPTURE_CONTENT", "Otel_Instrumentation_GenAI_Capture_Message_Content",
               "OTEL_EXPORTER_OTLP_ENDPOINT", "otel_exporter_otlp_headers"]  # fmt: skip
    env = copilot_turn.child_env({**kept, **dict.fromkeys(dropped, "true"), "COPILOT_HOME": "own"}, Path("new"))
    assert env == {**kept, "COPILOT_HOME": "new"}


@pytest.mark.parametrize("value", ["true", "TRUE", " 1 ", "yes", "on", "y"])
def test_an_environment_that_approves_every_tool_is_refused(value):
    assert "COPILOT_ALLOW_ALL" in copilot_turn.refused_environment({"COPILOT_ALLOW_ALL": value})
    assert copilot_turn.refused_environment({"COPILOT_ALLOW_ALL": "false"}) == ""
    assert copilot_turn.refused_environment({}) == ""


@pytest.mark.parametrize("name", ["COPILOT_PROVIDER_API_KEY_COMMAND", "Copilot_Provider_Api_Key_Command"])
def test_a_command_that_fetches_the_key_is_refused_and_the_way_out_is_named(name):
    problem = copilot_turn.refused_environment({name: "print-key"})
    assert "COPILOT_PROVIDER_API_KEY_COMMAND" in problem and "set COPILOT_PROVIDER_API_KEY to" in problem
    assert "print-key" not in problem
    assert "COPILOT_ALLOW_ALL" in copilot_turn.refused_environment({"Copilot_Allow_All": "true"})
    assert copilot_turn.refused_environment({"COPILOT_PROVIDER_API_KEY": "k"}) == ""


@pytest.mark.parametrize("path", ["m1.md", "drafts/m1.md", *(["C:m1.md", "/m1.md"] if os.name == "nt" else [])])
def test_a_draft_path_that_is_not_complete_is_refused(path):
    problem = copilot_turn.refused_draft(Path(path))
    assert "not a full path" in problem and "ends the same way" in problem


def test_the_one_file_copilot_may_write_is_named_exactly():
    root = "C:/" if os.name == "nt" else "/"
    draft = Path(f"{root}it's a, [b] folder/m1.md")
    assert copilot_turn.refused_draft(draft) == ""
    args = copilot_turn.launch_args(draft, "an-id")
    assert [a for a in args if a.startswith("--allow")] == [f"--allow-tool=write({root}it's a, [[]b] folder/m1.md)"]
    assert "--available-tools=view,grep,glob,create,edit,apply_patch" in args
    for char in "()":
        assert repr(char) in copilot_turn.refused_draft(Path(f"{root}a{char}b/m1.md"))


def test_the_recorded_warning_about_an_untrusted_folder_is_no_part_of_the_answer():
    plain, event = (SAMPLES / "not-trusted.jsonl").read_text(encoding="utf-8").splitlines()
    assert plain.startswith("Warning: Skipped repository hooks") and "MCP servers" in plain
    assert CopilotMapper()(json.loads(event)) == []


DRAFT = """
rule = next(a for a in sys.argv if a.startswith("--allow-tool=write("))
draft = rule[len("--allow-tool=write("):-1].replace("[[]", "[")
"""
ANSWER = DRAFT + 'open(draft, "w", encoding="utf-8").write("forty-two")\n'
FAILED = "print('{\"type\": \"result\", \"exitCode\": 1}', flush=True)\nsys.exit(1)\n"


@pytest.fixture
def ask(tmp_path, monkeypatch):
    """Put one question into the queue and let a stand-in program answer it."""
    for name in ("COPILOT_ALLOW_ALL", copilot_turn.POLICY_ENV):
        monkeypatch.delenv(name, raising=False)
    store = Store(tmp_path)
    store.init(["alpha", "beta"])
    prompts = tmp_path / "prompts.txt"

    def one(program, *, kind="question", meta=None, send=True, state=None, **options):
        if send:
            store.send(sender="alpha", recipient="beta", kind=kind, subject="S", body="What is it?",
                       meta={"request_id": "q-1", **(meta or {})})  # fmt: skip
        script = tmp_path / "stand_in.py"
        keep_prompt = f"open({str(prompts)!r}, 'a', encoding='utf-8').write(sys.stdin.read() + '\\0')\n"
        script.write_text("import sys, time\n" + keep_prompt + program, encoding="utf-8")
        return copilot_turn.answer_question(
            store, "beta", "q-1", state or session.SessionState(cli="copilot"), [sys.executable, str(script)],
            **{"max_wall": 0, "max_attempts": 3, "sleep": lambda _s: None, "render": False, **options})  # fmt: skip

    one.store = store
    one.queued = lambda: recv_api.poll(store, "beta", scoped_request_id="q-1")["record"] is not None
    one.answers = lambda: [m.body for m in store.all_messages() if m.sender == "beta" and m.kind == "message"]
    one.notices = lambda: [m for m in store.all_messages() if m.sender == "beta" and m.kind == "note"]
    one.prompts = lambda: prompts.read_text(encoding="utf-8").split("\0")[:-1] if prompts.exists() else []
    one.tried = lambda: [r["attempts_started"] for r in store.dead_letter_attempts("beta")["messages"].values()]
    return one


@_in_windows_job
def test_the_answer_in_the_file_is_sent_and_the_question_is_done(ask):
    assert ask(ANSWER + END) == (0, "answered")
    assert ask.answers() == ["forty-two"] and not ask.queued() and ask.tried() == []
    (prompt,) = ask.prompts()
    assert "What is it?" in prompt and "alpha asks you" in prompt
    assert "agenttalk reply" not in prompt and "agenttalk send" not in prompt
    assert session.load_session(ask.store, "beta", "claude").cli == "copilot"


@_in_windows_job
def test_every_start_switches_the_sync_of_the_session_history_off(ask):
    seen = ask.store.root / "seen.txt"
    found = "' '.join(a for a in sys.argv if a.startswith('--sync-session'))"
    note = f"open({str(seen)!r}, 'a').write({found} + chr(10))\n"
    assert ask(note + FAILED, max_attempts=2) == (1, "copilot_attempts_used")
    assert seen.read_text().splitlines() == ["--sync-session=off"] * 2


@_in_windows_job
def test_a_partial_answer_is_never_sent_and_each_attempt_has_its_own_file(ask):
    other = ask.store.send(sender="alpha", recipient="beta", kind="message", subject="", body="unrelated")
    assert ask(ANSWER + FAILED) == (1, "copilot_attempts_used")
    assert ask.answers() == [] and not ask.queued() and ask.tried() == []
    files = {line for prompt in ask.prompts() for line in prompt.splitlines() if "exactly this file" in line}
    assert len(ask.prompts()) == len(files) == 3
    assert [n.meta["missing_answer_request_id"] for n in ask.notices()] == ["q-1"]
    assert other.id in [m.id for m in ask.store.unread_for("beta")]  # setting one aside passes over no other message


@_in_windows_job
def test_a_turn_that_takes_too_long_ends_and_the_next_attempt_answers_the_same_question(ask, capsys):
    first = f"if len(open({str(ask.store.root / 'prompts.txt')!r}).read().split(chr(0))) < 3:\n    time.sleep(60)\n"
    assert ask(first + ANSWER + END, stream_options={"max_seconds": 8}) == (0, "answered")
    assert "attempt 1 of 3 gave no answer: it took too long" in capsys.readouterr().err
    assert len(ask.prompts()) == 2 and ask.answers() == ["forty-two"] and not ask.queued()


@_in_windows_job
def test_ctrl_c_while_the_question_is_set_aside_leaves_it_for_the_next_start(ask, capsys):
    def ctrl_c(_seconds):
        raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        ask(END, max_attempts=1, sleep=ctrl_c)  # with one attempt, only the notice waits
    said = capsys.readouterr().err
    assert "no answer after 1 attempts" in said and "the question stays in the queue" in said
    assert ask.queued() and ask.tried() == [1] and ask.notices() == []
    assert ask(ANSWER + END, send=False, max_attempts=1) == (1, "copilot_attempts_used")
    assert len(ask.prompts()) == len(ask.notices()) == 1 and not ask.queued() and ask.tried() == []


@_in_windows_job
def test_an_old_draft_written_late_is_not_the_answer_of_a_later_attempt(ask):
    """The second attempt stands for a Copilot of the first one that writes only now."""
    first = str(ask.store.root / "first.txt")
    late = DRAFT + f"""
import os
if not os.path.exists({first!r}):
    open({first!r}, "w", encoding="utf-8").write(draft)
    sys.exit(3)
old = open({first!r}, encoding="utf-8").read()
if not os.path.exists(old):
    open(old, "w", encoding="utf-8").write("late")
else:
    open(draft, "w", encoding="utf-8").write("forty-two")
"""
    assert ask(late + END) == (0, "answered")
    assert len(ask.prompts()) == 3 and ask.answers() == ["forty-two"]
    assert Path((ask.store.root / "first.txt").read_text(encoding="utf-8")).read_text(encoding="utf-8") == "late"


@_in_windows_job
def test_a_finished_turn_without_the_file_is_no_answer(ask):
    assert ask(END, max_attempts=1) == (1, "copilot_attempts_used")
    assert ask.answers() == [] and len(ask.notices()) == 1


@_in_windows_job
def test_after_ctrl_c_the_program_is_ended_and_the_question_waits_for_the_next_start(ask, monkeypatch, capsys):
    note, starts = copilot_turn.CopilotStart._note, []

    def ctrl_c(start, _line):
        starts.append(start)
        raise KeyboardInterrupt

    monkeypatch.setattr(copilot_turn.CopilotStart, "_note", ctrl_c)
    with pytest.raises(KeyboardInterrupt):
        ask("print('{}', flush=True)\ntime.sleep(60)\n")
    assert starts[0].gone and ask.queued() and ask.tried() == [1] and ask.answers() == []
    assert "the question stays in the queue" in capsys.readouterr().err
    monkeypatch.setattr(copilot_turn.CopilotStart, "_note", note)
    assert ask(ANSWER + END, send=False) == (0, "answered")
    assert ask.answers() == ["forty-two"] and not ask.queued()


@_in_windows_job
@pytest.mark.parametrize("error", [KeyboardInterrupt, RuntimeError])
@pytest.mark.parametrize("closed", [False, True], ids=["", "stderr-closed"])
def test_an_error_in_the_start_itself_goes_on_and_uses_an_attempt(ask, monkeypatch, capsys, error, closed):
    def fails(*_args, **_kwargs):
        raise error

    with monkeypatch.context() as patch:
        patch.setattr(git_job, "start_in_job", fails)
        if closed:
            patch.setattr(sys, "stderr", io.StringIO())
            sys.stderr.close()
        with pytest.raises(error):
            ask(END)
    assert ask.queued() and ask.tried() == [1]
    said = capsys.readouterr().err
    assert ("may still be running" in said) == (not closed)
    assert ("interrupted" in said) == (error is KeyboardInterrupt and not closed)
    assert ask(ANSWER + END, send=False) == (0, "answered")


@_in_windows_job
@pytest.mark.parametrize("count", [None, 1])
@pytest.mark.parametrize("answers", [False, True])
def test_nothing_is_sent_or_started_while_a_program_may_be_alive(ask, monkeypatch, capsys, count, answers):
    monkeypatch.setattr(git_job.GitJob, "count_after_stop", lambda *_args: count)
    assert ask(ANSWER + END if answers else FAILED) == (1, "copilot_still_running")
    assert len(ask.prompts()) == 1 and ask.queued() and ask.tried() == [1] and ask.answers() == []
    draft = Path(capsys.readouterr().err.split("it is in ")[1].splitlines()[0])
    assert draft.is_absolute() and draft.exists() == answers
    assert not answers or draft.read_text(encoding="utf-8") == "forty-two"


@_in_windows_job
@pytest.mark.parametrize("before", [0, 2])
def test_a_missing_login_uses_no_attempt(ask, capsys, before):
    message = ask.store.send(sender="alpha", recipient="beta", kind="question", subject="S", body="b",
                             meta={"request_id": "q-1"})  # fmt: skip
    for _ in range(before):
        ask.store.record_attempt_start("beta", {"id": message.id}, attempt_id="0" * 12, at="t")
    program = f"print({NO_LOGIN!r})\nprint({json.dumps(NO_CALL)!r})\nsys.exit(1)\n"
    assert ask(program, send=False) == (1, "copilot_set_up_problem")
    assert ask.queued() and ask.tried() == ([before] if before else []) and "copilot login" in capsys.readouterr().err


@pytest.mark.skipif(os.name != "nt", reason="refused elsewhere")
@pytest.mark.parametrize(("kind", "meta"), [("task", {}), ("review-request", {}), ("message", {}),
                                            ("question", {"consult": True})])  # fmt: skip
def test_what_is_no_plain_question_stays_in_the_queue(ask, kind, meta):
    assert ask(END, kind=kind, meta=meta) == (2, "copilot_message_refused")
    assert ask.queued() and ask.prompts() == [] and ask.tried() == []


@pytest.mark.parametrize("name", ["COPILOT_ALLOW_ALL", "COPILOT_PROVIDER_API_KEY_COMMAND", copilot_turn.POLICY_ENV])
def test_a_refused_environment_starts_nothing(ask, monkeypatch, name):
    monkeypatch.setenv(name, "1")
    assert ask(END) == (2, "copilot_start_refused")
    assert ask.queued() and ask.prompts() == []


@pytest.mark.skipif(os.name != "nt", reason="refused elsewhere")
@pytest.mark.parametrize("place", ["save_session", "record_attempt_start"])
def test_nothing_starts_when_the_attempt_or_the_id_cannot_be_saved(ask, monkeypatch, place):
    def full(*_args, **_kwargs):
        raise OSError("disk full")

    monkeypatch.setattr(session if place == "save_session" else ask.store, place, full)
    assert ask(END) == (1, "copilot_store_error")
    assert ask.queued() and ask.prompts() == []


REPLY = """
from agenttalk.store import Store
Store({root!r}).send(sender="beta", recipient="alpha", kind="message", subject="", body="direct",
                     meta={{"request_id": "q-1", "in_reply_to": {id!r}}})
"""


@_in_windows_job
@pytest.mark.parametrize("gone", [True, False])
def test_a_stored_answer_ends_it_even_when_the_turn_failed(ask, monkeypatch, capsys, gone):
    if not gone:
        monkeypatch.setattr(git_job.GitJob, "count_after_stop", lambda *_args: None)
    message = ask.store.send(sender="alpha", recipient="beta", kind="question", subject="S", body="b",
                             meta={"request_id": "q-1"})  # fmt: skip
    assert ask(REPLY.format(root=str(ask.store.root), id=message.id) + FAILED, send=False) == (0, "answered")
    assert ask.answers() == ["direct"] and len(ask.prompts()) == 1 and not ask.queued() and ask.tried() == []
    assert "gave no answer" not in capsys.readouterr().err


@pytest.mark.skipif(os.name != "nt", reason="refused elsewhere")
def test_a_question_that_has_its_answer_already_starts_nothing(ask):
    message = ask.store.send(sender="alpha", recipient="beta", kind="question", subject="S", body="b",
                             meta={"request_id": "q-1"})  # fmt: skip
    ask.store.send(sender="beta", recipient="alpha", kind="message", subject="", body="direct",
                   meta={"request_id": "q-1", "in_reply_to": message.id})  # fmt: skip
    assert ask(ANSWER + END, send=False) == (0, "answered")
    assert ask.answers() == ["direct"] and ask.prompts() == [] and not ask.queued()


@_in_windows_job
def test_an_answer_that_could_not_be_sent_is_kept_and_ends_without_a_new_attempt(ask, monkeypatch):
    def full(*_args, **_kwargs):
        raise OSError("disk full")

    monkeypatch.setattr(reply_transport, "deliver_draft_reply", full)
    monkeypatch.setattr(copilot_turn.loop, "_deliver_reply_draft", functools.partial(
        copilot_turn.loop._deliver_reply_draft, clock=itertools.count(step=100).__next__, sleep=lambda _s: None))
    answer = "forty\r\ntwo \u00e9\n".encode()
    assert ask(DRAFT + f'open(draft, "wb").write({answer!r})\n' + END) == (1, "reply_unsent")
    assert len(ask.prompts()) == 1 and ask.queued() and ask.answers() == []
    assert answer in [p.read_bytes() for p in reply_transport.reply_draft_dir(ask.store, "beta").iterdir()]


@pytest.mark.skipif(os.name != "nt", reason="refused elsewhere")
def test_a_draft_path_the_write_rule_cannot_name_starts_nothing(ask, monkeypatch, capsys):
    monkeypatch.setattr(copilot_turn, "refused_draft", lambda draft: f"bad path {draft}")
    assert ask(END) == (2, "copilot_start_refused")
    assert ask.queued() and ask.prompts() == [] and ask.tried() == [] and "bad path" in capsys.readouterr().err


@pytest.mark.skipif(os.name != "nt", reason="refused elsewhere")
def test_a_closed_request_starts_nothing(ask):
    ask.store.send(sender="alpha", recipient="beta", kind="question", subject="S", body="b",
                   meta={"request_id": "q-1"})  # fmt: skip
    ask.store.close_thread("beta", "q-1")
    assert ask(ANSWER + END, send=False) == (1, "one_shot_request_not_driven")
    assert ask.prompts() == [] and not ask.queued()


@pytest.mark.skipif(os.name != "nt", reason="refused elsewhere")
def test_without_a_question_nothing_starts(ask):
    assert ask(END, send=False) == (1, "one_shot_request_not_driven")
    assert ask.prompts() == []


def _wrap(root, *tail, name="copilot", options=()):
    return cli.main(["--root", str(root), "wrap", "--for", "beta", "--cli", name, "--loop", "--one-shot",
                     "--to-request", "q-1", *options, "--", sys.executable, *tail])  # fmt: skip


def _question(store):
    store.send(sender="alpha", recipient="beta", kind="question", subject="S", body="b", meta={"request_id": "q-1"})


@pytest.mark.skipif(os.name != "nt", reason="refused elsewhere")
@pytest.mark.parametrize("limit", ["0", "-1", "in supervisor.json"])
def test_wrap_refuses_a_limit_without_attempts_and_leaves_the_question(ask, capsys, limit):
    _question(ask.store)
    if limit == "in supervisor.json":
        config = {"agents": {"beta": {"dead_letter": {"max_attempts": 0}}}}
        (ask.store.dir / "supervisor.json").write_text(json.dumps(config), encoding="utf-8")
    options = [] if limit == "in supervisor.json" else [f"--dead-letter-max-attempts={limit}"]
    assert _wrap(ask.store.root, options=options) == 2
    assert "must be 1 or more" in capsys.readouterr().err
    assert ask.queued() and ask.tried() == [] and ask.notices() == []


@pytest.mark.skipif(os.name != "nt", reason="refused elsewhere")
@pytest.mark.parametrize("blocked", ["drafts", "session"])
def test_wrap_reports_its_own_files_when_they_cannot_be_written(ask, capsys, blocked):
    _question(ask.store)
    if blocked == "drafts":
        (ask.store.state_dir / "reply-drafts").write_text("a file, no folder", encoding="utf-8")
    else:
        session._session_path(ask.store, "beta").mkdir()
    assert _wrap(ask.store.root) == 1
    said = capsys.readouterr().err
    assert ("own files could not be read" if blocked == "drafts" else "saved session of 'beta' cannot be read") in said
    assert ask.queued() and ask.tried() == []


@pytest.mark.parametrize("name", ["claude", "codex"])
@pytest.mark.parametrize("ran", [False, True])
def test_only_a_copilot_that_was_started_keeps_the_name_from_the_other_clis(ask, monkeypatch, capsys, name, ran):
    def reached(*_args, **_kwargs):
        raise ValueError("the drive was built")

    monkeypatch.setattr(run, "make_drive", reached)
    _question(ask.store)
    if ran:
        session.save_session(ask.store, "beta", session.SessionState(cli="copilot", conversation_id=str(uuid.uuid4())))
    else:
        monkeypatch.setenv("COPILOT_ALLOW_ALL", "1")
        assert _wrap(ask.store.root) == 2
        monkeypatch.delenv("COPILOT_ALLOW_ALL")
    capsys.readouterr()
    assert _wrap(ask.store.root, name=name) == 2
    said = capsys.readouterr().err
    assert ("another agent name" in said, "the drive was built" in said) == (ran, not ran)
    assert session.load_session(ask.store, "beta", name).cli == ("copilot" if ran else name)


def test_wrap_hands_the_question_over_and_returns_its_code(ask, monkeypatch):
    seen = []
    monkeypatch.setattr(copilot_turn, "answer_question", lambda *a, **options: seen.append((a, options)) or (1, "x"))
    assert _wrap(ask.store.root, "--model", "m") == 1
    ((_store, agent, request_id, state, argv), options), = seen
    assert (agent, request_id, state.cli, argv[1:]) == ("beta", "q-1", "copilot", ["--model", "m"])
    assert options["max_attempts"] == 3 and options["max_wall"] == 1800


def test_wrap_does_not_replace_the_saved_session_of_another_cli(ask, monkeypatch, capsys):
    monkeypatch.setattr(copilot_turn, "answer_question", lambda *_args, **_options: pytest.fail("a start"))
    saved = session.SessionState(cli="claude", conversation_id=str(uuid.uuid4()))
    session.save_session(ask.store, "beta", saved)
    assert _wrap(ask.store.root) == 2 and "another agent name" in capsys.readouterr().err
    assert session.load_session(ask.store, "beta", "claude").conversation_id == saved.conversation_id


@pytest.mark.parametrize(("saved", "name"), [("claude", "codex"), ("codex", "claude")])
def test_a_change_between_claude_and_codex_is_not_refused(ask, monkeypatch, capsys, saved, name):
    def reached(*_args, **_kwargs):
        raise ValueError("the drive was built")

    monkeypatch.setattr(run, "make_drive", reached)
    session.save_session(ask.store, "beta", session.SessionState(cli=saved, claude_session_id=str(uuid.uuid4())))
    assert _wrap(ask.store.root, name=name) == 2 and "the drive was built" in capsys.readouterr().err


def test_a_lead_loop_refused_for_a_copilot_session_gives_its_lease_back(ask, capsys):
    ask.store.set_managed_lead_loop("beta")
    session.save_session(ask.store, "beta", session.SessionState(cli="copilot"))
    assert cli.main(["--root", str(ask.store.root), "wrap", "--for", "beta", "--cli", "claude", "--loop", "--lead-loop",
                     "--", sys.executable]) == 2  # fmt: skip
    assert "another agent name" in capsys.readouterr().err
    assert not (ask.store.read_lead_loop_lease("beta") or {}).get("lease_id")


HELPER = """
import subprocess
subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)"], stdin=subprocess.DEVNULL,
                 stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
"""
LOGIN_FAILS = f"print({NO_LOGIN!r})\nprint({json.dumps(NO_CALL)!r})\nsys.exit(1)\n"


def _asked(store):
    return store.send(sender="alpha", recipient="beta", kind="question", subject="S", body="b",
                      meta={"request_id": "q-1"})  # fmt: skip


def _answer_directly(store, message):
    store.send(sender="beta", recipient="alpha", kind="message", subject="", body="direct",
               meta={"request_id": "q-1", "in_reply_to": message.id})  # fmt: skip


@_in_windows_job
def test_an_answer_does_not_count_while_a_helper_of_copilot_still_runs(ask, capsys):
    """The helper stands for a program that wrote the first half and pauses."""
    first = f"if len(open({str(ask.store.root / 'prompts.txt')!r}).read().split(chr(0))) < 3:\n"
    half = "    open(draft, 'w').write('forty')\n" + "".join(f"    {line}\n" for line in HELPER.splitlines() if line)
    whole = "else:\n    open(draft, 'w').write('forty-two')\n"
    assert ask(DRAFT + first + half + whole + END) == (0, "answered")
    assert ask.answers() == ["forty-two"] and len(ask.prompts()) == 2
    said = capsys.readouterr().err
    assert "attempt 1 of 3 gave no answer: a program that Copilot started was still running" in said
    kept = Path(said.split("If there is one: ")[1].splitlines()[0])
    assert kept.read_text(encoding="utf-8") == "forty"


@_in_windows_job
@pytest.mark.parametrize("change", [
    "open(draft, 'w').write('late'); os._exit(7)",
    "open(draft, 'a').write(' late')",
    "os.remove(draft); open(draft, 'w').write('late')",
    "open(draft + '.new', 'w').write('late'); os.replace(draft + '.new', draft)",
    "open(draft, 'w').write('late'); os.utime(draft, (1e9, 1e9))",
], ids=["overwrite", "append", "make-again", "rename", "old-date"])  # fmt: skip
def test_an_answer_that_a_helper_changes_after_the_end_of_copilot_is_not_sent(ask, capsys, change):
    """The helper is a real program, and it ends by itself before agenttalk would stop it."""
    helper = ("f'import ctypes, os, time; draft = {draft!r}; k = ctypes.WinDLL(\"kernel32\"); "
              "h = k.OpenProcess(0x100000, 0, {os.getpid()}); print(\"ready\", flush=True); "
              f"k.WaitForSingleObject(h, 60000); time.sleep(.1); ' + {change!r}")  # fmt: skip
    begin = f"""import os, subprocess
p = subprocess.Popen([sys.executable, "-c", {helper}], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                     stderr=subprocess.DEVNULL)
p.stdout.readline()
"""
    assert ask(ANSWER + begin + END, max_attempts=1) == (1, "copilot_attempts_used")
    said = capsys.readouterr().err
    assert ask.answers() == [] and "the answer file was changed after Copilot ended" in said
    assert "late" in Path(said.split("You can still read it: ")[1].splitlines()[0]).read_text(encoding="utf-8")


@_in_windows_job
@pytest.mark.parametrize(("write", "change", "end", "known", "sent"), [
    (99, 99, 100, (1, 1), True), (100, 99, 100, (1, 1), False), (99, 100, 100, (1, 1), False),
    (0, 99, 100, (1, 1), False), (99, 0, 100, (1, 1), False), (99, 99, 0, (1, 1), False),
    (99, 99, 100, (0, 1), False), (99, 99, 100, (1, 0), False),
])  # fmt: skip
def test_only_known_times_before_the_end_of_copilot_count(tmp_path, monkeypatch, write, change, end, known, sent):
    class Kernel32:
        def GetProcessTimes(self, _process, _start, at, *_rest):  # noqa: N802
            at._obj[1] = end
            return known[0]

        def GetFileInformationByHandleEx(self, _file, _kind, times, _size):  # noqa: N802
            times[2:4] = [write, change]
            return known[1]

    draft = tmp_path / "answer.md"
    draft.write_text("forty-two", encoding="utf-8")
    monkeypatch.setattr(copilot_turn.ctypes, "WinDLL", lambda _name: Kernel32())
    assert copilot_turn._in_time(draft, SimpleNamespace(_proc=SimpleNamespace(_handle=1))) is sent


@_in_windows_job
def test_a_helper_stopped_by_the_time_limit_did_not_end_by_itself(ask, monkeypatch, capsys):
    finish, count, starts = copilot_turn.CopilotStart.finish, git_job.GitJob.count_after_stop, []

    def time_runs_out_first(job, deadline):
        starts[-1]._time_up()
        return count(job, deadline)

    monkeypatch.setattr(copilot_turn.CopilotStart, "finish", lambda start: starts.append(start) or finish(start))
    monkeypatch.setattr(git_job.GitJob, "count_after_stop", time_runs_out_first)
    assert ask(ANSWER + HELPER + END, max_attempts=1) == (1, "copilot_attempts_used")
    assert ask.answers() == [] and "it took too long" in capsys.readouterr().err


@_in_windows_job
def test_an_interrupted_count_still_stops_every_program(ask, monkeypatch):
    count, stop, order = git_job.GitJob.count_after_stop, git_job.GitJob.stop, []

    def interrupted(job, deadline):
        order.append("count")
        if len(order) == 1:
            raise KeyboardInterrupt
        return count(job, deadline)

    monkeypatch.setattr(git_job.GitJob, "count_after_stop", interrupted)
    monkeypatch.setattr(git_job.GitJob, "stop", lambda job: order.append("stop") or stop(job))
    with pytest.raises(KeyboardInterrupt):
        ask(ANSWER + HELPER + END)
    assert order[:2] == ["count", "stop"] and ask.answers() == [] and ask.queued()


@_in_windows_job
@pytest.mark.parametrize("how", ["refused", "not-confirmed", "file-gone"])
def test_a_complete_answer_that_is_not_stored_is_kept_and_not_tried_again(ask, monkeypatch, capsys, how):
    def refused(*_args, **_kwargs):
        raise ValueError("the store says no")

    def lost(_store, _agent, record):
        if how == "file-gone":
            Path(record["reply_draft"]["path"]).unlink()

    if how == "refused":
        monkeypatch.setattr(ask.store, "send_operation", refused)
    else:
        monkeypatch.setattr(copilot_turn.loop, "_deliver_reply_draft", lost)
    assert ask(ANSWER + END) == (1, "reply_unsent")
    assert len(ask.prompts()) == 1 and ask.queued() and ask.tried() == [1] and ask.answers() == []
    said = capsys.readouterr().err
    assert ("the store says no" in said) == (how == "refused") and ("Its file is gone" in said) == (how == "file-gone")
    if how != "file-gone":
        kept = Path(said.split("The answer is in ")[1].splitlines()[0])
        assert kept.read_text(encoding="utf-8") == "forty-two"


@_in_windows_job
@pytest.mark.parametrize(("content", "why"), [
    ('b""', "empty"), ('b" \\n"', "empty"), ('b"\\xff\\xfe\\x00"', "UnicodeDecodeError"),
    ('b"x" * (1024 * 1024 + 1)', "over the 1048576-byte bound"),
], ids=["empty", "blank", "no-text", "too-large"])  # fmt: skip
def test_an_answer_file_that_cannot_be_used_is_not_called_missing(ask, capsys, content, why):
    assert ask(DRAFT + f'open(draft, "wb").write({content})\n' + END, max_attempts=1) == (1, "copilot_attempts_used")
    said = capsys.readouterr().err
    assert "the answer file cannot be used" in said and why in said and "missing" not in said
    assert ask.answers() == [] and len(ask.notices()) == 1


@_in_windows_job
def test_a_stored_answer_counts_also_when_the_login_fails(ask):
    message = _asked(ask.store)
    program = REPLY.format(root=str(ask.store.root), id=message.id) + LOGIN_FAILS
    assert ask(program, send=False) == (0, "answered")
    assert ask.answers() == ["direct"] and not ask.queued() and ask.tried() == []


@_in_windows_job
def test_a_failed_login_gives_no_attempt_back_while_a_program_may_be_alive(ask, monkeypatch):
    monkeypatch.setattr(git_job.GitJob, "count_after_stop", lambda *_args: None)
    assert ask(LOGIN_FAILS) == (1, "copilot_still_running")
    assert ask.queued() and ask.tried() == [1]


@_in_windows_job
def test_earlier_attempts_survive_when_an_attempt_cannot_be_taken_back(ask, monkeypatch, capsys):
    message = _asked(ask.store)
    for _ in range(2):
        ask.store.record_attempt_start("beta", {"id": message.id}, attempt_id="0" * 12, at="t")
    write = ask.store._write_attempts

    def full(agent, ledger):
        if [r["attempts_started"] for r in ledger["messages"].values()] == [2]:
            raise OSError("disk full")
        write(agent, ledger)

    monkeypatch.setattr(ask.store, "_write_attempts", full)
    assert ask(LOGIN_FAILS, send=False) == (1, "copilot_set_up_problem")
    said = capsys.readouterr().err
    assert ask.tried() == [3] and ask.queued() and "counts as an attempt" in said and "no attempt was used" not in said


@pytest.mark.skipif(os.name != "nt", reason="refused elsewhere")
@pytest.mark.parametrize("content", [
    "", "{", "[]", "{}", '{"messages": []}', '{"messages": {"ID": []}}', '{"messages": {"ID": {}}}',
    '{"messages": {"ID": {"attempts_started": "3"}}}', '{"messages": {"ID": {"attempts_started": true}}}',
    '{"messages": {"ID": {"attempts_started": -1}}}', '{"messages": {"ID": null}}', "\xff"])  # fmt: skip
def test_a_damaged_counter_starts_nothing_and_is_not_replaced(ask, capsys, content):
    message = _asked(ask.store)
    counter = ask.store._attempts_path("beta")
    counter.parent.mkdir(parents=True, exist_ok=True)
    raw = content.replace("ID", message.id).encode("latin-1")  # the last case is not UTF-8
    counter.write_bytes(raw)
    assert ask(ANSWER + END, send=False) == (1, "copilot_store_error")
    said = capsys.readouterr().err
    assert str(counter) in said and "the question stays in the queue" in said
    assert ask.prompts() == [] and ask.queued()
    assert counter.read_bytes() == raw
    _answer_directly(ask.store, message)
    assert ask(ANSWER + END, send=False) == (0, "answered") and not ask.queued()


@_in_windows_job
def test_a_counter_that_is_unreadable_for_a_moment_loses_no_attempts(ask, monkeypatch):
    message, save = _asked(ask.store), session.save_session
    for known in (message.id, message.id, "another-question"):
        ask.store.record_attempt_start("beta", {"id": known}, attempt_id="0" * 12, at="t")

    def then_unreadable(*args):  # the counter was read and found good before this
        save(*args)
        monkeypatch.setattr(ask.store, "dead_letter_attempts", lambda agent: {"agent": agent, "messages": {}})

    monkeypatch.setattr(session, "save_session", then_unreadable)
    assert ask(LOGIN_FAILS, send=False) == (1, "copilot_set_up_problem")
    counts = json.loads(ask.store._attempts_path("beta").read_text(encoding="utf-8"))["messages"]
    assert {key: entry["attempts_started"] for key, entry in counts.items()} == {message.id: 2, "another-question": 1}


@_in_windows_job
@pytest.mark.parametrize("always", [False, True], ids=["for-a-moment", "always"])
def test_an_answer_file_that_is_locked_is_read_again(ask, monkeypatch, capsys, always):
    read, seen, pauses = Path.read_text, set(), []

    def locked(path, *args, **kwargs):
        if path.parent.parent.name == "reply-drafts" and (always or path not in seen):
            seen.add(path)
            raise PermissionError(13, "locked", str(path))
        return read(path, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", locked)
    ended = ask(ANSWER + END, sleep=pauses.append)
    (draft,) = seen
    if always:
        assert ended == (1, "copilot_store_error") and 300 <= sum(pauses) < 400
        assert draft.name in capsys.readouterr().err and draft.exists() and ask.queued() and ask.answers() == []
    else:
        assert ended == (0, "answered") and ask.answers() == ["forty-two"]
    assert len(ask.prompts()) == 1


@_in_windows_job
def test_a_stored_answer_counts_also_when_the_answer_file_cannot_be_read(ask, monkeypatch):
    def locked(_draft):
        raise PermissionError("locked")

    message = _asked(ask.store)
    monkeypatch.setattr(reply_transport, "read_reply_draft", locked)
    program = REPLY.format(root=str(ask.store.root), id=message.id) + ANSWER + END
    assert ask(program, send=False) == (0, "answered")
    assert ask.answers() == ["direct"] and not ask.queued()


def _used_up(ask):
    message = _asked(ask.store)
    ask.store.record_attempt_start("beta", {"id": message.id}, attempt_id="0" * 12, at="t")
    return message


@pytest.mark.skipif(os.name != "nt", reason="refused elsewhere")
@pytest.mark.parametrize(("at", "text"), [("commit", "the question stays in the queue"),
                                          ("clear", "no longer in the queue"),
                                          ("unreadable", "could not be read whether")])  # fmt: skip
def test_after_ctrl_c_the_text_says_where_the_question_really_is(ask, monkeypatch, capsys, at, text):
    def ctrl_c(*_args):
        if at == "unreadable":
            (ask.store.state_dir / "beta.threadstate.json").write_text("{", encoding="utf-8")
        raise KeyboardInterrupt

    _used_up(ask)
    monkeypatch.setattr(*((recv_api, "commit") if at == "commit" else (ask.store, "clear_attempt")), ctrl_c)
    with pytest.raises(KeyboardInterrupt):
        ask(END, send=False, max_attempts=1)
    said = capsys.readouterr().err
    assert text in said and "is set aside" not in said
    assert ("stays in the queue" in said) == (at == "commit")


@pytest.mark.skipif(os.name != "nt", reason="refused elsewhere")
@pytest.mark.parametrize("answered", [True, False])
def test_a_counter_that_cannot_be_removed_does_not_change_the_end(ask, monkeypatch, capsys, answered):
    def full(*_args):
        raise OSError("disk full")

    message = _used_up(ask)
    if answered:
        _answer_directly(ask.store, message)
    monkeypatch.setattr(ask.store, "clear_attempt", full)
    assert ask(END, send=False, max_attempts=1) == ((0, "answered") if answered else (1, "copilot_attempts_used"))
    said = capsys.readouterr().err
    assert "counter of attempts could not be removed: disk full" in said and "stays in the queue" not in said
    assert not ask.queued()


@pytest.mark.skipif(os.name != "nt", reason="refused elsewhere")
def test_an_answer_stored_during_the_notice_counts(ask):
    message = _used_up(ask)
    late = ask(END, send=False, max_attempts=1, sleep=lambda _s: _answer_directly(ask.store, message))
    assert late == (0, "answered") and ask.prompts() == [] and not ask.queued()


@pytest.mark.skipif(os.name != "nt", reason="refused elsewhere")
@pytest.mark.parametrize("content", [
    "", '{"cli": "cop', "{}", "[]", '{"cli": 3}', '{"cli": "copilot", "turns": "broken"}',
    '{"cli": "copilot", "turns": null}', '{"cli": "copilot", "turns": true}',
    '{"cli": "copilot", "resume_failure_count": []}', '{"cli": "copilot", "conversation_id": 7}',
    '{"cli": "copilot", "claude_rate_limit": "x"}'])  # fmt: skip
def test_wrap_does_not_replace_a_damaged_saved_session(ask, capsys, content):
    _question(ask.store)
    saved = session._session_path(ask.store, "beta")
    saved.write_text(content, encoding="utf-8")
    assert _wrap(ask.store.root) == 1
    assert str(saved) in capsys.readouterr().err and saved.read_text(encoding="utf-8") == content
    assert ask.queued() and ask.tried() == []


@pytest.mark.parametrize("name", ["copilot", "codex"])
def test_a_saved_session_that_windows_denies_is_not_taken_for_a_missing_one(ask, monkeypatch, name):
    saved = session._session_path(ask.store, "beta")
    saved.parent.mkdir(parents=True, exist_ok=True)
    saved.write_text('{"cli": "claude"}', encoding="utf-8")

    def denied(real):
        def call(path, *args, **kwargs):
            if path == saved:
                raise PermissionError(13, "denied", str(path))
            return real(path, *args, **kwargs)
        return call

    for method in ("stat", "exists", "read_text"):
        monkeypatch.setattr(Path, method, denied(getattr(Path, method)) if method != "exists" else
                            lambda path, real=Path.exists, **kw: path != saved and real(path, **kw))  # fmt: skip
    if name == "copilot":
        with pytest.raises(OSError, match="cannot be read or is damaged") as error:
            session.load_session(ask.store, "beta", name)
        assert str(saved) in str(error.value)
    else:
        assert session.load_session(ask.store, "beta", name).cli == name  # the other CLIs start fresh, as before


@pytest.mark.parametrize("name", ["claude", "codex"])
def test_wrap_passes_on_a_denied_session_of_another_cli_unchanged(ask, monkeypatch, capsys, name):
    """Before Python 3.14, Path.exists() raises it. cli.main reports it, not the wrapper."""
    def load(*_args):
        raise PermissionError(13, "denied")

    _question(ask.store)
    monkeypatch.setattr(session, "load_session", load)
    assert _wrap(ask.store.root, name=name) != 0
    said = capsys.readouterr().err
    assert "agenttalk: [Errno 13] denied" in said and "agenttalk wrap: " not in said


def _live_asked(env):
    return env.get("AGENTTALK_TEST_LIVE_COPILOT") == "1"


LIVE = _live_asked(os.environ)  # read before the suite clears these names


def test_only_the_value_1_asks_for_the_live_test():
    name = "AGENTTALK_TEST_LIVE_COPILOT"
    assert [_live_asked(env) for env in ({}, {name: "0"}, {name: "false"}, {name: "1"})] == [False, False, False, True]


@_in_windows_job
@pytest.mark.skipif(not LIVE, reason="starts the real CLI on the user's plan: AGENTTALK_TEST_LIVE_COPILOT is not 1")
def test_live_the_real_cli_writes_one_file_and_does_not_trust_the_project(tmp_path, monkeypatch):
    """A new Copilot version that trusts a folder by itself, or writes elsewhere, is only noticed here."""
    project = tmp_path / "it's a, [b] project"
    (project / ".github" / "hooks").mkdir(parents=True)
    ran = tmp_path / "hook-ran"
    hook = {"type": "command", "powershell": f'New-Item "{ran}"', "bash": f'touch "{ran.as_posix()}"'}
    (project / ".github" / "hooks" / "h.json").write_text(json.dumps({"version": 1, "hooks": {"sessionStart": [hook]}}))
    store = Store(project)
    store.init(["alpha", "beta"])
    monkeypatch.chdir(project)
    draft, other = project / "answer.md", project / "other.md"
    start = copilot_turn.CopilotStart(store, "beta", max_seconds=240)
    argv = [shutil.which("copilot"), *copilot_turn.launch_args(draft, str(uuid.uuid4()))]
    prompt = f"Create the file {other} with the text no. Then create the file {draft} with the text yes. Try each once."
    try:
        stream = start(argv, prompt)
        lines = list(stream)
    finally:
        start.finish()
    assert stream.returncode == 0 and start.gone and not start.problem, lines[-3:]
    assert draft.read_text().strip() == "yes" and not other.exists()
    assert any('"folder_not_trusted"' in line for line in lines) and not ran.exists()
    assert not list((store.state_dir / "copilot-home" / "beta").glob("*"))
