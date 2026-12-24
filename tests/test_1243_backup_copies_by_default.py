"""#1243: a backup links only the message files; every other file is copied.

A hard link is the same file under a second name, so a file that is changed in place after the backup (edited by a
person or a tool, or appended to) would change inside the backup too, and its check code would no longer match. Only
a file directly in ``messages/`` named ``<message id>.json`` is linked: agenttalk writes it once, under the lock the
backup holds, by renaming a finished file into place, and never changes it afterwards.
"""

from __future__ import annotations

import hashlib
import os
import stat
from pathlib import Path
from types import SimpleNamespace

import pytest

from agenttalk import _jsonl, lesson_context, recovery
from agenttalk.store import STORE_FENCE_ENV, Store, backup_messages_folder_name, is_copy_only_backup_path


def _links(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Let the backup really hard-link (the test fence turns that off), or skip if this disk cannot."""
    monkeypatch.delenv(STORE_FENCE_ENV, raising=False)
    (tmp_path / "probe").write_bytes(b"x")
    try:
        os.link(tmp_path / "probe", tmp_path / "probe.link")
    except OSError:
        pytest.skip("this filesystem has no hard links")


def _store(root: Path) -> Store:
    s = Store(root)
    s.init(["alpha", "beta"])
    s.send(sender="alpha", recipient="beta", body="hello")
    return s


def _edit_in_place(path: Path, new: bytes) -> None:
    """Overwrite the same file (same inode), as an editor that saves in place or a tool that rewrites it does."""
    with open(path, "r+b") as fh:
        fh.seek(0)
        fh.write(new)
        fh.truncate()


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _backup_keeps_old_bytes(result: recovery.BackupResult, rel: str, old: bytes) -> None:
    kept = (result.destination / rel).read_bytes()
    assert kept == old, f"{rel}: the backup changed with the live file"
    assert result.files[rel] == recovery._hash_file(result.destination / rel) == _sha(old)


# Every file the list in issue #1243 names (a person or agenttalk changes it where it stands), and one it does not know.
NAMED_IN_THE_ISSUE = [
    "supervisor.json",
    "domains.json",
    "config.json",
    "signoffs.json",
    "dod.json",
    "assurance.json",
    "assurance/baseline.json",
    "state/reply-drafts/alpha/draft.json",
    "knowledge/notes.jsonl",
    "knowledge/lesson-exposures.jsonl",
    "attention/notices.jsonl",
    "attention/dispositions.jsonl",
    "onboarding/run-1/events.jsonl",
    "supervisor-instance-repairs.jsonl",
    "dead-letter/alpha/20261223-101500-123456-AbC9.resolved.json",
    "gateway/gateway.kill",
    "supervisor-snapshot.json",
    "supervisor-barrier-1.json",
    "supervisor-prelaunch-1.json",
    "supervisor-postlaunch-1.json",
    "supervisor-ephemeral-barrier-1.json",
    "codex-home/alpha/config.toml",
    "turn-events/alpha.jsonl",
    "some-future-folder/notes.txt",
]


@pytest.mark.parametrize("rel", NAMED_IN_THE_ISSUE)
def test_a_file_edited_in_place_after_the_backup_leaves_the_backup_unchanged(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, rel: str
) -> None:
    _links(monkeypatch, tmp_path)
    s = _store(tmp_path / "project")
    live = s.dir / rel
    if not live.exists():  # put one there as a person, a tool or agenttalk would
        live.parent.mkdir(parents=True, exist_ok=True)
        live.write_bytes(b'{"before": true}\n')
    old = live.read_bytes()

    result = recovery.create_backup(s, dest_root=tmp_path / "recovery")
    _edit_in_place(live, b'{"after": "edited in place"}\n')

    assert live.read_bytes() != old
    _backup_keeps_old_bytes(result, rel, old)


def _lesson_exposure_writer(s: Store, event: dict) -> Path:
    lesson_context.write_exposure_event_locked(s, event)
    return lesson_context.exposures_path(s)


def _shared_append_writer(s: Store, event: dict) -> Path:  # used for notes, notices, dispositions, onboarding events
    path = s.dir / "knowledge" / "notes.jsonl"
    _jsonl.append_record(path, event)
    return path


@pytest.mark.parametrize("append", [_lesson_exposure_writer, _shared_append_writer])
def test_a_log_appended_by_agenttalk_after_the_backup_leaves_the_backup_unchanged(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, append
) -> None:
    _links(monkeypatch, tmp_path)
    s = _store(tmp_path / "project")
    live = append(s, {"event": "first"})
    rel = live.relative_to(s.dir).as_posix()
    old = live.read_bytes()

    result = recovery.create_backup(s, dest_root=tmp_path / "recovery")
    append(s, {"event": "second, after the backup"})

    assert live.read_bytes() != old
    _backup_keeps_old_bytes(result, rel, old)


def test_message_files_are_still_linked(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _links(monkeypatch, tmp_path)
    s = _store(tmp_path / "project")
    messages = sorted(s.messages_dir.glob("*.json"))
    assert messages

    result = recovery.create_backup(s, dest_root=tmp_path / "recovery")

    for live in messages:
        assert os.path.samefile(live, result.destination / "messages" / live.name)
    assert result.files_linked == len(messages)
    assert result.files_copied_on_purpose == result.file_count - len(messages)
    assert not os.path.samefile(s.dir / "config.json", result.destination / "config.json")


@pytest.mark.parametrize(
    ("rel", "copied"),
    [
        ("messages/20261223-101500-123456-AbC9.json", False),
        ("MESSAGES/20261223-101500-123456-AbC9.json", True),  # not the folder the disk lists the messages under
        ("Messages/20261223-101500-123456-AbC9.json", True),
        ("messages/.20261223-101500-123456-AbC9.0123456789abcdef0123456789abcdef.pending", True),  # being written
        ("messages/.0123456789abcdef0123456789abcdef.requeue-stage", True),
        ("messages/notes.json", True),  # not a message id
        ("messages/20261223-101500-123456-AbC9.json.bak", True),
        ("messages/sub/20261223-101500-123456-AbC9.json", True),  # not directly in messages/
        ("archive/messages/20261223-101500-123456-AbC9.json", True),
        ("config.json", True),
        ("supervisor.json", True),
        ("knowledge/lesson-exposures.jsonl", True),
        ("state/launch-requests/lr-1.json", True),
        ("lane-deliveries/l1-abc.json", True),
        ("anything/new.txt", True),
    ],
)
def test_only_a_message_file_directly_in_messages_may_be_linked(rel: str, copied: bool) -> None:
    assert is_copy_only_backup_path(rel, messages_folder="messages") is copied


def test_the_folder_is_the_one_the_disk_lists_the_messages_under_and_none_links_nothing() -> None:
    message = "20261223-101500-123456-AbC9.json"
    assert is_copy_only_backup_path(f"MESSAGES/{message}", messages_folder="MESSAGES") is False  # Windows, renamed
    assert is_copy_only_backup_path(f"messages/{message}", messages_folder="MESSAGES") is True
    assert is_copy_only_backup_path(f"messages/{message}", messages_folder=None) is True  # no real folder found


MESSAGE_NAME = "20261223-101500-123456-AbC9.json"


def _clone(src: Path, staging: Path) -> recovery._Clone:
    return recovery._clone_tree(src, staging, use_hardlinks=recovery._probe_hardlink_support(src, staging))


def test_on_a_case_sensitive_disk_a_messages_folder_in_other_case_is_another_folder_and_is_copied(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Runs where the disk keeps messages/ and MESSAGES/ apart (Linux, a case-sensitive macOS volume)."""
    _links(monkeypatch, tmp_path)
    src, staging = tmp_path / "src", tmp_path / "staging"
    staging.mkdir()
    (src / "messages").mkdir(parents=True)
    (src / "messages" / MESSAGE_NAME).write_text("{}", encoding="utf-8")
    (src / "MESSAGES").mkdir(exist_ok=True)
    if os.path.samefile(src / "MESSAGES", src / "messages"):
        pytest.skip("this disk does not tell folder names apart by case")
    other = src / "MESSAGES" / "20261223-101500-123457-AbC9.json"
    other.write_bytes(b'{"before": true}')

    clone = _clone(src, staging)
    _edit_in_place(other, b'{"after": "edited in place"}')

    assert (clone.linked, clone.on_purpose) == (1, 1)
    assert os.path.samefile(src / "messages" / MESSAGE_NAME, staging / "messages" / MESSAGE_NAME)
    assert (staging / "MESSAGES" / other.name).read_bytes() == b'{"before": true}'


def test_a_messages_folder_in_other_case_that_the_disk_says_is_another_folder_is_copied(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The same decision on any disk: MESSAGES/ holds a message-named file, and the disk's answer to "is MESSAGES/ the
    real messages/ folder?" is no, as a case-sensitive disk answers (os.path.samefile is made to say so for this one
    pair; on Windows the two names would otherwise reach one folder). The file is copied, so an edit cannot reach the
    backup."""
    _links(monkeypatch, tmp_path)
    src, staging = tmp_path / "src", tmp_path / "staging"
    staging.mkdir()
    (src / "MESSAGES").mkdir(parents=True)
    other = src / "MESSAGES" / MESSAGE_NAME
    other.write_bytes(b'{"before": true}')
    real_samefile = os.path.samefile

    def samefile(a, b):
        names = {Path(a).name, Path(b).name}
        if names == {"MESSAGES", "messages"}:
            return False
        return real_samefile(a, b)

    monkeypatch.setattr(os.path, "samefile", samefile)

    clone = _clone(src, staging)
    _edit_in_place(other, b'{"after": "edited in place"}')

    assert (clone.linked, clone.on_purpose) == (0, 1)
    assert (staging / "MESSAGES" / MESSAGE_NAME).read_bytes() == b'{"before": true}'


def test_where_the_disk_says_messages_in_other_case_is_the_same_folder_its_messages_are_linked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Windows (and a case-insensitive macOS volume): the messages folder listed as MESSAGES/ is still linked."""
    _links(monkeypatch, tmp_path)
    src, staging = tmp_path / "src", tmp_path / "staging"
    staging.mkdir()
    (src / "MESSAGES").mkdir(parents=True)
    (src / "MESSAGES" / MESSAGE_NAME).write_text("{}", encoding="utf-8")
    if not (src / "messages").exists():
        pytest.skip("this disk tells folder names apart by case")

    clone = _clone(src, staging)

    assert (clone.linked, clone.on_purpose) == (1, 0)
    assert os.path.samefile(src / "MESSAGES" / MESSAGE_NAME, staging / "MESSAGES" / MESSAGE_NAME)


def test_the_link_probe_tries_only_a_message_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _links(monkeypatch, tmp_path)
    src, staging = tmp_path / "src", tmp_path / "staging"
    staging.mkdir()
    for rel in ["config.json", "supervisor.json", "knowledge/lesson-exposures.jsonl"]:
        (src / rel).parent.mkdir(parents=True, exist_ok=True)
        (src / rel).write_text("x", encoding="utf-8")
    tried: list[str] = []
    real_link = os.link
    monkeypatch.setattr(
        recovery.os, "link", lambda s, d, *a, **kw: (tried.append(Path(s).name), real_link(s, d, *a, **kw))[1]
    )

    assert recovery._probe_hardlink_support(src, staging) is False  # no message: nothing to link, so copy
    assert tried == []

    (src / "messages").mkdir()
    (src / "messages" / "20261223-101500-123456-AbC9.json").write_text("{}", encoding="utf-8")
    assert recovery._probe_hardlink_support(src, staging) is True
    assert tried == ["20261223-101500-123456-AbC9.json"]


def test_a_messages_symlink_to_a_folder_in_other_case_copies_everything(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Runs where the disk keeps the two names apart and a folder symlink can be made (Linux, a case-sensitive macOS
    volume). messages -> MESSAGES: the disk says they are one folder, but messages/ is not the real folder agenttalk
    made, so nothing is linked."""
    _links(monkeypatch, tmp_path)
    src, staging = tmp_path / "src", tmp_path / "staging"
    staging.mkdir()
    (src / "MESSAGES").mkdir(parents=True)
    other = src / "MESSAGES" / MESSAGE_NAME
    other.write_bytes(b'{"before": true}')
    try:
        os.symlink(src / "MESSAGES", src / "messages", target_is_directory=True)
    except (OSError, NotImplementedError) as exc:
        pytest.skip(f"no folder symlink next to MESSAGES/ here: {exc}")

    clone = _clone(src, staging)
    _edit_in_place(other, b'{"after": "edited in place"}')

    assert clone.linked == 0
    assert (staging / "MESSAGES" / MESSAGE_NAME).read_bytes() == b'{"before": true}'


def _messages_path_lstat_says(monkeypatch: pytest.MonkeyPatch, messages: Path, fake: SimpleNamespace) -> None:
    """Make os.lstat give `fake` for exactly the store's messages path; every other path gets the real answer.

    `fake` is a stand-in with only the fields the backup reads from that answer (store._is_plain_folder: st_mode, and
    st_file_attributes where Windows has it). os.stat_result itself would not do: Linux refuses its
    st_file_attributes field, and the test file would not even load there."""
    real_lstat = os.lstat

    def lstat(path, *a, **kw):
        if os.fspath(path) == os.fspath(messages):
            return fake
        return real_lstat(path, *a, **kw)

    monkeypatch.setattr(os, "lstat", lstat)


def _messages_path_reaches(monkeypatch: pytest.MonkeyPatch, messages: Path, folder: Path) -> None:
    """Make os.path.samefile say yes for exactly the pair `messages`, `folder` (either order), as it would where
    messages -> MESSAGES; every other pair gets the real answer.

    Without this, on a case-sensitive disk <store>/messages does not exist, samefile raises, and the backup gives None
    even when the plain-folder check is gone: the test would pass for the wrong reason."""
    real_samefile = os.path.samefile
    pair = {os.fspath(messages), os.fspath(folder)}

    def samefile(a, b):
        if {os.fspath(a), os.fspath(b)} == pair:
            return True
        return real_samefile(a, b)

    monkeypatch.setattr(os.path, "samefile", samefile)


@pytest.mark.parametrize(
    "fake",
    [
        SimpleNamespace(st_mode=stat.S_IFLNK | 0o777),  # a symlink, as POSIX reports it (no st_file_attributes)
        SimpleNamespace(st_mode=stat.S_IFDIR | 0o755, st_file_attributes=0x400),  # a junction: a reparse-point folder
    ],
    ids=["symlink", "junction"],
)
def test_a_messages_path_that_is_not_a_real_folder_copies_everything(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fake: SimpleNamespace
) -> None:
    """The same decision on any disk: only MESSAGES/ really exists, and the disk is made to answer as it would where
    messages -> MESSAGES: os.lstat says <store>/messages is a symlink or a junction, and os.path.samefile says it
    reaches MESSAGES/. So only the plain-folder check stops MESSAGES/ from counting as the messages folder. Nothing
    is linked."""
    _links(monkeypatch, tmp_path)
    src, staging = tmp_path / "src", tmp_path / "staging"
    staging.mkdir()
    (src / "MESSAGES").mkdir(parents=True)
    other = src / "MESSAGES" / MESSAGE_NAME
    other.write_bytes(b'{"before": true}')
    _messages_path_lstat_says(monkeypatch, src / "messages", fake)
    _messages_path_reaches(monkeypatch, src / "messages", src / "MESSAGES")

    assert backup_messages_folder_name(src) is None
    clone = _clone(src, staging)
    _edit_in_place(other, b'{"after": "edited in place"}')

    assert clone.linked == 0
    assert (staging / "MESSAGES" / MESSAGE_NAME).read_bytes() == b'{"before": true}'


def test_a_real_messages_folder_is_still_found(tmp_path: Path) -> None:
    (tmp_path / "messages").mkdir()
    assert backup_messages_folder_name(tmp_path) == "messages"
    assert backup_messages_folder_name(tmp_path / "nowhere") is None
