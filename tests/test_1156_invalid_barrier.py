"""Epoch checks must not skip a barrier that fails message validation."""

import json

import pytest

from agenttalk import cli, signing
from agenttalk.store import Store


@pytest.fixture
def team(tmp_path, monkeypatch):
    root = tmp_path / "team"
    root.mkdir()
    monkeypatch.setenv("AGENTTALK_HMAC_KEY_FILE", str(tmp_path / "test.key"))
    store = Store(root)
    store.init(["alice", "bob"])
    signing.init_key(store.project_id())
    return store


def run(store, capsys, *args):
    code = cli.main(["--root", str(store.root), *args])
    captured = capsys.readouterr()
    return code, captured.out


def barrier(store):
    return store.send(
        sender="alice",
        recipient="alice",
        kind="message",
        body="barrier",
        meta={"barrier": {"version": 1, "scope": "global", "type": "epoch-bump"}},
    )


def question(store, rid="q"):
    return store.send(sender="alice", recipient="bob", kind="question", body="work", meta={"request_id": rid})


def check(store, capsys, rid="q", *, as_json=True):
    args = ["check", "--for", "bob", "--to-request", rid, "--epoch"]
    return run(store, capsys, *args, *(["--json"] if as_json else []))


def damage(store, message, fault):
    path = store.messages_dir / f"{message.id}.json"
    original = path.read_bytes()
    data = json.loads(original)
    if fault == "signature":
        data["body"] = "damaged"
    else:
        data["from" if fault == "sender" else "kind"] = "not-in-the-team" if fault == "sender" else "not-a-kind"
        data = signing.sign_message(data, signing.load_key(store.project_id()), key_id=store.project_id())
    path.write_text(json.dumps(data), encoding="utf-8")
    return path, original


@pytest.mark.parametrize("fault", ["signature", "sender", "kind"])
def test_invalid_barrier_refused_and_repair_restores_check(team, capsys, fault):
    event = barrier(team)
    question(team)
    path, original = damage(team, event, fault)
    code, output = run(team, capsys, "doctor", "--json")
    checks = json.loads(output)["checks"]
    hygiene = next(row for row in checks if row["name"] == "store_hygiene")
    assert hygiene["data"]["invalid"] == 1 and path.name in hygiene["details"]
    code, output = run(team, capsys, "prune", "--invalid", "--dry-run", "--json")
    assert code == 0 and [row["id"] for row in json.loads(output)["selected"]] == [event.id]
    before = {p.relative_to(team.dir): p.read_bytes() for p in team.dir.rglob("*") if p.is_file()}
    code, output = check(team, capsys)
    result = json.loads(output)
    assert code == 3 and result["request_id"] == "q" and result["rescind"] is None
    assert result["state"] == "unreadable" and str(path) in result["files"]
    assert "repair" in result["advice"].lower() and "barrier bump" in result["advice"]
    code, output = check(team, capsys, as_json=False)
    assert code == 3 and path.name in output and "prune --invalid" in output
    assert {p.relative_to(team.dir): p.read_bytes() for p in team.dir.rglob("*") if p.is_file()} == before
    path.write_bytes(original)
    code, output = check(team, capsys)
    result = json.loads(output)
    assert code == 0 and result["epoch"]["current_epoch"] == event.id


def test_valid_barrier_unrelated_invalid_and_no_barrier_controls(team, capsys):
    question(team)
    code, output = check(team, capsys)
    assert code == 0 and json.loads(output)["epoch"]["current_epoch"] is None
    event = barrier(team)
    question(team, "after")
    other = team.send(sender="alice", recipient="bob", kind="message", body="unrelated")
    damage(team, other, "signature")
    code, output = check(team, capsys, "after")
    assert code == 0 and json.loads(output)["epoch"]["current_epoch"] == event.id


def test_several_invalid_barriers_bump_then_prune(team, capsys):
    question(team)
    paths = [damage(team, barrier(team), fault)[0] for fault in ("sender", "kind", "signature")]
    code, output = check(team, capsys)
    assert code == 3 and set(json.loads(output)["files"]) == {str(path) for path in paths}
    assert run(team, capsys, "barrier", "bump", "--from", "alice")[0] == 0
    assert check(team, capsys)[0] == 3
    assert run(team, capsys, "prune", "--invalid")[0] == 0
    code, output = check(team, capsys)
    assert code == 3 and json.loads(output)["epoch"]["state"] == "previous-epoch"
    question(team, "new")
    assert check(team, capsys, "new")[0] == 0


def test_invalid_barrier_wins_over_unknown_request(team, capsys):
    path, _ = damage(team, barrier(team), "signature")
    code, output = check(team, capsys, "unknown")
    result = json.loads(output)
    assert code == 3 and result["request_id"] == "unknown" and str(path) in result["files"]


@pytest.mark.parametrize(
    "shape",
    [
        {"scope": "local", "version": 1, "type": "bump"},
        {"scope": "Global", "version": 1, "type": "epoch-bump"},
        {"scope": "global", "version": 1},
        {"scope": "global", "type": "bump"},
        {},
        None,
        [],
        False,
        "damaged",
    ],
)
def test_invalid_message_with_any_barrier_mark_stops(team, capsys, shape):
    question(team)
    event = barrier(team)
    path = team.messages_dir / f"{event.id}.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    data["meta"]["barrier"] = shape
    path.write_text(json.dumps(data), encoding="utf-8")
    code, output = run(team, capsys, "doctor", "--json")
    hygiene = next(row for row in json.loads(output)["checks"] if row["name"] == "store_hygiene")
    assert hygiene["data"]["invalid"] == 1 and path.name in hygiene["details"]
    code, output = run(team, capsys, "prune", "--invalid", "--dry-run", "--json")
    assert code == 0 and [row["id"] for row in json.loads(output)["selected"]] == [event.id]
    code, output = check(team, capsys)
    assert code == 3 and str(path) in json.loads(output)["files"]


@pytest.mark.parametrize("field", ["ts", "from", "body"])
def test_barrier_with_other_broken_fields_stops(team, capsys, field):
    question(team)
    event = barrier(team)
    path = team.messages_dir / f"{event.id}.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    data[field] = None
    path.write_text(json.dumps(data), encoding="utf-8")
    code, output = run(team, capsys, "doctor", "--json")
    hygiene = next(row for row in json.loads(output)["checks"] if row["name"] == "store_hygiene")
    assert hygiene["data"]["invalid"] == 1 and path.name in hygiene["details"]
    code, output = run(team, capsys, "prune", "--invalid", "--dry-run", "--json")
    assert code == 0 and [row["id"] for row in json.loads(output)["selected"]] == [event.id]
    code, output = check(team, capsys)
    assert code == 3 and str(path) in json.loads(output)["files"]


@pytest.mark.parametrize("broken", ["key", "config"])
def test_trust_failure_advice_points_to_the_affected_file(team, capsys, broken):
    question(team)
    path = signing.resolve_key_path(team.project_id()) if broken == "key" else team.config_path
    path.write_text("{", encoding="utf-8")
    code, output = check(team, capsys)
    result = json.loads(output)
    assert code == 3 and result["state"] == "unreadable"
    assert ("signing key" if broken == "key" else "config") in result["advice"].lower()
    assert "messages/" not in result["advice"]


@pytest.mark.parametrize("with_copy", [False, True], ids=["no-copy", "recovery-copy"])
@pytest.mark.parametrize("as_json", [False, True], ids=["text", "json"])
@pytest.mark.parametrize(
    "payload,expected", [(b"{", "Expecting property name"), (b"\xff", "codec can't decode")], ids=["json", "utf8"]
)
def test_damaged_config_error_names_file(team, capsys, as_json, payload, expected, with_copy):
    question(team)
    copy = team.dir / "config.json.recover"
    if with_copy:
        copy.write_bytes(team.config_path.read_bytes())
    team.config_path.write_bytes(payload)
    code, output = check(team, capsys, as_json=as_json)
    assert code == 3
    if as_json:
        result = json.loads(output)
        assert result["request_id"] == "q" and result["state"] == "unreadable" and result["rescind"] is None
        output = result["error"]
    assert str(team.config_path) in output and expected in output
    assert (copy.name in output) == with_copy
    assert team.config_path.read_bytes() == payload


def test_a_removed_barrier_mark_cannot_be_identified(team, capsys):
    question(team)
    event = barrier(team)
    path = team.messages_dir / f"{event.id}.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    del data["meta"]["barrier"]
    path.write_text(json.dumps(data), encoding="utf-8")
    code, output = check(team, capsys)
    assert code == 0 and json.loads(output)["epoch"]["current_epoch"] is None


def test_valid_message_with_a_malformed_barrier_mark_does_not_stop(team, capsys):
    question(team)
    team.send(sender="alice", recipient="bob", kind="message", body="valid", meta={"barrier": None})
    code, output = check(team, capsys)
    assert code == 0 and json.loads(output)["epoch"]["current_epoch"] is None


def test_retired_sender_barrier_remains_valid(team, capsys):
    event = barrier(team)
    question(team)
    team.retire_agent("alice")
    code, output = check(team, capsys)
    assert code == 0 and json.loads(output)["epoch"]["current_epoch"] == event.id


def test_epoch_check_reuses_the_same_message_scan(team, capsys, monkeypatch):
    event = barrier(team)
    question(team)
    path, _ = damage(team, event, "signature")
    scan = Store._scan_messages_with_paths
    calls = []

    def counted(self, *args, **kwargs):
        calls.append(1)
        return scan(self, *args, **kwargs)

    monkeypatch.setattr(Store, "_scan_messages_with_paths", counted)
    code, output = check(team, capsys)
    assert code == 3 and str(path) in json.loads(output)["files"]
    assert calls == [1]


@pytest.mark.parametrize("unavailable", ["roster", "key"])
def test_projection_cannot_hide_a_temporary_trust_failure(team, capsys, monkeypatch, unavailable):
    question(team)
    original_projection = Store._invalid_file_entries
    original_config = Store.load_config
    original_key = signing.load_key
    checking = []

    def project(self, *args, **kwargs):
        checking.append(1)
        try:
            return original_projection(self, *args, **kwargs)
        finally:
            checking.pop()

    def config(self):
        if checking and unavailable == "roster":
            raise OSError("temporary roster failure")
        return original_config(self)

    def key(*args, **kwargs):
        if checking and unavailable == "key":
            raise OSError("temporary key failure")
        return original_key(*args, **kwargs)

    monkeypatch.setattr(Store, "_invalid_file_entries", project)
    monkeypatch.setattr(Store, "load_config", config)
    monkeypatch.setattr(signing, "load_key", key)
    code, output = check(team, capsys)
    assert code == 3 and json.loads(output)["state"] == "unreadable"


def test_validation_disagreement_between_snapshot_and_projection_is_unknown(team, capsys, monkeypatch):
    question(team)
    original = signing.load_key
    calls = []

    def briefly_unavailable(*args, **kwargs):
        calls.append(1)
        if len(calls) == 1:
            raise OSError("key unavailable during snapshot")
        return original(*args, **kwargs)

    monkeypatch.setattr(signing, "load_key", briefly_unavailable)
    code, output = check(team, capsys)
    result = json.loads(output)
    assert code == 3 and result["state"] == "unreadable"
    assert "validation changed" in result["error"] and len(calls) > 1


@pytest.mark.parametrize("failure", ["roster", "key", "validation", "snapshot", "unexpected", "no-snapshot"])
def test_unavailable_validation_is_unknown_not_clean(team, capsys, monkeypatch, failure):
    barrier(team)
    question(team)
    if failure == "roster":

        def denied(self):
            raise OSError("roster unavailable")

        monkeypatch.setattr(Store, "load_config", denied)
    elif failure == "key":

        def denied(*args, **kwargs):
            raise OSError("key unavailable")

        monkeypatch.setattr(signing, "load_key", denied)
    elif failure == "validation":

        def denied(*args, **kwargs):
            raise ValueError("validation unavailable")

        monkeypatch.setattr(Store, "_invalid_file_entries", denied)
    elif failure == "snapshot":

        def denied(*args, **kwargs):
            raise ValueError("snapshot unavailable")

        monkeypatch.setattr(Store, "_epoch_history", denied)
    elif failure == "unexpected":

        def denied(*args, **kwargs):
            raise RuntimeError("unexpected validation failure")

        monkeypatch.setattr(Store, "_invalid_file_entries", denied)
    else:
        monkeypatch.setattr(Store, "_epoch_history", lambda self: [])
    code, output = check(team, capsys)
    result = json.loads(output)
    assert code == 3 and result["state"] == "unreadable"
    assert result["request_id"] == "q" and result["rescind"] is None
