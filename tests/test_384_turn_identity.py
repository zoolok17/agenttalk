"""An accidental acting name is caught only in its wrapped team's store."""

import argparse
from pathlib import Path

import pytest

from agenttalk import cli
from agenttalk.wrapper import run


def _leaves(parser, path=()):
    children = [a for a in parser._actions if isinstance(a, argparse._SubParsersAction)]
    if not children:
        yield path, parser
        return
    for child in children:
        for name, nested in child.choices.items():
            yield from _leaves(nested, (*path, name))


def _relax(parser):
    for group in parser._mutually_exclusive_groups:
        group.required = False
    for action in parser._actions:
        if isinstance(action, argparse._SubParsersAction):
            action.required = False
            for nested in action.choices.values():
                _relax(nested)
        elif action.option_strings:
            action.required = False
        elif action.nargs is None:
            action.nargs = "?"


def _commands():
    parser = cli.build_parser()
    cases = []
    for path, leaf in _leaves(parser):
        flags = {flag for action in leaf._actions for flag in action.option_strings}
        if "--from" in flags:
            cases.append((path, "--from", path not in {("relay", "waiting"), ("knowledge", "pack", "load")}))
        if "--for" in flags:
            acts = path in {("recv",), ("drain",), ("wait",), ("ack",), ("heartbeat",),
                            ("lead-routine", "complete"), ("checkpoint", "save")}
            cases.append((path, "--for", acts))
    return cases


@pytest.fixture(scope="module")
def parser():
    parser = cli.build_parser()
    _relax(parser)
    for _path, leaf in _leaves(parser):
        leaf.set_defaults(func=lambda args: 47)
    return parser


@pytest.mark.parametrize("path,flag,acting", _commands())
@pytest.mark.parametrize(
    "context", ["wrapped_own", "wrapped_other", "unwrapped_own", "unwrapped_other", "same_own", "same_other"]
)
def test_every_identity_option_at_dispatch(parser, monkeypatch, tmp_path, capsys, path, flag, acting, context):
    own = tmp_path / "own"
    other = tmp_path / "other"
    own.mkdir()
    other.mkdir()
    monkeypatch.setattr(cli, "build_parser", lambda: parser)
    monkeypatch.setenv("AGENTTALK_SELF", "alpha")
    if not context.startswith("unwrapped"):
        monkeypatch.setenv("AGENTTALK_TURN_STORE", str(own / ".agenttalk"))
    else:
        monkeypatch.delenv("AGENTTALK_TURN_STORE", raising=False)
    target = other if context.endswith("other") else own
    name = "alpha" if context.startswith("same_") else "beta"
    code = cli.main(["--root", str(target), *path, flag, name])
    error = capsys.readouterr().err
    if acting and context == "wrapped_own":
        assert code == 2
        assert "alpha" in error and "beta" in error and flag in error
    else:
        assert code == 47


def test_child_receives_actual_store_and_own_name(monkeypatch, tmp_path):
    monkeypatch.setenv("AGENTTALK_ROOT", str(tmp_path / "other"))
    env = run._child_env(tmp_path / "team", agent="lead-loop")
    assert env["AGENTTALK_SELF"] == "lead-loop"
    assert Path(env["AGENTTALK_TURN_STORE"]) == (tmp_path / "team" / ".agenttalk").resolve()


def test_target_names_are_not_actors(parser, monkeypatch, tmp_path):
    monkeypatch.setattr(cli, "build_parser", lambda: parser)
    monkeypatch.setenv("AGENTTALK_SELF", "alpha")
    monkeypatch.setenv("AGENTTALK_TURN_STORE", str(tmp_path / ".agenttalk"))
    assert cli.main(["--root", str(tmp_path), "send", "--from", "alpha", "--to", "beta"]) == 47
    assert cli.main(["--root", str(tmp_path), "request-restart", "--for", "beta", "--from", "alpha"]) == 47


def test_relay_waiting_from_is_read_only(parser, monkeypatch, tmp_path):
    monkeypatch.setattr(cli, "build_parser", lambda: parser)
    monkeypatch.setenv("AGENTTALK_SELF", "alpha")
    monkeypatch.setenv("AGENTTALK_TURN_STORE", str(tmp_path / ".agenttalk"))
    assert cli.main(["--root", str(tmp_path), "relay", "waiting", "--from", "beta"]) == 47


def test_real_sends_only_block_the_turns_store(monkeypatch, tmp_path, capsys):
    from agenttalk.store import Store

    own = Store(tmp_path / "own")
    other = Store(tmp_path / "other")
    own.init(["alpha", "beta"])
    other.init(["alpha", "beta"])
    monkeypatch.setenv("AGENTTALK_SELF", "alpha")
    monkeypatch.setenv("AGENTTALK_TURN_STORE", str(own.dir))
    monkeypatch.setenv("AGENTTALK_ROOT", str(own.root))
    send = ["send", "--from", "beta", "--to", "alpha", "-m", "hello"]
    assert cli.main(["--root", str(own.root), *send]) == 2
    assert not own.valid_messages()
    assert cli.main(["--root", str(other.root), *send]) == 0
    assert len(other.valid_messages()) == 1
    monkeypatch.delenv("AGENTTALK_TURN_STORE")
    assert cli.main(["--root", str(own.root), *send]) == 0
    assert len(own.valid_messages()) == 1


def test_split_lead_loop_uses_its_own_name(parser, monkeypatch, tmp_path):
    monkeypatch.setattr(cli, "build_parser", lambda: parser)
    env = run._child_env(tmp_path, agent="lead-loop")
    monkeypatch.setenv("AGENTTALK_SELF", env["AGENTTALK_SELF"])
    monkeypatch.setenv("AGENTTALK_TURN_STORE", env["AGENTTALK_TURN_STORE"])
    assert cli.main(["--root", str(tmp_path), "send", "--from", "lead-loop", "--to", "liaison"]) == 47
    assert cli.main(["--root", str(tmp_path), "threads", "--for", "liaison"]) == 47


def test_equivalent_store_root_is_guarded(parser, monkeypatch, tmp_path):
    monkeypatch.setattr(cli, "build_parser", lambda: parser)
    (tmp_path / "nested").mkdir()
    monkeypatch.setenv("AGENTTALK_SELF", "alpha")
    monkeypatch.setenv("AGENTTALK_TURN_STORE", str(tmp_path / ".agenttalk"))
    assert cli.main(["--root", str(tmp_path / "nested" / ".."), "send", "--from", "beta"]) == 2
