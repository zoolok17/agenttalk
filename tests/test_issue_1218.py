"""A huge number in a message must be reported as unreadable history."""

import json
import sys

import pytest

from agenttalk import cli
from agenttalk.store import Store


@pytest.fixture(autouse=True)
def limit_integer_conversion():
    if not hasattr(sys, "set_int_max_str_digits"):
        pytest.skip("this Python has no integer conversion limit")
    previous = sys.get_int_max_str_digits()
    sys.set_int_max_str_digits(4300)
    try:
        yield
    finally:
        sys.set_int_max_str_digits(previous)


@pytest.mark.parametrize("json_output", [False, True])
@pytest.mark.parametrize("epoch", [False, True])
def test_check_names_a_message_file_with_a_huge_number(tmp_path, capsys, json_output, epoch):
    store = Store(tmp_path)
    store.init(["alice", "bob"])
    msg = store.send(
        sender="alice", recipient="bob", kind="question", body="q", meta={"request_id": "rq-1218"},
    )
    files = [p for p in store.dir.rglob("*.json") if msg.id in p.name]
    assert len(files) == 1
    path = files[0]
    text = path.read_text(encoding="utf-8")
    assert text.rstrip().endswith("}")
    path.write_text(text.rstrip()[:-1] + ', "huge": ' + "9" * 5000 + "}", encoding="utf-8")
    before = {
        p.relative_to(tmp_path): (p.read_bytes(), p.stat().st_mtime_ns)
        for p in tmp_path.rglob("*") if p.is_file()
    }
    capsys.readouterr()
    args = ["--root", str(tmp_path), "check", "--for", "bob", "--to-request", "rq-1218"]
    if json_output:
        args.append("--json")
    if epoch:
        args.append("--epoch")
    try:
        rc = cli.main(args)
    except SystemExit as exc:
        rc = exc.code
    out = capsys.readouterr()
    after = {
        p.relative_to(tmp_path): (p.read_bytes(), p.stat().st_mtime_ns)
        for p in tmp_path.rglob("*") if p.is_file()
    }
    assert after == before
    assert rc == 3
    if json_output:
        result = json.loads(out.out)
        assert result["state"] == "unreadable"
        assert str(path) in result["files"]
    else:
        assert "unreadable" in out.out
        assert path.name in out.out


def test_other_message_readers_keep_good_messages(tmp_path, capsys):
    store = Store(tmp_path)
    store.init(["alice", "bob"])
    good = store.send(sender="alice", recipient="bob", kind="message", body="good", meta={})
    damaged = store.messages_dir / "damaged.json"
    damaged.write_text('{"huge": ' + "9" * 5000 + "}", encoding="utf-8")
    assert [message.id for message in store.all_messages()] == [good.id]
    assert [name for name, _reason in store.list_invalid_messages()] == ["damaged"]
    capsys.readouterr()
    assert cli.main(["--root", str(tmp_path), "status", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["invalid_messages"][0]["id"] == "damaged"
    assert cli.main(["--root", str(tmp_path), "threads", "--for", "bob"]) == 0
