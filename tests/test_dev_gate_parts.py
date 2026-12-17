"""#378: each Windows CI leg runs as six parts (two package modes, three groups), and the aggregate accepts only every
part of every Windows leg."""

import copy
import json
import shutil
import sys
import tempfile
import zipfile
from pathlib import Path
from types import SimpleNamespace

import pytest

from agenttalk import dev_gate as gate
from agenttalk.cli import build_parser, cmd_dev_gate
from test_dev_gate import _binding, _ci_inputs, _gate_repo, _git, _leg_artifact, _manifest
from test_dev_gate_groups import LISTED_GROUPS
from test_lead_docs import _require_build_tools, hatch_build

PARTS = [
    "source-a",
    "source-b",
    "source-c",
    "source-d",
    "source-e",
    "wheel-a",
    "wheel-b",
    "wheel-c",
    "wheel-d",
    "wheel-e",
]
MACOS_PARTS = ["source", "wheel"]
GROUP_A = LISTED_GROUPS["A"]
GROUP_C = LISTED_GROUPS["C"]
GROUP_D = LISTED_GROUPS["D"]
GROUP_E = LISTED_GROUPS["E"]


def _part(artifacts, leg, part):
    return next(a for a in artifacts if (a["ci_leg"], a.get("part")) == (leg, part))


def _pytest_check(artifact):
    return next(c for c in artifact["checks"] if c["id"].startswith("pytest-"))


def _aggregate(manifest, artifacts, tmp_path):
    return gate.aggregate_leg_artifacts(manifest, "release", artifacts, _binding(manifest, root=_gate_repo(tmp_path)))


# --- the manifest declares the parts, and the code pins them


def test_manifest_declares_the_six_windows_parts():
    spec = gate.validate_manifest(_manifest())["checks"]["pytest"]
    assert spec["windows_parts"] == gate.WINDOWS_PARTS == PARTS


@pytest.mark.parametrize("change", ["missing-field", "dropped", "reordered", "extra", "renamed", "two-parts"])
def test_manifest_refuses_any_other_part_list(change):
    manifest = _manifest()
    spec = manifest["checks"]["pytest"]
    if change == "missing-field":
        spec.pop("windows_parts")
    elif change == "dropped":
        spec["windows_parts"].pop()
    elif change == "reordered":
        spec["windows_parts"].reverse()
    elif change == "extra":
        spec["windows_parts"].append("wheel-x")
    elif change == "renamed":
        spec["windows_parts"][0] = "source-x"
    else:
        spec["windows_parts"] = ["a", "b"]
    with pytest.raises(gate.GateBlock, match="windows_parts"):
        gate.validate_manifest(manifest)


# --- what each part runs


def test_parts_split_one_windows_leg_without_losing_or_adding_a_check():
    manifest = _manifest()
    whole = gate.required_check_ids(manifest, execution_scope="ci-leg", ci_leg="windows/3.12")
    by_part = {
        part: gate.required_check_ids(manifest, execution_scope="ci-leg", ci_leg="windows/3.12", part=part)
        for part in PARTS
    }
    sources = [by_part[part] for part in PARTS if part.startswith("source-")]
    wheels = [by_part[part] for part in PARTS if part.startswith("wheel-")]
    assert sources == [["git-binding", "pytest-source-py312", "final-binding"]] * 5
    assert wheels == [[check for check in whole if check != "pytest-source-py312"]] * 5
    assert set().union(*by_part.values()) == set(whole)
    assert [gate.parse_ci_part(part, manifest, "windows/3.12") for part in PARTS] == [
        (mode, group) for mode in ("source", "wheel") for group in "ABCDE"
    ]


@pytest.mark.parametrize(
    "leg,part,scope",
    [
        ("linux/3.12", "source-a", "ci-leg"),
        ("macos/3.10", "wheel-b", "ci-leg"),
        ("windows/3.12", "wheel-x", "ci-leg"),
        ("windows/3.12", "", "ci-leg"),
        (None, "source-a", "local"),
    ],
)
def test_a_part_exists_only_for_a_declared_windows_leg(leg, part, scope):
    with pytest.raises(gate.GateBlock) as refused:
        gate.required_check_ids(_manifest(), execution_scope=scope, ci_leg=leg, part=part)
    assert refused.value.code == "ci_part_invalid"


def test_expected_inputs_are_every_leg_and_every_windows_part_in_order():
    inputs = gate.expected_ci_inputs(_manifest())
    assert len(inputs) == 5 * (2 + 10 + 2)
    assert inputs[:4] == [
        ("linux/3.10", "source"), ("linux/3.10", "wheel"),
        ("linux/3.11", "source"), ("linux/3.11", "wheel"),
    ]
    assert [gate.ci_input_label(leg, part) for leg, part in inputs][10:20] == [f"windows/3.10/{part}" for part in PARTS]


# --- one part's evidence


@pytest.mark.parametrize("part", PARTS)
def test_part_evidence_is_valid_with_only_its_own_checks_and_group(part):
    manifest = _manifest()
    artifact = _leg_artifact(manifest, "windows/3.11", part=part)
    record = gate.validate_run_artifact(artifact, manifest)
    assert record["part"] == part
    assert [run["group"] for run in _pytest_check(record)["group_runs"]] == [part[-1].upper()]


@pytest.mark.parametrize(
    "damage,code",
    [("linux-leg", "ci_part_invalid"), ("undeclared", "ci_part_invalid"), ("not-text", "ci_part_invalid"),
     ("local-scope", "evidence_schema_invalid"), ("both-groups", "pytest_selection_invalid"),
     ("wrong-group", "pytest_selection_invalid"), ("source-with-wheel", "evidence_schema_invalid"),
     ("not-its-share", "pytest_selection_invalid"), ("whole-leg-checks", "evidence_cardinality_invalid")],
)
def test_part_evidence_refuses_a_part_that_is_not_exactly_one_declared_part(damage, code):
    manifest = _manifest()
    part = "wheel-a" if damage == "wrong-group" else "source-b"
    artifact = _leg_artifact(manifest, "windows/3.11", part=part)
    whole = _leg_artifact(manifest, "windows/3.11")
    check = _pytest_check(artifact)
    if damage == "linux-leg":
        artifact = _leg_artifact(manifest, "linux/3.11")
        artifact["part"] = "source-a"
    elif damage == "undeclared":
        artifact["part"] = "source-x"
    elif damage == "not-text":
        artifact["part"] = 2
    elif damage == "local-scope":
        artifact["execution_scope"] = "local"
    elif damage == "both-groups":
        check["group_runs"] = copy.deepcopy(next(c for c in whole["checks"] if c["id"] == check["id"])["group_runs"])
    elif damage == "wrong-group":
        check["group_runs"][0]["group"] = "B"
    elif damage == "source-with-wheel":
        artifact["artifacts"] = copy.deepcopy(whole["artifacts"])
    elif damage == "not-its-share":
        check["group_runs"][0]["selection"].append(f"{GROUP_A[0]}::test_one")
    else:
        artifact["required_check_ids"] = whole["required_check_ids"]
    with pytest.raises(gate.GateBlock) as refused:
        gate.validate_run_artifact(artifact, manifest)
    assert refused.value.code == code


# --- the aggregate


def test_aggregate_passes_with_every_part_of_every_windows_leg(tmp_path):
    manifest = gate.validate_manifest(_manifest())
    aggregate = _aggregate(manifest, _ci_inputs(manifest), tmp_path)
    assert aggregate["complete"] is True and aggregate["verdict"] == "pass" and aggregate["blockers"] == []
    labels = [gate.ci_input_label(row["ci_leg"], row["part"]) for row in aggregate["legs"]]
    assert labels == [gate.ci_input_label(leg, part) for leg, part in gate.expected_ci_inputs(manifest)]
    assert {row["part"] for row in aggregate["legs"] if row["ci_leg"].startswith("windows/")} == set(PARTS)
    assert {row["part"] for row in aggregate["legs"] if row["ci_leg"].startswith("macos/")} == set(MACOS_PARTS)
    assert {row["part"] for row in aggregate["legs"] if row["ci_leg"].startswith("linux/")} == set(MACOS_PARTS)
    gate.validate_aggregate_artifact(aggregate, manifest)


@pytest.mark.parametrize("missing", PARTS)
def test_aggregate_fails_when_any_one_part_is_missing(tmp_path, missing):
    manifest = gate.validate_manifest(_manifest())
    artifacts = [a for a in _ci_inputs(manifest) if (a["ci_leg"], a.get("part")) != ("windows/3.12", missing)]
    with pytest.raises(gate.GateBlock) as refused:
        _aggregate(manifest, artifacts, tmp_path)
    assert refused.value.code == "aggregate_missing_leg"
    assert f"windows/3.12/{missing}" in refused.value.detail


def test_aggregate_fails_on_a_duplicate_part(tmp_path):
    manifest = gate.validate_manifest(_manifest())
    artifacts = _ci_inputs(manifest)
    duplicate = copy.deepcopy(_part(artifacts, "windows/3.13", "wheel-b"))
    duplicate["run_id"] = "a second run of the same part"
    with pytest.raises(gate.GateBlock) as refused:
        _aggregate(manifest, [*artifacts, duplicate], tmp_path)
    assert refused.value.code == "aggregate_duplicate_leg"
    assert "windows/3.13/wheel-b" in refused.value.detail


@pytest.mark.parametrize("extra", ["whole-windows-leg", "whole-leg-in-place-of-parts"])
def test_aggregate_fails_on_an_extra_or_unsplit_windows_leg(tmp_path, extra):
    manifest = gate.validate_manifest(_manifest())
    artifacts = _ci_inputs(manifest)
    whole = _leg_artifact(manifest, "windows/3.10")
    if extra == "whole-windows-leg":
        artifacts.append(whole)
    else:
        artifacts = [a for a in artifacts if a["ci_leg"] != "windows/3.10"] + [whole]
    with pytest.raises(gate.GateBlock) as refused:
        _aggregate(manifest, artifacts, tmp_path)
    assert refused.value.code in {"aggregate_unexpected_leg", "aggregate_missing_leg"}
    assert "windows/3.10" in refused.value.detail


def test_aggregate_fails_on_an_undeclared_part(tmp_path):
    manifest = gate.validate_manifest(_manifest())
    artifacts = _ci_inputs(manifest)
    _part(artifacts, "windows/3.10", "wheel-b")["part"] = "wheel-x"
    with pytest.raises(gate.GateBlock) as refused:
        _aggregate(manifest, artifacts, tmp_path)
    assert refused.value.code == "ci_part_invalid"


@pytest.mark.parametrize("field", ["candidate_sha", "candidate_tree"])
def test_aggregate_fails_when_one_part_ran_on_another_commit(tmp_path, field):
    manifest = gate.validate_manifest(_manifest())
    artifacts = _ci_inputs(manifest)
    _part(artifacts, "windows/3.11", "source-b")["subject"][field] = "9" * 40
    with pytest.raises(gate.GateBlock) as refused:
        _aggregate(manifest, artifacts, tmp_path)
    assert refused.value.code == "aggregate_binding_mismatch"


@pytest.mark.parametrize("mode", ["source", "wheel"])
def test_aggregate_fails_when_the_parts_do_not_add_up_to_one_collection(tmp_path, mode):
    """Each part is valid alone (its group is its share of its own full collection), but the B part collected a
    test the other parts never saw, so the parts are not one suite."""
    manifest = gate.validate_manifest(_manifest())
    artifacts = _ci_inputs(manifest)
    check = _pytest_check(_part(artifacts, "windows/3.12", f"{mode}-b"))
    check["selection"].append("tests/test_only_here.py::test_one")
    check["group_runs"][0]["selection"].append("tests/test_only_here.py::test_one")
    gate.validate_run_artifact(_part(artifacts, "windows/3.12", f"{mode}-b"), manifest)
    with pytest.raises(gate.GateBlock) as refused:
        _aggregate(manifest, artifacts, tmp_path)
    assert refused.value.code == "aggregate_part_mismatch"
    assert f"windows/3.12 {mode}" in refused.value.detail


@pytest.mark.parametrize("damage", ["overlap", "incomplete"])
def test_aggregate_fails_on_overlapping_or_incomplete_groups(tmp_path, damage):
    manifest = gate.validate_manifest(_manifest())
    artifacts = _ci_inputs(manifest)
    a_run = _pytest_check(_part(artifacts, "windows/3.10", "source-a"))["group_runs"][0]
    b_run = _pytest_check(_part(artifacts, "windows/3.10", "source-b"))["group_runs"][0]
    if damage == "overlap":
        b_run["selection"].append(a_run["selection"][0])
    else:
        a_run["selection"].pop()
    with pytest.raises(gate.GateBlock) as refused:
        _aggregate(manifest, artifacts, tmp_path)
    assert refused.value.code == "pytest_selection_invalid"


def _build_wheel(tmp_path, monkeypatch, level, change=None, required=()):
    """Feed a real ZIP through the gate's package evidence writer."""
    out = tmp_path / str(level)
    out.mkdir()
    (out / "agenttalk.tar.gz").touch()
    wheel = out / "agenttalk.whl"
    entries = [("agenttalk/a.py", b"A" * 8192), ("agenttalk/b.py", b"B")]
    if change == "byte":
        entries[-1] = ("agenttalk/b.py", b"C")
    elif change == "name":
        entries[-1] = ("agenttalk/c.py", b"B")
    elif change == "order":
        entries.reverse()
    elif change == "extra":
        entries.append(("agenttalk/c.py", b"C"))
    elif change == "missing":
        entries.pop()
    elif change == "duplicate":
        entries.append(entries[0])
    with zipfile.ZipFile(wheel, "w") as archive:
        for name, data in entries:
            info = zipfile.ZipInfo(name)
            info.external_attr = (0o100755 if change == "mode" else 0o100644) << 16
            archive.writestr(info, data, compress_type=zipfile.ZIP_DEFLATED, compresslevel=level)
    manifest = _manifest()
    manifest["checks"]["wheel-contract"]["required_wheel_resources"] = list(required)
    monkeypatch.setattr(gate, "_probe_python_module", lambda *args: "1")
    monkeypatch.setattr(gate, "_sdist_contract", lambda *args: [])
    outcome = gate.CommandOutcome(("build",), 0, 1, "pass", None, "", out / "build.log")
    monkeypatch.setattr(gate, "run_command", lambda **kwargs: outcome)
    return gate.run_package_build(
        interpreter=gate.InterpreterInfo("3.14", Path(sys.executable), "CPython", "3.14.0"),
        package_root=tmp_path, out_dir=out, env={}, manifest=manifest, logs_dir=out,
    )


def _wheel_parts(tmp_path, monkeypatch, change=None):
    manifest = gate.validate_manifest(_manifest())
    artifacts = _ci_inputs(manifest)
    wheels = []
    for level, mutation in [(1, None), (9, change)]:
        record, package, path = _build_wheel(tmp_path, monkeypatch, level, mutation)
        assert record["status"] == "pass"
        assert package["wheel"]["sha256"] == gate._sha256_file(path)
        wheels.append(package["wheel"])
    assert wheels[0]["sha256"] != wheels[1]["sha256"]
    for part in PARTS:
        if part.startswith("wheel-"):
            evidence = _part(artifacts, "windows/3.14", part)
            wheel = wheels[1 if part == "wheel-d" else 0]
            evidence["artifacts"]["wheel"] = wheel
            for check in evidence["checks"]:
                if check["id"].startswith("wheel-install-"):
                    check["argv"][-1] = wheel["path"]
    return manifest, artifacts


def test_aggregate_accepts_different_wheel_compression(tmp_path, monkeypatch):
    manifest, artifacts = _wheel_parts(tmp_path, monkeypatch)
    assert _aggregate(manifest, artifacts, tmp_path)["verdict"] == "pass"


@pytest.mark.parametrize("change", ["byte", "name", "mode", "order", "extra", "missing"])
def test_aggregate_refuses_changed_wheel_entry(tmp_path, monkeypatch, change):
    manifest, artifacts = _wheel_parts(tmp_path, monkeypatch, change)
    with pytest.raises(gate.GateBlock) as refused:
        _aggregate(manifest, artifacts, tmp_path)
    assert refused.value.code == "aggregate_part_mismatch"
    assert "wheel-d" in refused.value.detail and "content_sha256" in refused.value.detail


@pytest.mark.parametrize("required", [(), ("agenttalk/missing.py",)])
def test_build_refuses_duplicate_wheel_entry(tmp_path, monkeypatch, required):
    with pytest.warns(UserWarning, match="Duplicate name"):
        record, _, wheel = _build_wheel(tmp_path, monkeypatch, 1, "duplicate", required)
    assert record["status"] == "fail" and wheel is None
    assert "duplicate" in record["diagnostic"] and "agenttalk/a.py" in record["diagnostic"]
    if required:
        assert "wheel is missing agenttalk/missing.py" in record["diagnostic"]


@pytest.mark.parametrize("damage", ["missing", "malformed", "unknown", "sdist"])
def test_strict_wheel_content_evidence(tmp_path, damage):
    manifest = gate.validate_manifest(_manifest())
    artifacts = _ci_inputs(manifest)
    package = _part(artifacts, "windows/3.14", "wheel-d")["artifacts"]
    if damage == "missing":
        del package["wheel"]["content_sha256"]
    elif damage == "malformed":
        package["wheel"]["content_sha256"] = "x" * 64
    elif damage == "unknown":
        package["wheel"]["other_sha256"] = "b" * 64
    else:
        package["sdist"]["content_sha256"] = "b" * 64
    with pytest.raises(gate.GateBlock) as refused:
        _aggregate(manifest, artifacts, tmp_path)
    assert refused.value.code == "evidence_schema_invalid"
    assert "wheel-d" in refused.value.detail


def test_aggregate_fails_when_the_wheel_parts_tested_different_wheels(tmp_path):
    manifest = gate.validate_manifest(_manifest())
    artifacts = _ci_inputs(manifest)
    _part(artifacts, "windows/3.13", "wheel-b")["artifacts"]["wheel"]["content_sha256"] = "e" * 64
    with pytest.raises(gate.GateBlock) as refused:
        _aggregate(manifest, artifacts, tmp_path)
    assert refused.value.code == "aggregate_part_mismatch"
    assert "windows/3.13 wheel parts tested different wheels" in refused.value.detail


@pytest.mark.parametrize("failed_check", ["first", "pytest"])
def test_aggregate_is_complete_but_blocked_when_one_part_failed(tmp_path, failed_check):
    """A failed part blocks the aggregate as an ordinary failed check. When its own test group failed, the other
    two parts of that mode do not add up to the suite, and that must not be reported as a mismatch."""
    manifest = gate.validate_manifest(_manifest())
    failed = ("windows/3.10", "wheel-a")
    artifacts = [
        _leg_artifact(manifest, leg, part=part, status="fail" if (leg, part) == failed and failed_check == "first"
                      else "pass")
        for leg, part in gate.expected_ci_inputs(manifest)
    ]
    if failed_check == "pytest":
        artifact = _part(artifacts, *failed)
        check = next(c for c in artifact["checks"] if "group_runs" in c)
        check.update(status="fail", exit_code=1, reason_code="check_failed")
        check["group_runs"][0].update(status="fail", exit_code=1)
        artifact.update(verdict="block", blockers=[{"code": "check_failed", "check_id": check["id"], "detail": "x"}])
        artifact["summary"].update(passed=artifact["summary"]["passed"] - 1, blocked=1)
    aggregate = _aggregate(manifest, artifacts, tmp_path)
    assert aggregate["complete"] is True and aggregate["verdict"] == "block"
    assert [b["check_id"] for b in aggregate["blockers"]] == ["windows/3.10/wheel-a"]
    gate.validate_aggregate_artifact(aggregate, manifest)


@pytest.mark.parametrize(
    "damage,reason",
    [("row-missing", "exact ordered CI matrix"), ("row-without-part", "group times are incomplete"),
     ("part-on-linux", "undeclared Linux CI part"),
     ("both-groups", "group times are malformed"),
     ("other-mode", "group times are incomplete")],
)
def test_aggregate_record_must_hold_every_part_row_with_only_its_own_times(tmp_path, damage, reason):
    manifest = gate.validate_manifest(_manifest())
    aggregate = _aggregate(manifest, _ci_inputs(manifest), tmp_path)
    rows = aggregate["legs"]
    row = next(r for r in rows if (r["ci_leg"], r["part"]) == ("windows/3.10", "source-a"))
    if damage == "row-missing":
        rows.remove(row)
    elif damage == "row-without-part":
        row["part"] = None
    elif damage == "part-on-linux":
        rows[0]["part"] = "source-a"
    elif damage == "both-groups":
        row["pytest_group_times_ms"]["pytest-source-py310"]["B"] = 1
    else:
        row["pytest_group_times_ms"] = {"pytest-wheel-py310": {"A": 1}}
    with pytest.raises(gate.GateBlock, match=reason):
        gate.validate_aggregate_artifact(aggregate, manifest)


def _write_inputs(tmp_path, manifest, artifacts):
    inputs = tmp_path / "inputs"
    for index, artifact in enumerate(artifacts):
        directory = inputs / f"input-{index}"
        directory.mkdir(parents=True)
        (directory / "dev-gate-evidence.json").write_text(json.dumps(artifact), encoding="utf-8")
    return inputs


def _pr_result(artifact):
    artifact["execution_scope"] = "ci-pr-leg"
    artifact["authority"].update(declared_required_ci_matrix=gate.expected_ci_legs(_manifest(), pr_only=True),
                                 ci_aggregate_authoritative=False)
    return artifact


def _run_summary(tmp_path, monkeypatch, manifest, artifacts):
    candidate = tmp_path / "candidate"
    candidate.mkdir()
    binding = _binding(manifest, root=candidate)
    monkeypatch.setattr(gate, "capture_candidate_binding", lambda root: binding)
    monkeypatch.setattr(gate, "load_bound_manifest", lambda binding: manifest)
    monkeypatch.setattr(gate, "_committed_version", lambda root: "0.78.1")
    validate = gate.validate_run_artifact
    # Synthetic artifacts have no sibling log files; keep the real schema checks.
    monkeypatch.setattr(gate, "validate_run_artifact", lambda artifact, manifest, **_: validate(artifact, manifest))
    return gate.execute_aggregate(
        root=candidate, input_root=_write_inputs(tmp_path, manifest, artifacts), temp_base=tmp_path / "out"
    )


@pytest.mark.parametrize("case", [
    "every-part", "duplicate-part", "missing-part", "missing-310", "schedule", "rollout",
    "pr-complete", "pr-missing", "pr-wrong", "pr-extra",
])
def test_execute_aggregate_reads_one_file_per_part(tmp_path, monkeypatch, case):
    manifest = gate.validate_manifest(_manifest())
    monkeypatch.delenv("AGENTTALK_DEV_GATE_SUITE_ONCE", raising=False)
    artifacts = _ci_inputs(manifest)
    pr = case.startswith("pr-")
    if pr:
        for artifact in artifacts:
            if artifact["ci_leg"].endswith("/3.14"):
                _pr_result(artifact)
    event = "pull_request" if pr or case == "rollout" else "schedule" if case == "schedule" else "push"
    monkeypatch.setenv("GITHUB_EVENT_NAME", event)
    monkeypatch.setenv("AGENTTALK_DEV_GATE_PR_ONLY", "true" if pr or case == "missing-310" else "false")
    if pr and case != "pr-extra":
        version = "3.12" if case == "pr-wrong" else "3.14"
        artifacts = [a for a in artifacts if a["ci_leg"].endswith("/" + version)]
    if case == "pr-missing":
        artifacts = [a for a in artifacts if (a["ci_leg"], a["part"]) != ("windows/3.14", "wheel-e")]
    elif case == "missing-310":
        artifacts = [a for a in artifacts if not a["ci_leg"].endswith("/3.10")]
    elif case == "duplicate-part":
        artifacts.append(copy.deepcopy(_part(artifacts, "windows/3.11", "source-a")))
    elif case == "missing-part":
        artifacts.remove(_part(artifacts, "windows/3.11", "source-a"))
    result = _run_summary(tmp_path, monkeypatch, manifest, artifacts)
    if case in {"every-part", "pr-complete", "schedule", "rollout"}:
        assert result.exit_code == 0 and result.artifact["verdict"] == "pass"
        assert len(result.artifact["legs"]) == (14 if pr else 70)
        assert result.artifact["authority"]["ci_aggregate_authoritative"] is (not pr)
        if pr:
            with pytest.raises(gate.GateBlock):
                gate.validate_aggregate_artifact(result.artifact, manifest)
        return
    assert result.exit_code == 1 and result.artifact["complete"] is False
    assert len(result.artifact["authority"]["declared_required_ci_matrix"]) == (3 if pr else 15)
    blocker = result.artifact["blockers"][0]
    codes = {"duplicate-part": "aggregate_duplicate_leg", "pr-extra": "aggregate_unexpected_leg"}
    assert blocker["code"] == codes.get(case, "aggregate_missing_leg")
    missing = {"missing-310": "linux/3.10", "pr-wrong": "linux/3.14", "pr-missing": "windows/3.14/wheel-e",
               "pr-extra": "linux/3.10"}
    assert missing.get(case, "windows/3.11/source-a") in blocker["detail"]


@pytest.fixture
def pr_parts(monkeypatch):
    monkeypatch.setenv("GITHUB_EVENT_NAME", "pull_request")
    monkeypatch.setenv("AGENTTALK_DEV_GATE_PR_ONLY", "true")
    monkeypatch.setenv("AGENTTALK_DEV_GATE_SUITE_ONCE", "true")
    manifest = _manifest()
    return [
        _pr_result(_leg_artifact(manifest, system + "/3.14", part=part))
        for system in ("linux", "windows", "macos")
        for part in (PARTS[:5] if system == "windows" else ["source"]) + ["package"]
    ]


def test_pr_checks_that_windows_groups_add_up_to_the_full_collection(tmp_path, monkeypatch, pr_parts):
    check = _pytest_check(_part(pr_parts, "windows/3.14", "source-e"))
    extra = GROUP_E[0] + "::test_extra"
    check["selection"].append(extra)
    check["group_runs"][0]["selection"].append(extra)
    result = _run_summary(tmp_path, monkeypatch, _manifest(), pr_parts)
    assert result.exit_code == 1
    assert result.artifact["blockers"][0]["code"] == "aggregate_part_mismatch"


def test_pr_requires_every_windows_source_group(tmp_path, monkeypatch, pr_parts):
    pr_parts.remove(_part(pr_parts, "windows/3.14", "source-e"))
    result = _run_summary(tmp_path, monkeypatch, _manifest(), pr_parts)
    assert result.exit_code == 1
    assert "windows/3.14/source-e" in result.artifact["blockers"][0]["detail"]


@pytest.mark.parametrize("system", ["linux", "windows", "macos"])
def test_pr_requires_each_package(tmp_path, monkeypatch, pr_parts, system):
    pr_parts.remove(_part(pr_parts, system + "/3.14", "package"))
    result = _run_summary(tmp_path, monkeypatch, _manifest(), pr_parts)
    assert result.exit_code == 1
    assert system + "/3.14/package" in result.artifact["blockers"][0]["detail"]


@pytest.mark.parametrize("missing", [
    "ruff", "bandit", "gitleaks", "pip-audit", "semgrep", "zizmor",
    "package-build", "wheel-install-py314", "wheel-dependency-check-py314", "wheel-contract-py314",
    "wheel-roundtrip-py314",
])
def test_pr_requires_each_static_and_package_check(tmp_path, monkeypatch, pr_parts, missing):
    package = _part(pr_parts, "linux/3.14", "package")
    package["checks"].remove(next(c for c in package["checks"] if c["id"] == missing))
    result = _run_summary(tmp_path, monkeypatch, _manifest(), pr_parts)
    assert result.exit_code == 1
    blocker = result.artifact["blockers"][0]
    assert blocker["code"] == "aggregate_input_invalid"
    assert f"missing {missing}" in blocker["detail"]


def test_pr_summary_cannot_certify_a_release(tmp_path, monkeypatch, pr_parts):
    summary = _run_summary(tmp_path, monkeypatch, _manifest(), pr_parts)
    assert summary.exit_code == 0, summary.artifact["blockers"]
    assert len(summary.artifact["legs"]) == 10
    assert summary.artifact["authority"]["ci_aggregate_authoritative"] is False
    with pytest.raises(gate.GateBlock):
        gate.validate_aggregate_artifact(summary.artifact, _manifest())


def test_pr_round_trip_cannot_be_replaced_by_version(tmp_path, monkeypatch, pr_parts):
    package = _part(pr_parts, "windows/3.14", "package")
    checks = {c["id"]: c for c in package["checks"]}
    checks["wheel-roundtrip-py314"]["argv"] = checks["wheel-contract-py314"]["argv"]
    result = _run_summary(tmp_path, monkeypatch, _manifest(), pr_parts)
    assert result.exit_code == 1
    assert "wheel-roundtrip-py314" in result.artifact["blockers"][0]["detail"]


@pytest.mark.parametrize("event", ["push", "schedule", "workflow_dispatch"])
def test_other_events_reject_pr_inputs(tmp_path, monkeypatch, pr_parts, event):
    monkeypatch.setenv("GITHUB_EVENT_NAME", event)
    result = _run_summary(tmp_path, monkeypatch, _manifest(), pr_parts)
    assert result.exit_code == 1
    assert "linux/3.10/wheel" in result.artifact["blockers"][0]["detail"]


def test_release_rejects_one_pr_source_result_in_a_full_matrix(tmp_path, monkeypatch):
    monkeypatch.setenv("GITHUB_EVENT_NAME", "push")
    manifest = _manifest()
    artifacts = _ci_inputs(manifest)
    _pr_result(_part(artifacts, "windows/3.14", "source-a"))
    result = _run_summary(tmp_path, monkeypatch, manifest, artifacts)
    assert result.exit_code == 1
    assert "windows/3.14/source-a has the wrong CI scope" in result.artifact["blockers"][0]["detail"]


def test_old_base_rejects_new_pr_inputs(tmp_path, monkeypatch, pr_parts):
    monkeypatch.setenv("AGENTTALK_DEV_GATE_SUITE_ONCE", "false")
    result = _run_summary(tmp_path, monkeypatch, _manifest(), pr_parts)
    assert result.exit_code == 1
    assert "windows/3.14/wheel-e" in result.artifact["blockers"][0]["detail"]


def _run_package(tmp_path, monkeypatch, *, exclude=None, replace=None):
    _require_build_tools()
    # Each case builds a repository and installs the wheel. Release both before the next case.
    with tempfile.TemporaryDirectory(dir=tmp_path) as folder:
        return _check_package(Path(folder), monkeypatch, exclude, replace)


def _check_package(tmp_path, monkeypatch, exclude, replace):
    root = _gate_repo(tmp_path)
    shutil.copytree("src", root / "src", dirs_exist_ok=True, ignore=shutil.ignore_patterns("__pycache__"))
    # The source archive requires a few pages that the wheel does not ship.
    required = _manifest()["checks"]["package-build"]["required_sdist_paths"]
    pages = set(hatch_build.LEAD_DOCS).union(path for path in required if path.startswith("docs/"))
    for name in ("README.md", "dev-gate-requirements.txt", "hatch_build.py", *sorted(pages)):
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(name, root / name)
    project = Path("pyproject.toml").read_text(encoding="utf-8")
    if exclude:
        section = "[tool.hatch.build.targets.wheel]"
        project = project.replace(section, section + f'\nexclude = ["/src/agenttalk/{exclude}"]')
    if replace:
        # Change one byte without changing the length. Leave the tracked source intact.
        data = (root / "src/agenttalk" / replace).read_bytes() if exclude else b"extra"
        (root / "replacement.bin").write_bytes(bytes([data[0] ^ 1]) + data[1:])
        project += f'\n[tool.hatch.build.targets.wheel.force-include]\n"replacement.bin" = "agenttalk/{replace}"\n'
    (root / "pyproject.toml").write_text(project, encoding="utf-8")
    _git(root, "add", ".")
    _git(root, "commit", "-m", "package fixture")
    # Use a non-static leg so this test never contacts the live scanners.
    monkeypatch.setattr(gate, "_platform_label", lambda: "macos")
    result = gate.execute_gate(root=root, ci_leg="macos/3.14", part="package", temp_base=tmp_path / "run",
                               python_overrides={"3.14": Path(sys.executable)})
    if exclude:
        assert (root / "src/agenttalk" / exclude).exists()
    assert result.artifact["execution_scope"] == "ci-pr-leg"
    assert result.artifact["authority"]["ci_aggregate_authoritative"] is False
    checks = {c["id"]: c for c in result.artifact["checks"]}
    for name in ("package-build", "wheel-install-py314", "wheel-dependency-check-py314"):
        assert checks[name]["status"] == "pass", checks[name]["diagnostic"]
    return result, checks


@pytest.mark.subprocess
@pytest.mark.skipif(sys.version_info[:2] != (3, 14), reason="the PR package runs on Python 3.14")
@pytest.mark.parametrize("exclude,replace,problem,path", [
    ("skills", None, "missing", "skills/claude/agenttalk.challenge.md"),
    ("web_static/avatars", None, "missing", "web_static/avatars/claude-arch.png"),
    ("web_static/avatars/claude-dev.png", "web_static/avatars/claude-dev.png", "differs",
     "web_static/avatars/claude-dev.png"),
    (None, "docs/unexpected.md", "unexpected", "docs/unexpected.md"),
], ids=["skills", "avatars", "changed", "extra"])
def test_installed_package_data_matches_git(tmp_path, monkeypatch, exclude, replace, problem, path):
    result, checks = _run_package(tmp_path, monkeypatch, exclude=exclude, replace=replace)
    contract = checks["wheel-contract-py314"]
    assert result.exit_code == 1 and contract["status"] == "fail", contract["diagnostic"]
    assert contract["reason_code"] == "wheel_resource_mismatch"
    assert problem in contract["diagnostic"] and path in contract["diagnostic"]


@pytest.mark.subprocess
@pytest.mark.skipif(sys.version_info[:2] != (3, 14), reason="the PR package runs on Python 3.14")
def test_installed_package_requires_late_import(tmp_path, monkeypatch):
    module = "ovh_gateway_service.py"
    result, checks = _run_package(tmp_path, monkeypatch, exclude=module)
    assert checks["wheel-roundtrip-py314"]["status"] == "pass"
    contract = checks["wheel-contract-py314"]
    assert result.exit_code == 1 and contract["status"] == "fail", contract["diagnostic"]
    assert contract["diagnostic"] == f"missing installed resource: {module}"


@pytest.mark.subprocess
@pytest.mark.skipif(sys.version_info[:2] != (3, 14), reason="the PR package runs on Python 3.14")
@pytest.mark.parametrize("omit", [False, True], ids=["intact", "missing-module"])
def test_installed_round_trip_needs_the_pack_loader(tmp_path, monkeypatch, omit):
    result, checks = _run_package(tmp_path, monkeypatch, exclude="knowledge_pack.py" if omit else None)
    contract = checks["wheel-contract-py314"]
    trip = checks["wheel-roundtrip-py314"]
    assert not any(name.startswith("pytest-") for name in checks)
    if omit:
        assert contract["status"] == "fail" and "knowledge_pack.py" in contract["diagnostic"]
        assert result.exit_code == 1 and trip["status"] != "pass"
        assert "knowledge_pack" in trip["diagnostic"]
    else:
        assert contract["status"] == "pass", contract["diagnostic"]
        assert result.exit_code == 0 and trip["status"] == "pass", trip["diagnostic"]


# --- running a part


@pytest.mark.parametrize(
    "leg,part,trial_mode",
    [
        ("windows/3.12", "source-a", "source"),
        ("linux/3.12", "source-a", None),
        (None, "wheel-a", None),
        ("windows/3.12", "wheel-x", None),
    ],
)
def test_execute_gate_runs_a_part_only_for_a_declared_windows_leg(tmp_path, monkeypatch, leg, part, trial_mode):
    monkeypatch.setattr(gate, "capture_candidate_binding", lambda root: SimpleNamespace())
    monkeypatch.setattr(gate, "load_bound_manifest", lambda binding: gate.validate_manifest(_manifest()))
    with pytest.raises(gate.GateBlock) as refused:
        gate.execute_gate(root=tmp_path, ci_leg=leg, part=part, trial_mode=trial_mode)
    assert refused.value.code == "ci_part_invalid"


@pytest.mark.parametrize("mode", ["source", "wheel"])
@pytest.mark.parametrize("group", ["A", "B", "C", "D", "E"])
def test_a_real_part_runs_only_its_group_and_proves_its_share(tmp_path, monkeypatch, group, mode):
    root = tmp_path / "candidate"
    (root / "tests").mkdir(parents=True)
    (root / "src").mkdir()
    for path in [*GROUP_A, *GROUP_C, *GROUP_D, *GROUP_E, "tests/test_new.py"]:
        (root / path).write_text("def test_one(): pass\n")
    monkeypatch.setattr(gate, "_probe_python_module", lambda *a: "pytest")
    monkeypatch.setattr(gate, "import_probe", lambda **kw: {})
    monkeypatch.delenv("AGENTTALK_DEV_GATE_POSIX_PARALLEL", raising=False)
    result = gate._run_pytest_mode(
        mode=mode,
        interpreter=gate.InterpreterInfo("3.14", Path(sys.executable), "CPython", "3.14.0"),
        source_root=root,
        import_root=root / "src",
        env=gate._base_env(tmp_path),
        expected_version="1",
        manifest=_manifest(),
        basetemp=tmp_path / "pt",
        logs_dir=tmp_path / "logs",
        windows_groups=True,
        only_group=group,
    )
    assert result["status"] == "pass", result["diagnostic"]
    [run] = result["group_runs"]
    assert run["group"] == group
    listed = {"A": GROUP_A, "C": GROUP_C, "D": GROUP_D, "E": GROUP_E}
    files = listed.get(group, ["tests/test_new.py"])
    expected = sorted(f"{path}::test_one" for path in files)
    assert run["selection"] == expected
    assert len(result["selection"]) == len(GROUP_A) + len(GROUP_C) + len(GROUP_D) + len(GROUP_E) + 1
    assert [other for other in "ABCDE" if (tmp_path / "logs" / f"{result['id']}-{other}.log").exists()] == [group]


def test_cli_refuses_a_part_with_the_aggregate(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(gate, "discover_repo_root", lambda cwd=None: tmp_path)
    monkeypatch.setattr(gate, "reenter_candidate_source", lambda root, argv: None)
    monkeypatch.setattr(gate, "write_preflight_block_evidence", lambda **kw: (_ for _ in ()).throw(OSError("none")))
    args = build_parser().parse_args(["dev-gate", "--aggregate", str(tmp_path), "--part", "source-a"])
    assert cmd_dev_gate(args) == 2
    assert "[aggregate_argument_invalid] --part is not valid with --aggregate" in capsys.readouterr().err


# --- #1064: each macOS leg runs as two parts, the whole suite in one package mode each


def test_manifest_declares_the_two_macos_parts_and_refuses_any_other_list():
    spec = gate.validate_manifest(_manifest())["checks"]["pytest"]
    assert spec["macos_parts"] == gate.MACOS_PARTS == MACOS_PARTS
    for change in (["source"], ["wheel", "source"], ["source", "wheel", "extra"], []):
        manifest = _manifest()
        manifest["checks"]["pytest"]["macos_parts"] = change
        with pytest.raises(gate.GateBlock, match="macos_parts"):
            gate.validate_manifest(manifest)
    manifest = _manifest()
    manifest["checks"]["pytest"].pop("macos_parts")
    with pytest.raises(gate.GateBlock, match="macos_parts"):
        gate.validate_manifest(manifest)


def test_macos_parts_split_one_leg_without_losing_or_adding_a_check():
    manifest = _manifest()
    whole = gate.required_check_ids(manifest, execution_scope="ci-leg", ci_leg="macos/3.12")
    source, wheel = (
        gate.required_check_ids(manifest, execution_scope="ci-leg", ci_leg="macos/3.12", part=part)
        for part in MACOS_PARTS
    )
    assert source == ["git-binding", "pytest-source-py312", "final-binding"]
    assert wheel == [check for check in whole if check != "pytest-source-py312"]
    assert [gate.parse_ci_part(part, manifest, "macos/3.12") for part in MACOS_PARTS] == [
        ("source", None), ("wheel", None),
    ]


@pytest.mark.parametrize("part", MACOS_PARTS)
def test_macos_part_evidence_is_valid_with_only_its_own_checks_and_no_groups(part):
    manifest = _manifest()
    record = gate.validate_run_artifact(_leg_artifact(manifest, "macos/3.11", part=part), manifest)
    assert record["part"] == part and "group_runs" not in _pytest_check(record)


@pytest.mark.parametrize("missing", MACOS_PARTS)
def test_aggregate_fails_when_a_macos_part_is_missing(tmp_path, missing):
    manifest = gate.validate_manifest(_manifest())
    artifacts = [a for a in _ci_inputs(manifest) if (a["ci_leg"], a.get("part")) != ("macos/3.12", missing)]
    with pytest.raises(gate.GateBlock, match="missing CI leg") as refused:
        _aggregate(manifest, artifacts, tmp_path)
    assert refused.value.code == "aggregate_missing_leg" and f"macos/3.12/{missing}" in refused.value.detail


@pytest.mark.parametrize("damage", ["duplicate", "cancelled", "whole-leg"])
def test_aggregate_refuses_a_duplicate_a_blocked_or_a_whole_leg_macos_part(tmp_path, damage):
    manifest = gate.validate_manifest(_manifest())
    artifacts = _ci_inputs(manifest)
    if damage == "duplicate":
        artifacts.append(copy.deepcopy(_part(artifacts, "macos/3.12", "wheel")))
    elif damage == "cancelled":  # a part that never produced passing evidence blocks the whole aggregate
        artifacts[artifacts.index(_part(artifacts, "macos/3.12", "wheel"))] = _leg_artifact(
            manifest, "macos/3.12", status="fail", part="wheel"
        )
    else:  # the old shape: one artifact for the whole leg instead of its two parts
        artifacts = [a for a in artifacts if a["ci_leg"] != "macos/3.12"] + [_leg_artifact(manifest, "macos/3.12")]
    if damage == "cancelled":
        assert _aggregate(manifest, artifacts, tmp_path)["verdict"] == "block"
        return
    with pytest.raises(gate.GateBlock) as refused:
        _aggregate(manifest, artifacts, tmp_path)
    assert refused.value.code in {"aggregate_duplicate_leg", "aggregate_missing_leg"}


# #1070: five Windows groups in each package mode.
LITERAL_TEN_PARTS = PARTS
EXPECTED_GROUPS = LISTED_GROUPS


def test_1070_manifest_has_ten_parts_and_exact_listed_groups():
    spec = gate.validate_manifest(_manifest())["checks"]["pytest"]
    assert spec["windows_parts"] == LITERAL_TEN_PARTS
    assert spec["windows_groups"] == EXPECTED_GROUPS
    assert "B" not in spec["windows_groups"]
    assert gate.windows_group_of(spec, "tests/test_new.py::test_one") == "B"


@pytest.mark.parametrize("part", LITERAL_TEN_PARTS)
@pytest.mark.parametrize("claim_pass", [False, True])
def test_1070_timed_out_part_blocks_or_cannot_claim_pass(tmp_path, part, claim_pass):
    manifest = gate.validate_manifest(_manifest())
    artifacts = _ci_inputs(manifest)
    artifact = _part(artifacts, "windows/3.10", part)
    check = _pytest_check(artifact)
    check["group_runs"][0].update(status="timeout", exit_code=None)
    if claim_pass:
        with pytest.raises(gate.GateBlock, match="passing mode lacks a passing group run"):
            gate.validate_run_artifact(artifact, manifest)
        return
    check.update(status="timeout", exit_code=None, reason_code="check_timeout")
    artifact.update(verdict="block", blockers=[{"code": "check_timeout", "check_id": check["id"], "detail": "x"}])
    artifact["summary"].update(passed=artifact["summary"]["passed"] - 1, blocked=1)
    aggregate = _aggregate(manifest, artifacts, tmp_path)
    assert aggregate["complete"] is True and aggregate["verdict"] == "block"
    assert [b["check_id"] for b in aggregate["blockers"]] == [f"windows/3.10/{part}"]
    gate.validate_aggregate_artifact(aggregate, manifest)


@pytest.mark.parametrize("damage", ["overlap", "empty", "listed-b", "parts"])
def test_1070_invalid_group_definitions_are_schema_errors(damage):
    manifest = _manifest()
    spec = manifest["checks"]["pytest"]
    groups = spec["windows_groups"]
    if damage == "overlap":
        groups["D"].append(groups["E"][0])
    elif damage == "empty":
        groups["D"] = []
    elif damage == "listed-b":
        groups["B"] = ["tests/test_new.py"]
    else:
        spec["windows_parts"].pop()
    with pytest.raises(gate.GateBlock) as refused:
        gate.validate_manifest(manifest)
    assert refused.value.code == "manifest_schema_invalid"


@pytest.mark.parametrize("group, other", [("D", "E"), ("E", "D")])
def test_1070_wrong_new_group_share_is_refused(group, other):
    manifest = gate.validate_manifest(_manifest())
    artifact = _leg_artifact(manifest, "windows/3.11", part="source-" + group.lower())
    _pytest_check(artifact)["group_runs"][0]["selection"].append(EXPECTED_GROUPS[other][0] + "::test_one")
    with pytest.raises(gate.GateBlock) as refused:
        gate.validate_run_artifact(artifact, manifest)
    assert refused.value.code == "pytest_selection_invalid"


@pytest.mark.parametrize("group", ["D", "E"])
def test_1070_aggregate_rejects_new_group_collection_mismatch(tmp_path, group):
    manifest = gate.validate_manifest(_manifest())
    artifacts = _ci_inputs(manifest)
    part = _part(artifacts, "windows/3.12", "source-" + group.lower())
    check = _pytest_check(part)
    extra = EXPECTED_GROUPS[group][0] + "::test_extra"
    check["selection"].append(extra)
    check["group_runs"][0]["selection"].append(extra)
    gate.validate_run_artifact(part, manifest)
    with pytest.raises(gate.GateBlock) as refused:
        _aggregate(manifest, artifacts, tmp_path)
    assert refused.value.code == "aggregate_part_mismatch"


def test_1070_aggregate_part_guard_catches_overlap():
    manifest = gate.validate_manifest(_manifest())
    artifacts = _ci_inputs(manifest)
    by_label = {gate.ci_input_label(a["ci_leg"], a.get("part")): a for a in artifacts}
    d = _pytest_check(_part(artifacts, "windows/3.10", "source-d"))["group_runs"][0]
    e = _pytest_check(_part(artifacts, "windows/3.10", "source-e"))["group_runs"][0]
    e["selection"].append(d["selection"][0])
    with pytest.raises(gate.GateBlock) as refused:
        gate._check_windows_parts(by_label, manifest, "release")
    assert refused.value.code == "aggregate_part_mismatch"
    assert "same test twice" in refused.value.detail
