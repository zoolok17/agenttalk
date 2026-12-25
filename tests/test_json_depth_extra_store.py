"""Deeply nested store files follow the same damaged-file paths as malformed JSON."""

import json

import pytest

from agenttalk.store import Store

MALFORMED = "{not json"
DEEP = "[" * 200000 + "]" * 200000


@pytest.fixture(params=["deep", "forced"])
def too_deep(request, monkeypatch):
    if request.param == "deep":
        try:
            json.loads(DEEP)
        except RecursionError:
            return DEEP
        pytest.skip("JSON decoder accepts the 200,000-level input on this runtime")
    content = '{"force_recursion": true}'
    original = json.loads

    def loads(value, *args, **kwargs):
        if value == content:
            raise RecursionError("forced decoder failure")
        return original(value, *args, **kwargs)

    monkeypatch.setattr(json, "loads", loads)
    return content


def _store(root):
    store = Store(root)
    store.init(["alpha"])
    return store


def test_existing_archive_nested_file_matches_malformed(tmp_path, too_deep):
    store = _store(tmp_path)
    active = store._launch_request_path("r1")
    active.parent.mkdir(parents=True, exist_ok=True)
    marker = {"request_id": "r1"}
    active.write_text(json.dumps(marker), encoding="utf-8")
    archive = store.launch_requests_archive_dir / "r1.json"
    archive.parent.mkdir(parents=True, exist_ok=True)
    errors = []
    for text in (MALFORMED, too_deep):
        archive.write_text(text, encoding="utf-8")
        with pytest.raises(ValueError) as error:
            store.complete_launch_request_archive("r1", {"original": marker})
        errors.append(str(error.value))
        assert archive.read_text(encoding="utf-8") == text
        assert json.loads(active.read_text(encoding="utf-8")) == marker
        assert sorted(p.name for p in archive.parent.iterdir()) == ["r1.json"]
    assert errors == ["launch request archive 'r1' is unreadable"] * 2


def test_read_intent_nested_file_matches_malformed(tmp_path, too_deep):
    store = _store(tmp_path)
    path = store._intent_path("wi-test")
    path.parent.mkdir(parents=True, exist_ok=True)
    outcomes = []
    for text in (MALFORMED, too_deep):
        path.write_text(text, encoding="utf-8")
        outcomes.append(store.read_intent("wi-test"))
        assert path.read_text(encoding="utf-8") == text
    assert outcomes == [None, None]


def test_quarantine_nested_intent_matches_malformed(tmp_path, too_deep, monkeypatch):
    stores = [_store(tmp_path / label) for label in ("malformed", "deep")]
    monkeypatch.setattr("agenttalk.store.secrets.token_hex", lambda _n: "12345678")
    observations = []
    for store, text in zip(stores, (MALFORMED, too_deep), strict=True):
        path = store._intent_path("wi-test")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        result = store.quarantine_invalid_intents(now_epoch=1000.0)
        sink = store.control_audit_dir / "intents-invalid"
        files = sorted(sink.iterdir())
        assert result == {"quarantined": 1} and not path.exists() and len(files) == 2
        content = next(p for p in files if not p.name.endswith(".meta.json"))
        sidecar = next(p for p in files if p.name.endswith(".meta.json"))
        assert content.read_text(encoding="utf-8") == text
        meta = json.loads(sidecar.read_text(encoding="utf-8"))
        parse_error = meta.pop("parse_error")
        assert parse_error.startswith("JSONDecodeError:" if text == MALFORMED else "RecursionError:")
        observations.append((result, [p.name for p in files], meta))
    assert observations[0] == observations[1]


def test_supervisor_marker_nested_file_matches_malformed(tmp_path, too_deep):
    store = _store(tmp_path)
    path = store.supervisor_instance_path()
    for text in (MALFORMED, too_deep):
        path.write_text(text, encoding="utf-8")
        status, marker, detail = store.read_supervisor_instance_strict()
        assert (status, marker) == ("invalid", None)
        assert detail.startswith("malformed marker JSON:")
        assert store.read_supervisor_instance() is None
        assert path.read_text(encoding="utf-8") == text
