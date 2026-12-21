import pytest

from agenttalk.store import Store
from test_1043_cancelled_broadcast_resume import again, copies, fan_out


@pytest.fixture
def store(tmp_path):
    team = Store(tmp_path)
    team.init(["lead", "alpha", "beta", "gamma"])
    team.set_role("lead", "lead")
    for seat in ("alpha", "beta", "gamma"):
        team.set_role(seat, "builder")
        team.write_health(seat, {"state": "running", "agenttalk_version": "0.88.0"})
    return team


@pytest.mark.parametrize("scan", [1, 2])
@pytest.mark.parametrize("odd", ["99999999-999999-999999-aaaa", "２０９９１２３１-２３５９５９-９９９９９８-aaaa"])
def test_impossible_date_may_be_an_unreadable_cancellation(store, monkeypatch, scan, odd):
    fan_out(store, monkeypatch)
    first = copies(store)[0]
    if scan == 1:
        (store.messages_dir / f"{odd}.json").mkdir()
    else:
        (store.messages_dir / "20000101-000000-000000-aaaa.json").mkdir()
        guard = Store._refuse_cancelled_broadcast

        def during_guard(self, sender, kind, meta):
            valid = self.valid_messages
            calls = 0

            def read():
                nonlocal calls
                calls += 1
                if calls == 2:
                    (self.messages_dir / f"{odd}.json").mkdir()
                return valid()

            with monkeypatch.context() as patch:
                patch.setattr(self, "valid_messages", read)
                return guard(self, sender, kind, meta)

        monkeypatch.setattr(Store, "_refuse_cancelled_broadcast", during_guard)

    with pytest.raises(ValueError, match=odd):
        again(store, first)

    assert [message.recipient for message in copies(store)] == ["alpha"]


def test_last_real_timestamp_may_still_be_an_unreadable_cancellation(store, monkeypatch):
    fan_out(store, monkeypatch)
    first = copies(store)[0]
    (store.messages_dir / "99991231-235959-999999-aaaa.json").mkdir()

    with pytest.raises(ValueError, match="99991231-235959-999999-aaaa"):
        again(store, first)
