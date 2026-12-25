"""#1298: what compact says about a damaged reset marker, followed, never brings old work back.

Each case is a throwaway project with an order sent before a reset marker that is then damaged. The test runs
compact, does what its advice says, and asks whether the order counts as current again.
"""

import json
import shutil
import time

import pytest

from agenttalk import cli, signing
from agenttalk.cli import main
from agenttalk.store import Store

CASES = ["torn_marker", "refused_marker", "moved_project"]
FORMS = [[], ["--dry-run"], ["--json"]]


@pytest.fixture(autouse=True)
def keys_home(tmp_path, monkeypatch):
    """The per-user keys folder lives in the test's own folder, on every platform; no key file is named."""
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "home"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "home"))
    monkeypatch.delenv("AGENTTALK_HMAC_KEY_FILE", raising=False)
    monkeypatch.delenv("AGENTTALK_ROOT", raising=False)


def run(capsys, store, *args):
    capsys.readouterr()
    code = main(["--root", str(store.root), *args])
    out = capsys.readouterr()
    return code, out.out


def marker(capsys, store, sender):
    code, out = run(capsys, store, "barrier", "bump", "--from", sender, "--json")
    assert code == 0, out
    return json.loads(out)["epoch"]


def project(tmp_path, capsys, case):
    """A store where the order ``q`` was sent before a reset marker that is now damaged."""
    store = Store(tmp_path / "orig")
    store.init(["alice", "bob", "carol"])
    if case == "moved_project":
        signing.init_key(store.project_id())
    for name in ("alice", "carol"):
        store.set_role(name, "lead")
    marker(capsys, store, "alice")                       # an older, good one: compact may name it
    store.send(sender="alice", recipient="bob", kind="question", body="old work", meta={"request_id": "q"})
    newest = marker(capsys, store, "carol")
    later = store.send(sender="alice", recipient="bob", kind="message", body="after").id
    store.advance_cursor("bob", later)
    store.advance_cursor("alice", later)
    store.advance_cursor("carol", later)
    if case == "torn_marker":
        (store.messages_dir / f"{newest}.json").write_bytes(b"{")
    elif case == "refused_marker":                       # readable, but its sender is no longer in the team
        config = json.loads(store.config_path.read_text(encoding="utf-8"))
        config["agents"].remove("carol")
        config.get("roles", {}).pop("carol", None)
        store.config_path.write_text(json.dumps(config), encoding="utf-8")
    else:
        shutil.copytree(store.root, tmp_path / "copy")
        store = Store(tmp_path / "copy")
        signing.init_key(store.project_id())             # signing is on in the new place too
    return store


def follow(capsys, store, case, text):
    """Do what the text says, as far as it can be done: a torn or refused marker cannot be repaired."""
    if case == "moved_project" and "may have been moved or copied, stop here" in text:
        return
    if "prune --invalid" not in text:
        return
    bump = text.find("agenttalk barrier bump")
    if 0 <= bump < text.find("run agenttalk prune --invalid"):
        marker(capsys, store, "alice")
    run(capsys, store, "prune", "--invalid")


@pytest.mark.parametrize("form", FORMS, ids=["text", "dry-run", "json"])
@pytest.mark.parametrize("case", CASES)
def test_following_compacts_advice_never_makes_the_old_order_current(tmp_path, capsys, case, form):
    store = project(tmp_path, capsys, case)
    before = sorted(p.name for p in store.messages_dir.glob("*.json"))

    code, out = run(capsys, store, "compact", "--keep-count", "0", "--keep-age-days", "0", *form)

    assert code == 0, out
    text = out
    if "--json" in form:
        payload = json.loads(out)
        text = payload["reason"] + " " + " ".join(row["text"] for row in payload["held"])
    follow(capsys, store, case, text)
    stops, out = run(capsys, store, "check", "--epoch", "--for", "bob", "--to-request", "q", "--json")
    assert stops == 3, out                               # 0 would mean: act on the old order
    assert "agenttalk barrier bump" in text, text
    assert "nothing to do" not in text.lower(), text
    if case == "moved_project":
        assert sorted(p.name for p in store.messages_dir.glob("*.json")) == before


def test_a_project_with_good_markers_still_hears_that_nothing_needs_doing(tmp_path, capsys):
    store = Store(tmp_path)
    store.init(["alice", "bob"])
    store.set_role("alice", "lead")
    mark = marker(capsys, store, "alice")
    later = store.send(sender="alice", recipient="bob", kind="message", body="after").id
    store.advance_cursor("bob", later)
    store.advance_cursor("alice", later)

    code, out = run(capsys, store, "compact", "--keep-count", "0", "--keep-age-days", "0", "--dry-run")

    assert code == 0 and "barrier bump" not in out, out
    assert f"the current barrier (message {mark}) and everything after it are kept on purpose: nothing to do." in out


@pytest.mark.parametrize("torn", [False, True], ids=["markers_only", "and_a_torn_message"])
def test_a_look_that_fails_is_not_taken_as_nothing_damaged(tmp_path, capsys, monkeypatch, torn):
    """A good older marker, a newer one from a removed sender, and the store changing while compact looks."""
    store = project(tmp_path, capsys, "refused_marker")
    if torn:
        damaged = store.send(sender="alice", recipient="bob", kind="message", body="x").id + ".json"
        (store.messages_dir / damaged).write_bytes(b"{")
    args = ("compact", "--keep-count", "0", "--keep-age-days", "0", "--dry-run", "--json")
    usual = json.loads(run(capsys, store, *args)[1])
    with monkeypatch.context() as changing:
        changing.setattr(Store, "_invalid_file_entries", lambda self, **kwargs: [])   # disagrees with the history read
        with pytest.raises(ValueError, match="changed during inspection"):
            store._epoch_history_and_invalid_barriers()
        code, out = run(capsys, store, *args)
        payload = json.loads(out)
        text_code, text = run(capsys, store, *args[:-1])
        config = json.loads(store.config_path.read_text(encoding="utf-8"))
        config["compact"] = {"enabled": True, "trigger_threshold": 1, "keep_count": 0, "keep_age_days": 0}
        store.config_path.write_text(json.dumps(config), encoding="utf-8")
        capsys.readouterr()
        cli._maybe_auto_compact(store, now_epoch=time.time())
        warning = capsys.readouterr().err

    assert code == 0 and text_code == 0 and payload["held"] == []
    assert payload["archived_ids"] == usual["archived_ids"]
    for said in (payload["reason"], text, warning):
        assert "the reset markers could not be checked; run agenttalk doctor." in said
        assert "nothing to do" not in said.lower()
        if torn:                                         # both happened: the known file and its steps come first
            assert said.index(damaged) < said.index("agenttalk barrier bump") < said.index("could not be checked")
    assert len(warning.splitlines()) == 1
    assert run(capsys, store, "check", "--epoch", "--for", "bob", "--to-request", "q")[0] == 3
