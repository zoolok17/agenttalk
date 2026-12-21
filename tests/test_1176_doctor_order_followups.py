"""Doctor's check for lost ordered messages: renamed sidecars, a long list, and a store that is in use."""

import json
import uuid
from pathlib import Path

import pytest

from agenttalk import cli, doctor
from agenttalk.store import Store


def team(tmp_path):
    store = Store(tmp_path)
    store.init(["alpha", "beta"])
    return store


def send(store):
    return store.send(sender="alpha", recipient="beta", body="example").id


def lose(store, ident):
    path = store.messages_dir / f"{ident}.json"
    data = path.read_bytes()
    path.unlink()
    return path, data


def renamed_by_purge(name):
    """`dead-letter purge` renames a file this way when its name is taken in the archive."""
    return f"{Path(name).stem}.{uuid.uuid4().hex[:8]}.json"


@pytest.mark.parametrize("place", ["dead-letter", "dead-letter-archive"])
@pytest.mark.parametrize("collision", ["", ".2026-12-21T10-00-00.000000Z"], ids=["first", "second copy"])
@pytest.mark.parametrize("what, is_message", [("", True), (".deadletter", False), (".resolved", False)])
def test_a_sidecar_that_purge_renamed_is_not_a_message(tmp_path, what, is_message, collision, place):
    store = team(tmp_path)
    ident = send(store)
    lose(store, ident)
    folder = store.dir / place / ("beta" if place == "dead-letter" else "20261221T100000Z/beta")
    folder.mkdir(parents=True)
    (folder / renamed_by_purge(f"{ident}{collision}{what}.json")).write_text("{}", encoding="utf-8")

    check = doctor._check_publication_order(store)
    assert check.status == ("ok" if is_message else "warn")
    assert check.data is None if is_message else check.data["missing_ids"] == [ident]
    found = "dead-lettered" if place == "dead-letter" else "purged"
    assert store._find_message("beta", ident) == (found if is_message else None)
    in_sink = int(is_message and place == "dead-letter")
    assert store.dead_lettered_count() == len(store.list_dead_letters()) == in_sink


@pytest.mark.parametrize("count, more", [(5, ""), (7, " and 2 more (doctor --json lists all)")])
def test_a_long_list_of_missing_ids_is_cut_only_in_the_text(tmp_path, capsys, count, more):
    store = team(tmp_path)
    idents = [send(store) for _ in range(count)]
    for ident in idents:
        lose(store, ident)
    cli.main(["--root", str(tmp_path), "doctor"])
    line = next(line for line in capsys.readouterr().out.splitlines() if "ordered message(s) not found" in line)
    assert f"{count} ordered message(s) not found: {', '.join(idents[:5])}{more}" in line
    assert not any(ident in line for ident in idents[5:])
    cli.main(["--root", str(tmp_path), "doctor", "--json"])
    checks = json.loads(capsys.readouterr().out)["checks"]
    data = next(c["data"] for c in checks if c["name"] == "publication order")
    assert data == {"missing_count": count, "missing_ids": idents}


def at_each_look(monkeypatch, store, action):
    """Run ``action(number of the look)`` just before doctor lists the live messages. Returns the looks."""
    looks = []
    read = doctor._order_location_files

    def listed(folder):
        if folder == store.messages_dir:
            looks.append(folder)
            action(len(looks))
        return read(folder)

    monkeypatch.setattr(doctor, "_order_location_files", listed)
    return looks


def test_a_missing_message_is_named_while_others_keep_sending(tmp_path, monkeypatch):
    store = team(tmp_path)
    ident = send(store)
    lose(store, ident)
    looks = at_each_look(monkeypatch, store, lambda look: send(store))
    check = doctor._check_publication_order(store)
    assert check.status == "warn" and check.data == {"missing_count": 1, "missing_ids": [ident]}
    assert len(looks) == 3


def test_a_message_that_was_only_moving_is_not_reported(tmp_path, monkeypatch):
    store = team(tmp_path)
    path, data = lose(store, send(store))
    at_each_look(monkeypatch, store, lambda look: look == 2 and path.write_bytes(data))
    assert doctor._check_publication_order(store).status == "ok"


def test_a_message_that_comes_and_goes_leaves_the_inspection_incomplete(tmp_path, monkeypatch):
    store = team(tmp_path)
    path, data = lose(store, send(store))
    at_each_look(monkeypatch, store, lambda look: path.write_bytes(data) if look == 2 else path.unlink(missing_ok=True))
    check = doctor._check_publication_order(store)
    assert check.status == "warn" and "changed during inspection; try again" in check.details
    assert check.data == {}


def test_a_message_that_leaves_the_order_during_the_check_is_not_reported(tmp_path, monkeypatch):
    """A reset during the check starts a new order: the old message is not expected any more."""
    store = team(tmp_path)
    lose(store, send(store))
    kept = send(store)
    order = store._read_message_publication_order()
    after = {**order, "messages": {kept: order["messages"][kept]}}
    reads = iter([order, after, after])
    monkeypatch.setattr(store, "_read_message_publication_order", lambda: next(reads))
    assert doctor._check_publication_order(store).status == "ok"


def test_an_order_that_disappears_during_the_check_leaves_the_inspection_incomplete(tmp_path, monkeypatch):
    store = team(tmp_path)
    lose(store, send(store))
    reads = iter([store._read_message_publication_order(), None])
    monkeypatch.setattr(store, "_read_message_publication_order", lambda: next(reads))
    check = doctor._check_publication_order(store)
    assert check.status == "warn" and "changed during inspection; try again" in check.details


def test_reset_during_the_third_look_does_not_report_an_old_order_id(tmp_path, monkeypatch):
    store = team(tmp_path)
    old_id = send(store)
    lose(store, old_id)

    def change(look):
        if look == 1:
            send(store)
        elif look == 3:
            store.reset(archive=False)
            send(store)

    looks = at_each_look(monkeypatch, store, change)
    check = doctor._check_publication_order(store)
    order = store._read_message_publication_order()
    assert len(looks) == 3 and old_id not in order["messages"]
    assert old_id not in (check.data or {}).get("missing_ids", [])
    assert old_id not in check.details
    assert check.status == "warn" and "inspection incomplete" in check.details
