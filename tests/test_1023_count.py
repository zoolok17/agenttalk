import contextlib
import io
import json
from datetime import datetime, timedelta, timezone

from agenttalk import cli, knowledge as kn
from agenttalk.store import Store


def publish(
    store, key, *, at="2020-01-01T00:00:00Z", expires="2100-01-01T00:00:00Z", body="atlas private body", supersedes=None
):
    lesson = {
        "scope": "process",
        "trigger": "atlas trigger",
        "evidence_ref": "proof",
        "applies_to": [],
        "owner": "dev",
        "review_after": "2020-02-01T00:00:00Z",
        "expires_at": expires,
        "supersedes": supersedes or [],
        "anchor": None,
    }
    event = kn.new_publish_event(
        note_id="kn-" + key + "-" + "".join(filter(str.isdigit, at)),
        key=key,
        type="lesson",
        domain_id="process",
        body=body,
        anchor=None,
        verified_against_sha=None,
        domain_registry_hash="rh1",
        domain_definition_hash=kn.VIRTUAL_PROCESS_DOMAIN_HASH,
        author="dev",
        resolved_from="active_agent",
        at=at,
        lesson=lesson,
    )
    kn.append_event(store, event)
    return event


def command(root, *args):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        rc = cli.main(["--root", str(root), *args])
    assert rc == 0, err.getvalue()
    return out.getvalue()


def test_count_shows_older_unverified_lesson(tmp_path):
    store = Store(tmp_path)
    store.init(["lead", "dev"])
    store.set_role("lead", "lead")
    publish(store, "old")
    text = command(tmp_path, "lead-routine", "status", "--for", "lead")
    assert "1 unverified lesson(s) older than one day" in text


def test_count_does_not_show_author_text(tmp_path):
    store = Store(tmp_path)
    store.init(["lead", "dev"])
    publish(store, "old")
    text = command(tmp_path, "lead-routine", "status", "--for", "lead")
    assert "private body" not in text and "old" not in text.replace("older", "")


def test_count_excludes_expired_lesson(tmp_path):
    store = Store(tmp_path)
    store.init(["lead", "dev"])
    publish(store, "expired", expires="2021-01-01T00:00:00Z")
    assert "unverified lesson" not in command(tmp_path, "lead-routine", "status", "--for", "lead")


def test_zero_has_no_count_line(tmp_path):
    store = Store(tmp_path)
    store.init(["lead", "dev"])
    text = command(tmp_path, "lead-routine", "status", "--for", "lead")
    assert "unverified lesson" not in text


def test_backlog_excludes_verified_retracted_and_recent(tmp_path):
    store = Store(tmp_path)
    store.init(["lead", "dev"])
    recent = (datetime.now(timezone.utc) - timedelta(hours=2)).isoformat()
    publish(store, "recent", at=recent)
    for name, action in [("verified", "verify"), ("retracted", "retract")]:
        item = publish(store, name)
        event = kn.new_curate_event(
            base=item,
            action=action,
            curated_by="lead",
            resolved_from="lead",
            at="2020-01-02T00:00:00Z",
            reason="old" if action == "retract" else None,
        )
        kn.append_event(store, event)
    publish(store, "retracted", at="2020-01-03T00:00:00Z")
    data = json.loads(command(tmp_path, "lead-routine", "status", "--for", "lead", "--json"))
    assert "unverified_lessons_over_day" not in data


def test_backlog_day_boundary_is_strict(tmp_path):
    store = Store(tmp_path)
    store.init(["lead", "dev"])
    event = publish(store, "boundary")
    views = kn.resolve_views([event])
    args = {"domains": {}, "registry_hash": "rh1", "registry_exists": False, "older_than": 86400}
    assert kn.unverified_lesson_count(views, now="2020-01-02T00:00:00Z", **args) == 0
    assert kn.unverified_lesson_count(views, now="2020-01-02T00:00:01Z", **args) == 1


def test_hard_stale_unverified_lesson_is_not_counted(tmp_path):
    store = Store(tmp_path)
    store.init(["lead", "dev"])
    event = publish(store, "stale")
    event["domain_definition_hash"] = "0" * 64
    views = kn.resolve_views([event])
    assert kn.unverified_lesson_count(views, domains={}, registry_hash="rh1", registry_exists=False) == 0


def test_superseded_unverified_lesson_is_not_counted(tmp_path):
    store = Store(tmp_path)
    store.init(["lead", "dev"])
    publish(store, "old")
    latest = publish(store, "replacement", supersedes=["old"])
    kn.append_event(
        store,
        kn.new_curate_event(
            base=latest,
            action="verify",
            curated_by="lead",
            resolved_from="lead",
            at="2020-01-02T00:00:00Z",
            reason=None,
        ),
    )
    data = json.loads(command(tmp_path, "lead-routine", "status", "--for", "lead", "--json"))
    assert "unverified_lessons_over_day" not in data
    assert "not reviewed" not in command(tmp_path, "knowledge", "search", "--", "atlas")
