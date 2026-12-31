"""#1215: one `doctor` run reads every message file four times, not six.

`store_hygiene` and `hmac` now share one read. What doctor prints does not change: each case is compared with a run
where the shared read hands nothing over, so that both checks read for themselves.
"""

import json
import os
import shutil
import sys

import pytest

from agenttalk import cli, doctor, signing
from agenttalk.store import Store

_opened: list[str] | None = None


def _note_open(event, args):
    if _opened is not None and event == "open" and isinstance(args[0], str):
        _opened.append(args[0])


sys.addaudithook(_note_open)  # an audit hook cannot be removed, so it is added once and only counts when asked


@pytest.fixture(autouse=True)
def keys_home(tmp_path, monkeypatch):
    """The per-user keys folder lives in the test's own folder, on every platform; no key file is named."""
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "home"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "home"))
    monkeypatch.delenv("AGENTTALK_HMAC_KEY_FILE", raising=False)


def project(root, *, signed=False):
    store = Store(root)
    store.init(["lead", "alpha", "bob"])
    store.set_operator_facing("lead")
    if signed:
        signing.init_key(store.project_id())
    for i in range(3):
        store.send(sender="lead", recipient="alpha", kind="question", body=f"q{i}", meta={"request_id": f"q-{i}"})
    store.send(sender="lead", recipient="bob", kind="rescind", body="stop", meta={"request_id": "q-0"})
    return store


def damaged(tmp_path):
    store = project(tmp_path / "p")
    first = sorted(store.messages_dir.glob("*.json"))[0]
    first.write_text(first.read_text(encoding="utf-8")[:40], encoding="utf-8")
    return store, "store_hygiene", "INVALID message file"


def idless(tmp_path):
    store = project(tmp_path / "p")
    last = sorted(store.messages_dir.glob("*.json"))[-1]
    record = json.loads(last.read_text(encoding="utf-8"))
    del record["meta"]["request_id"]
    last.write_text(json.dumps(record), encoding="utf-8")
    return store, "store_hygiene", "without a request id"


def healthy(tmp_path):
    return project(tmp_path / "p"), "store_hygiene", "clean"


def moved(tmp_path):
    """A signed project copied to another folder, where no key exists yet."""
    shutil.copytree(project(tmp_path / "p", signed=True).root, tmp_path / "copy")
    return Store(tmp_path / "copy"), "hmac", "probably moved or copied"


def moved_with_new_key(tmp_path):
    """The same, after a key was made for the new folder: the old messages no longer pass."""
    store = moved(tmp_path)[0]
    signing.init_key(store.project_id())
    return store, "store_hygiene", "probably moved or copied"


def printed(capsys, store):
    """Everything `doctor` prints, as text and as JSON, with the exit codes."""
    out = []
    for args in (["doctor"], ["doctor", "--json"]):
        capsys.readouterr()
        code = cli.main(["--root", str(store.root), *args])
        captured = capsys.readouterr()
        out.append((code, captured.out, captured.err))
    return out


def assert_without_shared_history(expected, actual):
    """The unopened check cannot decide without the shared history; all other checks still match."""
    expected_report, actual_report = (json.loads(output[1][1]) for output in (expected, actual))
    unknown = next(check for check in actual_report["checks"] if check["name"] == "unopened_requests")
    assert unknown["status"] == "warn"
    assert unknown["details"] == "unknown: the message history could not be read completely; see store_hygiene."
    assert unknown["fix"] == "Check the store_hygiene line."
    for report in (expected_report, actual_report):
        report["checks"] = [check for check in report["checks"] if check["name"] != "unopened_requests"]
        report.pop("overall")  # The extra warning can change the overall result.
    assert actual_report == expected_report
    for (expected_code, expected_text, expected_err), (actual_code, actual_text, actual_err) in zip(
        expected, actual, strict=True
    ):
        assert actual_code == expected_code
        assert actual_err == expected_err
        if expected_text.lstrip().startswith("{"):
            continue  # Compared as structured JSON above.

        def without_unopened(text):
            lines = text.splitlines()
            for index, line in enumerate(lines):
                if "] unopened_requests " in line:
                    del lines[index : index + 2]  # Its warning and fix are the only expected differences.
                    break
            return [line for line in lines if not line.startswith("overall:")]

        assert without_unopened(actual_text) == without_unopened(expected_text)


def reads_of_each_message(store):
    """How many times one doctor run opened each message file."""
    global _opened
    _opened = []
    try:
        doctor.run(store.root)
        opened = list(_opened)
    finally:
        _opened = None
    folder = os.path.normcase(str(store.messages_dir))
    names = [p for p in os.listdir(folder) if p.endswith(".json")]
    paths = [os.path.normcase(path) for path in opened]
    return {name: paths.count(os.path.join(folder, os.path.normcase(name))) for name in names}


@pytest.mark.parametrize("signed", [False, True], ids=["unsigned", "signed"])
def test_one_doctor_run_reads_each_message_four_times(tmp_path, signed):
    store = project(tmp_path / "p", signed=signed)
    assert set(reads_of_each_message(store).values()) == {4}


@pytest.mark.parametrize("case", [healthy, damaged, idless, moved, moved_with_new_key])
def test_doctor_prints_the_same_as_with_one_read_per_check(tmp_path, capsys, monkeypatch, case):
    store, check, words = case(tmp_path)
    shared = printed(capsys, store)
    found = next(c for c in json.loads(shared[1][1])["checks"] if c["name"] == check)
    assert words in found["details"]  # the case really is the state it is named for
    monkeypatch.setattr(doctor, "_read_history", lambda _store: None)
    assert_without_shared_history(shared, printed(capsys, store))


@pytest.mark.parametrize("case", [healthy, damaged, moved])
@pytest.mark.parametrize("failure", [OSError, ValueError, RecursionError])
def test_a_failed_shared_read_leaves_every_check_as_it_was(tmp_path, capsys, monkeypatch, case, failure):
    store = case(tmp_path)[0]
    expected = printed(capsys, store)
    original = Store._validated_message_snapshot
    refused = []

    def snapshot(self, **kwargs):
        if kwargs["collect_problems"]:  # only the shared read asks for them
            refused.append(1)
            raise failure("cannot read the history")
        return original(self, **kwargs)

    monkeypatch.setattr(Store, "_validated_message_snapshot", snapshot)
    assert_without_shared_history(expected, printed(capsys, store))
    assert refused


def test_the_signing_check_still_ignores_a_read_error_when_the_shared_read_fails(tmp_path, monkeypatch):
    store = project(tmp_path / "p")

    def unreadable(_self):
        raise OSError("cannot list messages")

    monkeypatch.setattr(doctor, "_read_history", lambda _store: None)
    monkeypatch.setattr(Store, "valid_messages", unreadable)
    assert doctor._check_hmac(store, store.root, None).status != "error"


def busy(monkeypatch, store, pattern, times):
    """The newest message that matches ``pattern`` cannot be read ``times`` times, from the hygiene check on."""
    target = sorted(store.messages_dir.glob(pattern))[-1].name
    left = [0]
    identity = doctor._check_identity_registry
    read = type(store.messages_dir).read_text

    def arm(checked):  # the check just before store_hygiene, so every doctor run starts afresh
        result = identity(checked)
        left[0] = times
        return result

    def read_text(path, *args, **kwargs):
        if left[0] and path.name == target:
            left[0] -= 1
            raise PermissionError("the file is busy")
        return read(path, *args, **kwargs)

    monkeypatch.setattr(doctor, "_check_identity_registry", arm)
    monkeypatch.setattr(type(store.messages_dir), "read_text", read_text)


@pytest.mark.parametrize("times,warned", [(1, 1), (10**6, 0)], ids=["for one read", "the whole time"])
def test_a_busy_message_file_is_reported_as_with_one_read_per_check(tmp_path, capsys, monkeypatch, times, warned):
    store = idless(tmp_path)[0]
    busy(monkeypatch, store, "*.json", times)
    shared = printed(capsys, store)
    data = next(c for c in json.loads(shared[1][1])["checks"] if c["name"] == "store_hygiene")["data"]
    assert (data["invalid"], len(data["idless_rescinds"])) == (1, warned)
    monkeypatch.setattr(doctor, "_read_history", lambda _store: None)
    assert printed(capsys, store) == shared


@pytest.mark.parametrize("times", [1, 10**6], ids=["for one read", "the whole time"])
def test_the_signing_check_counts_as_before_when_a_file_was_busy(tmp_path, capsys, monkeypatch, times):
    store = moved(tmp_path)[0]
    busy(monkeypatch, store, "*.json", times)
    shared = printed(capsys, store)
    monkeypatch.setattr(doctor, "_read_history", lambda _store: None)
    assert printed(capsys, store) == shared
