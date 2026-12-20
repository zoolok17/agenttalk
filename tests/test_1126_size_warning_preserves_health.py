"""A size warning change keeps the rest of the current health record."""

import json

import pytest

from agenttalk import health as health_model
from agenttalk.store import Store
from agenttalk.wrapper.health import WrapperHealthWriter


@pytest.mark.parametrize("enabled", [True, False])
@pytest.mark.parametrize("field", ["detail", "warning"])
def test_size_warning_change_keeps_parked_detail_and_extra_warning(tmp_path, enabled, field):
    store = Store(tmp_path)
    store.init(["lead", "worker"])
    writer = WrapperHealthWriter(store, "worker", "codex", mode="wrapper-loop")
    if not enabled:
        writer.size_unsaved(True)
    writer._write(
        health_model.STATE_RATE_LIMITED_OR_OUTAGE,
        reason_code="provider_wait_parked",
        reason_detail="overloaded",
        warnings=["another_warning"],
        request_id="tk-test",
        msg_id="20990101-000000-000000-TEST",
        force=True,
    )
    before = json.loads(store.health_path("worker").read_text(encoding="utf-8"))
    assert before["reason_detail"] == "overloaded"
    assert "another_warning" in before["warnings"]

    writer.size_unsaved(enabled)

    after = json.loads(store.health_path("worker").read_text(encoding="utf-8"))
    for key in ("state", "reason_code", "since", "request_id", "msg_id"):
        assert after[key] == before[key]
    if field == "detail":
        assert after.get("reason_detail") == before["reason_detail"]
    else:
        assert "another_warning" in after["warnings"]
    assert (health_model.SIZE_UNSAVED_WARNING in after["warnings"]) is enabled
