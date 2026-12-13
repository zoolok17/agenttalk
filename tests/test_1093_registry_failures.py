import json

import pytest

from agenttalk import cli, lead_routine
from agenttalk.store import Store


@pytest.fixture(params=["owner", "category", "deep"])
def damaged_registry(tmp_path, request):
    store = Store(tmp_path)
    store.init(["lead"])
    lead_routine.complete(store, "lead", "relay", note="done")
    if request.param == "owner":
        raw = json.dumps(
            {
                "schema_version": 1,
                "domains": {"bad": {"title": "Bad", "owners": {"agents": ["bad name"]}, "owned_globs": ["src/**"]}},
                "shared_paths": [],
            }
        )
    elif request.param == "category":
        raw = json.dumps(
            {
                "schema_version": 1,
                "domains": {},
                "shared_paths": [{"glob": "src/**", "category": [], "requires": "shared-lease"}],
            }
        )
    else:
        raw = "[" * 100000 + "]" * 100000
    (store.dir / "domains.json").write_text(raw, encoding="utf8")
    return tmp_path


@pytest.mark.parametrize("as_json", [False, True])
def test_status_survives_registry_validation_failures(damaged_registry, capsys, as_json):
    args = ["--root", str(damaged_registry), "lead-routine", "status", "--for", "lead"]
    if as_json:
        args.append("--json")
    assert cli.main(args) == 0
    out = capsys.readouterr().out
    if as_json:
        data = json.loads(out)
        assert data["lead_routine"] is not None
        assert data["unverified_lessons_over_day"] is None
        assert data["unverified_lessons_error"]
        assert len(data["unverified_lessons_error"]) <= 160
    else:
        assert "lead-routine for lead:" in out and "part relay" in out
        errors = [line for line in out.splitlines() if line.startswith("unverified lesson count unavailable:")]
        assert len(errors) == 1 and len(errors[0]) <= 200


def test_long_registry_reason_is_bounded(tmp_path, capsys):
    store = Store(tmp_path)
    store.init(["lead"])
    registry = {"schema_version": "x" * 1000, "domains": {}, "shared_paths": []}
    (store.dir / "domains.json").write_text(json.dumps(registry), encoding="utf8")
    assert cli.main(["--root", str(tmp_path), "lead-routine", "status", "--for", "lead"]) == 0
    out = capsys.readouterr().out
    line = next(line for line in out.splitlines() if line.startswith("unverified lesson count unavailable:"))
    assert len(line) <= 200 and line.endswith("...")
