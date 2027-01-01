"""A changed description of an area must not make lessons disappear without a word (#1388)."""
from __future__ import annotations

import contextlib
import json
import re
import shutil
from pathlib import Path

import pytest

from agenttalk import cli, knowledge as kn, knowledge_pack as kp, lesson_context as lc
from agenttalk.store import Store

PROCESS = kn.PROCESS_DOMAIN
HINT = "left out: the description of their area changed"


def _run(root: Path, *argv: str) -> int:
    return cli.main(["--root", str(root), *argv])


def _store(root: Path) -> Path:
    root.mkdir(exist_ok=True)
    Store(root).init(["lead", "dev"])
    Store(root).set_role("lead", "lead")
    return root


def _area(title: str, owner: str, globs: str) -> dict:
    return {"title": title, "description": f"About {title}", "owners": {"agents": [owner]}, "owned_globs": [globs]}


def _areas(root: Path, *, process_owner: str | None = None) -> None:
    domains = {"code": _area("Code", "dev", "src/**")}
    if process_owner:
        domains[PROCESS] = _area("Process", process_owner, "docs/**")
    text = json.dumps({"schema_version": 1, "domains": domains})
    (Store(root).dir / "domains.json").write_text(text, encoding="utf-8")


def _line(slug: str, pack: str = "demo") -> str:
    return json.dumps({"key": slug, "scope": "process", "trigger": f"When {slug} applies",
                       "body": f"Do {slug}. Why: it matters. Check: look.", "applies_to": ["migration"],
                       "evidence": "a practice run", "pack": pack, "pack_version": 1}) + "\n"


@pytest.fixture
def root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A new project with a two-lesson shipped pack called demo loaded."""
    folder = tmp_path / "packs"
    folder.mkdir()
    (folder / "demo.jsonl").write_text(_line("alpha") + _line("beta"), encoding="utf-8")
    monkeypatch.setattr(kp, "PACKS_DIR", folder)
    project = _store(tmp_path / "project")
    assert _run(project, "knowledge", "pack", "load", "demo") == 0
    return project


def _team_lesson(root: Path, key: str) -> None:
    assert _run(root, "knowledge", "publish", "--from", "dev", "--type", "lesson", "--key", key, "--scope", "process",
                "--trigger", "t", "--evidence-ref", "e", "--review-after", "2099-01-01",
                "--expires-at", "2100-01-01", "-m", "our own migration rule") == 0
    assert _run(root, "knowledge", "curate", "verify", "--from", "lead", "--domain", PROCESS, "--key", key) == 0


def _search(root: Path, capsys, *extra: str) -> str:
    capsys.readouterr()
    assert _run(root, "knowledge", "search", *extra, "--", "migration") == 0
    return capsys.readouterr().out


def _pack_list(root: Path, capsys) -> str:
    capsys.readouterr()
    assert _run(root, "knowledge", "pack", "list") == 0
    return capsys.readouterr().out


def _load_again(root: Path, capsys, *extra: str) -> str:
    capsys.readouterr()
    assert _run(root, "knowledge", "pack", "load", "demo", *extra) == 0
    return capsys.readouterr().out


def _events(root: Path) -> int:
    return len(kn.read_events(Store(root))[0])


def test_the_steps_of_the_issue(root: Path, capsys) -> None:
    for _ in ("new project", "areas described without process"):
        out = _search(root, capsys, "--type", "lesson")
        assert "2 matching lesson(s)" in out and HINT not in out
        assert "out of date" not in _pack_list(root, capsys)
        _areas(root)

    for owner in ("dev", "lead"):  # the area added, then another owner entered for it
        _areas(root, process_owner=owner)
        for extra in (("--type", "lesson"), ()):
            out = _search(root, capsys, *extra)
            assert f"2 matching lesson(s) {HINT}" in out
            assert "--include-stale" in out and "knowledge curate verify" in out and "knowledge pack load <name>" in out
        assert "2 live, 2 of them out of date" in _pack_list(root, capsys)
        assert HINT not in _search(root, capsys, "--type", "lesson", "--include-stale")

        before = _events(root)
        assert "would update 2" in _load_again(root, capsys, "--dry-run") and _events(root) == before
        assert "update 2" in _load_again(root, capsys) and _events(root) > before
        out = _search(root, capsys, "--type", "lesson")
        assert "2 matching lesson(s)" in out and HINT not in out
        assert "out of date" not in _pack_list(root, capsys)
        after = _events(root)
        assert "update" not in _load_again(root, capsys) and _events(root) == after
        assert "update" not in _load_again(root, capsys, "--dry-run")


def test_loading_again_does_not_move_the_dates(root: Path) -> None:
    def dates() -> list:
        lesson = kn.current_view(kn.read_events(Store(root))[0])[(PROCESS, "pack.demo:alpha")]["lesson"]
        return [lesson["review_after"], lesson["expires_at"]]

    before = dates()
    _areas(root, process_owner="dev")
    assert kp.load(Store(root), "demo", registry=cli._kn_pack_registry(Store(root)),
                   now=kp.datetime(2027, 6, 1, tzinfo=kp.timezone.utc)).updated
    assert dates() == before


def test_the_json_answers_gain_one_field_and_the_lesson_list_keeps_its_shape(root: Path, capsys) -> None:
    before = json.loads(_search(root, capsys, "--json"))
    _areas(root, process_owner="dev")
    after = json.loads(_search(root, capsys, "--json"))
    assert set(after) - set(before) == {"area_changed_count"} and after["area_changed_count"] == 2
    capsys.readouterr()
    assert _run(root, "knowledge", "search", "--type", "lesson", "--json", "--", "migration") == 0
    captured = capsys.readouterr()
    assert json.loads(captured.out) == [] and f"2 matching lesson(s) {HINT}" in captured.err


def test_the_teams_own_lessons_are_counted_and_never_rewritten(root: Path, capsys) -> None:
    _team_lesson(root, "ours")
    _team_lesson(root, "old-retired")
    assert _run(root, "knowledge", "curate", "retract", "--from", "lead", "--domain", PROCESS,
                "--key", "old-retired", "--reason", "no longer true") == 0
    assert _run(root, "knowledge", "curate", "retract", "--from", "lead", "--domain", PROCESS,
                "--key", "pack.demo:beta", "--reason", "not for us") == 0
    assert _run(root, "knowledge", "curate", "verify", "--from", "lead", "--domain", PROCESS,
                "--key", "pack.demo:alpha") == 0  # confirmed by the team: theirs from now on
    _areas(root, process_owner="dev")
    assert f"2 matching lesson(s) {HINT}" in _search(root, capsys, "--type", "lesson")  # ours and alpha, not retired
    before = _events(root)
    out = _load_again(root, capsys)
    assert _events(root) == before and "update" not in out
    # the hook in front of a turn leaves the team's lesson out as well, and says nothing (only reported)
    rows = lc.lesson_rows(kn.read_events(Store(root))[0], active_only=True,
                          domains=json.loads((Store(root).dir / "domains.json").read_text(encoding="utf-8"))["domains"])
    assert [note["key"] for note, _ in rows] == []


def test_a_team_lesson_with_a_pack_key_stays_as_it_is(tmp_path: Path, root: Path, capsys) -> None:
    other = _store(tmp_path / "other")
    hand = kn.new_publish_event(
        note_id="kn-hand", key="pack.demo:alpha", type=kn.TYPE_LESSON, domain_id=PROCESS,
        body="Written by hand about migration. Why: x. Check: y.", anchor=None, verified_against_sha=None,
        domain_registry_hash="rh", domain_definition_hash=kn.VIRTUAL_PROCESS_DOMAIN_HASH,
        author="dev", resolved_from="active_agent", at="2026-10-16T11:00:00Z",
        lesson={"scope": "process", "trigger": "t", "evidence_ref": "e", "owner": "dev",
                "review_after": "2099-01-01", "expires_at": "2100-01-01"})
    kn.append_event(Store(other), hand)
    _areas(other, process_owner="dev")
    assert _run(other, "knowledge", "pack", "load", "demo") == 0
    assert kn.current_view(kn.read_events(Store(other))[0])[(PROCESS, "pack.demo:alpha")]["id"] == "kn-hand"


def test_an_outside_pack_is_counted_and_loading_it_again_brings_it_back(tmp_path: Path, root: Path, capsys) -> None:
    folder = tmp_path / "outside"
    folder.mkdir()
    (folder / "house.jsonl").write_text(_line("gamma", "house"), encoding="utf-8")
    assert _run(root, "knowledge", "pack", "load", "house", "--from", str(folder)) == 0
    _areas(root, process_owner="dev")
    assert f"3 matching lesson(s) {HINT}" in _search(root, capsys, "--type", "lesson")
    assert "1 live, 1 of them out of date" in _pack_list(root, capsys)
    assert _run(root, "knowledge", "pack", "load", "house", "--from", str(folder)) == 0
    assert "1 of them out of date" not in _pack_list(root, capsys)


def test_a_damaged_areas_file_does_not_stop_the_pack_list(root: Path, capsys) -> None:
    (Store(root).dir / "domains.json").write_text("{broken", encoding="utf-8")
    assert "2 live" in _pack_list(root, capsys)


def _dates(root: Path) -> dict:
    views = kn.current_view(kn.read_events(Store(root))[0])
    return {key: (note["lesson"]["review_after"], note["lesson"]["expires_at"], kn.is_curated(note))
            for (_, key), note in views.items()}


def _repair(root: Path, day: tuple[int, int, int]):
    return kp.load(Store(root), "demo", registry=cli._kn_pack_registry(Store(root)),
                   now=kp.datetime(*day, tzinfo=kp.timezone.utc))


@pytest.mark.parametrize("written", [1, 2, 3, 4])
def test_a_repair_stopped_after_any_write_and_run_later_keeps_the_dates(tmp_path: Path, root: Path, monkeypatch,
                                                                        written: int) -> None:
    class Stopped(Exception):
        pass

    old = _store(tmp_path / "old")
    kp.load(Store(old), "demo", registry=cli._kn_pack_registry(Store(old)),
            now=kp.datetime(2025, 1, 1, tzinfo=kp.timezone.utc))  # long expired by the day of the repair
    _areas(old, process_owner="dev")
    before = _dates(old)
    whole = tmp_path / "whole"
    shutil.copytree(old, whole)
    _repair(whole, (2027, 6, 1))
    assert _dates(whole) == before

    real, writes = kn.write_event_locked, []

    def stopping(store, event):
        if len(writes) == written:
            raise Stopped
        writes.append(event)
        real(store, event)

    monkeypatch.setattr(kn, "write_event_locked", stopping)
    if written < 4:
        with pytest.raises(Stopped):
            _repair(old, (2027, 6, 1))
    else:  # every event written, stopped before the loader's own record of it
        monkeypatch.setattr(kp, "_write_ledger", lambda *_: (_ for _ in ()).throw(Stopped()))
        with contextlib.suppress(Stopped):
            _repair(old, (2027, 6, 1))
    monkeypatch.undo()
    monkeypatch.setattr(kp, "PACKS_DIR", tmp_path / "packs")
    _repair(old, (2027, 7, 1))
    assert _dates(old) == _dates(whole)


@pytest.mark.parametrize("limit", [("--limit", "0"), ("--limit", "1"), ()])
def test_the_steps_in_the_hint_show_the_left_out_lesson_and_its_newest_text(root: Path, capsys, limit) -> None:
    _team_lesson(root, "ours")
    assert _run(root, "knowledge", "publish", "--from", "dev", "--type", "lesson", "--key", "ours", "--scope",
                "process", "--trigger", "t", "--evidence-ref", "e", "--review-after", "2099-01-01",
                "--expires-at", "2100-01-01", "-m", "our own migration rule. " * 12 + "Nobody has confirmed this.") == 0
    _areas(root, process_owner="dev")
    out = _search(root, capsys, "--type", "lesson", *limit)
    assert HINT in out
    assert "--include-stale and no --limit" in out
    assert "ours" in _search(root, capsys, "--type", "lesson", "--include-stale")
    # the command as printed, with the two placeholders filled in
    command = re.search(r"knowledge search (--include-uncurated [^.]*?) -- <key>\.", out).group(1)
    argv = command.replace("<domain>", PROCESS).replace("<key>", "ours").split()
    capsys.readouterr()
    assert _run(root, "knowledge", "search", *argv, "--", "ours") == 0
    assert "Nobody has confirmed this." in capsys.readouterr().out  # the whole text, not a cut preview
    assert out.index("--include-uncurated") < out.index("knowledge curate verify")
