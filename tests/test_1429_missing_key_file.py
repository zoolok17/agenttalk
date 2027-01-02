"""A named signing file is required even when the default file exists."""

import json

import pytest

from agenttalk import cli, signing
from agenttalk.store import Store


SETTING = "AGENTTALK_HMAC_KEY_FILE"


@pytest.fixture
def team(tmp_path, signing_home):
    store = Store(tmp_path / "team")
    store.init(["alpha", "beta"])
    return store


def run(team, *args):
    return cli.main(["--root", str(team.root), *args])


@pytest.mark.parametrize("args", [
    ("send", "--from", "beta", "--to", "alpha", "-m", "hello"),
    ("reply", "--from", "beta", "-m", "hello"),
    ("recv", "--for", "beta", "--ack", "--limit", "1"),
    ("drain", "--for", "beta", "--limit", "1"),
    ("wait", "--for", "beta", "--timeout", "1"),
    ("tail", "--from-start", "--timeout", "0.1"),
    ("checkpoint", "save", "--for", "beta"),
    ("threads", "--for", "beta"),
    ("status",),
    ("reset",),
])
def test_typo_stops_messages_and_leaves_the_inbox_alone(team, monkeypatch, capsys, args):
    first = team.send(sender="alpha", recipient="beta", body="seen")
    team.advance_cursor("beta", first.id)
    team.send(sender="alpha", recipient="beta", body="unsigned and unread")
    key = signing.init_key(team.project_id())
    missing = key.with_suffix(".kye")
    monkeypatch.setenv(SETTING, str(missing))
    before = set(team.messages_dir.iterdir())

    code = run(team, *args)
    out, err = capsys.readouterr()

    assert set(team.messages_dir.iterdir()) == before
    assert team.cursor("beta") == first.id
    assert "unsigned and unread" not in out + err
    assert code == 2
    assert str(missing) in err and SETTING in err and "hmac-init" in err


def test_wrapper_stops_before_delivery_if_the_named_file_disappears(team, tmp_path, monkeypatch):
    from agenttalk.wrapper import recv_api

    monkeypatch.setenv(SETTING, str(tmp_path / "wrapper.key"))
    key = signing.init_key(team.project_id())
    team.send(sender="alpha", recipient="beta", body="still waiting")
    key.unlink()
    with pytest.raises(FileNotFoundError, match=SETTING):
        recv_api.next_record(team, "beta")
    assert team.cursor("beta") == ""


def test_doctor_reports_missing_key_as_an_error(team, tmp_path, monkeypatch, capsys):
    missing = tmp_path / "absent.key"
    monkeypatch.setenv(SETTING, str(missing))
    code = run(team, "doctor", "--json")
    report = json.loads(capsys.readouterr().out)
    check = next(c for c in report["checks"] if c["name"] == "hmac")
    assert check["status"] == "error" and code == 2
    assert str(missing) in check["details"] and SETTING in check["details"]
    assert "hmac-init" in check["details"]


def test_hmac_init_creates_the_named_file_and_restores_sending(team, tmp_path, monkeypatch, capsys):
    key = tmp_path / "new" / "signing.key"
    monkeypatch.setenv(SETTING, str(key))
    send = ("send", "--from", "alpha", "--to", "beta", "-m", "hello")
    refused = run(team, *send)
    assert run(team, "hmac-init") == 0 and key.is_file()
    assert "To disable enforcement" not in capsys.readouterr().out
    assert run(team, *send) == 0
    assert refused == 2
    message, = team.messages_for("beta")
    assert message.meta["signature"]


def test_relative_key_names_the_folder_where_the_command_ran(team, tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv(SETTING, "relative.key")
    assert run(team, "hmac-init") == 0
    capsys.readouterr()
    monkeypatch.chdir(team.root)
    code = run(team, "send", "--from", "alpha", "--to", "beta", "-m", "hello")
    assert code == 2
    assert str(team.root / "relative.key") in capsys.readouterr().err
    assert not list(team.messages_dir.iterdir())


@pytest.mark.parametrize("setting", [None, ""])
def test_default_file_remains_optional_until_created(team, monkeypatch, setting):
    if setting is not None:
        monkeypatch.setenv(SETTING, setting)
    early = team.send(sender="alpha", recipient="beta", body="before")
    assert "signature" not in early.meta
    signing.init_key(team.project_id())
    late = team.send(sender="alpha", recipient="beta", body="after")
    assert late.meta["signature"]
    assert [m.id for m in team.messages_for("beta")] == [late.id]


def test_missing_key_explains_safe_choices_before_creating_a_key(team, tmp_path, monkeypatch, capsys):
    monkeypatch.setenv(SETTING, str(tmp_path / "wrong.kye"))
    assert run(team, "status") == 2
    err = capsys.readouterr().err
    assert err.index("Correct the path") < err.index("remove " + SETTING) < err.index("hmac-init")
    assert "only if your key is there; without one, messages are no longer signed" in err
    assert "default" in err and "NEW key" in err and "signed with the old key" in err and "cannot" in err


@pytest.mark.parametrize("flags", [(), ("--force",)])
def test_new_key_counts_only_mismatched_signatures_and_explains_recovery(team, tmp_path, monkeypatch, capsys, flags):
    team.send(sender="alpha", recipient="beta", body="unsigned")
    monkeypatch.setenv(SETTING, str(tmp_path / "team.key"))
    original = signing.init_key(team.project_id())
    signed = [team.send(sender="alpha", recipient="beta", body=text) for text in ("first", "second")]
    typo = original.with_suffix(".kye")
    monkeypatch.setenv(SETTING, str(typo))
    assert run(team, "hmac-init", *flags) == 0
    out = capsys.readouterr().out
    assert ("New key hides 2 signed message(s). Wrong path? Then move the new file to a safe place "
            "and correct the setting. Do not delete it: messages signed with it need it.") in out
    assert "moved or copied" not in out
    assert not team.messages_for("beta")
    later = team.send(sender="alpha", recipient="beta", body="third")
    kept = typo.rename(tmp_path / "saved.key")
    monkeypatch.setenv(SETTING, str(original))
    assert [m.id for m in team.messages_for("beta")] == [m.id for m in signed]
    monkeypatch.setenv(SETTING, str(kept))
    assert [m.id for m in team.messages_for("beta")] == [later.id]


def test_default_key_warning_does_not_suggest_correcting_a_setting(team, capsys):
    original = signing.init_key(team.project_id())
    team.send(sender="alpha", recipient="beta", body="first")
    original.rename(original.with_suffix(".saved"))
    assert run(team, "hmac-init") == 0
    out = capsys.readouterr().out
    assert "New key hides 1 signed message(s)." in out.splitlines()
    assert "Wrong path?" not in out and "correct the setting" not in out and "delete" not in out


def test_doctor_stops_before_history_and_explains_how_to_finish(team, tmp_path, monkeypatch, capsys):
    from agenttalk import doctor

    monkeypatch.setenv(SETTING, str(tmp_path / "missing.key"))
    monkeypatch.setattr(doctor, "_read_history", lambda store: pytest.fail("read history without a key"))
    assert run(team, "doctor", "--json") == 2
    last = json.loads(capsys.readouterr().out)["checks"][-1]
    assert last["name"] == "hmac" and last["status"] == "error"
    assert "checks" in last["fix"] and "rerun doctor" in last["fix"]


@pytest.fixture
def launch(team, monkeypatch):
    from agenttalk.wrapper import run as wrapper

    monkeypatch.setattr(wrapper, "preflight_launch_runtime",
                        lambda argv, *_: wrapper.LaunchPreflightResult(list(argv)))

    def start(stand_in):
        monkeypatch.setattr(cli, "_wrap_loop_mode", stand_in)
        return run(team, "wrap", "--for", "beta", "--cli", "codex", "--loop", "--", "stand-in", "exec")

    return start


def test_launch_holds_before_reading_and_clears_after_repair(team, tmp_path, monkeypatch, launch, capsys):
    missing = tmp_path / "team.kye"
    monkeypatch.setenv(SETTING, str(missing))
    assert launch(lambda *_a, **_kw: pytest.fail("entered loop without a key")) == 1
    hold = team.read_config_blocked_hold("beta")
    assert str(missing) in hold["summary"] and SETTING in hold["summary"]
    assert ("For an agent that the supervisor starts, correct the setting where the supervisor gets it "
            "and restart the supervisor, or put the key file at that path. Then ask for a restart of the agent."
            in hold["summary"])
    assert hold["summary"] in capsys.readouterr().err
    monkeypatch.setenv(SETTING, str(tmp_path / "team.key"))
    signing.init_key(team.project_id())
    assert launch(lambda *_a, **_kw: 0) == 0
    assert team.read_config_blocked_hold("beta") is None


def test_key_lost_during_delivery_holds_on_next_start(team, tmp_path, monkeypatch, launch):
    from agenttalk.wrapper import recv_api

    monkeypatch.setenv(SETTING, str(tmp_path / "team.key"))
    key = signing.init_key(team.project_id())
    team.send(sender="alpha", recipient="beta", body="still waiting")

    def lose_key(store, agent, **kwargs):
        key.unlink()
        recv_api.next_record(store, agent)
        pytest.fail("read succeeded without a key")

    assert launch(lose_key) == 2
    assert team.cursor("beta") == ""
    assert launch(lambda *_a, **_kw: pytest.fail("restarted without a key")) == 1
    assert str(key) in team.read_config_blocked_hold("beta")["summary"]
