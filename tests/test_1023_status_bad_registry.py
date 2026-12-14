import json

import pytest

from agenttalk import cli, lead_routine
from agenttalk.store import Store


@pytest.mark.parametrize(
    ("contents", "reason"),
    [(b"{", "not valid JSON"), (b"{}", "schema_version"), (b"\xff", "codec can't decode")],
)
@pytest.mark.parametrize("as_json", [False, True])
def test_bad_registry_preserves_status_and_reports_unavailable(tmp_path, capsys, contents, reason, as_json):
    store = Store(tmp_path)
    store.init(["lead"])
    lead_routine.complete(store, "lead", "relay", note="done")
    args = ["--root", str(tmp_path), "lead-routine", "status", "--for", "lead"]
    if as_json:
        args.append("--json")
    assert cli.main(args) == 0
    before = capsys.readouterr().out
    (store.dir / "domains.json").write_bytes(contents)
    assert cli.main(args) == 0
    after = capsys.readouterr().out
    if as_json:
        result = json.loads(after)
        assert result.pop("unverified_lessons_over_day") is None
        assert reason in result.pop("unverified_lessons_error")
        assert result == json.loads(before)
        assert result["lead_routine"] is not None
    else:
        assert "lead-routine for lead:" in after
        assert "part relay" in after
        lines = after.splitlines(keepends=True)
        errors = [line for line in lines if "unavailable" in line]
        assert len(errors) == 1
        assert reason in errors[0]
        assert "".join(line for line in lines if line not in errors) == before


@pytest.mark.parametrize("as_json", [False, True])
def test_missing_registry_preserves_normal_status(tmp_path, capsys, as_json):
    store = Store(tmp_path)
    store.init(["lead"])
    args = ["--root", str(tmp_path), "lead-routine", "status", "--for", "lead"]
    if as_json:
        args.append("--json")
    assert not (store.dir / "domains.json").exists()
    assert cli.main(args) == 0
    output = capsys.readouterr().out
    if as_json:
        assert json.loads(output) == {"agent": "lead", "lead_routine": None}
    else:
        assert output == "lead-routine: nothing recorded and nothing owed for lead.\n"
