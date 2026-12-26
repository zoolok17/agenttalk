from agenttalk import cli, threads
from test_dead_letter import _always_false, _requeue, _runloop, _send, _store


def test_requeue_fails_under_a_fresh_message_id(tmp_path):
    store = _store(tmp_path)
    store.set_operator_facing("lead")
    original = _send(store, "poison")
    emit = cli._dead_letter_notifier(store, "beta")
    _runloop(store, drive=_always_false(), k_poison=1, max_polls=1,
             now_iso=lambda: "2020-01-01T00:00:00Z",
             on_dead_letter=lambda info: emit(info, disposed=True))
    assert _requeue(store, original) == 0
    fresh = store.messages_for("beta")[-1]
    assert fresh.id != original.id
    _runloop(store, drive=_always_false(), k_poison=99, k_escalate=1, max_polls=3,
             now_iso=lambda: "2021-01-01T00:00:00Z",
             on_escalate=lambda info: emit(info, disposed=False))
    notice = next(m for m in store.messages_for("lead") if m.meta.get("dl_disposed") == "false")
    assert notice.meta["dl_msg_id"] == fresh.id
    assert cli.main(["--root", str(tmp_path), "dead-letter", "resolve", "--agent", "beta",
                     "--id", original.id, "--from", "lead", "--reason", "handled"]) == 0
    rows = threads.derive_threads(store.valid_messages(), agent="lead", cursor="")
    assert next(row for row in rows if row.request_id == notice.meta["request_id"]).operator_state == "pending"
