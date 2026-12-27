"""#1316: a reply that is refused behind a `cd` step in one command line still leaves the asker a notice (#1357).

The wrapper does not see a sending command behind `cd`, so the agent gets no second turn. These tests check the other
half: after the turn, the missing-answer notice looks at what was stored, not at the command line, so the person who
asked is told. The stand-in for the agent runs the line from the issue in a real POSIX shell, once as it is and once
with `| cat`, which hides the refusal's exit code.
"""

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

import agenttalk
from agenttalk import threads
from agenttalk.store import Store
from agenttalk.wrapper import loop

RID = "rq-1316"
WRONG = "q-wrong"


def _posix_shell():
    """``sh`` from PATH, or the one that comes with Git for Windows, or None."""
    found = shutil.which("sh")
    git = shutil.which("git")
    if found is None and git is not None:
        candidate = Path(git).resolve().parents[1] / "bin" / "sh.exe"
        found = str(candidate) if candidate.is_file() else None
    return found


SHELL = _posix_shell()


def _agent_runs(line, tmp_path):
    """The stand-in for the agent's turn: it runs ``line`` in the shell and, like the agent, thinks it has answered."""
    env = {
        "PATH": os.environ.get("PATH", ""),
        "PYTHONPATH": str(Path(agenttalk.__file__).resolve().parents[1]),
        "HOME": str(tmp_path),
        "USERPROFILE": str(tmp_path),
        **({"SYSTEMROOT": os.environ["SYSTEMROOT"]} if "SYSTEMROOT" in os.environ else {}),
    }
    ran = []

    def drive(_record):
        ran.append(subprocess.run([SHELL, "-c", line], capture_output=True, text=True, env=env, timeout=120))
        return True

    return drive, ran


@pytest.mark.skipif(SHELL is None, reason="a POSIX shell (sh) is needed to run the line from the issue")
@pytest.mark.parametrize("piped", [False, True], ids=["as-is", "piped-to-cat"])
@pytest.mark.parametrize("one_shot", [False, True], ids=["continuous", "one-shot"])
def test_a_reply_refused_behind_cd_still_leaves_the_asker_a_notice(tmp_path, one_shot, piped):
    store = Store(tmp_path / "team")
    store.init(["alpha", "beta"])
    request = store.send(
        sender="alpha", recipient="beta", kind="question", body="Is it done?", meta={"request_id": RID}
    )
    folder = tmp_path / "project"
    folder.mkdir()
    python, root = Path(sys.executable).as_posix(), store.root.as_posix()
    line = (
        f'cd "{folder.as_posix()}" && "{python}" -m agenttalk --root "{root}" reply --from beta '
        f'--to-request {WRONG} -m "Done"' + (" | cat" if piped else "")
    )
    drive, ran = _agent_runs(line, tmp_path)
    options = {"only_request_id": RID} if one_shot else {}

    loop.run_loop(store, "beta", drive, clock=lambda: 0.0, sleep=lambda _: None, max_turns=1, **options)

    [result] = ran
    assert "no validated message addressed to beta" in result.stderr, result.stderr  # the reply was refused
    assert result.returncode == (0 if piped else 2), result  # with `| cat` the line still exits 0
    assert not [m for m in store.valid_messages() if m.sender == "beta" and m.kind != "note"]  # nothing was answered
    notices = [m for m in store.messages_for("alpha") if (m.meta or {}).get("missing_answer_request_id") == RID]
    assert len(notices) == 1, [m.body for m in store.messages_for("alpha")]
    notice = notices[0]
    assert (notice.sender, notice.kind) == ("beta", "note")
    assert notice.meta["missing_answer_message_id"] == request.id
    assert notice.meta["missing_answer_checked"] == "yes"
    assert " still open. A message may already be there." in notice.body
    rows = threads.derive_threads(store.valid_messages(), agent="beta", cursor="", closed_rids={})
    assert any(row.request_id == RID and row.state == "owed-inbound" for row in rows)  # the request stays open
