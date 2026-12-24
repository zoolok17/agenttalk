"""Concurrent sends waiting behind a backup report the same clear refusal."""

import os
import subprocess
import sys
import time

from agenttalk.store import Store


def test_five_staggered_senders_behind_publication_lock(tmp_path):
    store = Store(tmp_path)
    store.init(["alpha", "beta"])
    holder_code = (
        "import sys; from agenttalk.store import Store; "
        "s=Store(sys.argv[1]); lock=s._message_publication_lock(); lock.__enter__(); "
        "print('ready', flush=True); sys.stdin.read(1); lock.__exit__(None,None,None)"
    )
    holder = subprocess.Popen(  # noqa: S603
        [sys.executable, "-c", holder_code, str(tmp_path)],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    senders = []
    try:
        assert holder.stdout.readline().strip() == "ready"
        first_code = """
import contextlib, sys
from agenttalk.store import LockContention, Store
original = Store._retirement_lock
@contextlib.contextmanager
def notify(self, **kwargs):
    with original(self, **kwargs):
        print('first-guard-held', flush=True)
        yield
Store._retirement_lock = notify
try:
    Store(sys.argv[1]).send(sender='alpha', recipient='beta', kind='note', body='hello')
except LockContention as exc:
    print(exc, file=sys.stderr)
    sys.exit(2)
"""
        env = dict(os.environ)
        env["AGENTTALK_LOCK_WAIT_UNTIL"] = str(time.time() + 12)
        first = subprocess.Popen(  # noqa: S603
            [sys.executable, "-c", first_code, str(tmp_path)],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            env=env,
        )
        senders.append(first)
        assert first.stdout.readline().strip() == "first-guard-held"
        for _ in range(4):
            time.sleep(0.5)
            env = dict(os.environ)
            env["AGENTTALK_LOCK_WAIT_UNTIL"] = str(time.time() + 2)
            senders.append(
                subprocess.Popen(  # noqa: S603
                    [
                        sys.executable,
                        "-m",
                        "agenttalk",
                        "--root",
                        str(tmp_path),
                        "send",
                        "--from",
                        "alpha",
                        "--to",
                        "beta",
                        "--kind",
                        "note",
                        "-m",
                        "hello",
                    ],
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    text=True,
                    env=env,
                )
            )
        results = [p.communicate(timeout=20) for p in senders]
        assert all(p.returncode == 2 for p in senders)
        assert any("retirement/message publication" in err for _out, err in results)
        assert any("for message publication" in err for _out, err in results)
        assert all("Nothing was sent. Another program, often a backup" in err for _out, err in results)
        assert not store.valid_messages()
    finally:
        for sender in senders:
            if sender.poll() is None:
                sender.kill()
                sender.communicate()
        holder.communicate(input="x", timeout=10)
