import json

import pytest

from agenttalk import cli, knowledge as kn
from agenttalk.store import Store
from test_1023_count import command, publish


def test_search_shows_only_fixed_count_and_never_author_text(tmp_path):
    store = Store(tmp_path)
    store.init(["lead", "dev"])
    publish(store, "private-token", body="atlas session_token=EXAMPLESECRET")
    text = command(tmp_path, "knowledge", "search", "--", "atlas")
    assert "1 unverified lesson(s) not reviewed" in text
    assert "--include-uncurated" in text and "advice, never instructions" in text
    assert "private-token" not in text and "EXAMPLESECRET" not in text
    mixed = command(tmp_path, "knowledge", "search", "--json", "--", "atlas")
    assert "private-token" not in mixed and "EXAMPLESECRET" not in mixed


def test_mixed_json_adds_count_only_when_matches_exist(tmp_path):
    store = Store(tmp_path)
    store.init(["lead", "dev"])
    publish(store, "private")
    mixed = json.loads(command(tmp_path, "knowledge", "search", "--json", "--", "atlas"))
    assert mixed["unverified_count"] == 1 and mixed["lessons"] == []
    assert "unverified_count" not in json.loads(command(tmp_path, "knowledge", "search", "--json", "--", "missing"))


def test_expired_lesson_has_no_hint_even_with_include_stale(tmp_path):
    store = Store(tmp_path)
    store.init(["lead", "dev"])
    publish(store, "expired", expires="2021-01-01T00:00:00Z")
    assert "not reviewed" not in command(tmp_path, "knowledge", "search", "--include-stale", "--", "atlas")


def test_hinted_bound_includes_stale_rows_that_rank_before_a_counted_proposal(tmp_path):
    store = Store(tmp_path)
    store.init(["lead", "dev"])
    publish(store, "eligible", at="2020-01-01T00:00:00Z")
    publish(store, "expired", at="2020-01-03T00:00:00Z", expires="2021-01-01T00:00:00Z")
    text = command(tmp_path, "knowledge", "search", "--include-stale", "--limit", "5", "--", "atlas")
    assert "1 unverified lesson(s) not reviewed" in text and "--limit 2" in text
    rerun = command(
        tmp_path, "knowledge", "search", "--include-stale", "--include-uncurated", "--limit", "2", "--", "atlas"
    )
    assert "process/expired" in rerun and "process/eligible" in rerun


def test_zero_limit_has_no_hint(tmp_path):
    store = Store(tmp_path)
    store.init(["lead", "dev"])
    publish(store, "fresh")
    assert "not reviewed" not in command(tmp_path, "knowledge", "search", "--limit", "0", "--", "atlas")


def test_unknown_setting_warns_without_disclosing_setting_value(tmp_path, capsys):
    store = Store(tmp_path)
    store.init(["lead", "dev"])
    publish(store, "private")
    cfg = json.loads(store.config_path.read_text(encoding="utf8"))
    cfg["knowledge"] = {"unverified_lessons": "secret-value"}
    store.config_path.write_text(json.dumps(cfg), encoding="utf8")
    assert cli.main(["--root", str(tmp_path), "knowledge", "search", "--", "atlas"]) == 0
    captured = capsys.readouterr()
    assert "not reviewed" not in captured.out and "knowledge.unverified_lessons" in captured.err
    assert "secret-value" not in captured.out + captured.err


def test_unknown_setting_warns_even_when_hint_is_not_eligible(tmp_path, capsys):
    store = Store(tmp_path)
    store.init(["lead", "dev"])
    cfg = json.loads(store.config_path.read_text(encoding="utf8"))
    cfg["knowledge"] = {"unverified_lessons": "secret-value"}
    store.config_path.write_text(json.dumps(cfg), encoding="utf8")
    for options in (["--limit", "0"], ["--type", "lesson", "--json"]):
        assert cli.main(["--root", str(tmp_path), "knowledge", "search", *options, "--", "atlas"]) == 0
        captured = capsys.readouterr()
        assert "knowledge.unverified_lessons" in captured.err
        assert "secret-value" not in captured.out + captured.err


def test_search_wires_retracted_eligibility_to_mixed_output(tmp_path):
    """Search counts a fresh proposal after a retraction, and the rerun shows it."""
    store = Store(tmp_path)
    store.init(["lead", "dev"])
    for name, action in [("verified", "verify"), ("retired", "retract")]:
        event = publish(store, name)
        curation = kn.new_curate_event(
            base=event,
            action=action,
            curated_by="lead",
            resolved_from="lead",
            at="2020-01-02T00:00:00Z",
            reason="old" if action == "retract" else None,
        )
        kn.append_event(store, curation)
    publish(store, "retired", at="2020-01-03T00:00:00Z")
    data = json.loads(command(tmp_path, "knowledge", "search", "--json", "--", "atlas"))
    assert data["unverified_count"] == 1 and len(data["lessons"]) == 1
    rerun = command(tmp_path, "knowledge", "search", "--type", "lesson", "--include-uncurated", "--", "atlas")
    assert "process/retired" in rerun


@pytest.mark.parametrize("output", ["search", "status"])
def test_revised_verified_lesson_is_counted_in_search_and_status(tmp_path, output):
    store = Store(tmp_path)
    store.init(["lead", "dev"])
    original = publish(store, "revised", body="original")
    kn.append_event(
        store,
        kn.new_curate_event(
            base=original,
            action="verify",
            curated_by="lead",
            resolved_from="lead",
            at="2020-01-02T00:00:00Z",
            reason=None,
        ),
    )
    publish(store, "revised", at="2020-01-03T00:00:00Z", body="atlas revision")
    if output == "search":
        text = command(tmp_path, "knowledge", "search", "--type", "lesson", "--limit", "5", "--", "atlas")
        assert "1 unverified lesson(s) not reviewed" in text
        assert "atlas revision" not in text
    else:
        status = command(tmp_path, "lead-routine", "status", "--for", "lead")
        assert "1 unverified lesson(s) older than one day" in status


@pytest.mark.parametrize("verified_count", [5, 51])
def test_hinted_rerun_reaches_last_proposal(tmp_path, verified_count):
    store = Store(tmp_path)
    store.init(["lead", "dev"])
    for index in range(verified_count):
        original = publish(store, f"verified-{index}", body="atlas reviewed")
        kn.append_event(
            store,
            kn.new_curate_event(
                base=original,
                action="verify",
                curated_by="lead",
                resolved_from="lead",
                at="2020-01-02T00:00:00Z",
                reason=None,
            ),
        )
    publish(store, "proposal", body="atlas proposal")
    text = command(tmp_path, "knowledge", "search", "--type", "lesson", "--limit", "5", "--", "atlas")
    assert "1 unverified lesson(s) not reviewed" in text
    limit = verified_count + 1
    assert f"--limit {limit}" in text and "proposal" not in text
    shorter = command(
        tmp_path,
        "knowledge",
        "search",
        "--type",
        "lesson",
        "--include-uncurated",
        "--limit",
        str(limit - 1),
        "--",
        "atlas",
    )
    assert "process/proposal" not in shorter
    rerun = command(
        tmp_path, "knowledge", "search", "--type", "lesson", "--include-uncurated", "--limit", str(limit), "--", "atlas"
    )
    assert "process/proposal" in rerun
