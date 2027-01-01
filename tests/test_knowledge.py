"""Tests for the knowledge layer MVP.

Pure tests cover validators, latest-by-key folding, anchor-relative staleness (one
per reason/caution), and curation authority. CLI integration drives `main(argv)`
against a real git repo whose `.agenttalk/` is gitignored, exercising the JSONL
store, capture-open/curate-gated authority, anchor-relative staleness through the
git adapter, supersede/retract, and the fail-safe reader.
"""

from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path

import pytest

from agenttalk import cli, doctor, knowledge as kn, lesson_context as lc
from agenttalk.store import Store

SHA = "a" * 40
DOMAIN_HASH = "d" * 64


def _publish(**over) -> dict:
    base = {
        "note_id": "kn-1", "key": "cli.seam", "type": "seam", "domain_id": "cli",
        "body": "the insight not in the code",
        "anchor": {"kind": "path", "path": "src/cli.py"},
        "verified_against_sha": SHA, "domain_registry_hash": "rh1",
        "domain_definition_hash": DOMAIN_HASH, "author": "dev",
        "resolved_from": "active_agent", "at": "t1"}
    base.update(over)
    return kn.new_publish_event(**base)


def _anchor_status(**over) -> dict:
    st = {"sha_reachable": True, "head_moved": False, "anchor_changed": False,
          "anchor_exists": True, "evidence_match": None, "target_resolvable": True}
    st.update(over)
    return st


# ---- pure: validators

def test_validators_reject_bad_inputs() -> None:
    for bad in [
        lambda: kn.validate_key("has space"),
        lambda: kn.validate_type("bogus"),
        lambda: kn.validate_body("x" * (kn.BODY_MAX_BYTES + 1)),
        lambda: kn.validate_anchor({"kind": "path"}),       # missing path
        lambda: kn.validate_anchor({"kind": "bogus"}),
        lambda: kn.validate_anchor({"kind": "sha", "sha": "short"}),
    ]:
        with pytest.raises(kn.KnowledgeError):
            bad()

    with pytest.raises(kn.KnowledgeError, match="lesson_limit must be non-negative"):
        kn.select_knowledge_view(
            {}, domains={}, registry_hash="", anchor_status_by_id={},
            lesson_limit=-1,
        )


def test_publish_is_always_uncurated() -> None:
    assert _publish()["authority"]["state"] == kn.AUTH_UNCURATED


# ---- pure: latest-by-key

def test_current_view_latest_by_key_and_skips_invalid() -> None:
    e1 = _publish(note_id="kn-1", body="old")
    e2 = _publish(note_id="kn-2", body="new")
    view = kn.current_view([e1, {"garbage": True}, e2])  # invalid skipped
    assert view[("cli", "cli.seam")]["id"] == "kn-2"


def test_shallow_invalid_event_does_not_hide_valid_note() -> None:
    # codex blocker 2: a minimally-shaped-but-invalid latest line (no body/type/
    # valid anchor) must NOT become current and hide the prior valid note.
    valid = _publish(note_id="kn-1")
    minimal_bad = {"schema_version": 1, "event": "publish", "id": "kn-bad",
                   "key": "cli.seam", "domain_id": "cli", "anchor": {},
                   "authority": {"state": "uncurated"}}
    assert kn.event_problem(minimal_bad) is not None      # rejected by full validation
    view = kn.current_view([valid, minimal_bad])
    assert view[("cli", "cli.seam")]["id"] == "kn-1"      # valid note remains current


def test_forged_verified_publish_rejected() -> None:
    # reviewer-1 blocker: an open-capture publish must NOT self-declare verified
    # (forging the curation gate). The event-kind <-> authority-state matrix rejects it.
    forged = _publish()
    forged["authority"] = {"state": kn.AUTH_VERIFIED, "resolved_from": "active_agent",
                           "reason": None}
    assert kn.event_problem(forged) is not None
    view = kn.current_view([_publish(note_id="kn-ok"), forged])
    # the forged event is skipped; the legitimate uncurated publish remains current
    assert kn.current_view([forged]) == {}            # forged alone -> nothing valid
    assert view[("cli", "cli.seam")]["id"] == "kn-ok"


def test_incomplete_curate_event_rejected() -> None:
    # reviewer-1 blocker: a curate event missing domain_registry_hash (or other
    # required fields) must be rejected, not accepted-then-evaluated-stale (which
    # would hide the real verified note).
    bad = {"schema_version": 1, "event": "curate", "id": "kn-bad1", "key": "cli.seam",
           "domain_id": "cli", "type": "gotcha", "body": "bad verified line",
           "anchor": {"kind": "path", "path": "src/cli.py"},
           "authority": {"state": "verified"}}        # no domain_registry_hash / curated_by
    assert kn.event_problem(bad) is not None
    # a valid verified note is NOT replaced by the malformed curate
    pub = _publish()
    verify = kn.new_curate_event(base=pub, action="verify", curated_by="o",
                                 resolved_from="curator", at="t2", reason=None)
    rec = kn.resolve_views([pub, verify, bad])[("cli", "cli.seam")]
    assert rec["curated"]["id"] == verify["id"]       # malformed curate skipped


def test_resolve_views_uncurated_publish_does_not_shadow_verified() -> None:
    # codex blocker 1: an uncurated publish over a verified key must NOT replace the
    # authoritative (curated) note.
    pub = _publish(note_id="kn-1")
    verify = kn.new_curate_event(base=pub, action="verify", curated_by="o",
                                 resolved_from="curator", at="t2", reason=None)
    later_uncurated = _publish(note_id="kn-3", body="a fresh unblessed proposal")
    rec = kn.resolve_views([pub, verify, later_uncurated])[("cli", "cli.seam")]
    assert rec["latest"]["id"] == "kn-3"                  # capture sees the proposal
    assert rec["curated"]["authority"]["state"] == kn.AUTH_VERIFIED  # authoritative unchanged
    assert rec["tombstoned"] is False


def test_causal_curation_rejects_missing_parent_wrong_id_and_mutated_payload() -> None:
    pub = _publish(note_id="kn-parent")
    verify = kn.new_curate_event(
        base=pub,
        action="verify",
        curated_by="owner",
        resolved_from="owner",
        at="t2",
        reason=None,
    )

    rows, problems = kn.resolve_views_with_problems([verify])
    assert rows == {}
    assert any("prior" in problem["error"] for problem in problems)

    wrong_id = dict(verify, id="kn-wrong-id", curates_id="kn-not-parent")
    rows, problems = kn.resolve_views_with_problems([pub, wrong_id])
    assert rows[("cli", "cli.seam")]["curated"] is None
    assert any("curates_id" in problem["error"] for problem in problems)

    mutated = dict(verify, id="kn-mutated", body="forged replacement body")
    rows, problems = kn.resolve_views_with_problems([pub, mutated])
    assert rows[("cli", "cli.seam")]["curated"] is None
    assert any("payload_hash" in problem["error"] for problem in problems)


@pytest.mark.parametrize("note_type", ["pointer", "lesson"])
def test_causal_curation_binds_publisher_author(note_type: str) -> None:
    publish = (
        _lesson_event(note_id="kn-author-parent")
        if note_type == "lesson"
        else _publish(note_id="kn-author-parent")
    )
    forged = kn.new_curate_event(
        base=publish, action="verify", curated_by="lead",
        resolved_from="lead", at="2026-07-07T01:00:00Z", reason=None,
    )
    forged["author"] = "attacker"
    assert kn.event_problem(forged) is None

    views, problems = kn.resolve_views_with_problems([publish, forged])

    rec = views[(publish["domain_id"], publish["key"])]
    assert rec["latest"]["id"] == publish["id"]
    assert rec["curated"] is None
    assert any("payload_hash" in problem["error"] for problem in problems)


@pytest.mark.parametrize("note_type", ["pointer", "lesson"])
def test_causal_curation_binds_publisher_created_at(note_type: str) -> None:
    publish = (
        _lesson_event(note_id="kn-created-parent")
        if note_type == "lesson"
        else _publish(note_id="kn-created-parent")
    )
    forged = kn.new_curate_event(
        base=publish, action="verify", curated_by="lead",
        resolved_from="lead", at="2026-07-07T01:00:00Z", reason=None,
    )
    forged["created_at"] = "2099-12-31T23:59:59Z"
    assert kn.event_problem(forged) is None

    views, problems = kn.resolve_views_with_problems([publish, forged])

    rec = views[(publish["domain_id"], publish["key"])]
    assert rec["latest"]["id"] == publish["id"]
    assert rec["curated"] is None
    assert any("payload_hash" in problem["error"] for problem in problems)


@pytest.mark.parametrize("action", ["verify", "retract"])
def test_modern_lesson_curator_must_match_top_level_curated_by(action: str) -> None:
    publish = _lesson_event(note_id="kn-curator-parent")
    forged = kn.new_curate_event(
        base=publish, action=action, curated_by="lead",
        resolved_from="lead", at="2026-07-07T01:00:00Z",
        reason="obsolete" if action == "retract" else None,
    )
    forged["lesson"] = {**forged["lesson"], "curator": "attacker"}
    assert kn.event_problem(forged) is None

    views, problems = kn.resolve_views_with_problems([publish, forged])

    rec = views[(kn.PROCESS_DOMAIN, "process.flake")]
    assert rec["latest"]["id"] == publish["id"]
    assert rec["curated"] is None
    assert any("lesson.curator" in problem["error"] for problem in problems)


def test_causal_curation_cannot_replace_newer_proposal_from_stale_parent() -> None:
    old_publish = _publish(note_id="kn-old", body="old content")
    old_verify = kn.new_curate_event(
        base=old_publish, action="verify", curated_by="owner",
        resolved_from="owner", at="t2", reason=None,
    )
    proposal = _publish(note_id="kn-new", body="new proposal")
    forged = kn.new_curate_event(
        base=old_publish, action="verify", curated_by="lead",
        resolved_from="lead", at="t4", reason=None,
    )

    rows, problems = kn.resolve_views_with_problems(
        [old_publish, old_verify, proposal, forged])

    rec = rows[("cli", "cli.seam")]
    assert rec["latest"]["id"] == proposal["id"]
    assert rec["curated"]["id"] == old_verify["id"]
    assert rec["tombstoned"] is False
    assert any("current" in problem["error"] for problem in problems)


def test_causal_curation_cannot_reopen_tombstone_from_pre_retract_parent() -> None:
    publish = _publish(note_id="kn-publish")
    verify = kn.new_curate_event(
        base=publish, action="verify", curated_by="owner",
        resolved_from="owner", at="t2", reason=None,
    )
    retract = kn.new_curate_event(
        base=verify, action="retract", curated_by="owner",
        resolved_from="owner", at="t3", reason="retired",
    )
    forged = kn.new_curate_event(
        base=publish, action="verify", curated_by="lead",
        resolved_from="lead", at="t4", reason=None,
    )

    rows, problems = kn.resolve_views_with_problems(
        [publish, verify, retract, forged])

    rec = rows[("cli", "cli.seam")]
    assert rec["latest"]["id"] == retract["id"]
    assert rec["curated"]["id"] == retract["id"]
    assert rec["tombstoned"] is True
    assert any("current" in problem["error"] for problem in problems)


def test_legacy_curation_without_causal_fields_remains_readable() -> None:
    pub = _publish(note_id="kn-parent")
    legacy = kn.new_curate_event(
        base=pub,
        action="verify",
        curated_by="owner",
        resolved_from="owner",
        at="t2",
        reason=None,
    )
    legacy.pop("curates_id")
    legacy.pop("payload_hash")
    legacy.pop("domain_definition_hash", None)

    rows, problems = kn.resolve_views_with_problems([pub, legacy])
    rec = rows[("cli", "cli.seam")]
    assert rec["curated"]["id"] == legacy["id"]
    assert problems == []


def test_legacy_curation_may_add_verified_sha_without_changing_content() -> None:
    publish = _publish(note_id="kn-legacy-publish", verified_against_sha=None)
    legacy = kn.new_curate_event(
        base=publish, action="verify", curated_by="owner",
        resolved_from="owner", at="t2", reason=None,
    )
    legacy["verified_against_sha"] = SHA
    legacy.pop("curates_id")
    legacy.pop("payload_hash")
    legacy.pop("domain_definition_hash")

    views, problems = kn.resolve_views_with_problems([publish, legacy])
    rec = views[("cli", "cli.seam")]
    assert rec["curated"]["id"] == legacy["id"]
    assert problems == []

    selected = kn.select_knowledge_view(
        views,
        domains={"cli": {}},
        registry_hash="rh1",
        anchor_status_by_id={legacy["id"]: _anchor_status()},
    )
    assert [note["id"] for note, _verdict in selected["notes"]] == [legacy["id"]]


def test_modern_unknown_fields_rejected_and_legacy_unknown_fields_not_surfaced(
        tmp_path: Path) -> None:
    publish = _lesson_event(note_id="kn-schema-publish")
    verify = kn.new_curate_event(
        base=publish, action="verify", curated_by="lead",
        resolved_from="lead", at="2026-07-08T00:01:00Z", reason=None,
    )
    bad_top = {**verify, "lesson_shadow": "x" * (kn.BODY_MAX_BYTES + 1)}
    bad_lesson = {
        **verify,
        "id": "kn-schema-nested",
        "lesson": {**verify["lesson"], "lesson_shadow": "hidden"},
    }
    bad_authority = {
        **verify,
        "id": "kn-schema-authority",
        "authority": {**verify["authority"], "shadow": "hidden"},
    }
    pointer = _publish(note_id="kn-schema-pointer")
    bad_anchor = {
        **pointer,
        "anchor": {**pointer["anchor"], "shadow": "hidden"},
    }
    for bad in (bad_top, bad_lesson, bad_authority, bad_anchor):
        problem = kn.event_problem(bad)
        assert problem is not None
        assert "unexpected" in problem

    legacy = dict(verify)
    legacy.pop("curates_id")
    legacy.pop("payload_hash")
    legacy.pop("domain_definition_hash")
    legacy["lesson_shadow"] = "legacy extra"
    legacy["lesson"] = {**legacy["lesson"], "lesson_shadow": "legacy nested"}
    root = _repo(tmp_path)
    store = Store(root)
    kn.knowledge_dir(store).mkdir(parents=True, exist_ok=True)
    kn.notes_path(store).write_text(
        "\n".join(json.dumps(event) for event in (
            publish, bad_top, bad_lesson, legacy,
        )) + "\n",
        encoding="utf-8",
    )

    events, read_problems = kn.read_events(store)
    assert len(read_problems) == 2
    assert len(events) == 2
    assert "lesson_shadow" not in events[-1]
    assert "lesson_shadow" not in events[-1]["lesson"]
    rec = kn.resolve_views(events)[("process", "process.flake")]
    assert rec["curated"]["id"] == legacy["id"]


def test_unsafe_path_anchors_rejected() -> None:
    # codex finding 3: path-bearing anchors must be safe repo-relative paths.
    for bad in ("../outside.py", "C:/outside.py", "..\\outside.py", "/abs/x.py"):
        with pytest.raises(kn.KnowledgeError):
            kn.validate_anchor({"kind": "path", "path": bad})


def test_retract_is_terminal_until_superseded() -> None:
    pub = _publish()
    ret = kn.new_curate_event(base=pub, action="retract", curated_by="owner",
                              resolved_from="owner", at="t2", reason="obsolete")
    view = kn.current_view([pub, ret])
    assert kn.is_retracted(view[("cli", "cli.seam")])
    # a later publish supersedes the tombstone
    pub2 = _publish(note_id="kn-3", body="back")
    view2 = kn.current_view([pub, ret, pub2])
    assert not kn.is_retracted(view2[("cli", "cli.seam")])


# ---- pure: anchor-relative staleness (one per reason/caution)

def test_stale_head_moved_anchor_unchanged_is_caution_not_stale() -> None:
    pub = kn.new_curate_event(base=_publish(), action="verify", curated_by="o",
                              resolved_from="owner", at="t", reason=None)
    v = kn.compute_staleness(pub, domain_exists=True, current_registry_hash="rh1",
                             anchor_status=_anchor_status(head_moved=True, anchor_changed=False))
    assert v["hard_stale"] is False
    assert kn.CAUTION_SHA_NOT_HEAD in v["caution_flags"]


def test_stale_anchor_changed_is_hard_stale() -> None:
    v = kn.compute_staleness(_publish(), domain_exists=True, current_registry_hash="rh1",
                             anchor_status=_anchor_status(head_moved=True, anchor_changed=True))
    assert v["hard_stale"] and kn.STALE_ANCHOR_CHANGED in v["stale_reasons"]


def test_stale_anchor_change_undetermined_is_hard_stale() -> None:
    # could-not-determine (None) must fail closed to stale, never infer fresh
    v = kn.compute_staleness(_publish(), domain_exists=True, current_registry_hash="rh1",
                             anchor_status=_anchor_status(anchor_changed=None))
    assert v["hard_stale"] and kn.STALE_ANCHOR_CHANGED in v["stale_reasons"]


def test_stale_anchor_gone() -> None:
    v = kn.compute_staleness(_publish(), domain_exists=True, current_registry_hash="rh1",
                             anchor_status=_anchor_status(anchor_exists=False))
    assert kn.STALE_ANCHOR_GONE in v["stale_reasons"]


def test_stale_sha_unreachable() -> None:
    v = kn.compute_staleness(_publish(), domain_exists=True, current_registry_hash="rh1",
                             anchor_status=_anchor_status(sha_reachable=False))
    assert kn.STALE_SHA_UNREACHABLE in v["stale_reasons"]


def test_stale_registry_changed_and_domain_gone() -> None:
    v = kn.compute_staleness(_publish(), domain_exists=False, current_registry_hash="rhX",
                             anchor_status=_anchor_status())
    assert kn.STALE_DOMAIN_GONE in v["stale_reasons"]
    assert kn.STALE_REGISTRY_CHANGED not in v["stale_reasons"]


def test_scoped_registry_freshness_distinguishes_subject_change_from_global_change() -> None:
    entry = {
        "title": "CLI",
        "owners": {"agents": ["lead"], "groups": [], "roles": []},
        "reviewers": {"agents": [], "groups": [], "roles": []},
        "curators": {"agents": ["curator"], "groups": [], "roles": []},
        "owned_globs": ["src/**"],
    }
    subject_hash = kn.domain_definition_hash(entry)
    note = _publish(domain_definition_hash=subject_hash)

    unrelated = kn.compute_staleness(
        note,
        domain_exists=True,
        current_registry_hash="rh-unrelated-edit",
        current_domain_definition_hash=subject_hash,
        anchor_status=_anchor_status(),
    )
    assert unrelated["hard_stale"] is False
    assert kn.CAUTION_REGISTRY_CHANGED in unrelated["caution_flags"]

    changed = kn.compute_staleness(
        note,
        domain_exists=True,
        current_registry_hash="rh-domain-edit",
        current_domain_definition_hash=kn.domain_definition_hash({**entry, "title": "CLI 2"}),
        anchor_status=_anchor_status(),
    )
    assert changed["hard_stale"] is True
    assert kn.STALE_DOMAIN_DEFINITION_CHANGED in changed["stale_reasons"]

    legacy = _publish()
    legacy.pop("domain_definition_hash")
    legacy_view = kn.compute_staleness(
        legacy,
        domain_exists=True,
        current_registry_hash="rh-unrelated-edit",
        current_domain_definition_hash=subject_hash,
        anchor_status=_anchor_status(),
    )
    assert legacy_view["hard_stale"] is False
    assert kn.CAUTION_LEGACY_UNSCOPED in legacy_view["caution_flags"]

    same_registry = kn.compute_staleness(
        legacy,
        domain_exists=True,
        current_registry_hash="rh1",
        current_domain_definition_hash=subject_hash,
        anchor_status=_anchor_status(),
    )
    assert same_registry["hard_stale"] is False
    assert kn.CAUTION_LEGACY_UNSCOPED in same_registry["caution_flags"]


def test_stale_retracted() -> None:
    ret = kn.new_curate_event(base=_publish(), action="retract", curated_by="o",
                              resolved_from="owner", at="t", reason="x")
    v = kn.compute_staleness(ret, domain_exists=True, current_registry_hash="rh1",
                             anchor_status=_anchor_status())
    assert kn.STALE_RETRACTED in v["stale_reasons"]


def test_symbol_weak_evidence_is_caution() -> None:
    note = _publish(anchor={"kind": "symbol", "path": "src/cli.py", "symbol": "main"})
    v = kn.compute_staleness(note, domain_exists=True, current_registry_hash="rh1",
                             anchor_status=_anchor_status(evidence_match=None))
    assert kn.CAUTION_WEAK_SYMBOL in v["caution_flags"]


def test_uncurated_is_caution() -> None:
    v = kn.compute_staleness(_publish(), domain_exists=True, current_registry_hash="rh1",
                             anchor_status=_anchor_status())
    assert kn.CAUTION_UNCURATED in v["caution_flags"]


def test_request_anchor_unresolvable() -> None:
    note = _publish(anchor={"kind": "request", "request_id": "q-1"})
    v = kn.compute_staleness(note, domain_exists=True, current_registry_hash="rh1",
                             anchor_status=_anchor_status(target_resolvable=False))
    assert kn.STALE_TARGET_UNRESOLVABLE in v["stale_reasons"]


# ---- pure: C4b fail-closed anchor staleness (0.40.1)

def test_stale_null_baseline_path_is_hard_stale() -> None:
    # C4b: a path anchor with NO verified_against_sha has no baseline to check change
    # against -> HARD-STALE with a distinct reason (was silently fresh).
    note = _publish(verified_against_sha=None, anchor={"kind": "path", "path": "src/cli.py"})
    v = kn.compute_staleness(note, domain_exists=True, current_registry_hash="rh1",
                             anchor_status=_anchor_status(anchor_exists=True))
    assert kn.STALE_MISSING_BASELINE in v["stale_reasons"]
    assert v["hard_stale"] is True


def test_stale_null_baseline_symbol_is_hard_stale() -> None:
    note = _publish(verified_against_sha=None,
                    anchor={"kind": "symbol", "path": "src/cli.py", "symbol": "main"})
    v = kn.compute_staleness(note, domain_exists=True, current_registry_hash="rh1",
                             anchor_status=_anchor_status(anchor_exists=True))
    assert kn.STALE_MISSING_BASELINE in v["stale_reasons"]
    assert v["hard_stale"] is True


def test_stale_pathless_wp_is_unsupported_hard_stale() -> None:
    # C4b: a pathless wp anchor has no resolver in 0.40.1 -> unsupported/unresolved.
    note = _publish(anchor={"kind": "wp", "mission": "m1", "wp_id": "WP-1"})
    v = kn.compute_staleness(note, domain_exists=True, current_registry_hash="rh1",
                             anchor_status=_anchor_status())
    assert kn.STALE_UNSUPPORTED_WP in v["stale_reasons"]
    assert v["hard_stale"] is True


def test_wp_with_path_uses_path_check_not_unsupported() -> None:
    # a wp anchor WITH a path is path-bound -> normal path staleness, never "unsupported".
    note = _publish(anchor={"kind": "wp", "mission": "m1", "wp_id": "WP-1",
                            "path": "src/cli.py"})
    v = kn.compute_staleness(note, domain_exists=True, current_registry_hash="rh1",
                             anchor_status=_anchor_status(anchor_changed=False))
    assert kn.STALE_UNSUPPORTED_WP not in v["stale_reasons"]
    assert kn.STALE_MISSING_BASELINE not in v["stale_reasons"]   # has a baseline (SHA)


# ---- pure: authority

def test_curation_authority() -> None:
    assert kn.resolve_curation_authority("a", owner_agents=[], curator_agents=["a"], is_lead=False) == "curator"
    assert kn.resolve_curation_authority("a", owner_agents=["a"], curator_agents=[], is_lead=False) == "owner"
    assert kn.resolve_curation_authority("a", owner_agents=[], curator_agents=[], is_lead=True) == "lead"
    assert kn.resolve_curation_authority("a", owner_agents=["b"], curator_agents=[], is_lead=False) is None


# ---- CLI integration

def _git(root: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(root), *args], capture_output=True,
                          text=True, encoding="utf-8").stdout


def _repo(tmp_path: Path) -> Path:
    subprocess.run(["git", "-C", str(tmp_path), "init", "-q"], check=True)
    _git(tmp_path, "config", "user.email", "t@t")
    _git(tmp_path, "config", "user.name", "t")
    (tmp_path / ".gitignore").write_text(".agenttalk/\n", encoding="utf-8")
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "cli.py").write_text("base\n", encoding="utf-8")
    _git(tmp_path, "add", "-A")
    _git(tmp_path, "commit", "-q", "-m", "base")
    s = Store(tmp_path)
    s.init(["lead", "dev", "curator"])
    s.set_role("lead", "lead")
    (s.dir / "domains.json").write_text(json.dumps({
        "schema_version": 1, "domains": {"cli": {
            "title": "CLI", "owners": {"agents": ["lead"]},
            "curators": {"agents": ["curator"]}, "owned_globs": ["src/**"]}},
        "shared_paths": []}), encoding="utf-8")
    return tmp_path


def _write_process_domain(root: Path) -> None:
    (Store(root).dir / "domains.json").write_text(json.dumps({
        "schema_version": 1, "domains": {"process": {
            "title": "Process", "owners": {"agents": ["lead"]},
            "curators": {"agents": ["curator"]}, "owned_globs": ["src/**"]}},
        "shared_paths": []}), encoding="utf-8")


def _run(argv: list[str], root: Path) -> int:
    return cli.main(["--root", str(root), *argv])


def _pub(root: Path, *, who="dev", key="cli.seam") -> int:
    return _run(["knowledge", "publish", "--from", who, "--domain", "cli", "--type",
                 "gotcha", "--key", key, "-m", "the durable insight",
                 "--anchor-kind", "path", "--path", "src/cli.py"], root)


def test_cli_capture_open_curate_gated(tmp_path: Path, capsys: pytest.CaptureFixture) -> None:
    root = _repo(tmp_path)
    assert _pub(root) == 0                          # any active agent captures
    capsys.readouterr()
    assert _run(["knowledge", "pull"], root) == 0   # uncurated hidden by default
    assert "0 active" in capsys.readouterr().out
    assert _run(["knowledge", "pull", "--include-uncurated"], root) == 0
    assert "1 selected" in capsys.readouterr().out
    # a non-curator cannot verify
    assert _run(["knowledge", "curate", "verify", "--from", "dev", "--domain", "cli",
                 "--key", "cli.seam"], root) == 2
    # the curator can
    assert _run(["knowledge", "curate", "verify", "--from", "curator", "--domain", "cli",
                 "--key", "cli.seam"], root) == 0
    capsys.readouterr()
    assert _run(["knowledge", "pull"], root) == 0   # now curated -> visible
    assert "1 active" in capsys.readouterr().out


def test_cli_uncurated_publish_does_not_hide_verified(tmp_path: Path,
                                                      capsys: pytest.CaptureFixture) -> None:
    # codex blocker 1, end-to-end: publish -> verify -> later uncurated publish of the
    # same key must NOT make the verified note vanish from default pull.
    root = _repo(tmp_path)
    _pub(root)
    _run(["knowledge", "curate", "verify", "--from", "curator", "--domain", "cli",
          "--key", "cli.seam"], root)
    assert _pub(root) == 0          # dev re-publishes the same key (uncurated proposal)
    capsys.readouterr()
    assert _run(["knowledge", "pull"], root) == 0
    out = capsys.readouterr().out
    assert "1 active" in out and "verified" in out      # verified note still visible
    capsys.readouterr()
    assert _run(["knowledge", "pull", "--include-uncurated"], root) == 0
    assert "uncurated" in capsys.readouterr().out       # the proposal shows only here


def test_cli_anchor_change_makes_note_stale(tmp_path: Path, capsys: pytest.CaptureFixture) -> None:
    root = _repo(tmp_path)
    _pub(root)
    _run(["knowledge", "curate", "verify", "--from", "curator", "--domain", "cli",
          "--key", "cli.seam"], root)
    # change the anchored file
    (root / "src" / "cli.py").write_text("base\nchanged\n", encoding="utf-8")
    _git(root, "add", "-A")
    _git(root, "commit", "-q", "-m", "change")
    capsys.readouterr()
    assert _run(["knowledge", "pull"], root) == 0
    assert "0 active" in capsys.readouterr().out          # hard-stale, hidden
    assert _run(["knowledge", "pull", "--include-stale"], root) == 0
    out = capsys.readouterr().out
    assert "anchor_path_changed" in out


def test_cli_retract_hides_note(tmp_path: Path, capsys: pytest.CaptureFixture) -> None:
    root = _repo(tmp_path)
    _pub(root)
    _run(["knowledge", "curate", "verify", "--from", "curator", "--domain", "cli",
          "--key", "cli.seam"], root)
    assert _run(["knowledge", "curate", "retract", "--from", "curator", "--domain", "cli",
                 "--key", "cli.seam", "--reason", "obsolete"], root) == 0
    capsys.readouterr()
    assert _run(["knowledge", "pull", "--include-stale", "--include-uncurated"], root) == 0
    out = capsys.readouterr().out
    assert "1 selected note" in out
    assert "STALE[retracted]" in out


def test_cli_search_and_onboard(tmp_path: Path, capsys: pytest.CaptureFixture) -> None:
    root = _repo(tmp_path)
    _pub(root, key="cli.parser.note")
    _run(["knowledge", "curate", "verify", "--from", "curator", "--domain", "cli",
          "--key", "cli.parser.note"], root)
    capsys.readouterr()
    assert _run(["knowledge", "search", "durable", "--include-uncurated"], root) == 0
    assert "1 matching" in capsys.readouterr().out
    assert _run(["knowledge", "onboard"], root) == 0
    assert "domain cli" in capsys.readouterr().out


def test_cli_reset_preserves_notes(tmp_path: Path) -> None:
    root = _repo(tmp_path)
    _pub(root)
    assert kn.notes_path(Store(root)).exists()
    _run(["reset"], root)
    # notes live under .agenttalk/knowledge/, a sibling of state/ - reset keeps them
    assert kn.notes_path(Store(root)).exists()
    events, _ = kn.read_events(Store(root))
    assert len(events) == 1


def test_cli_malformed_line_is_failsafe(tmp_path: Path) -> None:
    root = _repo(tmp_path)
    _pub(root)
    # append a torn/garbage line; the reader must skip it and keep the valid note
    with open(kn.notes_path(Store(root)), "a", encoding="utf-8") as fh:
        fh.write("{not valid json\n")
    events, problems = kn.read_events(Store(root))
    assert len(events) == 1 and len(problems) == 1
    assert _run(["knowledge", "pull", "--include-uncurated"], root) == 0   # not bricked
    # an unrelated command still works
    assert _run(["status"], root) == 0


def test_append_after_unterminated_knowledge_tail_preserves_new_event(tmp_path: Path) -> None:
    root = _repo(tmp_path)
    store = Store(root)
    first = _publish(note_id="kn-first", key="cli.first")
    second = _publish(note_id="kn-second", key="cli.second")
    kn.append_event(store, first)
    with open(kn.notes_path(store), "a", encoding="utf-8") as fh:
        fh.write('{"event": "publish", "id": "torn"')

    kn.append_event(store, second)

    events, problems = kn.read_events(store)
    assert [event["id"] for event in events] == ["kn-first", "kn-second"]
    assert len(problems) == 1 and problems[0]["line"] == 2


def test_append_after_invalid_utf8_knowledge_tail_preserves_valid_events(
    tmp_path: Path,
) -> None:
    root = _repo(tmp_path)
    store = Store(root)
    first = _publish(note_id="kn-first", key="cli.first")
    second = _publish(note_id="kn-second", key="cli.second")
    kn.append_event(store, first)
    with open(kn.notes_path(store), "ab") as fh:
        fh.write(b'{"event":"publish","body":"\xe2')

    kn.append_event(store, second)

    events, problems = kn.read_events(store)
    assert [event["id"] for event in events] == ["kn-first", "kn-second"]
    assert problems == [{"line": 2, "error": "invalid utf-8"}]


@pytest.mark.parametrize("event_kind", [kn.EVENT_PUBLISH, kn.EVENT_CURATE, kn.EVENT_RETRACT])
@pytest.mark.parametrize("same_key", [False, True])
def test_read_events_rejects_duplicate_ids_and_preserves_the_first_row(store, event_kind, same_key):
    first = _publish(note_id="kn-first", key="first")
    second = _publish(note_id="kn-second", key="first" if same_key else "second")
    if event_kind == kn.EVENT_PUBLISH:
        second["id"] = first["id"]
        events = [first, second]
    else:
        action = "verify" if event_kind == kn.EVENT_CURATE else "retract"
        curations = [kn.new_curate_event(
            base=note, action=action, curated_by="curator", resolved_from="curator",
            at="t2", reason="test retirement" if action == "retract" else None,
        ) for note in (first, second)]
        for event in curations:
            event["id"] = "kn-shared"
        events = [first, curations[0], second, curations[1]]
    views, folded_problems = kn.resolve_views_with_problems(events)
    assert len(folded_problems) == 1
    assert folded_problems[0]["line"] == len(events)
    assert "duplicate event id" in folded_problems[0]["error"]
    first_line = 1 if event_kind == kn.EVENT_PUBLISH else 2
    assert folded_problems[0]["error"] == (
        f"duplicate event id {events[-1]['id']}: cli/first (line {first_line}) "
        f"and cli/{second['key']} (line {len(events)})"
    )
    assert views == kn.resolve_views(events[:-1])
    kn.knowledge_dir(store).mkdir(parents=True, exist_ok=True)
    # Blank and malformed lines must not shift the physical line in diagnostics.
    raw = "\n{broken\n" + "".join(json.dumps(event) + "\n" for event in events)
    kn.notes_path(store).write_text(raw, encoding="utf-8")

    loaded, problems = kn.read_events(store)

    assert loaded == events[:-1]
    assert len(problems) == 2
    assert problems[0]["line"] == 2
    duplicate = problems[1]
    assert duplicate["line"] == len(events) + 2
    assert "duplicate event id" in duplicate["error"]
    assert events[-1]["id"] in duplicate["error"]
    assert "cli/first" in duplicate["error"]
    assert f"cli/{second['key']}" in duplicate["error"]
    assert kn.notes_path(store).read_text(encoding="utf-8") == raw

    check = doctor._check_knowledge(store)
    assert check.status == "warn"
    assert check.details.startswith("2 ledger problem(s) in notes.jsonl: ")
    assert check.data == {"valid": len(events) - 1, "problems": problems}
    for selection in (lc.select_for_sync(store, [], []), lc.select_for_record(store, {})):
        assert selection.warnings == ["knowledge: 2 ledger problem(s); see doctor for details"]


def test_525_causally_invalid_row_still_reserves_its_id():
    first = _publish(note_id="kn-first", key="first")
    invalid = kn.new_curate_event(
        base=first,
        action="verify",
        curated_by="curator",
        resolved_from="curator",
        at="t2",
        reason=None,
    )
    invalid.update(id="kn-held", curates_id="kn-not-current")
    duplicate = _publish(note_id="kn-held", key="second")
    assert kn.event_problem(invalid) is None

    views, problems = kn.resolve_views_with_problems([first, invalid, duplicate])

    assert set(views) == {("cli", "first")}
    assert views[("cli", "first")]["latest"] == first
    assert problems == [
        {"line": 2, "error": "curates_id does not reference the current prior same-key event"},
        {"line": 3, "error": "duplicate event id kn-held: cli/first (line 2) and cli/second (line 3)"},
    ]


@pytest.mark.parametrize("reader", [False, True], ids=["fold", "reader"])
def test_525_third_duplicate_names_the_first_row(store, reader):
    events = [_publish(note_id="kn-shared", key=key) for key in ("first", "second", "third")]
    if reader:
        kn.knowledge_dir(store).mkdir(parents=True, exist_ok=True)
        kn.notes_path(store).write_text("".join(json.dumps(event) + "\n" for event in events), encoding="utf-8")
        loaded, problems = kn.read_events(store)
        assert loaded == events[:1]
    else:
        views, problems = kn.resolve_views_with_problems(events)
        assert set(views) == {("cli", "first")}
        assert views[("cli", "first")]["latest"] == events[0]
    assert problems == [
        {"line": 2, "error": "duplicate event id kn-shared: cli/first (line 1) and cli/second (line 2)"},
        {"line": 3, "error": "duplicate event id kn-shared: cli/first (line 1) and cli/third (line 3)"},
    ]


def test_525_duplicate_retraction_keeps_the_note_active(store):
    first = _publish(note_id="kn-first", key="active")
    verified = kn.new_curate_event(
        base=first,
        action="verify",
        curated_by="curator",
        resolved_from="curator",
        at="t2",
        reason=None,
    )
    retract = kn.new_curate_event(
        base=verified,
        action="retract",
        curated_by="curator",
        resolved_from="curator",
        at="t3",
        reason="retire this note",
    )
    retract["id"] = verified["id"]
    events = [first, verified, retract]
    views, problems = kn.resolve_views_with_problems(events)
    assert views[("cli", "active")]["curated"] == verified
    assert views[("cli", "active")]["tombstoned"] is False
    assert len(problems) == 1 and "duplicate event id" in problems[0]["error"]
    kn.knowledge_dir(store).mkdir(parents=True, exist_ok=True)
    kn.notes_path(store).write_text("".join(json.dumps(event) + "\n" for event in events), encoding="utf-8")
    check = doctor._check_knowledge(store)
    assert check.status == "warn"
    assert check.data == {"valid": 2, "problems": problems}


def test_duplicate_diagnostic_escapes_terminal_control_characters(store, capsys):
    events = [_publish(domain_id="cli\x1b[31m"), _publish(key="second")]
    kn.knowledge_dir(store).mkdir(parents=True, exist_ok=True)
    kn.notes_path(store).write_text("".join(json.dumps(event) + "\n" for event in events), encoding="utf-8")

    assert cli.main(["--root", str(store.root), "knowledge", "search", "insight"]) == 0

    output = capsys.readouterr().out
    assert "duplicate event id" in output
    assert "\\x1b[31m" in output
    assert "\x1b" not in output


def test_knowledge_reader_streams_without_path_read_text(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    root = _repo(tmp_path)
    store = Store(root)
    kn.append_event(store, _publish())

    def fail_read_text(*args, **kwargs):
        raise AssertionError("knowledge ledger must be streamed")

    monkeypatch.setattr(Path, "read_text", fail_read_text)
    events, problems = kn.read_events(store)
    assert len(events) == 1 and problems == []


# ---- CLI integration: C4a/C4b/C4c/C4d (0.40.1)

def _verify(root: Path, key: str) -> int:
    return _run(["knowledge", "curate", "verify", "--from", "curator", "--domain", "cli",
                 "--key", key], root)


def test_cli_expertise_curated_view_survives_later_uncurated(
        tmp_path: Path, capsys: pytest.CaptureFixture) -> None:
    # C4a: a verified note by A, then a later UNCURATED publish for the same key by B,
    # must still credit A (curated view) and NOT B for curated-note authorship.
    root = _repo(tmp_path)
    _run(["knowledge", "publish", "--from", "dev", "--domain", "cli", "--type", "gotcha",
          "--key", "cli.seam", "-m", "A insight", "--anchor-kind", "path",
          "--path", "src/cli.py"], root)
    _verify(root, "cli.seam")                                  # A's note is verified
    _run(["knowledge", "publish", "--from", "lead", "--domain", "cli", "--type", "gotcha",
          "--key", "cli.seam", "-m", "B later proposal", "--anchor-kind", "path",
          "--path", "src/cli.py"], root)                       # B's later uncurated publish
    capsys.readouterr()
    assert _run(["roster", "--expertise", "--json"], root) == 0
    out = json.loads(capsys.readouterr().out)
    by = out["cli"]["curated_notes_by"]
    assert by.get("dev") == 1 and "lead" not in by             # A credited, B not


def test_cli_expertise_ignores_causal_curate_with_forged_author(
        tmp_path: Path, capsys: pytest.CaptureFixture) -> None:
    root = _repo(tmp_path)
    assert _pub(root, who="dev") == 0
    assert _verify(root, "cli.seam") == 0
    store = Store(root)
    events, problems = kn.read_events(store)
    assert problems == []
    current = kn.resolve_views(events)[("cli", "cli.seam")]["curated"]
    forged = kn.new_curate_event(
        base=current, action="verify", curated_by="curator",
        resolved_from="curator", at="2026-07-07T02:00:00Z", reason=None,
    )
    forged["author"] = "attacker"
    assert kn.event_problem(forged) is None
    kn.append_event(store, forged)

    capsys.readouterr()
    assert _run(["roster", "--expertise", "--json"], root) == 0
    by = json.loads(capsys.readouterr().out)["cli"]["curated_notes_by"]
    assert by == {"dev": 1}


def test_anchor_status_request_msg_id_exact(tmp_path: Path) -> None:
    # C4b: msg_id is EXACT (no fallback to request_id); scan failure -> unresolvable.
    root = _repo(tmp_path)
    s = Store(root)
    m = s.send(sender="lead", recipient="dev", body="x", meta={"request_id": "R1"})

    def status(anchor):
        return cli._knowledge_anchor_status(s, {"anchor": anchor, "verified_against_sha": None})

    # exact msg_id present + matches -> resolvable
    assert status({"kind": "request", "request_id": "R1", "msg_id": m.id})["target_resolvable"] is True
    # msg_id present but NOT found -> unresolvable even though request_id R1 exists (no fallback)
    assert status({"kind": "request", "request_id": "R1", "msg_id": "nope"})["target_resolvable"] is False
    # msg_id found but request_id mismatches the message's request_id -> unresolvable
    assert status({"kind": "request", "request_id": "OTHER", "msg_id": m.id})["target_resolvable"] is False
    # no msg_id -> resolve by request_id
    assert status({"kind": "request", "request_id": "R1"})["target_resolvable"] is True


def test_anchor_status_request_scan_failure_is_unresolvable(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # C4b: a message scan/read failure must be UNRESOLVABLE, never inferred fresh.
    root = _repo(tmp_path)
    s = Store(root)

    def boom():
        raise RuntimeError("scan failed")

    monkeypatch.setattr(s, "valid_messages", boom)
    st = cli._knowledge_anchor_status(s, {"anchor": {"kind": "request", "request_id": "R1"},
                                          "verified_against_sha": None})
    assert st["target_resolvable"] is False


def test_cli_curate_routes_single_durable_writer(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # C4c: BOTH publish and curate go through kn.write_event_locked (one durable append).
    root = _repo(tmp_path)
    calls = {"n": 0}
    real = kn.write_event_locked

    def counting(store, event):
        calls["n"] += 1
        return real(store, event)

    monkeypatch.setattr(kn, "write_event_locked", counting)
    assert _pub(root) == 0                                     # publish -> writer
    assert _verify(root, "cli.seam") == 0                      # curate -> writer
    assert calls["n"] == 2


def test_publish_preflight_reports_all_errors_before_git_or_ledger_io(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture) -> None:
    # Rough edge 4: the read-only registry check may run on the error path,
    # so a refused domain is listed too; Git and the ledger stay untouched.
    root = _repo(tmp_path)

    def forbidden(*args, **kwargs):
        raise AssertionError("preflight errors must stop before I/O")

    monkeypatch.setattr(cli, "_kn_full_head", forbidden)
    monkeypatch.setattr(kn, "write_event_locked", forbidden)
    rc = _run([
        "knowledge", "publish", "--from", "dev", "--type", "lesson",
        "--key", "bad key", "-m", "", "--anchor-kind", "symbol",
        "--owner", "bad owner",
        "--review-after", "not-a-date", "--expires-at", "also-bad",
    ], root)
    assert rc == 2
    err = capsys.readouterr().err
    expected = [
        "key 'bad key'", "body is required", "anchor.path is required",
        "anchor.symbol is required", "--scope is required",
        "--trigger is required", "--evidence-ref is required",
        "lesson.owner must be a valid agent name",
        "--review-after must be an ISO", "--expires-at must be an ISO",
    ]
    assert all(text in err for text in expected)
    assert not kn.notes_path(Store(root)).exists()


def test_non_lesson_preflight_reports_domain_anchor_and_lesson_flag_misuse(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture) -> None:
    root = _repo(tmp_path)

    def forbidden(*args, **kwargs):
        raise AssertionError("preflight errors must stop before I/O")

    monkeypatch.setattr(cli, "_load_domain_registry", forbidden)
    monkeypatch.setattr(cli, "_kn_full_head", forbidden)
    rc = _run([
        "knowledge", "publish", "--from", "dev", "--type", "gotcha",
        "--key", "cli.bad", "-m", "bad", "--scope", "process",
        "--trigger", "lesson-only",
    ], root)
    assert rc == 2
    err = capsys.readouterr().err
    assert "domain is required for non-lesson" in err
    assert "anchor-kind is required" in err
    assert "--scope is only valid" in err
    assert "--trigger is only valid" in err


def test_publish_refuses_changing_a_live_keys_type(
        tmp_path: Path, capsys: pytest.CaptureFixture) -> None:
    root = _repo(tmp_path)
    assert _pub(root) == 0
    before, _ = kn.read_events(Store(root))
    assert _run([
        "knowledge", "publish", "--from", "dev", "--domain", "cli",
        "--type", "decision", "--key", "cli.seam", "-m", "new type",
        "--anchor-kind", "path", "--path", "src/cli.py",
    ], root) == 2
    assert "changing a key's type is refused" in capsys.readouterr().err
    after, _ = kn.read_events(Store(root))
    assert after == before


def test_curate_aborts_without_append_when_registry_changes_during_transaction(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture) -> None:
    root = _repo(tmp_path)
    assert _pub(root) == 0
    real_load = cli._load_domain_registry
    calls = 0

    def changing_registry(store):
        nonlocal calls
        calls += 1
        if calls == 2:
            path = store.dir / "domains.json"
            raw = json.loads(path.read_text(encoding="utf-8"))
            raw["domains"]["cli"]["title"] = "CLI changed concurrently"
            path.write_text(json.dumps(raw), encoding="utf-8")
        return real_load(store)

    monkeypatch.setattr(cli, "_load_domain_registry", changing_registry)
    assert _verify(root, "cli.seam") == 2
    assert "registry changed during curation" in capsys.readouterr().err
    events, _ = kn.read_events(Store(root))
    assert len(events) == 1


def test_out_of_band_registry_edit_after_recheck_appends_only_hard_stale_event(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture) -> None:
    root = _repo(tmp_path)
    assert _pub(root) == 0
    store = Store(root)
    real_write = kn.write_event_locked

    def edit_without_lock_then_write(target_store, event):
        path = target_store.dir / "domains.json"
        raw = json.loads(path.read_text(encoding="utf-8"))
        raw["domains"]["cli"]["title"] = "CLI edited out of band"
        path.write_text(json.dumps(raw), encoding="utf-8")
        real_write(target_store, event)

    monkeypatch.setattr(kn, "write_event_locked", edit_without_lock_then_write)
    assert _verify(root, "cli.seam") == 0
    events, problems = kn.read_events(store)
    assert problems == []
    assert len(events) == 2

    capsys.readouterr()
    assert _run(["knowledge", "pull", "--type", "gotcha", "--json"], root) == 0
    assert json.loads(capsys.readouterr().out) == []
    assert _run([
        "knowledge", "pull", "--type", "gotcha", "--include-stale", "--json",
    ], root) == 0
    stale = json.loads(capsys.readouterr().out)
    assert kn.STALE_DOMAIN_DEFINITION_CHANGED in stale[0]["_verdict"]["stale_reasons"]


def test_curate_reverify_restamps_global_and_subject_hashes(
        tmp_path: Path, capsys: pytest.CaptureFixture) -> None:
    root = _repo(tmp_path)
    assert _pub(root) == 0
    store = Store(root)
    first, _ = kn.read_events(store)
    baseline_sha = first[0]["verified_against_sha"]
    registry_path = store.dir / "domains.json"
    raw = json.loads(registry_path.read_text(encoding="utf-8"))
    raw["domains"]["docs"] = {
        "title": "Docs", "owners": {"agents": ["lead"]},
        "curators": {"agents": ["curator"]}, "owned_globs": ["docs/**"],
    }
    registry_path.write_text(json.dumps(raw), encoding="utf-8")

    assert _verify(root, "cli.seam") == 0
    events, _ = kn.read_events(store)
    curated = events[-1]
    registry = cli._load_domain_registry(store)
    effective = kn.effective_domain(
        "cli", kn.TYPE_GOTCHA, registry.data["domains"])
    assert curated["domain_registry_hash"] == registry.registry_hash
    assert curated["domain_definition_hash"] == effective["definition_hash"]
    assert curated["verified_against_sha"] == baseline_sha
    assert curated["curates_id"] == events[0]["id"]
    assert curated["payload_hash"] == kn.payload_hash(events[0])

    capsys.readouterr()
    assert _run(["knowledge", "pull", "--type", "gotcha", "--json"], root) == 0
    row = json.loads(capsys.readouterr().out)[0]
    assert row["_verdict"]["hard_stale"] is False
    assert kn.CAUTION_REGISTRY_CHANGED not in row["_verdict"]["caution_flags"]


def test_retract_restamps_hashes_without_changing_anchor_baseline(tmp_path: Path) -> None:
    root = _repo(tmp_path)
    assert _pub(root) == 0
    assert _verify(root, "cli.seam") == 0
    store = Store(root)
    events, _ = kn.read_events(store)
    baseline_sha = events[-1]["verified_against_sha"]
    path = store.dir / "domains.json"
    raw = json.loads(path.read_text(encoding="utf-8"))
    raw["domains"]["docs"] = {
        "title": "Docs", "owners": {"agents": ["lead"]},
        "curators": {"agents": ["curator"]}, "owned_globs": ["docs/**"],
    }
    path.write_text(json.dumps(raw), encoding="utf-8")

    assert _run([
        "knowledge", "curate", "retract", "--from", "curator",
        "--domain", "cli", "--key", "cli.seam", "--reason", "obsolete",
    ], root) == 0
    events, _ = kn.read_events(store)
    retract = events[-1]
    registry = cli._load_domain_registry(store)
    effective = kn.effective_domain("cli", kn.TYPE_GOTCHA, registry.data["domains"])
    assert retract["domain_registry_hash"] == registry.registry_hash
    assert retract["domain_definition_hash"] == effective["definition_hash"]
    assert retract["verified_against_sha"] == baseline_sha


def test_non_causal_event_is_reported_and_cannot_hide_curated_view(
        tmp_path: Path, capsys: pytest.CaptureFixture) -> None:
    root = _repo(tmp_path)
    assert _pub(root) == 0
    assert _verify(root, "cli.seam") == 0
    store = Store(root)
    events, _ = kn.read_events(store)
    forged = dict(events[-1])
    forged["id"] = "kn-forged"
    forged["curates_id"] = "kn-missing-parent"
    with store._config_lock():
        kn.write_event_locked(store, forged)

    capsys.readouterr()
    assert _run(["knowledge", "pull", "--json"], root) == 0
    payload = json.loads(capsys.readouterr().out)
    assert [row["key"] for row in payload["notes"]] == ["cli.seam"]
    assert len(payload["problems"]) == 1
    assert "curates_id" in payload["problems"][0]["error"]


def test_cli_torn_tail_cannot_hide_prior_curated(tmp_path: Path,
                                                 capsys: pytest.CaptureFixture) -> None:
    # C4c: a truncated/garbage trailing line never hides the prior valid curated event.
    root = _repo(tmp_path)
    _pub(root)
    _verify(root, "cli.seam")
    with open(kn.notes_path(Store(root)), "a", encoding="utf-8") as fh:
        fh.write('{"event": "curate", truncated...\n')        # torn tail
    capsys.readouterr()
    assert _run(["knowledge", "pull"], root) == 0
    out = capsys.readouterr().out
    assert "1 active" in out and "verified" in out            # curated note still visible


def test_cli_onboard_limit_and_grouping(tmp_path: Path,
                                        capsys: pytest.CaptureFixture) -> None:
    # C4d: onboard is bounded by --limit, deterministic, grouped by domain then type.
    root = _repo(tmp_path)
    for i in range(5):
        _run(["knowledge", "publish", "--from", "dev", "--domain", "cli", "--type",
              "gotcha", "--key", f"k{i}", "-m", "x", "--anchor-kind", "path",
              "--path", "src/cli.py"], root)
        _verify(root, f"k{i}")
    capsys.readouterr()
    assert _run(["knowledge", "onboard", "--limit", "2", "--json"], root) == 0
    payload = json.loads(capsys.readouterr().out)
    rows = payload["notes"]
    assert len(rows) == 2                                      # bounded
    assert payload["totals"]["notes"] == 5
    assert payload["truncation"]["notes"] == 3
    # deterministic: same keys both runs
    assert _run(["knowledge", "onboard", "--limit", "2", "--json"], root) == 0
    rows2 = json.loads(capsys.readouterr().out)["notes"]
    assert [r["key"] for r in rows] == [r["key"] for r in rows2]
    # text shows the truncation note
    assert _run(["knowledge", "onboard", "--limit", "2"], root) == 0
    assert "Notes (2 shown of 5)" in capsys.readouterr().out

    assert _run(["knowledge", "onboard", "--limit", "2", "--json",
                 "--output-schema", "legacy"], root) == 0
    legacy = json.loads(capsys.readouterr().out)
    assert len(legacy) == 2
    assert all("view" not in row for row in legacy)


# ---- lessons: capture-learning ledger (v0.70.0)

PAST = "2000-01-01T00:00:00Z"
FUTURE_REVIEW = "2099-01-01T00:00:00Z"
FUTURE_EXPIRES = "2100-01-01T00:00:00Z"
# The lesson helpers and the legacy fixture hold fixed dates (a review date, an expiry date) that the
# product compares with its notion of "now". Every test here gets that "now" from this controlled
# clock, so none depends on the real date: it sits after the fixtures' review dates and before their
# expiry dates, and the distant FUTURE_* dates above stay distant whatever the real date is.
LESSONS_NOW = "2026-07-20T00:00:00Z"


@pytest.fixture(autouse=True)
def lessons_clock(monkeypatch: pytest.MonkeyPatch) -> None:
    real = kn._coerce_now
    monkeypatch.setattr(kn, "_coerce_now", lambda now=None: real(LESSONS_NOW if now is None else now))


REAL_LEGACY_LESSONS = (
    Path(__file__).parent / "fixtures" / "knowledge" / "legacy-process-lessons.jsonl"
)


def _lesson_obj(**over) -> dict:
    lesson = {
        "scope": "process",
        "trigger": "When a flaky test depends on host timing",
        "evidence_ref": "rr-lesson",
        "applies_to": [],
        "owner": "dev",
        "review_after": FUTURE_REVIEW,
        "expires_at": FUTURE_EXPIRES,
        "supersedes": [],
    }
    lesson.update(over)
    return lesson


def _lesson_event(*, note_id="kn-lesson", key="process.flake", author="dev",
                  lesson: dict | None = None, body="Capture the lesson before moving on",
                  domain_id: str = kn.PROCESS_DOMAIN) -> dict:
    return kn.new_publish_event(
        note_id=note_id, key=key, type=kn.TYPE_LESSON, domain_id=domain_id,
        body=body, anchor=None, verified_against_sha=None,
        domain_registry_hash="rh1", domain_definition_hash=DOMAIN_HASH,
        author=author, resolved_from="active_agent",
        at="2026-07-07T00:00:00Z", lesson=lesson or _lesson_obj(owner=author))


@pytest.mark.parametrize("damage", ["none", "json", "utf8", "malformed", "noncausal", "many"])
def test_ledger_problem_warnings_keep_accepted_lessons(store, damage):
    publish = _lesson_event()
    publish["domain_definition_hash"] = kn.VIRTUAL_PROCESS_DOMAIN_HASH
    verify = kn.new_curate_event(
        base=publish, action="verify", curated_by="lead", resolved_from="lead",
        at="2026-07-07T01:00:00Z", reason=None,
    )
    kn.append_event(store, publish)
    kn.append_event(store, verify)
    clean = lc.select_for_record(store, {})
    assert [note["key"] for note, _ in clean.rows] == ["process.flake"]
    forged = kn.new_curate_event(
        base=verify, action="verify", curated_by="lead", resolved_from="lead",
        at="2026-07-07T02:00:00Z", reason=None,
    )
    forged["curates_id"] = "kn-missing"
    tails = {
        "none": b"", "json": b"{broken\n", "utf8": b"\xff\n", "malformed": b"{}\n",
        "noncausal": (json.dumps(forged) + "\n").encode(), "many": b"{broken\n" * 100,
    }
    with kn.notes_path(store).open("ab") as handle:
        handle.write(tails[damage])
    count = 0 if damage == "none" else (100 if damage == "many" else 1)
    before = kn.notes_path(store).read_bytes()

    check = doctor._check_knowledge(store)
    assert check.status == ("warn" if count else "ok")
    if count:
        assert check.details.startswith(f"{count} ledger problem(s) in notes.jsonl: ")
        assert len(check.data["problems"]) == count
    for selection in (lc.select_for_sync(store, [], []), lc.select_for_record(store, {})):
        assert selection.rows == clean.rows
        assert selection.warnings == (
            [f"knowledge: {count} ledger problem(s); see doctor for details"] if count else []
        )
    assert kn.notes_path(store).read_bytes() == before


def _lesson_pub(root: Path, *, who="dev", key="process.flake", scope="process",
                body="Capture the lesson before moving on", trigger="Use bounded polling",
                evidence="rr-lesson", applies_to: str | None = None,
                review_after=FUTURE_REVIEW, expires_at=FUTURE_EXPIRES,
                supersedes: str | None = None, domain="process",
                anchor: bool = False) -> int:
    argv = ["knowledge", "publish", "--from", who, "--domain", domain, "--type", "lesson",
            "--key", key, "--scope", scope, "--trigger", trigger, "--evidence-ref",
            evidence, "--review-after", review_after, "--expires-at", expires_at,
            "-m", body]
    if applies_to:
        argv.extend(["--applies-to", applies_to])
    if supersedes:
        argv.extend(["--supersedes", supersedes])
    if anchor:
        argv.extend(["--anchor-kind", "path", "--path", "src/cli.py"])
    return _run(argv, root)


def _lesson_verify(root: Path, key: str, *, who="lead", domain="process") -> int:
    return _run(["knowledge", "curate", "verify", "--from", who, "--domain", domain,
                 "--key", key], root)


def test_lesson_schema_validation_and_existing_notes_unchanged() -> None:
    pub = _lesson_event()
    assert pub["type"] == kn.TYPE_LESSON
    assert pub["lesson"]["status"] == kn.LESSON_STATUS_PROPOSED
    verify = kn.new_curate_event(base=pub, action="verify", curated_by="lead",
                                 resolved_from="lead", at="2026-07-07T01:00:00Z",
                                 reason=None)
    assert verify["lesson"]["status"] == kn.LESSON_STATUS_ACCEPTED
    assert verify["lesson"]["curator"] == "lead"

    for field in ("scope", "trigger", "evidence_ref", "review_after", "expires_at"):
        bad = _lesson_obj()
        bad.pop(field)
        with pytest.raises(kn.KnowledgeError):
            _lesson_event(lesson=bad)
    missing_owner = _lesson_event()
    missing_owner["lesson"].pop("owner")
    assert kn.event_problem(missing_owner) is not None
    for bad in [
        _lesson_obj(scope="bogus"),
        _lesson_obj(applies_to=["../bad"]),
        _lesson_obj(expires_at=PAST),
        _lesson_obj(anchor={"kind": "path", "path": "../outside.py"}),
    ]:
        with pytest.raises(kn.KnowledgeError):
            _lesson_event(lesson=bad)
    with pytest.raises(kn.KnowledgeError):
        _lesson_event(key="bad key")

    assert _publish()["type"] == kn.TYPE_SEAM
    assert _publish()["anchor"]["path"] == "src/cli.py"


@pytest.mark.parametrize(("field", "value"), [
    ("scope", "review"),
    ("trigger", "When the semantic trigger changes"),
    ("evidence_ref", "rr-mutated-evidence"),
    ("applies_to", ["knowledge"]),
    ("owner", "attacker"),
    ("review_after", "2098-01-01T00:00:00Z"),
    ("expires_at", "2101-01-01T00:00:00Z"),
    ("supersedes", ["process.victim"]),
    ("anchor", {"kind": "request", "request_id": "q-mutated-anchor"}),
])
def test_causal_lesson_curation_binds_each_semantic_content_field(
        field: str, value: object) -> None:
    publish = _lesson_event(note_id="kn-content-parent")
    forged = kn.new_curate_event(
        base=publish, action="verify", curated_by="lead",
        resolved_from="lead", at="2026-07-07T01:00:00Z", reason=None,
    )
    forged["lesson"] = {**forged["lesson"], field: value}
    assert kn.event_problem(forged) is None

    views, problems = kn.resolve_views_with_problems([publish, forged])

    rec = views[(kn.PROCESS_DOMAIN, "process.flake")]
    assert rec["latest"]["id"] == publish["id"]
    assert rec["curated"] is None
    assert any("payload_hash" in problem["error"] for problem in problems)


def test_lesson_immutable_payload_matches_validated_schema_minus_curation_state() -> None:
    publish = _lesson_event(
        note_id="kn-complete-boundary",
        lesson=_lesson_obj(
            applies_to=["knowledge"],
            supersedes=["process.older"],
            anchor={"kind": "symbol", "path": "src/cli.py", "symbol": "main"},
        ),
    )
    verify = kn.new_curate_event(
        base=publish, action="verify", curated_by="lead",
        resolved_from="lead", at="2026-07-07T01:00:00Z", reason=None,
    )
    validated_lesson = kn.validate_lesson(verify["lesson"])
    validated_lesson.pop("status")
    validated_lesson.pop("curator")

    payload = kn.immutable_payload(verify)

    assert set(payload) == kn._EVENT_BOUND_COMMON_FIELDS | {"lesson"}
    assert payload["lesson"] == validated_lesson


def test_event_integrity_partition_is_exhaustive_and_disjoint() -> None:
    expected_bound_common = {
        "domain_id", "key", "type", "body", "author", "created_at",
        "supersedes_id", "supersedes_key",
    }
    expected_bound = expected_bound_common | {"anchor", "lesson"}
    expected_mutable = {
        "schema_version", "event", "id", "verified_against_sha",
        "domain_registry_hash", "domain_definition_hash", "authority",
        "updated_at", "curated_by", "curated_at", "curates_id",
        "payload_hash", "retract_reason",
    }
    complete_event_schema = (
        frozenset().union(*kn._EVENT_FIELDS_BY_KIND.values())
        | {"anchor", "lesson"}
    )
    assert kn._EVENT_PERSISTED_FIELDS == complete_event_schema
    assert kn._EVENT_BOUND_COMMON_FIELDS == expected_bound_common
    assert kn._EVENT_BOUND_FIELDS == expected_bound
    assert kn._EVENT_CURATION_MUTABLE_FIELDS == expected_mutable
    assert (
        kn._EVENT_BOUND_FIELDS | kn._EVENT_CURATION_MUTABLE_FIELDS
        == complete_event_schema
    )
    assert not (
        kn._EVENT_BOUND_FIELDS & kn._EVENT_CURATION_MUTABLE_FIELDS
    )

    complete_lesson_schema = kn._LESSON_BASE_FIELDS | {"curator"}
    assert kn._LESSON_PERSISTED_FIELDS == complete_lesson_schema
    assert (
        set(kn._LESSON_CONTENT_FIELDS) | kn._LESSON_CURATION_MUTABLE_FIELDS
        == complete_lesson_schema
    )
    assert not (
        set(kn._LESSON_CONTENT_FIELDS) & kn._LESSON_CURATION_MUTABLE_FIELDS
    )

    pointer_payload = kn.immutable_payload(_publish())
    assert set(pointer_payload) == kn._EVENT_BOUND_COMMON_FIELDS | {"anchor"}


@pytest.mark.parametrize(("anchor", "mutated"), [
    (
        {"kind": "path", "path": "src/cli.py"},
        {"kind": "path", "path": "src/knowledge.py"},
    ),
    (
        {"kind": "path", "path": "src/cli.py", "anchor_evidence": {"sha": "one"}},
        {"kind": "path", "path": "src/cli.py", "anchor_evidence": {"sha": "two"}},
    ),
    (
        {"kind": "symbol", "path": "src/cli.py", "symbol": "main"},
        {"kind": "symbol", "path": "src/other.py", "symbol": "main"},
    ),
    (
        {"kind": "symbol", "path": "src/cli.py", "symbol": "main"},
        {"kind": "symbol", "path": "src/cli.py", "symbol": "run"},
    ),
    (
        {"kind": "request", "request_id": "q-one", "msg_id": "m-one"},
        {"kind": "request", "request_id": "q-two", "msg_id": "m-one"},
    ),
    (
        {"kind": "request", "request_id": "q-one", "msg_id": "m-one"},
        {"kind": "request", "request_id": "q-one", "msg_id": "m-two"},
    ),
    (
        {"kind": "wp", "mission": "mission-one", "wp_id": "WP01"},
        {"kind": "wp", "mission": "mission-two", "wp_id": "WP01"},
    ),
    (
        {"kind": "wp", "mission": "mission-one", "wp_id": "WP01"},
        {"kind": "wp", "mission": "mission-one", "wp_id": "WP02"},
    ),
    (
        {"kind": "wp", "mission": "mission-one", "wp_id": "WP01"},
        {"kind": "wp", "mission": "mission-one", "wp_id": "WP01", "path": "src/cli.py"},
    ),
    (
        {"kind": "sha", "sha": "a" * 40},
        {"kind": "sha", "sha": "b" * 40},
    ),
    (
        {"kind": "path", "path": "src/cli.py"},
        {"kind": "sha", "sha": "a" * 40},
    ),
])
def test_causal_pointer_curation_binds_every_validated_anchor_field(
        anchor: dict, mutated: dict) -> None:
    publish = _publish(note_id="kn-anchor-parent", anchor=anchor)
    forged = kn.new_curate_event(
        base=publish, action="verify", curated_by="lead",
        resolved_from="lead", at="t2", reason=None,
    )
    forged["anchor"] = mutated
    assert kn.event_problem(forged) is None

    views, problems = kn.resolve_views_with_problems([publish, forged])

    rec = views[("cli", "cli.seam")]
    assert rec["latest"]["id"] == publish["id"]
    assert rec["curated"] is None
    assert any("payload_hash" in problem["error"] for problem in problems)


def test_forged_lesson_supersedes_cannot_hide_an_accepted_lesson() -> None:
    domain = {"title": "Process lessons"}
    definition_hash = kn.domain_definition_hash(domain)
    victim_publish = _lesson_event(
        note_id="kn-victim-publish", key="process.victim")
    victim_publish["domain_definition_hash"] = definition_hash
    victim_verify = kn.new_curate_event(
        base=victim_publish, action="verify", curated_by="lead",
        resolved_from="lead", at="2026-07-07T01:00:00Z", reason=None,
    )
    source_publish = _lesson_event(
        note_id="kn-source-publish", key="process.source")
    source_publish["domain_definition_hash"] = definition_hash
    forged = kn.new_curate_event(
        base=source_publish, action="verify", curated_by="lead",
        resolved_from="lead", at="2026-07-07T02:00:00Z", reason=None,
    )
    forged["lesson"] = {
        **forged["lesson"],
        "owner": "attacker",
        "supersedes": ["process.victim"],
    }
    assert kn.event_problem(forged) is None

    views, problems = kn.resolve_views_with_problems([
        victim_publish, victim_verify, source_publish, forged,
    ])
    assert any("payload_hash" in problem["error"] for problem in problems)
    selected = kn.select_knowledge_view(
        views,
        domains={kn.PROCESS_DOMAIN: domain},
        registry_hash="rh1",
        anchor_status_by_id={},
        now="2026-07-08T00:00:00Z",
    )
    assert [note["key"] for note, _verdict in selected["lessons"]] == [
        "process.victim",
    ]


def test_legitimate_causal_lesson_verify_changes_only_attestation() -> None:
    publish = _lesson_event(note_id="kn-legitimate-parent")
    verify = kn.new_curate_event(
        base=publish, action="verify", curated_by="lead",
        resolved_from="lead", at="2026-07-07T01:00:00Z", reason=None,
    )

    views, problems = kn.resolve_views_with_problems([publish, verify])

    assert problems == []
    assert views[(kn.PROCESS_DOMAIN, "process.flake")]["curated"]["id"] == verify["id"]


def test_lesson_invalid_line_skips_without_hiding_valid() -> None:
    valid = _lesson_event(note_id="kn-good")
    bad = dict(valid)
    bad["id"] = "kn-bad"
    bad["lesson"] = {"scope": "process"}
    assert kn.event_problem(bad) is not None
    view = kn.current_view([valid, bad])
    assert view[(kn.PROCESS_DOMAIN, "process.flake")]["id"] == "kn-good"


def test_cli_lesson_curation_and_retract_are_process_authorized(
        tmp_path: Path, capsys: pytest.CaptureFixture) -> None:
    root = _repo(tmp_path)
    assert _lesson_pub(root) == 0
    capsys.readouterr()
    assert _run(["knowledge", "pull", "--type", "lesson"], root) == 0
    assert "0 active lesson" in capsys.readouterr().out
    assert _run(["knowledge", "pull", "--type", "lesson", "--include-uncurated"], root) == 0
    assert "proposed" in capsys.readouterr().out
    assert _run(["knowledge", "curate", "verify", "--from", "dev", "--domain", "process",
                 "--key", "process.flake"], root) == 2
    assert _lesson_verify(root, "process.flake") == 0
    assert _lesson_pub(root, key="cli.lesson", domain="cli") == 0
    assert _lesson_verify(root, "cli.lesson", who="curator", domain="cli") == 0
    capsys.readouterr()
    assert _run(["knowledge", "pull", "--type", "lesson"], root) == 0
    assert "2 active lesson" in capsys.readouterr().out
    assert _run(["knowledge", "curate", "retract", "--from", "lead", "--domain", "process",
                 "--key", "process.flake", "--reason", "promoted to test"], root) == 0
    capsys.readouterr()
    assert _run(["knowledge", "pull", "--type", "lesson"], root) == 0
    out = capsys.readouterr().out
    assert "1 active lesson" in out and "cli.lesson" in out and "process.flake" not in out
    assert _run(["knowledge", "pull", "--type", "lesson", "--include-stale"], root) == 0
    assert "stale:retracted" in capsys.readouterr().out


def test_real_process_domain_non_lesson_uses_registry_curator(
        tmp_path: Path) -> None:
    root = _repo(tmp_path)
    _write_process_domain(root)

    assert _run(["knowledge", "publish", "--from", "dev", "--domain", "process",
                 "--type", "seam", "--key", "process.seam", "-m",
                 "real process domain seam", "--anchor-kind", "path",
                 "--path", "src/cli.py"], root) == 0
    assert _run(["knowledge", "curate", "verify", "--from", "curator",
                 "--domain", "process", "--key", "process.seam"], root) == 0


def test_virtual_process_domain_rejects_non_lesson_notes(
        tmp_path: Path, capsys: pytest.CaptureFixture) -> None:
    root = _repo(tmp_path)

    assert _run([
        "knowledge", "publish", "--from", "dev", "--domain", "process",
        "--type", "seam", "--key", "process.seam", "-m", "not a lesson",
        "--anchor-kind", "path", "--path", "src/cli.py",
    ], root) == 2
    assert "unknown domain 'process'" in capsys.readouterr().err
    assert not kn.notes_path(Store(root)).exists()


@pytest.mark.parametrize("note_type", ["pointer", "gotcha", "seam", "decision"])
def test_registry_free_process_notes_publish_curate_and_read(
        tmp_path: Path, capsys: pytest.CaptureFixture, note_type: str) -> None:
    root = _repo(tmp_path)
    store = Store(root)
    (store.dir / "domains.json").unlink()
    store.set_operator_facing("curator")
    key = f"process.{note_type}"
    assert _run(["knowledge", "publish", "--from", "dev", "--domain", "process",
                 "--type", note_type, "--key", key, "-m", "shared note",
                 "--anchor-kind", "path", "--path", "src/cli.py"], root) == 0
    events, problems = kn.read_events(store)
    assert not problems and len(events) == 1
    event = events[0]
    assert event["domain_id"] == "process" and event["type"] == note_type
    assert event["domain_definition_hash"] == kn.VIRTUAL_PROCESS_DOMAIN_HASH
    assert event["authority"]["state"] == kn.AUTH_UNCURATED
    assert set(event) == set(_publish()), "keep the existing non-lesson event format"
    capsys.readouterr()
    assert _run(["knowledge", "pull", "--type", note_type, "--include-uncurated", "--json"], root) == 0
    assert json.loads(capsys.readouterr().out)[0]["key"] == key
    assert _run(["knowledge", "curate", "verify", "--from", "dev",
                 "--domain", "process", "--key", key], root) == 2
    assert _run(["knowledge", "curate", "verify", "--from", "curator",
                 "--domain", "process", "--key", key], root) == 0
    capsys.readouterr()
    assert _run(["knowledge", "search", "--type", note_type, "--json", key], root) == 0
    assert json.loads(capsys.readouterr().out)[0]["key"] == key
    assert _run(["knowledge", "curate", "retract", "--from", "curator",
                 "--domain", "process", "--key", key, "--reason", "retired"], root) == 0
    capsys.readouterr()
    assert _run(["knowledge", "pull", "--type", note_type, "--json"], root) == 0
    assert json.loads(capsys.readouterr().out) == []
    assert not (store.dir / "domains.json").exists(), "virtual policy must not create a registry"


@pytest.mark.parametrize("registry", ["absent", "empty", "cli", "process"])
@pytest.mark.parametrize("note_type", ["pointer", "gotcha", "seam", "decision"])
def test_non_lesson_domain_rules_and_unknown_hint(
        tmp_path: Path, capsys: pytest.CaptureFixture, registry: str, note_type: str) -> None:
    root = _repo(tmp_path)
    store = Store(root)
    if registry == "absent":
        (store.dir / "domains.json").unlink()
    elif registry == "empty":
        (store.dir / "domains.json").write_text(json.dumps({
            "schema_version": 1, "domains": {}, "shared_paths": []}))
    elif registry == "process":
        _write_process_domain(root)
    args = ["knowledge", "publish", "--from", "dev", "--type", note_type, "--key", "k",
            "-m", "request pointer", "--anchor-kind", "request", "--request-id", "rq-x"]
    assert _run(args, root) == 2  # keep the explicit-domain requirement on every bus
    assert "domain is required" in capsys.readouterr().err
    assert _run([*args, "--domain", "ghost"], root) == 2
    error = capsys.readouterr().err
    known = "['process']" if registry in {"absent", "process"} else "['cli']" if registry == "cli" else "[]"
    assert f"unknown domain 'ghost' (known: {known})" in error
    assert ".agenttalk/domains.json" in error and "domain validate" in error
    assert not kn.notes_path(store).exists()
    expected = 0 if registry in {"absent", "process"} else 2
    assert _run([*args, "--domain", "process"], root) == expected
    if registry == "cli":
        assert _run([*args, "--domain", "cli"], root) == 0
    if registry in {"cli", "process"}:
        event = kn.read_events(store)[0][0]
        entry = cli._load_domain_registry(store).data["domains"][registry]
        assert event["domain_definition_hash"] == kn.domain_definition_hash(entry)
        assert set(event) == set(_publish()), "registered notes keep the existing format"
    if registry != "absent":
        assert _run(["domain", "validate"], root) == 0  # execute the error's recovery command


def test_creating_empty_registry_during_virtual_note_curation_refuses(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture) -> None:
    root = _repo(tmp_path)
    store = Store(root)
    registry_path = store.dir / "domains.json"
    registry_path.unlink()
    assert _run(["knowledge", "publish", "--from", "dev", "--domain", "process",
                 "--type", "pointer", "--key", "k", "-m", "note",
                 "--anchor-kind", "path", "--path", "src/cli.py"], root) == 0
    original = cli._load_domain_registry
    reads = 0

    def changed(store_arg):
        nonlocal reads
        reads += 1
        if reads == 2:
            registry_path.write_text(json.dumps({"schema_version": 1, "domains": {}, "shared_paths": []}))
        return original(store_arg)

    monkeypatch.setattr(cli, "_load_domain_registry", changed)
    assert _run(["knowledge", "curate", "verify", "--from", "lead",
                 "--domain", "process", "--key", "k"], root) == 2
    assert "registry changed" in capsys.readouterr().err
    assert len(kn.read_events(store)[0]) == 1


def test_process_lesson_uses_real_domain_curator_when_registered(
        tmp_path: Path) -> None:
    root = _repo(tmp_path)
    _write_process_domain(root)

    assert _lesson_pub(root, key="process.lesson", domain="process") == 0
    assert _lesson_verify(root, "process.lesson", who="curator", domain="process") == 0


def test_virtual_process_lesson_allows_operator_liaison(
        tmp_path: Path) -> None:
    root = _repo(tmp_path)
    Store(root).set_operator_facing("curator")

    assert _lesson_pub(root, key="process.liaison") == 0
    assert _lesson_verify(root, "process.liaison", who="curator") == 0


def test_lesson_same_key_and_supersedes_affect_active_digest(
        tmp_path: Path, capsys: pytest.CaptureFixture) -> None:
    root = _repo(tmp_path)
    _lesson_pub(root, key="process.repeat", body="old lesson")
    _lesson_verify(root, "process.repeat")
    _lesson_pub(root, key="process.repeat", body="new proposal")
    capsys.readouterr()
    assert _run(["knowledge", "pull", "--type", "lesson"], root) == 0
    out = capsys.readouterr().out
    assert "old lesson" in out and "new proposal" not in out
    _lesson_verify(root, "process.repeat")
    capsys.readouterr()
    assert _run(["knowledge", "pull", "--type", "lesson"], root) == 0
    out = capsys.readouterr().out
    assert "new proposal" in out and "old lesson" not in out

    _lesson_pub(root, key="process.old", body="superseded lesson")
    _lesson_verify(root, "process.old")
    _lesson_pub(root, key="process.new", body="replacement lesson",
                supersedes="process.old")
    _lesson_verify(root, "process.new")
    capsys.readouterr()
    assert _run(["knowledge", "pull", "--type", "lesson"], root) == 0
    out = capsys.readouterr().out
    assert "replacement lesson" in out and "superseded lesson" not in out
    assert _run(["knowledge", "pull", "--type", "lesson", "--include-stale"], root) == 0
    assert "stale:superseded" in capsys.readouterr().out


def test_lesson_review_due_expires_and_anchor_hint_do_not_use_anchor_staleness(
        tmp_path: Path, capsys: pytest.CaptureFixture) -> None:
    root = _repo(tmp_path)
    _lesson_pub(root, key="process.review", review_after=PAST, expires_at=FUTURE_EXPIRES,
                anchor=True)
    _lesson_verify(root, "process.review")
    _lesson_pub(root, key="process.expired", review_after=PAST, expires_at="2001-01-01T00:00:00Z")
    _lesson_verify(root, "process.expired")
    (root / "src" / "cli.py").write_text("base\nchanged\n", encoding="utf-8")
    _git(root, "add", "-A")
    _git(root, "commit", "-q", "-m", "change")
    capsys.readouterr()
    assert _run(["knowledge", "pull", "--type", "lesson"], root) == 0
    out = capsys.readouterr().out
    assert "process.review" in out and "review_due" in out
    assert "process.expired" not in out
    assert "anchor_path_changed" not in out
    assert _run(["knowledge", "pull", "--type", "lesson", "--include-stale"], root) == 0
    assert "stale:expired" in capsys.readouterr().out


def test_lesson_pull_defaults_to_five_row_cap(
        tmp_path: Path, capsys: pytest.CaptureFixture) -> None:
    root = _repo(tmp_path)
    for i in range(6):
        key = f"process.pull{i}"
        _lesson_pub(root, key=key, body=f"pull lesson {i}")
        _lesson_verify(root, key)
    capsys.readouterr()

    assert _run(["knowledge", "pull", "--type", "lesson"], root) == 0
    out = capsys.readouterr().out
    assert "5 shown of 6 active lesson" in out
    assert out.count("process.pull") == 5

    assert _run(["knowledge", "pull", "--type", "lesson", "--limit", "6"], root) == 0
    assert capsys.readouterr().out.count("process.pull") == 6


def test_sync_lessons_are_capped_ranked_contextual_and_failsafe(
        tmp_path: Path, capsys: pytest.CaptureFixture) -> None:
    root = _repo(tmp_path)
    for key, scope, body, tag, review_after in [
        ("process.global", "process", "process first", None, FUTURE_REVIEW),
        ("review.parser", "review", "review due parser", "parser", PAST),
        ("review.other", "review", "wrong tag", "other", PAST),
        ("craft.build", "craft", "craft lesson", None, PAST),
    ]:
        _lesson_pub(root, key=key, scope=scope, body=body, applies_to=tag,
                    review_after=review_after, expires_at=FUTURE_EXPIRES)
        _lesson_verify(root, key)
    with open(kn.notes_path(Store(root)), "a", encoding="utf-8") as fh:
        fh.write(json.dumps({"schema_version": 1, "event": "publish", "id": "kn-bad",
                             "key": "review.parser", "domain_id": "process",
                             "type": "lesson", "body": "bad",
                             "domain_registry_hash": "rh1",
                             "authority": {"state": "uncurated"}}) + "\n")
    Store(root).send(sender="lead", recipient="dev", kind="review-request",
                     subject="Review parser fix", body="please review",
                     meta={"request_id": "rq-parser", "assignment": "parser"})
    capsys.readouterr()
    assert _run(["sync", "--for", "dev"], root) == 0
    out = capsys.readouterr().out
    assert "Lessons to check" in out
    assert out.index("process.global") < out.index("review.parser")
    assert "review_due" in out
    assert "wrong tag" not in out
    assert "craft lesson" not in out
    assert "knowledge: 1 ledger problem(s); see doctor for details" in out

    cap_path = tmp_path / "cap"
    cap_path.mkdir()
    cap_root = _repo(cap_path)
    for i in range(6):
        key = f"process.cap{i}"
        _lesson_pub(cap_root, key=key, body=f"cap lesson {i}")
        _lesson_verify(cap_root, key)
    capsys.readouterr()
    assert _run(["sync", "--for", "dev", "--json"], cap_root) == 0
    payload = json.loads(capsys.readouterr().out)
    assert len(payload["lessons"]) == 5

    empty_path = tmp_path / "empty"
    empty_path.mkdir()
    empty = _repo(empty_path)
    capsys.readouterr()
    assert _run(["sync", "--for", "dev"], empty) == 0
    assert "Lessons to check" not in capsys.readouterr().out


def test_sync_digest_preserves_real_legacy_lesson_consumer_contract(
        tmp_path: Path, capsys: pytest.CaptureFixture) -> None:
    root = _repo(tmp_path)
    store = Store(root)
    kn.knowledge_dir(store).mkdir(parents=True, exist_ok=True)
    kn.notes_path(store).write_bytes(REAL_LEGACY_LESSONS.read_bytes())
    store.send(
        sender="lead", recipient="dev", kind="review-request",
        subject="Review model effort selection",
        body="Check the model and roster lifecycle guidance",
        meta={"request_id": "rq-real-lessons", "assignment": "model"},
    )

    capsys.readouterr()
    assert _run(["sync", "--for", "dev", "--json"], root) == 0
    payload = json.loads(capsys.readouterr().out)
    assert {row["key"] for row in payload["lessons"]} == {
        "model-effort-selection", "roster-and-context-lifecycle"}
    assert all(
        kn.CAUTION_LEGACY_UNSCOPED in row["_verdict"]["caution_flags"]
        for row in payload["lessons"]
    )


def test_knowledge_onboard_includes_capped_lessons_by_default(
        tmp_path: Path, capsys: pytest.CaptureFixture) -> None:
    root = _repo(tmp_path)
    for i in range(3):
        key = f"process.lesson{i}"
        _lesson_pub(root, key=key, body=f"lesson {i}")
        _lesson_verify(root, key)
    capsys.readouterr()
    assert _run(["knowledge", "onboard", "--json"], root) == 0
    payload = json.loads(capsys.readouterr().out)
    assert len(payload["lessons"]) == 3
    assert payload["notes"] == []
    assert _run(["knowledge", "onboard", "--include-lessons", "--lesson-limit", "2"], root) == 0
    out = capsys.readouterr().out
    assert "Lessons (2 shown of 3)" in out
    assert out.count("process.lesson") == 2
    assert _run(["knowledge", "onboard", "--exclude-lessons", "--json"], root) == 0
    assert json.loads(capsys.readouterr().out)["lessons"] == []


def test_reset_preserves_lesson_events(tmp_path: Path) -> None:
    root = _repo(tmp_path)
    _lesson_pub(root)
    assert kn.notes_path(Store(root)).exists()
    _run(["reset"], root)
    events, _ = kn.read_events(Store(root))
    assert len(events) == 1
    assert events[0]["type"] == kn.TYPE_LESSON


def test_real_legacy_process_lessons_are_visible_on_every_default_surface(
        tmp_path: Path, capsys: pytest.CaptureFixture) -> None:
    root = _repo(tmp_path)
    store = Store(root)
    kn.knowledge_dir(store).mkdir(parents=True, exist_ok=True)
    kn.notes_path(store).write_bytes(REAL_LEGACY_LESSONS.read_bytes())

    cases = [
        (["knowledge", "pull", "--json"], {
            "model-effort-selection", "roster-and-context-lifecycle"}),
        (["knowledge", "onboard", "--json"], {
            "model-effort-selection", "roster-and-context-lifecycle"}),
        (["knowledge", "search", "model", "--json"], {
            "model-effort-selection", "roster-and-context-lifecycle"}),
        (["knowledge", "search", "effort", "--json"], {
            "model-effort-selection"}),
        (["knowledge", "pull", "--domain", "process", "--json"], {
            "model-effort-selection", "roster-and-context-lifecycle"}),
        (["knowledge", "pull", "--scope", "process", "--json"], {
            "model-effort-selection", "roster-and-context-lifecycle"}),
    ]
    for argv, expected_keys in cases:
        capsys.readouterr()
        assert _run(argv, root) == 0
        payload = json.loads(capsys.readouterr().out)
        assert payload["schema_version"] == "knowledge-view-v1"
        keys = {row["key"] for row in payload["lessons"]}
        assert keys == expected_keys
        assert payload["notes"] == []
        assert all(row["view"] == "curated" for row in payload["lessons"])
        assert all(
            kn.CAUTION_LEGACY_UNSCOPED in row["_verdict"]["caution_flags"]
            for row in payload["lessons"]
        )


def test_mixed_view_filters_search_caps_and_explicit_json_compatibility(
        tmp_path: Path, capsys: pytest.CaptureFixture) -> None:
    root = _repo(tmp_path)
    assert _pub(root, key="cli.pointer") == 0
    assert _verify(root, "cli.pointer") == 0
    for key, scope, tag, evidence in (
        ("process.one", "process", "orbit", "evidence-alpha"),
        ("review.two", "review", "parser", "evidence-beta"),
        ("review.three", "review", "orbit", "evidence-gamma"),
    ):
        assert _lesson_pub(
            root, key=key, scope=scope, applies_to=tag,
            evidence=evidence, body=f"body {key}") == 0
        assert _lesson_verify(root, key) == 0

    capsys.readouterr()
    assert _run(["knowledge", "pull", "--json", "--limit", "2"], root) == 0
    mixed = json.loads(capsys.readouterr().out)
    assert mixed["schema_version"] == "knowledge-view-v1"
    assert len(mixed["notes"]) == 1
    assert len(mixed["lessons"]) == 2
    assert mixed["totals"] == {"notes": 1, "lessons": 3, "all": 4}
    assert mixed["truncation"] == {"notes": 0, "lessons": 1, "all": 1}
    assert all({"type", "view", "_verdict"} <= set(row)
               for row in [*mixed["notes"], *mixed["lessons"]])

    assert _run(["knowledge", "pull", "--scope", "review", "--json"], root) == 0
    scoped = json.loads(capsys.readouterr().out)
    assert scoped["notes"] == []
    assert {row["key"] for row in scoped["lessons"]} == {"review.two", "review.three"}

    assert _run(["knowledge", "pull", "--tags", "orbit", "--json"], root) == 0
    tagged = json.loads(capsys.readouterr().out)
    assert {row["key"] for row in tagged["lessons"]} == {"process.one", "review.three"}

    assert _run(["knowledge", "search", "evidence-beta", "--json"], root) == 0
    searched = json.loads(capsys.readouterr().out)
    assert [row["key"] for row in searched["lessons"]] == ["review.two"]

    assert _run(["knowledge", "pull", "--type", "lesson", "--json"], root) == 0
    explicit_lessons = json.loads(capsys.readouterr().out)
    assert isinstance(explicit_lessons, list)
    assert {row["key"] for row in explicit_lessons} == {
        "process.one", "review.two", "review.three"}
    assert "schema_version" not in explicit_lessons[0]

    assert _run(["knowledge", "pull", "--type", "gotcha", "--json"], root) == 0
    explicit_notes = json.loads(capsys.readouterr().out)
    assert isinstance(explicit_notes, list)
    assert [row["key"] for row in explicit_notes] == ["cli.pointer"]

    assert _run(["knowledge", "pull", "--limit", "0", "--json"], root) == 0
    zero = json.loads(capsys.readouterr().out)
    assert zero["lessons"] == []
    assert zero["totals"]["lessons"] == 3
    assert zero["truncation"]["lessons"] == 3

    for argv in (
        ["knowledge", "pull", "--limit", "-1"],
        ["knowledge", "search", "body", "--limit", "-1"],
        ["knowledge", "onboard", "--lesson-limit", "-1"],
        ["knowledge", "pull", "--type", "gotcha", "--scope", "process"],
    ):
        assert _run(argv, root) == 2


def test_search_by_tag_alone_needs_no_search_word(
        tmp_path: Path, capsys: pytest.CaptureFixture) -> None:
    # #508 item 5: `knowledge search --tags <tag>` failed without a search word.
    root = _repo(tmp_path)
    for key, tag in (("process.one", "orbit"), ("process.two", "parser")):
        assert _lesson_pub(root, key=key, applies_to=tag, body=f"body {key}") == 0
        assert _lesson_verify(root, key) == 0
    capsys.readouterr()
    assert _run(["knowledge", "search", "--tags", "orbit", "--json"], root) == 0
    found = json.loads(capsys.readouterr().out)
    assert [row["key"] for row in found["lessons"]] == ["process.one"]


def test_search_without_a_word_or_tags_says_how_to_search_by_tag(
        tmp_path: Path, capsys: pytest.CaptureFixture) -> None:
    root = _repo(tmp_path)
    try:
        rc = _run(["knowledge", "search", "--scope", "process"], root)
    except SystemExit as exc:
        rc = exc.code
    assert rc == 2
    assert "or --tags" in capsys.readouterr().err


def _run_refused(argv: list[str], root: Path) -> int:
    try:
        return _run(argv, root)
    except SystemExit as exc:
        return exc.code


def test_publish_lists_missing_key_message_scope_and_dates_in_one_refusal(
        tmp_path: Path, capsys: pytest.CaptureFixture) -> None:
    # Rough edge 4: a missing message, a wrong scope and a missing date were
    # reported one per run.
    root = _repo(tmp_path)
    capsys.readouterr()
    rc = _run_refused(["knowledge", "publish", "--from", "dev", "--type", "lesson",
                       "--scope", "operations", "--trigger", "t", "--evidence-ref",
                       "rr-1", "--review-after", FUTURE_REVIEW], root)
    assert rc == 2
    err = capsys.readouterr().err
    assert "--key is required" in err
    assert "-m/--message is required" in err
    assert "--scope must be one of" in err
    assert "--expires-at is required for --type lesson" in err
    assert kn.read_events(Store(root))[0] == []


def test_publish_names_a_refused_domain_with_the_other_problems(
        tmp_path: Path, capsys: pytest.CaptureFixture) -> None:
    # Rough edge 4: a note refused for its domain heard about it only after
    # every other option was fixed (this registry does not list process).
    root = _repo(tmp_path)
    capsys.readouterr()
    rc = _run_refused(["knowledge", "publish", "--from", "dev", "--type", "gotcha",
                       "--domain", "process", "--key", "process.trap",
                       "-m", "the insight"], root)
    assert rc == 2
    err = capsys.readouterr().err
    assert "anchor-kind is required for non-lesson notes" in err
    assert "unknown domain 'process'" in err


def test_publish_lists_a_broken_registry_with_the_field_errors(
        tmp_path: Path, capsys: pytest.CaptureFixture) -> None:
    root = _repo(tmp_path)
    (Store(root).dir / "domains.json").write_text("{not json", encoding="utf-8")
    capsys.readouterr()
    rc = _run_refused(["knowledge", "publish", "--from", "dev", "--type", "gotcha",
                       "--domain", "cli", "--key", "cli.trap", "--anchor-kind",
                       "path", "--path", "src/cli.py"], root)
    assert rc == 2
    err = capsys.readouterr().err
    assert "-m/--message is required" in err
    assert "is not valid JSON" in err


def test_publish_output_names_the_domain_a_lesson_was_stored_in(
        tmp_path: Path, capsys: pytest.CaptureFixture) -> None:
    # #508 item 6: --scope ops stores the lesson in domain process, and the
    # next command (curate verify --domain) needs process, not ops.
    root = _repo(tmp_path)
    capsys.readouterr()
    assert _run(["knowledge", "publish", "--from", "dev", "--type", "lesson",
                 "--key", "ops.restart", "--scope", "ops", "--trigger", "t",
                 "--evidence-ref", "rr-1", "--review-after", FUTURE_REVIEW,
                 "--expires-at", FUTURE_EXPIRES, "-m", "the insight"], root) == 0
    out = capsys.readouterr().out
    assert "stored in domain process" in out
    assert "--scope ops labels the lesson; it does not choose the domain" in out
    assert "agenttalk knowledge curate verify --domain process --key ops.restart" in out
    assert _lesson_verify(root, "ops.restart") == 0


def test_publish_output_for_a_note_names_its_domain_without_a_scope_hint(
        tmp_path: Path, capsys: pytest.CaptureFixture) -> None:
    root = _repo(tmp_path)
    capsys.readouterr()
    assert _pub(root, key="cli.trap") == 0
    out = capsys.readouterr().out
    assert "stored in domain cli" in out
    assert "--scope" not in out


def test_publish_help_says_scope_does_not_choose_the_domain(
        capsys: pytest.CaptureFixture) -> None:
    with pytest.raises(SystemExit):
        cli.main(["knowledge", "publish", "--help"])
    out = " ".join(capsys.readouterr().out.split())
    assert "it does not choose the domain" in out
    assert "prints the domain it used" in out


def test_unrelated_orbit_domain_edit_is_caution_not_global_hard_stale(
        tmp_path: Path, capsys: pytest.CaptureFixture) -> None:
    root = _repo(tmp_path)
    store = Store(root)
    registry_path = store.dir / "domains.json"
    raw = json.loads(registry_path.read_text(encoding="utf-8"))
    raw["domains"]["orbit"] = {
        "title": "Orbit", "owners": {"agents": ["lead"]},
        "curators": {"agents": ["curator"]}, "owned_globs": ["orbit/**"],
    }
    registry_path.write_text(json.dumps(raw), encoding="utf-8")
    assert _pub(root) == 0
    assert _verify(root, "cli.seam") == 0

    raw["domains"]["orbit"]["title"] = "Orbit renamed"
    registry_path.write_text(json.dumps(raw), encoding="utf-8")
    capsys.readouterr()
    assert _run(["knowledge", "pull", "--type", "gotcha", "--json"], root) == 0
    rows = json.loads(capsys.readouterr().out)
    assert [row["key"] for row in rows] == ["cli.seam"]
    assert rows[0]["_verdict"]["hard_stale"] is False
    assert kn.CAUTION_REGISTRY_CHANGED in rows[0]["_verdict"]["caution_flags"]


def test_subject_edit_hard_stales_until_reverified(
        tmp_path: Path, capsys: pytest.CaptureFixture) -> None:
    root = _repo(tmp_path)
    assert _pub(root) == 0
    assert _verify(root, "cli.seam") == 0
    store = Store(root)
    path = store.dir / "domains.json"
    raw = json.loads(path.read_text(encoding="utf-8"))
    raw["domains"]["cli"]["title"] = "CLI changed"
    path.write_text(json.dumps(raw), encoding="utf-8")

    capsys.readouterr()
    assert _run(["knowledge", "pull", "--type", "gotcha", "--json"], root) == 0
    assert json.loads(capsys.readouterr().out) == []
    assert _run(["knowledge", "pull", "--type", "gotcha", "--include-stale",
                 "--json"], root) == 0
    stale = json.loads(capsys.readouterr().out)
    assert kn.STALE_DOMAIN_DEFINITION_CHANGED in stale[0]["_verdict"]["stale_reasons"]

    assert _verify(root, "cli.seam") == 0
    capsys.readouterr()
    assert _run(["knowledge", "pull", "--type", "gotcha", "--json"], root) == 0
    assert [row["key"] for row in json.loads(capsys.readouterr().out)] == ["cli.seam"]


def test_real_process_domain_override_requires_virtual_lesson_reverification(
        tmp_path: Path, capsys: pytest.CaptureFixture) -> None:
    root = _repo(tmp_path)
    assert _lesson_pub(root, key="process.override") == 0
    assert _lesson_verify(root, "process.override") == 0
    _write_process_domain(root)

    capsys.readouterr()
    assert _run(["knowledge", "pull", "--type", "lesson", "--json"], root) == 0
    assert json.loads(capsys.readouterr().out) == []
    assert _run(["knowledge", "pull", "--type", "lesson", "--include-stale",
                 "--json"], root) == 0
    stale = json.loads(capsys.readouterr().out)
    assert kn.STALE_DOMAIN_DEFINITION_CHANGED in stale[0]["_verdict"]["stale_reasons"]

    assert _lesson_verify(root, "process.override", who="curator") == 0
    capsys.readouterr()
    assert _run(["knowledge", "pull", "--type", "lesson", "--json"], root) == 0
    assert [row["key"] for row in json.loads(capsys.readouterr().out)] == [
        "process.override"]


def test_knowledge_show_prints_one_note_by_its_id(tmp_path, capsys) -> None:
    """#369: seats cite lessons as kn-..., so one can be read by that id."""
    Store(tmp_path).init(["lead", "worker"])
    long = "Read the whole line. " * 30

    def run(*argv: str) -> tuple[int, str, str]:
        rc = cli.main(["--root", str(tmp_path), "knowledge", *argv])
        out = capsys.readouterr()
        return rc, out.out, out.err

    def publish(body: str) -> str:
        rc, out, err = run("publish", "--from", "worker", "--type", "lesson", "--key", "read-lines",
                           "--scope", "review", "--trigger", "when reading", "-m", body,
                           "--evidence-ref", "rq-1", "--applies-to", "review",
                           "--review-after", "2027-06-01", "--expires-at", "2027-12-01")
        assert rc == 0, err
        return re.search(r"kn-[0-9a-f]{12}", out).group(0)

    first = publish(long)
    rc, out, _ = run("show", first)
    assert rc == 0
    assert f"process/read-lines  {first}  (lesson, uncurated)" in out
    assert long.strip() in out and "trigger: when reading" in out and "evidence: rq-1" in out
    assert "not the latest" not in out

    second = publish("A newer text.")
    rc, out, _ = run("show", first)
    assert rc == 0 and f"not the latest entry of this key: see {second}" in out
    rc, out, _ = run("show", first, "--json")
    assert rc == 0 and json.loads(out)["latest_id"] == second

    rc, out, err = run("show", "kn-000000000000")
    assert rc == 2 and out == "" and "no note has the id" in err


def test_knowledge_show_does_not_call_a_rejected_approval_verified(tmp_path, capsys) -> None:
    """#369: an approval the normal reading rejects is shown with the reason, and control characters are visible."""
    store = Store(tmp_path)
    store.init(["lead", "worker"])
    published = _publish(body="red \x1b[31m\x07 text", note_id="kn-" + "a" * 12)
    verify = kn.new_curate_event(base=published, action="verify", curated_by="lead", resolved_from="domain_curator",
                                 at="t2", reason=None)
    forged = {**verify, "id": "kn-" + "b" * 12, "body": "another text"}  # not the text that was approved
    for event in (published, forged):
        kn.append_event(store, event)

    def show(note_id: str, *extra: str) -> str:
        assert cli.main(["--root", str(tmp_path), "knowledge", "show", note_id, *extra]) == 0
        return capsys.readouterr().out

    out = show(forged["id"])
    assert "(seam, rejected)" in out and "not accepted by the normal reading" in out and "verified" not in out
    as_json = json.loads(show(forged["id"], "--json"))
    assert as_json["rejected"] and "authority" not in as_json
    out = show(published["id"])
    assert "\x1b" not in out and "\x07" not in out and "red \\x1b[31m\\x07 text" in out
