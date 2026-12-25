"""Lane commands must not treat a barrier that fails validation as if it were not there (#1186)."""

import json
import subprocess

import pytest

from agenttalk import cli, lanes, signing
from agenttalk.store import Store

CODE = "epoch_unreadable"
FAULTS = ["signature", "sender", "kind", "torn"]


def git(root, *args):
    return subprocess.run(
        ["git", "-C", str(root), *args], capture_output=True, text=True, encoding="utf-8", check=True
    ).stdout.strip()


class Lane:
    """One advisory lane with one commit to deliver, in a throwaway store and repository."""

    def __init__(self, root, capsys):
        self.root, self.capsys = root, capsys
        git(root, "init", "-q")
        git(root, "config", "user.email", "t@example.invalid")
        git(root, "config", "user.name", "t")
        (root / ".gitignore").write_text(".agenttalk/\n", encoding="utf-8")
        (root / "src/core").mkdir(parents=True)
        self.commit("base\n")
        self.store = Store(root)
        self.store.init(["lead", "dev"])
        self.store.set_role("lead", "lead")
        signing.init_key(self.store.project_id())
        core = {"title": "Core", "owners": {"agents": ["dev"]}, "owned_globs": ["src/core/**"]}
        (self.store.dir / "domains.json").write_text(
            json.dumps({"schema_version": 1, "domains": {"core": core}, "shared_paths": []}), encoding="utf-8"
        )
        self.assign("l1", "src/core")
        self.head = self.commit("base\nchange\n")

    def commit(self, text):
        (self.root / "src/core/a.py").write_text(text, encoding="utf-8")
        git(self.root, "add", "-A")
        git(self.root, "commit", "-q", "-m", "change")
        return git(self.root, "rev-parse", "HEAD")

    def run(self, *args):
        self.capsys.readouterr()
        code = cli.main(["--root", str(self.root), *args])
        captured = self.capsys.readouterr()
        return code, captured.out + captured.err

    def assign(self, lane_id, path):
        code, output = self.run(
            "lane", "assign", "--id", lane_id, "--from", "lead", "--assignee", "dev", "--domain", "core",
            "--base", git(self.root, "rev-parse", "HEAD"), "--target", git(self.root, "branch", "--show-current"),
            "--path", path, "--advisory", "--no-worktree", "--worktree-waiver-reason", "test",
        )  # fmt: skip
        assert code == 0, output

    def check(self, *args):
        return self.run("lane", "check", "--id", "l1", "--head", self.head, *args)

    def deliver(self):
        return self.run("lane", "deliver", "--id", "l1", "--from", "dev", "--head", self.head)

    def status(self, *args):
        return self.run("lane", "status", *args)

    def barrier(self):
        code, output = self.run("barrier", "bump", "--from", "lead", "--json")
        assert code == 0, output
        return self.store.messages_dir / f"{json.loads(output)['epoch']}.json"

    def row(self):
        return lanes.load_lanes(self.store)["lanes"]["l1"]

    def committed(self):
        return sorted((self.store.dir / "lane-deliveries").glob("*.json"))

    def assert_not_delivered(self):
        assert self.row()["status"] == lanes.STATUS_ACTIVE and self.committed() == []


@pytest.fixture
def lane(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("AGENTTALK_HMAC_KEY_FILE", str(tmp_path / "test.key"))
    root = tmp_path / "team"
    root.mkdir()
    return Lane(root, capsys)


def damage(store, path, fault):
    original = path.read_bytes()
    if fault == "torn":
        path.write_bytes(original[: len(original) // 2])
        return original
    data = json.loads(original)
    if fault == "signature":
        data["body"] = "damaged"
    else:
        data["from" if fault == "sender" else "kind"] = "not-in-the-team" if fault == "sender" else "not-a-kind"
        data = signing.sign_message(data, signing.load_key(store.project_id()), key_id=store.project_id())
    path.write_text(json.dumps(data), encoding="utf-8")
    return original


def break_key(store):
    path = signing.resolve_key_path(store.project_id())
    original = path.read_bytes()
    path.write_text("{", encoding="utf-8")
    return path, original


@pytest.mark.parametrize("command", ["check", "deliver"])
@pytest.mark.parametrize("fault", FAULTS)
def test_an_invalid_barrier_holds_the_lane_until_it_is_repaired(lane, fault, command):
    path = lane.barrier()
    code, output = getattr(lane, command)()
    assert code == 3 and "HOLD[stale_epoch]" in output and CODE not in output  # the valid barrier: ordinary STALE
    original = damage(lane.store, path, fault)
    code, output = getattr(lane, command)()
    assert code == 3 and output.count("HOLD[") == 1 and f"HOLD[{CODE}]" in output
    assert path.name in output and "barrier bump" in output and "prune --invalid" in output
    lane.assert_not_delivered()
    path.write_bytes(original)
    code, output = getattr(lane, command)()
    assert code == 3 and "HOLD[stale_epoch]" in output and CODE not in output
    assert lane.run("lane", "restamp", "--id", "l1", "--from", "lead", "--reason", "reviewed")[0] == 0
    assert getattr(lane, command)()[0] == 0


def test_check_json_names_every_invalid_barrier(lane):
    paths = [lane.barrier() for _ in range(2)]
    for path in paths:
        damage(lane.store, path, "signature")
    code, output = lane.check("--json")
    result = json.loads(output)
    assert code == 3 and set(result) == {"verdict", "holds", "ok", "target_moved", "merge"}
    assert [hold["code"] for hold in result["holds"]] == [CODE]
    assert all(str(path) in result["holds"][0]["detail"] for path in paths)


def test_bump_then_prune_then_restamp_releases_the_lane(lane):
    damage(lane.store, lane.barrier(), "signature")
    lane.barrier()
    assert f"HOLD[{CODE}]" in lane.check()[1]
    assert lane.run("prune", "--invalid")[0] == 0
    code, output = lane.check()
    assert code == 3 and "HOLD[stale_epoch]" in output and CODE not in output
    assert lane.run("lane", "restamp", "--id", "l1", "--from", "lead", "--reason", "reviewed")[0] == 0
    assert lane.deliver()[0] == 0


def test_an_invalid_message_without_a_barrier_mark_does_not_hold(lane):
    message = lane.store.send(sender="lead", recipient="dev", kind="message", body="unrelated")
    damage(lane.store, lane.store.messages_dir / f"{message.id}.json", "signature")
    assert lane.check()[0] == 0
    assert "HOLD" not in lane.status()[1]
    assert lane.deliver()[0] == 0


@pytest.mark.parametrize("command", ["check", "deliver"])
def test_unavailable_validation_holds_the_lane(lane, command):
    path, original = break_key(lane.store)
    code, output = getattr(lane, command)()
    assert code == 3 and "HOLD" in output and "cannot be checked" in output and "doctor" in output
    lane.assert_not_delivered()
    path.write_bytes(original)
    assert getattr(lane, command)()[0] == 0


# The three looks of `lane deliver` after its verdict: during the evaluation, before the first save, after that save.
WINDOWS = {
    "evaluated": (lanes, "compute_verdict"),
    "prepared": (lanes, "write_prepared_delivery_artifact"),
    "saved": (cli, "_lane_prepare_publication"),
}


def once_at(monkeypatch, window, action):
    owner, name = WINDOWS[window]
    real, reached = getattr(owner, name), []

    def wrapped(*args, **kwargs):
        if reached:
            return real(*args, **kwargs)
        reached.append(window)
        if window == "saved":
            action()
            return real(*args, **kwargs)
        result = real(*args, **kwargs)
        action()
        return result

    monkeypatch.setattr(owner, name, wrapped)
    return reached


def raise_damaged_barrier(store, fault):
    event = store.send(
        sender="lead", recipient="lead", kind="message", body="barrier",
        meta={"barrier": {"version": 1, "scope": "global", "type": "epoch-bump"}},
    )  # fmt: skip
    damage(store, store.messages_dir / f"{event.id}.json", fault)


# The look that stops the delivery: the first two come before anything is saved.
STOPPED_BY = {"evaluated": "changed during evaluation", "prepared": "CAS refused", "saved": "at the delivery boundary"}


@pytest.mark.parametrize("window", list(WINDOWS))
@pytest.mark.parametrize("fault", FAULTS)
def test_a_barrier_raised_and_damaged_during_deliver_stops_it(lane, monkeypatch, window, fault):
    reached = once_at(monkeypatch, window, lambda: raise_damaged_barrier(lane.store, fault))
    code, output = lane.deliver()
    assert reached == [window] and code == 3 and STOPPED_BY[window] in output
    lane.assert_not_delivered()
    code, output = lane.deliver()
    assert code == 3 and f"HOLD[{CODE}]" in output


@pytest.mark.parametrize("fault", FAULTS)
def test_a_barrier_damaged_after_the_last_evaluation_stops_the_delivery(lane, monkeypatch, fault):
    # No verdict is worked out after this moment, so only the fingerprint can see the damage.
    last, calls, real = 4, [], lanes.compute_verdict

    def evaluated(*args, **kwargs):
        verdict = real(*args, **kwargs)
        calls.append(verdict["verdict"])
        if len(calls) == last:
            raise_damaged_barrier(lane.store, fault)
        return verdict

    monkeypatch.setattr(lanes, "compute_verdict", evaluated)
    code, output = lane.deliver()
    assert calls == ["GO"] * last, "the number of evaluations in one delivery changed: damage after the last one"
    assert code == 3 and STOPPED_BY["saved"] in output
    lane.assert_not_delivered()


@pytest.mark.parametrize("window", list(WINDOWS))
def test_validation_lost_during_deliver_publishes_nothing_and_can_be_retried(lane, monkeypatch, window):
    lost = []
    reached = once_at(monkeypatch, window, lambda: lost.append(break_key(lane.store)))
    code, output = lane.deliver()
    assert reached == [window] and "cannot be checked" in output and lane.committed() == []
    assert not any((lane.store.dir / "lane-deliveries").rglob("*.json")) or window == "saved"
    if window == "saved":  # the first save is done: the delivery is kept for a retry, as for any other read failure
        assert code == 2 and lanes.delivery_recovery_required(lane.row())
    else:
        assert code == 3 and "HOLD" in output
        lane.assert_not_delivered()
    path, original = lost[0]
    path.write_bytes(original)
    assert lane.deliver()[0] == 0 and len(lane.committed()) == 1


@pytest.mark.parametrize("problem", ["barrier", "key"])
def test_status_marks_the_lanes_and_keeps_its_exit_code_and_json(lane, problem):
    lane.barrier()
    lane.run("lane", "restamp", "--id", "l1", "--from", "lead", "--reason", "reviewed")
    clean, clean_json = lane.status(), lane.status("--json")
    assert clean[0] == 0 and "HOLD" not in clean[1] and "STALE" not in clean[1]
    if problem == "barrier":
        path = lane.barrier()
        damage(lane.store, path, "signature")
    else:
        path, _ = break_key(lane.store)
    code, output = lane.status()
    line = next(row for row in output.splitlines() if row.startswith("  l1:"))
    assert code == 0 and f" HOLD[{CODE}]" in line and "STALE" not in line
    assert (path.name in output) if problem == "barrier" else ("cannot be checked" in output)
    assert lane.status("--json") == clean_json


def test_the_delivery_fingerprint_is_unchanged_without_damage(lane):
    # A delivery saved by an earlier version carries this token: it must still match after an update.
    assert lanes._barrier_evidence_token(lane.store) == {"current_epoch": None}
    path = lane.barrier()
    assert lanes._barrier_evidence_token(lane.store) == {
        "current_epoch": path.stem, "message": lanes._content_token(path),
    }  # fmt: skip


# --- #1271: the steps after a damaged barrier, in the same safe order as check and doctor ----------------------------

STEPS = [
    "may have been moved or copied",
    "stop here and keep the messages",
    "close that program and look again with agenttalk doctor.",
    "repair",
    "When agenttalk doctor lists no invalid message file, nothing else is needed.",
    "first set a new reset marker",
    "agenttalk barrier bump",
    "If that fails, stop here.",
    "If it worked, run agenttalk prune --invalid",
    "review and restamp the lane",
]


def assert_steps(text):
    """Also each step on its own line, and nothing that lets a reader skip the new marker (#1271 round 2)."""
    found = [text.find(step) for step in STEPS]
    assert -1 not in found and found == sorted(found), (found, text)
    assert [line[:3] for line in text.splitlines() if line[:1].isdigit()] == ["1. ", "2. ", "3. "], text
    assert "newest good reset marker" not in text and "needs no new marker" not in text, text
    assert not any(old in text for old in ["Then nothing else is needed", "stop here; then", "look again. "]), text


def said(lane, command):
    if command == "check-json":
        code, output = lane.check("--json")
        result = json.loads(output)
        assert set(result) == {"verdict", "holds", "ok", "target_moved", "merge"}
        [hold] = result["holds"]
        return code, f"{hold['code']}: {hold['detail']}"
    return getattr(lane, command)()


@pytest.mark.parametrize("newer_good_marker", [False, True], ids=["no-other-marker", "a-newer-good-marker"])
@pytest.mark.parametrize("command", ["check", "check-json", "deliver", "status"])
def test_every_lane_command_gives_the_steps_in_the_safe_order(lane, command, newer_good_marker):
    damage(lane.store, lane.barrier(), "signature")
    if newer_good_marker:  # #1271 round 2: a newer good marker changes nothing: the new marker is still step 3
        lane.barrier()
    code, output = said(lane, command)
    assert code == (0 if command == "status" else 3) and CODE in output
    assert_steps(output)
    lane.assert_not_delivered()
