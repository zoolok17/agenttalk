import json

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


def test_mixed_json_adds_count_but_typed_json_stays_unchanged(tmp_path):
    store = Store(tmp_path)
    store.init(["lead", "dev"])
    publish(store, "private")
    mixed = json.loads(command(tmp_path, "knowledge", "search", "--json", "--", "atlas"))
    assert mixed["unverified_count"] == 1 and mixed["lessons"] == []
    assert json.loads(command(tmp_path, "knowledge", "search", "--type", "lesson", "--json", "--", "atlas")) == []
    assert "unverified_count" not in json.loads(command(tmp_path, "knowledge", "search", "--json", "--", "missing"))


def test_opt_out_no_limit_and_expired_have_no_hint(tmp_path):
    store = Store(tmp_path)
    store.init(["lead", "dev"])
    publish(store, "expired", expires="2021-01-01T00:00:00Z")
    assert "not reviewed" not in command(tmp_path, "knowledge", "search", "--include-stale", "--", "atlas")
    publish(store, "fresh")
    assert "not reviewed" not in command(tmp_path, "knowledge", "search", "--limit", "0", "--", "atlas")
    cfg = json.loads(store.config_path.read_text(encoding="utf8"))
    cfg["knowledge"] = {"unverified_lessons": "hidden"}
    store.config_path.write_text(json.dumps(cfg), encoding="utf8")
    assert "not reviewed" not in command(tmp_path, "knowledge", "search", "--", "atlas")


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


def test_verified_and_retracted_proposals_are_not_counted(tmp_path):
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
    assert "unverified_count" not in data and len(data["lessons"]) == 1


def test_pull_and_injection_do_not_surface_unverified(tmp_path):
    from agenttalk import lesson_context

    store = Store(tmp_path)
    store.init(["lead", "dev"])
    publish(store, "private")
    assert "private body" not in command(tmp_path, "knowledge", "pull")
    selected = lesson_context.select_for_record(store, {"kind": "task", "subject": "atlas"})
    rendered = lesson_context.render_prompt_section(selected) or ""
    assert "private body" not in rendered and "not reviewed" not in rendered
