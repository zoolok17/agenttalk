"""One safe start of GitHub Copilot CLI: small stand-in programs run as real processes through the real drive.

Nothing here starts Copilot, except the one test at the end, which runs only when it is asked for.
"""

from __future__ import annotations

import io
import json
import os
import shutil
import sys
import uuid
from pathlib import Path

import pytest

from agenttalk import git_job
from agenttalk.store import Store
from agenttalk.wrapper import copilot_turn, run, session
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
def test_when_the_programs_are_not_known_to_be_gone_the_folder_stays(turn, monkeypatch, count):
    monkeypatch.setattr(git_job.GitJob, "count_after_stop", lambda *_args: count)
    outcome, start = turn(END)
    assert outcome.ok and not start.gone and len(turn.homes()) == 1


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
               "GITHUB_COPILOT_PROMPT_MODE_REPO_HOOKS", "GITHUB_COPILOT_PROMPT_MODE_WORKSPACE_MCP"]  # fmt: skip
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
