import re

import pytest

from agenttalk import cli, close, gates
from agenttalk.store import Store


def run(root, *args):
    return cli.main(["--root", str(root), *args])


def evidence(value):
    pairs = ["status=approved", f"risk_class={value}", "release_blocker=no",
             "tests_referenced=n/a", "tests_executed=n/a", "evidence=n/a",
             "residual_risk=n/a", "na_reason=lightweight"]
    return [item for pair in pairs for item in ("--meta", pair)]


def test_reply_can_be_repaired_from_refusal(tmp_path, capsys):
    store = Store(tmp_path)
    store.init(["alpha", "beta"])
    assert run(tmp_path, "send", "--from", "alpha", "--to", "beta", "--kind",
               "review-request", "--meta", "request_id=r1", "-m", "review", "--quiet") == 0
    before = store.messages_for("alpha")
    capsys.readouterr()
    reply = ["reply", "--from", "beta", "--to-request", "r1", "--kind", "review-result"]
    assert run(tmp_path, *reply, *evidence("correctness"), "-m", "approved") == 2
    text = capsys.readouterr().err
    assert "'correctness'" in text and "project:correctness" in text
    for name in gates.CORE_RISK_CLASSES:
        assert name in text
    assert store.messages_for("alpha") == before
    choice = re.search(r"Use one of: ([^;]+)", text).group(1).split(", ")[0]
    assert run(tmp_path, *reply, *evidence(choice), "-m", "approved") == 0
    assert len(store.messages_for("alpha")) == len(before) + 1


@pytest.mark.parametrize(("value", "suggestion"), [("Security", "security"),
                                                  ("docs_contract", "docs-contract")])
def test_near_match(value, suggestion):
    with pytest.raises(close.CloseError) as exc:
        close.validate_risk_class(value)
    assert f"did you mean {suggestion}?" in str(exc.value)
    assert "project:" not in str(exc.value)


def test_unmatched_and_unsafe_values():
    with pytest.raises(close.CloseError) as exc:
        close.validate_risk_class("correctness")
    assert "did you mean" not in str(exc.value)
    assert "if none fits" in str(exc.value) and "project:correctness" in str(exc.value)
    for value in ("bad\nvalue", "x" * 200):
        with pytest.raises(close.CloseError) as exc:
            close.validate_risk_class(value)
        text = str(exc.value)
        assert repr(value)[:64] in text and "project:" not in text
        assert "\n" not in text and "x" * 100 not in text
    with pytest.raises(ValueError, match="got 'maybe'"):
        gates.validate_review_result_evidence("review-result", {
            "status": "approved", "risk_class": "none", "release_blocker": "maybe"})


def test_close_ack_and_open_have_same_list(tmp_path, capsys, monkeypatch):
    store = Store(tmp_path)
    store.init(["lead", "alice"])
    store.set_role("lead", "lead")
    monkeypatch.setattr(cli, "_git", lambda *args, **kwargs: (-1, ""))
    (store.dir / "signoffs.json").write_text(
        '{"schema_version": 1, "risk_policies": {}, "allow_unmapped": false}', encoding="utf-8")
    args = ["--id", "rel", "--from", "lead"]
    assert run(tmp_path, "close", "open", *args, "--scope", "release", "--revision", "a" * 40,
               "--derive-signoffs", "--risk-class", "bogus", "--changed-path", "a.py",
               "--dirty-artifact", "d:1", "--non-lane-isolation-not-asserted") == 2
    opened = capsys.readouterr().err
    assert run(tmp_path, "close", "ack", "--id", "rel", "--from", "alice", "--lens", "rev",
               "--status", "accept", "--risk-class", "bogus", "--release-blocker", "no",
               "--tests-referenced", "n/a", "--tests-executed", "n/a", "--residual-risk", "n/a",
               "--na-reason", "test", "--evidence", "test") == 2
    ack = capsys.readouterr().err
    expected = ", ".join(sorted(gates.CORE_RISK_CLASSES))
    assert expected in opened and expected in ack
