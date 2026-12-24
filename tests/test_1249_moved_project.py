"""#1249: a signed project used from another folder is named as probably moved or copied, and nothing else changes.

The project's identity comes from its folder, so after a move or a copy the stored messages claim another identity.
doctor, status and hmac-init say so. The four cases of the issue's table, each also with one forged file among good
messages (a file can claim anything, so this is advice: at most a warning). A project that never moved prints what it
printed before.
"""

import json
import os
from pathlib import Path
import shutil

import pytest

from agenttalk import cli, doctor, signing
from agenttalk.store import Store

MOVED = "probably moved or copied"


@pytest.fixture(autouse=True)
def keys_home(tmp_path, monkeypatch):
    """The per-user keys folder lives in the test's own folder, on every platform; no key file is named."""
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "home"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "home"))
    monkeypatch.delenv("AGENTTALK_HMAC_KEY_FILE", raising=False)


def project(root, *, signed=True):
    store = Store(root)
    store.init(["alice", "bob"])
    if signed:
        signing.init_key(store.project_id())
    for i in range(3):
        store.send(sender="alice", recipient="bob", kind="message", body=f"m{i}")
    return store


def copied(store, tmp_path):
    """The project folder copied to a new place (a move or a restore elsewhere looks the same)."""
    shutil.copytree(store.root, tmp_path / "copy")
    return Store(tmp_path / "copy")


def forge(store, key_id="0" * 16):
    """One more message file, made from a good one, that claims another project's signature."""
    good = sorted(store.messages_dir.glob("*.json"))[0]
    record = json.loads(good.read_text(encoding="utf-8"))
    record["id"] = record["id"][:-4] + "Fake"
    record["meta"].update(
        {
            "signature": "0" * 64,
            "signature_version": signing.SIGNATURE_VERSION,
            "signature_alg": signing.SIGNATURE_ALG,
            "key_id": key_id,
            "signed_at": "2026-12-01T00:00:00Z",
        }
    )
    (store.messages_dir / f"{record['id']}.json").write_text(json.dumps(record), encoding="utf-8")


def checks(store):
    return {c.name: c for c in doctor.run(store.root).checks}


def say(capsys, store, *args):
    capsys.readouterr()
    code = cli.main(["--root", str(store.root), *args])
    out = capsys.readouterr()
    return code, out.out + out.err


def advice(found):
    """Every piece of advice doctor gives: no fix may tell a person to set messages aside or delete them."""
    return " ".join(f"{c.details} {c.fix or ''}" for c in found.values())


def no_set_aside(text):
    assert "prune --invalid --dry-run" not in text and "without --dry-run" not in text, text


# --- case 1: the original folder ------------------------------------------------------------------------------------


@pytest.mark.parametrize("signed", [True, False], ids=["signed", "unsigned"])
def test_a_project_that_never_moved_reports_as_before(tmp_path, capsys, signed):
    store = project(tmp_path / "orig", signed=signed)
    found = checks(store)
    assert found["store_hygiene"].status == "ok" and found["store_hygiene"].details == "clean"
    assert found["hmac"].status == "ok"
    assert found["hmac"].details.startswith("enabled" if signed else "disabled (no key file at ")
    code, said = say(capsys, store, "status")
    assert code == 0 and "INVALID" not in said and MOVED not in said
    assert MOVED not in advice(found)


STEPS = [  # #1271: the same steps, in the same order, as check and the lane commands
    "may have been moved or copied",
    "stop here and keep the messages",
    "close that program and look again with agenttalk doctor.",
    "repair",
    "When agenttalk doctor lists no invalid message file, nothing else is needed.",
    "first set a new reset marker",
    "agenttalk barrier bump",
    "If that fails, stop here.",
    "If it worked, run agenttalk prune --invalid",
    "ask again for work that is still wanted",
]


def assert_steps(text):
    found = [text.find(step) for step in STEPS]
    assert -1 not in found and found == sorted(found), (found, text)
    assert [line[:3] for line in text.splitlines() if line[:1].isdigit()] == ["1. ", "2. ", "3. "], text  # #1271
    assert not any(old in text for old in ["Then nothing else is needed", "stop here; then", "look again. "]), text


def test_a_broken_message_in_a_project_that_never_moved_gets_the_steps_in_the_safe_order(tmp_path, capsys):
    store = project(tmp_path / "orig")
    (store.messages_dir / "20261223-000000-000000-Bad0.json").write_text("{not json", encoding="utf-8")
    report = doctor.run(store.root)
    hygiene = {c.name: c for c in report.checks}["store_hygiene"]
    assert hygiene.status == "warn" and MOVED not in hygiene.details and MOVED not in hygiene.fix
    assert_steps(hygiene.fix)
    assert_steps(next(c for c in report.to_dict()["checks"] if c["name"] == "store_hygiene")["fix"])
    capsys.readouterr()
    cli._render_doctor_human(report)
    assert_steps(capsys.readouterr().out)


def test_one_forged_file_in_the_original_folder_is_at_most_a_warning(tmp_path, capsys):
    store = project(tmp_path / "orig")
    forge(store)
    found = checks(store)
    assert found["store_hygiene"].status == "warn" and "1 of them" in found["store_hygiene"].details
    assert found["hmac"].status == "ok"
    assert all(c.status != "error" for c in found.values() if MOVED in f"{c.details} {c.fix}")
    no_set_aside(advice(found))
    code, said = say(capsys, store, "status")
    assert code == 0 and MOVED in said
    no_set_aside(said)


# --- case 2: a copy in another folder, no key there: signing is off -------------------------------------------------


def test_a_copy_without_its_key_warns_that_signing_is_off(tmp_path):
    store = copied(project(tmp_path / "orig"), tmp_path)
    hmac = checks(store)["hmac"]
    assert hmac.status == "warn" and MOVED in hmac.details and "3 stored message(s)" in hmac.details
    assert "hmac-init" in hmac.fix
    no_set_aside(hmac.fix)


def test_one_forged_file_in_an_unsigned_project_is_at_most_a_warning(tmp_path):
    store = project(tmp_path / "orig", signed=False)
    forge(store)
    found = checks(store)
    assert found["hmac"].status == "warn" and "1 stored message(s)" in found["hmac"].details
    assert found["store_hygiene"].status == "ok"


def test_hmac_init_in_a_copy_says_earlier_messages_will_no_longer_be_shown(tmp_path, capsys):
    store = copied(project(tmp_path / "orig"), tmp_path)
    code, said = say(capsys, store, "hmac-init")
    assert code == 0 and "3 earlier message(s)" in said and "no longer be shown" in said and MOVED in said
    note = said.split("earlier message(s)")[1]
    assert "original folder" in note and "delet" not in note.lower()  # deleting the key is no recovery (round 2)
    expected = [
        f"agenttalk: HMAC key written to {signing.default_key_path(store.project_id())}",
        f"  project_id: {store.project_id()}",
    ]
    expected += (
        [
            "  reminder:   on Windows, ensure the per-user keys dir is",
            "              NOT inherited by other accounts on this box.",
        ]
        if os.name == "nt"
        else ["  file mode:  0600 (user-readable only)"]
    )
    expected += [
        "",
        "Signature enforcement is now ACTIVE for this project:",
        "  - Outbound messages from `agenttalk send` are signed automatically.",
        "  - Inbound messages without a valid signature are silently skipped",
        "    (visible in `agenttalk status` and `agenttalk doctor`).",
        "",
        f"Note: 3 earlier message(s) are signed for another folder ({doctor.MOVED_HINT}).",
        "They will no longer be shown here; the files stay as they are. To see them again, use the project",
        "from its original folder, with the key it was signed with (for example, restore its backup there).",
    ]
    assert said == "\n".join(expected) + "\n"


@pytest.mark.parametrize("failure", [OSError("cannot list messages"), ValueError("cannot parse message data")])
def test_failed_warning_scan_does_not_stop_hmac_health(tmp_path, monkeypatch, failure):
    store = project(tmp_path / "orig", signed=False)

    def unreadable(_self):
        raise failure

    monkeypatch.setattr(Store, "valid_messages", unreadable)
    assert doctor._check_hmac(store, store.root).status != "error"


@pytest.mark.parametrize("failure", [OSError("cannot list messages"), ValueError("cannot parse message data")])
def test_warning_scan_failure_does_not_break_doctor_or_status(tmp_path, capsys, monkeypatch, failure):
    store = project(tmp_path / "orig", signed=False)
    original = doctor.signed_elsewhere_unchecked

    def failed_scan(current):
        def unreadable():
            raise failure

        with monkeypatch.context() as scope:
            scope.setattr(current, "valid_messages", unreadable)
            return original(current)

    monkeypatch.setattr(doctor, "signed_elsewhere_unchecked", failed_scan)
    assert checks(store)["hmac"].status != "error"
    code, _ = say(capsys, store, "status")
    assert code == 0


@pytest.mark.parametrize("failure", [OSError("cannot list messages"), ValueError("cannot parse message data")])
def test_failed_warning_scan_does_not_stop_hmac_init(tmp_path, capsys, monkeypatch, failure):
    store = project(tmp_path / "orig", signed=False)

    def unreadable(_self):
        raise failure

    monkeypatch.setattr(Store, "valid_messages", unreadable)
    code, said = say(capsys, store, "hmac-init")
    assert code == 0 and signing.default_key_path(store.project_id()).exists()
    assert MOVED not in said


@pytest.mark.parametrize("key_id", [None, "", 123], ids=["missing", "empty", "number"])
def test_damaged_key_id_is_not_a_moved_project_and_message_is_refused(tmp_path, capsys, key_id):
    store = project(tmp_path / "orig")
    path = sorted(store.messages_dir.glob("*.json"))[0]
    record = json.loads(path.read_text(encoding="utf-8"))
    if key_id is None:
        del record["meta"]["key_id"]
    else:
        record["meta"]["key_id"] = key_id
    path.write_text(json.dumps(record), encoding="utf-8")
    assert len(store.valid_messages()) == 2
    hygiene = checks(store)["store_hygiene"]
    assert hygiene.status == "warn" and MOVED not in hygiene.details and MOVED not in (hygiene.fix or "")
    code, said = say(capsys, store, "status")
    assert code == 0 and "INVALID" in said and MOVED not in said


@pytest.mark.parametrize("key_id", ["", 123])
def test_invalid_key_id_is_not_a_moved_unsigned_project(tmp_path, key_id):
    store = project(tmp_path / "orig", signed=False)
    forge(store, key_id=key_id)
    assert checks(store)["hmac"].status == "ok"


def test_unreadable_number_in_message_does_not_stop_hmac_init(tmp_path, capsys):
    store = project(tmp_path / "orig", signed=False)
    (store.messages_dir / "20261223-000000-000000-Bad0.json").write_text(
        '{"number": ' + "1" * 5000 + "}", encoding="utf-8"
    )
    code, _ = say(capsys, store, "hmac-init")
    assert code == 0 and signing.default_key_path(store.project_id()).exists()


def unsigned_with_a_key_id(tmp_path):
    """A project that never moved and never signed, with one ordinary message that carries a key_id field: no
    signature at all. key_id is not reserved, so this is no sign of a move (Codex reviewer, round 1)."""
    store = project(tmp_path / "orig", signed=False)
    store.send(sender="bob", recipient="alice", kind="message", body="m", meta={"key_id": "0" * 16})
    return store


def test_doctor_does_not_take_a_key_id_alone_for_a_signature(tmp_path):
    hmac = checks(unsigned_with_a_key_id(tmp_path))["hmac"]
    assert hmac.status == "ok" and hmac.details.startswith("disabled (no key file at ")


def test_hmac_init_does_not_take_a_key_id_alone_for_a_signature(tmp_path, capsys):
    code, said = say(capsys, unsigned_with_a_key_id(tmp_path), "hmac-init")
    assert code == 0 and "no longer be shown" not in said and MOVED not in said


def test_hmac_init_in_a_project_that_never_signed_says_nothing_more(tmp_path, capsys):
    store = project(tmp_path / "orig", signed=False)
    code, said = say(capsys, store, "hmac-init")
    assert code == 0 and "no longer be shown" not in said and MOVED not in said


# --- cases 3 and 4: the copy with signing on, by a new key or by naming the original key ----------------------------


def signed_copy(tmp_path, monkeypatch, how):
    original = project(tmp_path / "orig")
    store = copied(original, tmp_path)
    if how == "new key":
        signing.init_key(store.project_id())
    else:  # the original key named in the setting
        monkeypatch.setenv("AGENTTALK_HMAC_KEY_FILE", str(signing.default_key_path(original.project_id())))
    return store


@pytest.mark.parametrize("forged", [False, True], ids=["copy", "copy with a forged file"])
@pytest.mark.parametrize("how", ["new key", "original key named"])
def test_a_signed_copy_says_moved_and_never_advises_setting_messages_aside(tmp_path, capsys, monkeypatch, how, forged):
    store = signed_copy(tmp_path, monkeypatch, how)
    if forged:
        store.send(sender="bob", recipient="alice", kind="message", body="new here")  # a good one, signed here
        forge(store)
    found = checks(store)
    hygiene = found["store_hygiene"]
    assert hygiene.status == "warn" and MOVED in hygiene.details
    assert f"{4 if forged else 3} of them" in hygiene.details
    assert "original folder" in hygiene.fix
    assert found["hmac"].status == "ok"
    no_set_aside(advice(found))
    code, said = say(capsys, store, "status")
    assert code == 0 and MOVED in said and "original folder" in said
    assert said.count("to see them again") + said.count("To see them again") == 1
    no_set_aside(said)


@pytest.mark.parametrize("how", ["new key", "original key named"])
def test_threads_and_sync_in_a_signed_copy_keep_their_exit_codes(tmp_path, capsys, monkeypatch, how):
    store = signed_copy(tmp_path, monkeypatch, how)
    assert say(capsys, store, "threads", "--for", "bob")[0] == 0
    code, said = say(capsys, store, "sync", "--for", "bob")
    assert code == 0 and MOVED not in said


def test_no_message_file_is_moved_or_changed(tmp_path, monkeypatch, capsys):
    store = signed_copy(tmp_path, monkeypatch, "new key")
    before = {p.name: p.read_bytes() for p in store.messages_dir.iterdir()}
    checks(store)
    say(capsys, store, "status")
    assert {p.name: p.read_bytes() for p in store.messages_dir.iterdir()} == before
    assert not (store.dir / "quarantine").exists()
    assert Path(store.root).is_dir()
