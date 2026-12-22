"""`knowledge publish` with a full commit id starts no Git; everything that does need Git says so (#1192)."""

from __future__ import annotations

import os
import subprocess  # nosec B404
import sys
from pathlib import Path

import pytest

from agenttalk import cli, knowledge as kn
from agenttalk.store import Store

FULL = "a1" * 20
HEAD = "b2" * 20
LESSON = [
    "--type",
    "lesson",
    "--scope",
    "process",
    "--trigger",
    "a trigger",
    "--evidence-ref",
    "rq-1",
    "--review-after",
    "2098-01-01",
    "--expires-at",
    "2099-01-01",
]
POINTER = ["--type", "gotcha", "--domain", "process", "--anchor-kind", "path", "--path", "src/cli.py"]


@pytest.fixture
def store(tmp_path):
    store = Store(tmp_path)
    store.init(["lead", "dev"])
    store.set_role("lead", "lead")
    return store


@pytest.fixture
def no_git(tmp_path, monkeypatch):
    """No git program can be found; the list holds every call that agenttalk's own helper gets."""
    empty = tmp_path / "empty-path"
    empty.mkdir()
    monkeypatch.setenv("PATH", str(empty))
    calls, real = [], cli._git
    monkeypatch.setattr(cli, "_git", lambda root, argv, **kw: calls.append(argv) or real(root, argv, **kw))
    return calls


def fake_git(monkeypatch, answer):
    calls = []
    monkeypatch.setattr(cli, "_git", lambda root, argv, **kw: calls.append(argv) or answer(argv))
    return calls


def knowledge(store, *argv):
    return cli.main(["--root", str(store.root), "knowledge", *argv])


def publish(store, *argv, key="a.key"):
    return knowledge(store, "publish", "--from", "dev", "--key", key, "-m", "what we learned", *argv)


def baselines(store):
    return [event["verified_against_sha"] for event in kn.read_events(store)[0]]


@pytest.mark.parametrize("note", [LESSON, POINTER], ids=["lesson", "pointer"])
def test_a_full_id_is_stored_as_given_without_git(store, no_git, capsys, note):
    assert publish(store, *note, "--verified-against", FULL) == 0
    assert (baselines(store), no_git) == ([FULL], [])
    assert capsys.readouterr().err == ""


@pytest.mark.parametrize("ref", ["a1a1a1a", "HEAD", "main", FULL.upper(), FULL + "a", "-x"])
def test_anything_else_needs_git_and_the_refusal_says_what_to_do(store, no_git, capsys, ref):
    assert publish(store, *LESSON, f"--verified-against={ref}") == 2
    err = capsys.readouterr().err
    assert repr(ref) in err and "needs Git" in err and "full 40-character commit id" in err
    assert len(no_git) == 1 and not kn.notes_path(store).exists()


def test_a_repository_that_git_refuses_gets_the_same_guidance(store, monkeypatch, capsys):
    fake_git(monkeypatch, lambda argv: (128, ""))
    assert publish(store, *LESSON, "--verified-against", "a1a1a1a") == 2
    err = capsys.readouterr().err
    assert "git rc=128" in err and "needs Git" in err and "full 40-character commit id" in err
    assert not kn.notes_path(store).exists()


@pytest.mark.parametrize("note", [LESSON, POINTER], ids=["lesson", "pointer"])
def test_without_the_option_an_unreadable_head_is_a_warning(store, no_git, capsys, note):
    assert publish(store, *note) == 0
    out, err = capsys.readouterr()
    assert "published note" in out
    assert len(err.splitlines()) == 1 and "no base commit" in err and "--verified-against" in err
    assert (baselines(store), no_git) == ([None], [["rev-parse", "HEAD"]])


def test_a_warning_that_cannot_be_printed_does_not_fail_a_written_note(store, no_git, monkeypatch):
    class BrokenStderr:
        def write(self, text):
            raise OSError("stderr is closed")

        def flush(self):
            pass

    with monkeypatch.context() as broken:
        broken.setattr(sys, "stderr", BrokenStderr())
        assert publish(store, *LESSON) == 0
    assert baselines(store) == [None]


@pytest.mark.parametrize(
    "option, asked",
    [
        ([], ["rev-parse", "HEAD"]),
        (["--verified-against", "main"], ["rev-parse", "--verify", "main^{commit}"]),
        (["--verified-against", "b2b2b2b"], ["rev-parse", "--verify", "b2b2b2b^{commit}"]),
    ],
)
def test_a_ref_that_git_can_read_is_stored_as_its_full_id(store, monkeypatch, capsys, option, asked):
    calls = fake_git(monkeypatch, lambda argv: (0, HEAD + "\n"))
    assert publish(store, *LESSON, *option) == 0
    assert (baselines(store), calls) == ([HEAD], [asked])
    assert capsys.readouterr().err == ""


READS = [["pull"], ["search", "learned"], ["onboard"]]


@pytest.mark.parametrize("read", READS, ids=lambda read: read[0])
def test_only_reads_of_pointer_notes_ask_git(store, no_git, capsys, read):
    assert publish(store, *LESSON, "--applies-to", "a-tag", "--verified-against", FULL, key="a.lesson") == 0
    assert publish(store, *POINTER, "--verified-against", FULL, key="a.pointer") == 0
    capsys.readouterr()
    for lessons_only in (["--type", "lesson"], ["--scope", "process"], ["--tags", "a-tag"]):
        assert knowledge(store, *read, *lessons_only, "--include-uncurated") == 0
        assert "a.lesson" in capsys.readouterr().out and no_git == []
    assert knowledge(store, *read, "--include-uncurated") == 0
    assert "a.pointer" not in capsys.readouterr().out and no_git
    assert knowledge(store, *read, "--include-uncurated", "--include-stale") == 0
    out = capsys.readouterr().out
    assert "a.pointer" in out and kn.STALE_SHA_UNREACHABLE in out


def test_a_pointer_check_does_not_trust_a_full_id_that_git_does_not_know(store, monkeypatch, capsys):
    fake_git(monkeypatch, lambda argv: (1, "") if argv[0] == "merge-base" else (0, HEAD + "\n"))
    assert publish(store, *POINTER, "--verified-against", FULL) == 0
    capsys.readouterr()
    assert knowledge(store, "pull", "--include-uncurated") == 0
    assert "a.key" not in capsys.readouterr().out


@pytest.mark.parametrize(
    "command, says",
    [
        ("publish", ["needs Git", "full 40-character commit id", "not checked"]),
        *[(read[0], ["can start git", "--type lesson", "--include-stale"]) for read in READS],
    ],
)
def test_the_help_says_when_git_is_used(capsys, command, says):
    with pytest.raises(SystemExit):
        cli.main(["knowledge", command, "--help"])
    text = " ".join(capsys.readouterr().out.split())
    assert all(words in text for words in says), text


def test_closed_warning_pipe_does_not_turn_a_saved_lesson_into_a_failure(store, tmp_path):
    """The maintainers' case: no Git and no reader of the warnings; the lesson is saved once and exit is 0."""
    env = dict(os.environ)
    env.pop("PYTHONUNBUFFERED", None)
    env.update(PATH=str(tmp_path), PYTHONPATH=str(Path(cli.__file__).resolve().parents[1]))
    args = [
        sys.executable,
        "-m",
        "agenttalk",
        "--root",
        str(store.root),
        "knowledge",
        "publish",
        "--from",
        "dev",
        "--type",
        "lesson",
        "--scope",
        "review",
        "--trigger",
        "example",
        "--review-after",
        "2098-01-01",
        "--expires-at",
        "2099-01-01",
        "--evidence-ref",
        "example",
        "-m",
        "example",
        "--key",
    ]
    for key, options in [("control", ["--verified-against", "a" * 40]), ("default", [])]:
        reader, writer = os.pipe()
        os.close(reader)
        try:
            child = subprocess.run(
                [*args, key, *options],
                cwd=store.root,
                env=env,
                stdout=subprocess.PIPE,
                stderr=writer,
                timeout=30,
                check=False,
            )
        finally:
            os.close(writer)
        assert b"published note" in child.stdout
        events, errors = kn.read_events(store)
        assert not errors
        assert [e["key"] for e in events].count(key) == 1
        assert events[-1]["verified_against_sha"] == ("a" * 40 if options else None)
        assert child.returncode == 0, key


@pytest.mark.parametrize("failing", ["write", "flush"])
def test_an_unwritten_warning_leaves_the_next_command_working(store, no_git, monkeypatch, capsys, failing):
    """The maintainers' case: the warning fails once during publish; a later command in this process still works."""
    from agenttalk import lanes

    real = sys.stderr
    failed = []

    class FailsOnce:
        def __getattr__(self, name):
            return getattr(real, name)

        def write(self, text):
            if failing == "write" and not failed:
                failed.append(text)
                raise OSError("the warning could not be written")
            return real.write(text)

        def flush(self):
            if failing == "flush" and not failed:
                failed.append("flush")
                raise OSError("the warning could not be flushed")
            return real.flush()

    monkeypatch.setattr(sys, "stderr", FailsOnce())
    assert publish(store, *LESSON) == 0
    assert failed and baselines(store) == [None]
    path = lanes.lanes_path(store)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("{bad", encoding="utf-8")
    capsys.readouterr()
    assert cli.main(["--root", str(store.root), "lane", "status"]) == 2
    assert "lanes.json" in capsys.readouterr().err
    assert path.read_text(encoding="utf-8") == "{bad"


def test_an_earlier_embedded_warning_does_not_close_a_later_commands_stderr(store, no_git, monkeypatch):
    """The reviewer's case: a failed warning in an embedded main() call must not reach a later console_main's exit."""

    class Broken:
        closed = False

        def write(self, text):
            raise OSError("the warning could not be written")

        def flush(self):
            raise OSError("cannot flush")

        def close(self):
            self.closed = True

    with monkeypatch.context() as broken:
        broken.setattr(sys, "stderr", Broken())
        assert publish(store, *LESSON) == 0
    later = Broken()
    monkeypatch.setattr(sys, "stderr", later)
    monkeypatch.setattr(cli, "main", lambda argv=None: 2)
    assert cli.console_main(["--root", str(store.root), "lane", "status"]) == 2
    assert not later.closed

