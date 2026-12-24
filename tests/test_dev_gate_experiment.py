"""P6: experimental calls remain bound, non-voting, and separate from the gate."""

from __future__ import annotations

import csv
import io
import zipfile
import copy
import base64
import hashlib
import importlib
import json
import os
import platform
import re
import shutil
import sys
import subprocess
from pathlib import Path, PurePosixPath, PureWindowsPath
from types import SimpleNamespace
from unittest.mock import create_autospec

import pytest

from agenttalk import dev_gate as gate
from agenttalk import dev_gate_trial as trial
from agenttalk import dev_gate_experiment as frozen_installs
from test_dev_gate import _binding, _ci_inputs, _leg_artifact, _manifest


@pytest.fixture
def exp():
    return importlib.import_module("agenttalk.dev_gate_experiment")


@pytest.fixture
def identity_impl(exp):
    return exp.installed_identity


@pytest.fixture
def request_factory(exp, identity_impl, tmp_path, monkeypatch):
    checkout = tmp_path / "checkout"
    checkout.mkdir()
    manifest = _manifest()
    (checkout / "dev-gate.json").write_text(json.dumps(manifest), encoding="utf-8")
    contract = json.loads((Path(__file__).parents[1] / "dev-gate-experiment.json").read_text())
    (checkout / "dev-gate-experiment.json").write_text(json.dumps(contract), encoding="utf-8")
    (checkout / "tests").mkdir()
    # P3 defines the option in its helper and delegates registration from conftest.
    (checkout / "tests" / "experiment_record.py").write_text(
        'OPTION = "--experiment-record"\n'
        "def add_option(parser):\n"
        '    parser.addoption(OPTION, dest="experiment_record", default=None, metavar="DIR")\n',
        encoding="utf-8",
    )
    (checkout / "tests" / "conftest.py").write_text(
        "import experiment_record\ndef pytest_addoption(parser): experiment_record.add_option(parser)\n",
        encoding="utf-8",
    )
    binding = SimpleNamespace(candidate_sha="a" * 40, clean=True)
    monkeypatch.setattr(gate, "capture_candidate_binding", lambda root: binding)
    # Model Windows' one value per case-insensitive name even on POSIX hosts.
    for name, value in list(os.environ.items()):
        if name != name.upper():
            monkeypatch.delenv(name)
        monkeypatch.setenv(name.upper(), value)
    monkeypatch.setattr(gate, "_platform_label", lambda: "windows")
    monkeypatch.setattr(
        exp,
        "installed_identity",
        lambda root: {
            "commit": "a" * 40,
            "version": "1.0",
            "record_sha256": "b" * 64,
        },
    )
    frozen = {
        "contract_sha256": exp.contract_hash(contract),
        "commit": "a" * 40,
        "environments": {
            "3.12": {
                "freeze_sha256": "c" * 64,
                "wheel_sha256": "d" * 64,
                "candidate_version": "1.0",
                "python_version": "3.12.9",
                "roles": p7_frozen_roles(),
            }
        },
    }
    record = tmp_path / "frozen.json"
    record.write_text(json.dumps(frozen), encoding="utf-8")
    counter = 0

    def make(**kwargs):
        nonlocal counter
        counter += 1
        options = {
            "checkout": checkout,
            "record": record,
            "output": tmp_path / f"out{counter}",
            "leg": "windows/3.12",
            "modes": ("source", "wheel"),
            "arm": "serial",
            "probe": None,
        }
        options.update(kwargs)
        return exp.prepare_request(**options)

    make.checkout, make.record, make.contract, make.manifest = checkout, record, contract, manifest
    return make


def p7_frozen_roles():
    return {
        role: {
            "sha256": "b" * 64,
            "packages": {name: {"version": version} for name, version in p7_role_packages(role).items()},
        }
        for role in frozen_installs.LOCK_ROLES
    }


def p7_installed_roles(mode):
    return {
        role: {
            "lock_sha256": "b" * 64,
            "packages": {**p7_role_packages(role), **({"agenttalk": "1.0"} if role != "build" else {})},
            "records": dict.fromkeys(
                {**p7_role_packages(role), **({"agenttalk": "1.0"} if role != "build" else {})}, "b" * 64
            ),
            "observer_hashes": {},
            **({"wheel_sha256": "d" * 64} if role in {"runtime", "wheel-test"} else {}),
        }
        for role in (["host"] if mode == "source" else frozen_installs.LOCK_ROLES)
    }


def capture_ordinary(monkeypatch, manifest, mode, paths, env):
    """Use the actual ordinary-gate argv/environment/timeout path as the oracle."""
    captured = {}
    monkeypatch.setattr(gate, "_probe_python_module", lambda *a, **k: "pytest")
    monkeypatch.setattr(gate, "import_probe", lambda **k: {})
    monkeypatch.setattr(gate, "_platform_label", lambda: "windows")

    def run(**kwargs):
        captured.update(kwargs)
        log = paths["logs"] / "ordinary.log"
        log.parent.mkdir(parents=True, exist_ok=True)
        log.write_text("pass", encoding="utf-8")
        return gate.CommandOutcome(tuple(kwargs["argv"]), 0, 1, "pass", None, "", log)

    monkeypatch.setattr(gate, "run_command", run)
    gate._run_pytest_mode(
        mode=mode,
        interpreter=gate.InterpreterInfo("3.12", Path(sys.executable), "CPython", platform.python_version()),
        source_root=paths["source"],
        import_root=paths["imports"],
        env=env,
        expected_version="1.0",
        manifest=manifest,
        basetemp=paths["bt"],
        logs_dir=paths["logs"],
    )
    return captured


@pytest.mark.parametrize("mode", ["source", "wheel"])
def test_01_serial_equivalence_and_parallel_has_only_d4(exp, request_factory, tmp_path, monkeypatch, mode):
    req = request_factory(modes=(mode,))
    paths = {name: tmp_path / name for name in ("source", "imports", "bt", "logs", "records")}
    env = gate._base_env(tmp_path)
    ordinary = capture_ordinary(monkeypatch, req.manifest, mode, paths, env)
    call = exp.pytest_call(req, mode, Path(sys.executable), paths, env)
    expected = ordinary["argv"][: -len(req.manifest["checks"]["pytest"]["paths"])]
    expected += [f"--experiment-record={paths['records']}"] + req.manifest["checks"]["pytest"]["paths"]
    assert call["argv"] == expected
    assert call["env"] == ordinary["env"] and call["timeout_seconds"] == ordinary["timeout_seconds"]
    assert call["checks"] == trial.partition(req.manifest, req.leg, mode)
    req.arm = "parallel"
    parallel = exp.pytest_call(req, mode, Path(sys.executable), paths, env)
    insert = len(expected) - len(req.manifest["checks"]["pytest"]["paths"])
    expected[insert:insert] = req.contract["arms"]["parallel"]
    assert parallel["argv"] == expected


@pytest.mark.parametrize("mode", ["source", "wheel"])
@pytest.mark.parametrize("arm", ["serial", "parallel"])
@pytest.mark.parametrize("builder", ["pytest_call", "expected_call"])
def test_fix_n3_record_option_is_one_argument(exp, request_factory, tmp_path, mode, arm, builder):
    request = request_factory(modes=(mode,), arm=arm)
    work = tmp_path / "work with spaces"
    records = work / "records"
    records.mkdir(parents=True)
    paths = {name: work / name for name in ("source", "imports", "bt", "logs", "records")}
    if builder == "pytest_call":
        call = exp.pytest_call(request, mode, Path(sys.executable), paths, gate._base_env(work))
    else:
        prepared = SimpleNamespace(
            python=Path(sys.executable), source_root=paths["source"], import_root=paths["imports"]
        )
        call = exp.expected_call(request, mode, prepared, work)
    argv = call["argv"]
    # A separate existing folder can influence pytest's rootdir before option parsing.
    assert "--experiment-record" not in argv
    assert [arg for arg in argv if arg.startswith("--experiment-record=")] == [f"--experiment-record={records}"]
    assert str(records) not in argv


def test_02_ordinary_windows_parallel_evidence_still_rejected():
    manifest = _manifest()
    artifact = _leg_artifact(manifest, "windows/3.12")
    check = next(c for c in artifact["checks"] if c["kind"] == "pytest")
    check["argv"][-1:-1] = manifest["checks"]["pytest"]["posix_parallel_args"]
    with pytest.raises(gate.GateBlock):
        gate.validate_run_artifact(artifact, manifest)


def test_03_posix_switch_refused_even_when_empty(exp, request_factory, monkeypatch):
    monkeypatch.setenv("AGENTTALK_DEV_GATE_POSIX_PARALLEL", "")
    with pytest.raises(gate.GateBlock, match="POSIX"):
        request_factory()


def test_04_experiment_artifact_never_votes(exp, request_factory, tmp_path, monkeypatch):
    artifact = exp.artifact_header(request_factory())
    assert artifact["artifact_type"] == "agenttalk-windows-workers-preparation-v1"
    assert artifact["authoritative"] is False
    manifest = gate.validate_manifest(_manifest())
    ordinary = _leg_artifact(manifest, "windows/3.12")
    gate.validate_run_artifact(ordinary, manifest)
    ordinary["artifact_type"] = exp.TYPE
    with pytest.raises(gate.GateBlock, match="artifact schema or type"):
        gate.validate_run_artifact(ordinary, manifest)
    legs = _ci_inputs(manifest)
    monkeypatch.setattr(gate, "_committed_version", lambda root: "0.78.1")
    aggregate = gate.aggregate_leg_artifacts(manifest, "release", legs, _binding(manifest, root=tmp_path))
    gate.validate_aggregate_artifact(aggregate, manifest)
    aggregate["artifact_type"] = exp.TYPE
    # The ordinary aggregate validator calls its type refusal an invalid header.
    with pytest.raises(gate.GateBlock, match="aggregate header is invalid"):
        gate.validate_aggregate_artifact(aggregate, manifest)
    (tmp_path / "trial.json").write_text(json.dumps(artifact), encoding="utf-8")
    with pytest.raises(gate.GateBlock):
        trial.validate_part(tmp_path, {}, _manifest(), "windows/3.12", "source")


@pytest.mark.parametrize("change", ["hash", "probe", "arm", "leg", "missing-gate", "missing-contract"])
def test_05_preflight_refuses_unbound_inputs(exp, request_factory, change):
    options = {}
    if change == "hash":
        data = json.loads(request_factory.record.read_text())
        data["contract_sha256"] = "0" * 64
        request_factory.record.write_text(json.dumps(data), encoding="utf-8")
    elif change in {"probe", "arm", "leg"}:
        options[change] = "linux/3.12" if change == "leg" else "unexpected"
        if change == "probe":
            options["arm"] = None
    else:
        name = "dev-gate.json" if change == "missing-gate" else "dev-gate-experiment.json"
        (request_factory.checkout / name).unlink()
    with pytest.raises(gate.GateBlock):
        request_factory(**options)


def test_05_cli_requires_checkout_and_rejects_extra_flags(exp):
    with pytest.raises(SystemExit):
        exp.parse_args(
            [
                "accept",
                "--arm",
                "serial",
                "--leg",
                "windows/3.12",
                "--modes",
                "source",
                "--record",
                "freeze.json",
                "--output",
                "out",
            ]
        )
    with pytest.raises(SystemExit):
        exp.parse_args(
            [
                "run",
                "--checkout",
                ".",
                "--probe",
                "p10",
                "--arm",
                "serial",
                "--leg",
                "windows/3.12",
                "--modes",
                "source",
                "--record",
                "freeze.json",
                "--output",
                "out",
            ]
        )


def test_06_windows_timeout_is_9000(exp, request_factory, tmp_path):
    req = request_factory()
    paths = {name: tmp_path / name for name in ("source", "imports", "bt", "logs", "records")}
    assert exp.pytest_call(req, "source", Path(sys.executable), paths, {})["timeout_seconds"] == 9000


def test_wheel_contract_receives_candidate_binding(exp, request_factory, tmp_path, monkeypatch):
    req = request_factory()
    runtime = gate.InterpreterInfo("3.12", Path(sys.executable), "CPython", "3.12.9")
    contract = create_autospec(gate._wheel_contract, return_value={"status": "pass"})
    monkeypatch.setattr(gate, "_wheel_contract", contract)
    monkeypatch.setattr(gate, "_wheel_dependency_check", lambda **kwargs: {"status": "pass"})
    monkeypatch.setattr(exp, "partition", lambda *args: ["wheel-contract-py312"])
    exp.PinnedInstaller(runtime).non_pytest_checks(req, tmp_path, runtime, runtime, {}, {})
    assert contract.call_args.kwargs["binding"] is req.binding


def test_07_installed_commit_mismatch_refused(exp, request_factory, monkeypatch):
    monkeypatch.setattr(
        exp,
        "installed_identity",
        lambda root: {
            "commit": "d" * 40,
            "version": "1.0",
            "record_sha256": "b" * 64,
        },
    )
    with pytest.raises(gate.GateBlock, match="installed"):
        request_factory()


@pytest.mark.parametrize("proof", [None, {"complete": True}, {"complete": True, "plugins": ["experiment.audit_probe"]}])
def test_08_acceptance_requires_complete_clean_plugin_inventory(exp, proof):
    with pytest.raises(gate.GateBlock):
        exp.validate_inventory(proof, acceptance=True)


def test_08_probe_and_arm_cannot_mix(exp, request_factory):
    with pytest.raises(gate.GateBlock):
        request_factory(arm="serial", probe="p10")


def test_08_acceptance_rejects_probe_files(exp):
    with pytest.raises(gate.GateBlock):
        exp.validate_install(
            {"freeze_sha256": "c" * 64, "probe_files": ["observer.pth"], "gateway_policy": "error"},
            "c" * 64,
            frozen_roles={},
        )


def test_wheel_install_proof_requires_separate_wheel_identity(exp):
    proof = {"freeze_sha256": "c" * 64, "probe_files": [], "gateway_policy": "error"}
    with pytest.raises(gate.GateBlock, match="wheel fingerprint"):
        exp.validate_install(proof, "c" * 64, mode="wheel", frozen_roles={})


@pytest.mark.parametrize("field", ["argv", "env", "timeout_seconds"])
def test_09_undeclared_call_difference_rejected(exp, request_factory, tmp_path, field):
    req = request_factory()
    paths = {name: tmp_path / name for name in ("source", "imports", "bt", "logs", "records")}
    expected = exp.pytest_call(req, "source", Path(sys.executable), paths, {"Path": "safe"})
    actual = copy.deepcopy(expected)
    if field == "argv":
        actual[field].append("--unexpected")
    elif field == "env":
        actual[field]["EXTRA"] = "1"
    else:
        actual[field] -= 1
    with pytest.raises(gate.GateBlock):
        exp.validate_call(actual, expected)


def test_environment_case_and_only_own_root_are_normalised(exp, tmp_path):
    left = {"argv": [str(tmp_path / "a" / "file")], "env": {"Path": "safe"}, "timeout_seconds": 9000}
    right = {"argv": [str(tmp_path / "b" / "file")], "env": {"PATH": "safe"}, "timeout_seconds": 9000}
    exp.validate_call(right, left, actual_root=tmp_path / "b", expected_root=tmp_path / "a")


def test_contract_hash_is_canonical(exp, request_factory):
    data = request_factory.contract
    reversed_keys = dict(reversed(list(data.items())))
    assert exp.contract_hash(data) == exp.contract_hash(json.loads(json.dumps(reversed_keys, indent=4) + "\r\n"))


def test_production_dependencies_fail_closed(exp, request_factory):
    with pytest.raises(gate.GateBlock, match="P7|P3"):
        exp.production_dependencies(request_factory())


def test_credentialed_proxy_refused_without_echo(exp, request_factory, tmp_path):
    req = request_factory()
    paths = {name: tmp_path / name for name in ("source", "imports", "bt", "logs", "records")}
    supplied = "http://fixture:fixture@127.0.0.1:8080"
    with pytest.raises(gate.GateBlock) as caught:
        exp.pytest_call(req, "source", Path(sys.executable), paths, {"HTTPS_PROXY": supplied})
    assert supplied not in str(caught.value)


def observe_fixture_suite(suite, work, *, exp, request, experimental, mode):
    """Bounded pytest control: record collection marks separately from runtime reports."""
    work.mkdir()
    copy_root = work / "suite"
    shutil.copytree(suite, copy_root)
    (copy_root / "conftest.py").write_text(
        "import json\nfrom pathlib import Path\n"
        "observations = {'collection': [], 'skips': []}\n"
        "def pytest_addoption(parser): parser.addoption('--experiment-record')\n"
        "def pytest_collection_finish(session):\n"
        "    observations['collection'] = [\n"
        "        (i.nodeid, sorted(m.name for m in i.iter_markers())) for i in session.items]\n"
        "def pytest_runtest_logreport(report):\n"
        "    if report.skipped:\n"
        "        reason = str(report.longrepr[-1]).removeprefix('Skipped: ')\n"
        "        observations['skips'].append({'id': report.nodeid, 'phase': report.when, 'reason': reason})\n"
        "def pytest_sessionfinish(session):\n"
        "    observations['lifecycle'] = Path('lifecycle').read_text().splitlines()\n"
        "    Path('observations.json').write_text(json.dumps(observations))\n",
        encoding="utf-8",
    )
    (copy_root / "tests").mkdir()
    (copy_root / "test_fixture.py").rename(copy_root / "tests" / "test_fixture.py")
    paths = {"source": copy_root, "imports": copy_root, "bt": work / "bt", "records": work / "journals"}
    env = gate._base_env(work)
    if experimental:
        argv = exp.pytest_call(request, mode, Path(sys.executable), paths, env)["argv"]
    else:
        spec = request.manifest["checks"]["pytest"]
        argv = gate.isolated_tool_argv(
            sys.executable,
            "pytest",
            *spec["args"],
            "-p",
            "no:cacheprovider",
            "--basetemp",
            str(paths["bt"]),
            *spec["paths"],
            candidate_import_root=copy_root if mode == "source" else None,
        )
    outcome = gate.run_command(
        check_id="bounded-control", argv=argv, cwd=copy_root, env=env, timeout_seconds=45, logs_dir=work / "logs"
    )
    assert outcome.status == "pass", outcome.diagnostic
    return json.loads((copy_root / "observations.json").read_text())


@pytest.mark.parametrize("mode", ["source", "wheel"])
def test_01_real_collection_and_runtime_skips_setup_cleanup_match(exp, request_factory, tmp_path, mode):
    suite = tmp_path / "suite"
    suite.mkdir()
    (suite / "test_fixture.py").write_text(
        "import pytest\nfrom pathlib import Path\n"
        "@pytest.fixture\ndef resource():\n"
        "    Path('lifecycle').open('a').write('setup\\n')\n"
        "    yield\n    Path('lifecycle').open('a').write('cleanup\\n')\n"
        "def test_pass(resource): pass\n"
        "@pytest.mark.skip(reason='collection-mark')\ndef test_mark(): pass\n"
        "def test_body_skip(): pytest.skip('body-skip')\n"
        "@pytest.fixture\ndef unavailable(): pytest.skip('setup-skip')\n"
        "def test_setup_skip(unavailable): pass\n",
        encoding="utf-8",
    )
    observations = [
        observe_fixture_suite(
            suite, tmp_path / arm, exp=exp, request=request_factory(), experimental=arm == "experimental", mode=mode
        )
        for arm in ("ordinary", "experimental")
    ]
    assert observations[0] == observations[1]
    assert len(observations[0]["collection"]) == 4
    assert {row["reason"] for row in observations[0]["skips"]} == {"collection-mark", "body-skip", "setup-skip"}
    assert observations[0]["lifecycle"] == ["setup", "cleanup"]


@pytest.mark.parametrize("mode", ["source", "wheel"])
def test_installer_interface_execution_records_setup_freeze_and_cleanup(exp, request_factory, mode, monkeypatch):
    request = request_factory(modes=(mode,))
    events = []

    def export(binding, destination, archive):
        events.append(destination.name)
        destination.mkdir()

    monkeypatch.setattr(gate, "export_candidate", export)

    class FakeInstaller:
        def prepare(self, request, mode, work):
            events.append("prepare")
            source = work / f"candidate-{mode}"
            checks = [
                c
                for c in exp.partition(request.manifest, request.leg, mode)
                if c not in {"git-binding", "final-binding"} and not c.startswith("pytest-")
            ]
            p7_mock_prepared_inventory(monkeypatch, exp, request, mode)
            return exp.PreparedEnvironment(
                Path(sys.executable),
                source,
                source / "src" if mode == "source" else source,
                {
                    "freeze_sha256": "c" * 64,
                    "probe_files": [],
                    "gateway_policy": "error",
                    "wheel_sha256": "d" * 64,
                    "environments": p7_installed_roles(mode),
                },
                ["host"] if mode == "source" else ["host", "build", "runtime", "wheel-test"],
                [{"id": c, "status": "pass"} for c in checks],
            )

        def finish(self, prepared):
            events.append("finish")

    class FixtureRecorder:
        def inventory(self, directory):
            events.append("inventory")
            return {"complete": True, "plugins": ["pytest", "experiment_record"]}

    def runner(**kwargs):
        events.append("pytest")
        assert kwargs["check_id"] == f"pytest-{mode}-py312"
        r4_runner(**kwargs)
        return SimpleNamespace(status="pass")

    artifact = exp.execute(request, installer=FakeInstaller(), recorder=FixtureRecorder(), runner=runner)
    exports = ["candidate-source"] if mode == "source" else ["candidate-source", "candidate-package", "candidate-wheel"]
    assert events == [*exports, "prepare", "pytest", "inventory", "candidate-static", "finish"]
    assert artifact["status"] == "complete" and artifact["authoritative"] is False
    roles = ["host"] if mode == "source" else ["host", "build", "runtime", "wheel-test"]
    assert artifact["calls"][0]["setup_steps"] == roles
    measured = artifact["calls"][0]["prepared_inventory"]
    assert measured["role"] == ("host" if mode == "source" else "wheel-test")
    assert measured["records"] == artifact["calls"][0]["installed_set"]["environments"][measured["role"]]["records"]
    assert artifact["calls"][0]["cleanup"]["basetemp_removed"] is False
    assert artifact["calls"][0]["cleanup"]["basetemp_present"] is True
    if mode == "wheel":
        assert artifact["calls"][0]["installed_set"]["wheel_sha256"] == "d" * 64
        assert artifact["installed_candidate"]["record_sha256"] == "b" * 64
    assert (request.output / "experiment.json").is_file()


@pytest.mark.parametrize("kind", ["large", "deep", "duplicate", "hard-link", "escape"])
def test_json_input_is_bounded_plain_unambiguous_and_contained(exp, tmp_path, kind):
    root = tmp_path / "config"
    root.mkdir()
    path = root / "input.json"
    path.write_text('{"ok": true}', encoding="utf-8")
    if kind == "large":
        path.write_text(json.dumps({"payload": "a" * exp.MAX_JSON_BYTES}), encoding="utf-8")
    elif kind == "deep":
        path.write_text('{"a":' * 30 + "0" + "}" * 30, encoding="utf-8")
    elif kind == "duplicate":
        path.write_text('{"ok":true,"ok":false}', encoding="utf-8")
    elif kind == "hard-link":
        os.link(path, root / "second-name.json")
    else:
        path = tmp_path / "outside.json"
        path.write_text("{}", encoding="utf-8")
    with pytest.raises(gate.GateBlock):
        exp.read_json(path, within=root)


@pytest.mark.parametrize("change", [None, "missing-dir", "wrong-version", "source-entry", "record-link"])
def test_installed_distribution_provenance_and_record(exp, local_identity, tmp_path, monkeypatch, change):
    f = local_identity
    if change == "missing-dir":
        f.direct.write_text(json.dumps({"url": f.checkout.as_uri()}), encoding="utf-8")
    elif change == "wrong-version":
        f.distribution.version = "2.0"
    elif change == "source-entry":
        monkeypatch.setattr(exp, "__file__", str(tmp_path / "outside.py"))
    elif change == "record-link":
        os.link(f.record, f.record.with_name("linked-record"))
    if change is not None:
        with pytest.raises(gate.GateBlock):
            exp.installed_identity(f.checkout)
    else:
        identity = exp.installed_identity(f.checkout)
        assert identity == {
            "commit": "a" * 40,
            "version": "1.0",
            "record_sha256": gate.sha256_bytes(f.record.read_bytes()),
        }


@pytest.fixture
def local_identity(exp, tmp_path, monkeypatch):
    checkout = tmp_path / "checkout"
    source = checkout / "src" / "agenttalk" / "dev_gate_experiment.py"
    source.parent.mkdir(parents=True)
    source.write_text("# candidate fixture\n", encoding="utf-8")
    installed = tmp_path / "installed"
    entry = installed / "agenttalk" / source.name
    entry.parent.mkdir(parents=True)
    entry.write_bytes(source.read_bytes())
    info = installed / "agenttalk-1.0.dist-info"
    info.mkdir()
    direct = info / "direct_url.json"
    direct.write_text(json.dumps({"url": checkout.as_uri(), "dir_info": {}}), encoding="utf-8")
    record = info / "RECORD"
    digest = base64.urlsafe_b64encode(hashlib.sha256(source.read_bytes()).digest()).decode().rstrip("=")
    record.write_text(f"agenttalk/{source.name},sha256={digest},{source.stat().st_size}\n", encoding="utf-8")
    distribution = SimpleNamespace(
        version="1.0",
        files=[Path("agenttalk-1.0.dist-info/RECORD"), Path("agenttalk-1.0.dist-info/direct_url.json")],
        locate_file=lambda path: installed / path,
    )
    monkeypatch.setattr(exp.importlib.metadata, "distribution", lambda name: distribution)
    monkeypatch.setattr(exp, "__file__", str(entry))
    monkeypatch.setattr(gate, "_committed_version", lambda root: "1.0")
    monkeypatch.setattr(
        gate, "capture_candidate_binding", lambda root: SimpleNamespace(clean=True, candidate_sha="a" * 40)
    )
    return SimpleNamespace(
        checkout=checkout, source=source, entry=entry, direct=direct, record=record, distribution=distribution
    )


@pytest.mark.parametrize(
    "layout",
    [
        "vendored-first",
        "unrelated-first",
        "normalised",
        "missing",
        "two-folders",
        "wrong-folder-version",
        "missing-record",
        "missing-direct",
    ],
)
def test_p7_installed_identity_selects_own_metadata(exp, local_identity, layout):
    f = local_identity
    root = f.record.parent.parent
    own = list(f.distribution.files)
    if layout in {"vendored-first", "unrelated-first"}:
        folder = "agenttalk/_vendor/other-1.dist-info" if layout == "vendored-first" else "other-1.dist-info"
        info = root / folder
        info.mkdir(parents=True)
        (info / "RECORD").write_text("unrelated.py,,\n", encoding="utf-8")
        (info / "direct_url.json").write_text("{}", encoding="utf-8")
        f.distribution.files = [Path(folder) / "RECORD", Path(folder) / "direct_url.json", *own]
    elif layout in {"normalised", "two-folders", "wrong-folder-version"}:
        folder = "agenttalk-2.0.dist-info" if layout == "wrong-folder-version" else "AGENTTALK-1.0.dist-info"
        info = root / folder
        info.mkdir(exist_ok=True)
        (info / "RECORD").write_bytes(f.record.read_bytes())
        (info / "direct_url.json").write_bytes(f.direct.read_bytes())
        alternate = [Path(folder) / "RECORD", Path(folder) / "direct_url.json"]
        f.distribution.files = [*own, *alternate] if layout == "two-folders" else alternate
    elif layout in {"missing-record", "missing-direct"}:
        omitted = "RECORD" if layout == "missing-record" else "direct_url.json"
        f.distribution.files = [item for item in own if item.name != omitted]
    else:
        # Correct files exist on disk but are not part of this distribution's inventory.
        f.distribution.files = []
    if layout in {"missing-record", "missing-direct"}:
        with pytest.raises(gate.GateBlock, match="installed candidate metadata files missing"):
            exp.installed_identity(f.checkout)
    elif layout in {"missing", "two-folders", "wrong-folder-version"}:
        with pytest.raises(gate.GateBlock, match="installed candidate must have one matching dist-info folder"):
            exp.installed_identity(f.checkout)
    else:
        assert exp.installed_identity(f.checkout) == {
            "commit": "a" * 40,
            "version": "1.0",
            "record_sha256": gate.sha256_bytes(f.record.read_bytes()),
        }


@pytest.mark.parametrize(
    "committed,folder_version,installed,refusal",
    [
        ("0.104.0-rc.1", "0.104.0rc1", "0.104.0rc1", None),
        ("1.0.0", "1.0", "1.0", None),
        ("0.104.0-rc.1", "0.104.0rc2", "0.104.0rc2", "one matching dist-info folder"),
        ("1.0", "invalid", "1.0", "identity unavailable"),
        ("invalid", "1.0", "1.0", "identity unavailable"),
        ("1.0", "1.0", "invalid", "identity unavailable"),
        ("1.0", "1.0", "2.0", "installed candidate version differs"),
    ],
)
def test_p7_installed_identity_compares_parsed_versions(
    exp, local_identity, monkeypatch, committed, folder_version, installed, refusal
):
    f = local_identity
    folder = f.record.parent.parent / f"agenttalk-{folder_version}.dist-info"
    folder.mkdir(exist_ok=True)
    (folder / "RECORD").write_bytes(f.record.read_bytes())
    (folder / "direct_url.json").write_bytes(f.direct.read_bytes())
    f.distribution.files = [Path(folder.name) / name for name in ("RECORD", "direct_url.json")]
    f.distribution.version = installed
    monkeypatch.setattr(gate, "_committed_version", lambda root: committed)
    if refusal is not None:
        with pytest.raises(gate.GateBlock, match=refusal):
            exp.installed_identity(f.checkout)
    else:
        assert exp.installed_identity(f.checkout)["version"] == installed


def test_p7_installed_identity_refuses_missing_version(exp, local_identity):
    local_identity.distribution.version = None
    with pytest.raises(gate.GateBlock, match="installed candidate version differs"):
        exp.installed_identity(local_identity.checkout)


def test_p7_installed_identity_returns_the_version_it_checked(exp, local_identity, monkeypatch):
    versions = iter(["1.0", "2.0"])

    class ChangingVersion:
        files = local_identity.distribution.files
        locate_file = staticmethod(local_identity.distribution.locate_file)

        @property
        def version(self):
            return next(versions)

    monkeypatch.setattr(exp.importlib.metadata, "distribution", lambda name: ChangingVersion())
    assert exp.installed_identity(local_identity.checkout)["version"] == "1.0"


def test_fix_cx1_real_local_pip_install_identity(exp, tmp_path_factory, monkeypatch):
    pytest.importorskip("hatchling")
    # Keep the node directory short too: pip adds its own nested build paths.
    tmp_path = tmp_path_factory.mktemp("i")
    # CX1/CL1: reproduce the approved local-directory route, without a VCS URL.
    checkout = tmp_path / "p"
    source = checkout / "src" / "agenttalk"
    source.mkdir(parents=True)
    (source / "__init__.py").write_text("", encoding="utf-8")
    (source / "dev_gate_experiment.py").write_text("# fixture entry point\n", encoding="utf-8")
    (checkout / "pyproject.toml").write_text(
        '[build-system]\nrequires = ["hatchling"]\nbuild-backend = "hatchling.build"\n'
        '[project]\nname = "agenttalk"\nversion = "1.0"\n'
        '[tool.hatch.build.targets.wheel]\npackages = ["src/agenttalk"]\n',
        encoding="utf-8",
    )
    target = tmp_path / "i"
    temporary = tmp_path / "t"
    temporary.mkdir()
    env = gate._base_env(temporary)
    done = subprocess.run(  # noqa: S603 - fixed local pip argv, offline, temporary target
        [
            sys.executable,
            "-I",
            "-m",
            "pip",
            "install",
            "--no-deps",
            "--no-build-isolation",
            "--no-index",
            "--no-cache-dir",
            "--target",
            str(target),
            str(checkout),
        ],
        cwd=tmp_path,
        env=env,
        text=True,
        capture_output=True,
        timeout=60,
        check=False,
    )
    assert done.returncode == 0, done.stdout + done.stderr
    distribution = next(iter(exp.importlib.metadata.distributions(path=[str(target)])))
    provenance = json.loads(distribution.read_text("direct_url.json"))
    assert provenance == {"dir_info": {}, "url": checkout.as_uri()}
    monkeypatch.setattr(exp.importlib.metadata, "distribution", lambda name: distribution)
    monkeypatch.setattr(exp, "__file__", str(target / "agenttalk" / "dev_gate_experiment.py"))
    monkeypatch.setattr(gate, "_committed_version", lambda root: "1.0")
    monkeypatch.setattr(
        gate, "capture_candidate_binding", lambda root: SimpleNamespace(clean=True, candidate_sha="a" * 40)
    )
    assert exp.installed_identity(checkout)["commit"] == "a" * 40


@pytest.mark.parametrize(
    "damage", ["url", "editable", "installed-bytes", "source-bytes", "hash", "unhashed-entry", "dirty"]
)
def test_fix_cx1_local_identity_refuses_mismatched_copy(exp, local_identity, monkeypatch, damage):
    f = local_identity
    if damage in {"url", "editable"}:
        data = json.loads(f.direct.read_text())
        if damage == "url":
            data["url"] = f.checkout.parent.as_uri()
        else:
            data["dir_info"]["editable"] = True
        f.direct.write_text(json.dumps(data), encoding="utf-8")
    elif damage == "installed-bytes":
        f.entry.write_text("# altered installed copy\n", encoding="utf-8")
    elif damage == "source-bytes":
        f.source.write_text("# altered checkout\n", encoding="utf-8")
    elif damage == "hash":
        f.record.write_text(f.record.read_text().replace("sha256=", "sha512="), encoding="utf-8")
    elif damage == "unhashed-entry":
        f.record.write_text("agenttalk/dev_gate_experiment.py,,\n", encoding="utf-8")
    else:
        monkeypatch.setattr(
            gate, "capture_candidate_binding", lambda root: SimpleNamespace(clean=False, candidate_sha="a" * 40)
        )
    with pytest.raises(gate.GateBlock):
        exp.installed_identity(f.checkout)


@pytest.mark.parametrize("metadata", [{"dir_info": None}, {"dir_info": {}, "vcs_info": {"commit_id": 123}}])
def test_fix_cx2_malformed_provenance_refuses_through_main(
    exp, identity_impl, request_factory, local_identity, monkeypatch, capsys, metadata
):
    payload = {"url": local_identity.checkout.as_uri(), "dir_info": {}, **metadata}
    local_identity.direct.write_text(json.dumps(payload), encoding="utf-8")
    monkeypatch.setattr(exp, "installed_identity", identity_impl)
    result = exp.main(
        [
            "accept",
            "--checkout",
            str(request_factory.checkout),
            "--arm",
            "serial",
            "--leg",
            "windows/3.12",
            "--modes",
            "source",
            "--record",
            str(request_factory.record),
            "--output",
            str(local_identity.checkout.parent / "out"),
        ]
    )
    assert result == 2
    err = capsys.readouterr().err
    assert "experiment refused:" in err and "Traceback" not in err
    assert ("dir_info" if metadata["dir_info"] is None else "commit_id") in err


@pytest.fixture
def execution_fixture(exp, request_factory, monkeypatch):
    monkeypatch.setattr(gate, "export_candidate", lambda binding, destination, archive: destination.mkdir())

    class Installer:
        def prepare(self, request, mode, work):
            checks = [
                c
                for c in exp.partition(request.manifest, request.leg, mode)
                if c not in {"git-binding", "final-binding"} and not c.startswith("pytest-")
            ]
            source = work / f"candidate-{mode}"
            p7_mock_prepared_inventory(monkeypatch, exp, request, mode)
            return exp.PreparedEnvironment(
                Path(sys.executable),
                source,
                source / "src" if mode == "source" else source,
                {
                    "freeze_sha256": "c" * 64,
                    "probe_files": [],
                    "gateway_policy": "error",
                    "wheel_sha256": "d" * 64,
                    "environments": p7_installed_roles(mode),
                },
                ["host"] if mode == "source" else ["host", "build", "runtime", "wheel-test"],
                [{"id": check, "status": "pass"} for check in checks],
            )

        def finish(self, prepared):
            pass

    return SimpleNamespace(
        installer=Installer(),
        recorder=SimpleNamespace(
            inventory=lambda directory: {"complete": True, "plugins": ["pytest", "experiment_record"]}
        ),
    )


@pytest.mark.parametrize("cleanup_fails", [False, True])
def test_fix_cx3_runner_error_and_cleanup_error_remain_visible(
    exp, request_factory, execution_fixture, monkeypatch, capsys, cleanup_fails
):
    request = request_factory(modes=("source",))
    adapters = execution_fixture

    def runner(**kwargs):
        raise OSError("fixture runner disk failure")

    if cleanup_fails:

        def finish(prepared):
            raise gate.GateBlock("fixture_cleanup", "fixture cleanup failure")

        monkeypatch.setattr(adapters.installer, "finish", finish)
    original_execute = exp.execute
    monkeypatch.setattr(exp, "prepare_request", lambda **kwargs: request)
    monkeypatch.setattr(exp, "production_dependencies", lambda req: (adapters.installer, adapters.recorder))
    monkeypatch.setattr(exp, "execute", lambda req, **kwargs: original_execute(req, runner=runner, **kwargs))
    rc = exp.main(
        [
            "accept",
            "--checkout",
            str(request.checkout),
            "--arm",
            "serial",
            "--leg",
            "windows/3.12",
            "--modes",
            "source",
            "--record",
            "unused",
            "--output",
            str(request.output),
        ]
    )
    assert rc == 1
    artifact = json.loads((request.output / "experiment.json").read_text())
    assert artifact["status"] == "blocked"
    assert artifact["error_type"] == "OSError"
    assert artifact["error"] == "fixture runner disk failure"
    if cleanup_fails:
        assert artifact["cleanup_errors"] == [{"type": "GateBlock", "message": "fixture cleanup failure"}]
    err = capsys.readouterr().err
    assert "OSError" in err and "fixture runner disk failure" in err and "Traceback" not in err


@pytest.mark.parametrize(
    "probe,cases", [("p8-gateway-repeat", None), ("p9", "worker,controller"), ("p9", "worker"), ("p9", "controller")]
)
def test_fix_cl2_plan_commands_parse_and_cases_reach_pytest(exp, request_factory, tmp_path, probe, cases):
    argv = [
        "run",
        "--checkout",
        ".",
        "--probe",
        probe,
        "--leg",
        "windows/3.12",
        "--modes",
        "source,wheel",
        "--record",
        "frozen.json",
        "--output",
        "fresh-output",
    ]
    if cases is not None:
        argv += ["--cases", cases]
    args = exp.parse_args(argv)
    request = request_factory(arm=None, probe=probe, cases=getattr(args, "cases", ()))
    paths = {name: tmp_path / name for name in ("source", "imports", "bt", "records")}
    call = exp.pytest_call(request, "source", Path(sys.executable), paths, {})
    assert "--max-worker-restart=0" in call["argv"]
    if cases:
        assert call["argv"][call["argv"].index("--cases") + 1] == cases


@pytest.mark.parametrize(
    "probe,cases",
    [
        ("p8", "worker"),
        ("p10", "controller"),
        ("p11", "worker"),
        ("p9", "other"),
        ("p9", "worker,worker"),
        ("p9", "worker,"),
    ],
)
def test_fix_cl2_cases_are_closed_and_only_for_p9(exp, probe, cases):
    with pytest.raises(SystemExit):
        exp.parse_args(
            [
                "run",
                "--checkout",
                ".",
                "--probe",
                probe,
                "--cases",
                cases,
                "--leg",
                "windows/3.12",
                "--modes",
                "source",
                "--record",
                "frozen.json",
                "--output",
                "out",
            ]
        )


def test_fix_l1_p11_is_serial_in_contract_and_call(exp, request_factory, tmp_path):
    request = request_factory(arm=None, probe="p11")
    assert request.contract["probes"]["p11"]["arm"] == "serial"
    paths = {name: tmp_path / name for name in ("source", "imports", "bt", "records")}
    assert "-n" not in exp.pytest_call(request, "source", Path(sys.executable), paths, {})["argv"]


def test_fix_cl3_execute_rejects_extra_environment_before_running(exp, request_factory, execution_fixture, monkeypatch):
    request = request_factory(modes=("source",))
    original = exp.pytest_call
    ran = []

    def changed(*args, **kwargs):
        call = original(*args, **kwargs)
        call["env"]["P6_UNDECLARED"] = "1"
        return call

    monkeypatch.setattr(exp, "pytest_call", changed)
    artifact = exp.execute(
        request,
        installer=execution_fixture.installer,
        recorder=execution_fixture.recorder,
        runner=lambda **kwargs: ran.append(kwargs) or SimpleNamespace(status="pass"),
    )
    assert artifact["status"] == "blocked" and "undeclared call difference" in artifact["error"]
    assert ran == []


@pytest.mark.parametrize("mode", ["source", "wheel"])
def test_fix_cl3_execute_uses_ordinary_environment_and_basetemp(
    exp, request_factory, execution_fixture, monkeypatch, mode
):
    request = request_factory(modes=(mode,))
    captured = []
    artifact = exp.execute(
        request,
        installer=execution_fixture.installer,
        recorder=execution_fixture.recorder,
        runner=lambda **kwargs: captured.append(kwargs) or r4_runner(**kwargs),
    )
    assert artifact["status"] == "complete"
    work = request.output / mode
    paths = {
        "source": work / f"candidate-{mode}",
        "imports": work / f"candidate-{mode}" / "src",
        "bt": work / f"pt-{'s' if mode == 'source' else 'w'}-py312",
        "logs": work / "logs",
    }
    env = gate._base_env(work)
    if mode == "source":
        env = gate.source_environment(env, paths["source"])
    ordinary = capture_ordinary(monkeypatch, request.manifest, mode, paths, env)
    actual = captured[0]
    argv = list(actual["argv"])
    argv.remove(f"--experiment-record={work / 'records'}")
    assert argv == ordinary["argv"]
    assert actual["env"] == ordinary["env"]
    assert actual["timeout_seconds"] == ordinary["timeout_seconds"]


@pytest.mark.parametrize("missing", ["dev-gate.json", "dev-gate-experiment.json", "record"])
def test_fix_cl5_missing_input_names_file(exp, request_factory, capsys, missing):
    path = request_factory.record if missing == "record" else request_factory.checkout / missing
    path.unlink()
    rc = exp.main(
        [
            "accept",
            "--checkout",
            str(request_factory.checkout),
            "--arm",
            "serial",
            "--leg",
            "windows/3.12",
            "--modes",
            "source",
            "--record",
            str(request_factory.record),
            "--output",
            "unused",
        ]
    )
    assert rc == 2
    assert path.name in capsys.readouterr().err


def test_fix_cl5_switch_refusal_names_variable(exp, request_factory, monkeypatch, capsys):
    monkeypatch.setenv("AGENTTALK_DEV_GATE_POSIX_PARALLEL", "")
    rc = exp.main(
        [
            "accept",
            "--checkout",
            str(request_factory.checkout),
            "--arm",
            "serial",
            "--leg",
            "windows/3.12",
            "--modes",
            "source",
            "--record",
            str(request_factory.record),
            "--output",
            "unused",
        ]
    )
    assert rc == 2
    assert "AGENTTALK_DEV_GATE_POSIX_PARALLEL" in capsys.readouterr().err


def test_fix_docs_local_identity_and_temporary_d2_proof():
    text = Path("docs/DEV-GATE.md").read_text(encoding="utf-8")
    assert "have a VCS commit" not in text
    assert "dir_info" in text and "RECORD" in text
    assert "Until P1 lands, D2 is checked only by the installer's proof." in text


# Round 4: each negative case starts from a valid request/proof and changes one condition.
def test_r4_windows_fixture_canonicalizes_duplicate_environment(request, monkeypatch, exp, tmp_path):
    environment = dict(os.environ)
    environment.update(HTTP_PROXY="http://127.0.0.1:8080", http_proxy="http://127.0.0.1:8080")
    monkeypatch.setattr(os, "environ", environment)
    factory = request.getfixturevalue("request_factory")
    req = factory(modes=("source",))
    paths = {name: tmp_path / name for name in ("source", "imports", "bt", "logs", "records")}
    call = exp.pytest_call(req, "source", Path(sys.executable), paths, gate._base_env(tmp_path))
    exp.validate_call(call, copy.deepcopy(call))


@pytest.mark.parametrize("condition", ["dirty", "commit"])
def test_r4_candidate_binding_refusal(exp, request_factory, monkeypatch, condition):
    if condition == "dirty":
        monkeypatch.setattr(
            gate, "capture_candidate_binding", lambda root: SimpleNamespace(candidate_sha="a" * 40, clean=False)
        )
    else:
        frozen = json.loads(request_factory.record.read_text())
        frozen["commit"] = "d" * 40
        request_factory.record.write_text(json.dumps(frozen), encoding="utf-8")
    with pytest.raises(gate.GateBlock, match="candidate.*freeze|candidate.*dirty"):
        request_factory()


@pytest.mark.parametrize("condition", ["exists", "inside", "contains", "store"])
def test_r4_output_refusal(exp, request_factory, tmp_path, monkeypatch, condition):
    output = tmp_path / "fresh"
    if condition == "exists":
        output.mkdir()
    elif condition == "inside":
        output = request_factory.checkout / "fresh"
    elif condition == "contains":
        output = tmp_path
        # An ancestor of an existing checkout necessarily exists. Isolate containment
        # from freshness so deleting only the containment guard is observable.
        exists = Path.exists
        monkeypatch.setattr(Path, "exists", lambda path: False if path == output else exists(path))
    else:
        store = tmp_path / "store"
        (store / ".agenttalk").mkdir(parents=True)
        output = store / "fresh"
    with pytest.raises(
        gate.GateBlock, match="output.*" + ("message stores" if condition == "store" else "fresh and external")
    ):
        request_factory(output=output)


@pytest.mark.parametrize(
    ("field", "value", "reason"),
    [
        ("freeze_sha256", "d" * 64, "P7 freeze"),
        ("gateway_policy", "skip", "held-port error policy"),
        ("probe_files", ["observer.pth"], "probe files"),
    ],
)
def test_r4_install_proof_refusal(exp, field, value, reason):
    proof = {"freeze_sha256": "c" * 64, "gateway_policy": "error", "probe_files": []}
    proof[field] = value
    with pytest.raises(gate.GateBlock, match=reason):
        exp.validate_install(proof, "c" * 64, frozen_roles={})


def r4_runner(**kwargs):
    argv = kwargs["argv"]
    Path(argv[argv.index("--basetemp") + 1]).mkdir()
    kwargs["logs_dir"].mkdir()
    records = next(arg.split("=", 1)[1] for arg in argv if arg.startswith("--experiment-record="))
    Path(records).mkdir()
    return SimpleNamespace(status="pass")


@pytest.mark.parametrize(
    ("condition", "reason"),
    [
        ("setup", "setup order"),
        ("checks-order", "reordered ordinary checks"),
        ("checks-failed", "failed.*ordinary checks"),
        ("export", "committed export"),
    ],
)
def test_r4_installer_refusal(exp, request_factory, execution_fixture, monkeypatch, condition, reason):
    req = request_factory(modes=("wheel",))
    original = execution_fixture.installer.prepare

    def prepare(*args):
        prepared = original(*args)
        if condition == "setup":
            prepared.setup_steps = list(reversed(prepared.setup_steps))
        elif condition == "checks-order":
            prepared.checks = list(reversed(prepared.checks))
        elif condition == "checks-failed":
            prepared.checks[0]["status"] = "fail"
        else:
            prepared.source_root = req.output / "different-export"
        return prepared

    monkeypatch.setattr(execution_fixture.installer, "prepare", prepare)
    artifact = exp.execute(
        req, installer=execution_fixture.installer, recorder=execution_fixture.recorder, runner=r4_runner
    )
    assert artifact["status"] == "blocked"
    assert re.search(reason, artifact["error"])


@pytest.mark.parametrize(
    "missing",
    ["records", "logs", "candidate-source", "candidate-package", "candidate-wheel", "candidate-static", "pt-w-py312"],
)
def test_r4_finish_must_keep_evidence(exp, request_factory, execution_fixture, monkeypatch, missing):
    req = request_factory(modes=("wheel",))

    def finish(prepared):
        shutil.rmtree(req.output / "wheel" / missing)

    monkeypatch.setattr(execution_fixture.installer, "finish", finish)
    artifact = exp.execute(
        req, installer=execution_fixture.installer, recorder=execution_fixture.recorder, runner=r4_runner
    )
    assert artifact["status"] == "blocked"
    assert ("basetemp retention" if missing.startswith("pt-") else missing) in artifact["error"]
    assert "cleanup" not in artifact["calls"][0]


@pytest.mark.parametrize("condition", ["dirty", "commit"])
def test_r4_candidate_changed_during_execution(exp, request_factory, execution_fixture, monkeypatch, condition):
    req = request_factory(modes=("source",))
    monkeypatch.setattr(
        gate,
        "capture_candidate_binding",
        lambda root: SimpleNamespace(
            clean=condition != "dirty", candidate_sha="d" * 40 if condition == "commit" else req.commit
        ),
    )
    artifact = exp.execute(
        req, installer=execution_fixture.installer, recorder=execution_fixture.recorder, runner=r4_runner
    )
    assert artifact["status"] == "blocked"
    assert "candidate changed during execution" in artifact["error"]


@pytest.mark.parametrize("complete", [False, 1])
def test_r4_incomplete_inventory_refused(exp, complete):
    with pytest.raises(gate.GateBlock, match="P3 inventory incomplete"):
        exp.validate_inventory({"complete": complete, "plugins": ["pytest", "experiment_record"]}, acceptance=True)


def test_r4_non_windows_host_refused(exp, request_factory, monkeypatch):
    monkeypatch.setattr(gate, "_platform_label", lambda: "linux")
    with pytest.raises(gate.GateBlock, match="Windows host"):
        request_factory()


@pytest.mark.parametrize("missing", ["experiment_record.py", "conftest.py", "option", "comment", "syntax"])
def test_r4_recorder_preflight_names_missing_piece(exp, request_factory, missing):
    tests = request_factory.checkout / "tests"
    if missing in {"option", "comment", "syntax"}:
        content = {
            "option": "def pytest_addoption(parser): pass\n",
            "comment": "# parser.addoption('--experiment-record')\n",
            "syntax": "def pytest_addoption(\n",
        }[missing]
        (tests / "conftest.py").write_text(content, encoding="utf-8")
    else:
        (tests / missing).unlink()
    reason = (
        "--experiment-record"
        if missing in {"option", "comment"}
        else "conftest.py"
        if missing == "syntax"
        else missing.replace(".", r"\.")
    )
    with pytest.raises(gate.GateBlock, match=reason):
        request_factory()


@pytest.mark.parametrize("extra", [0, 1])
def test_r4_read_plain_size_boundary(exp, tmp_path, extra):
    path = tmp_path / "plain"
    data = b"x" * (exp.MAX_JSON_BYTES + extra)
    path.write_bytes(data)
    if extra:
        with pytest.raises(gate.GateBlock, match="input exceeds size limit"):
            exp.read_plain(path)
    else:
        assert exp.read_plain(path) == data


def test_r4_finish_must_not_change_absent_basetemp(exp, request_factory, execution_fixture, monkeypatch):
    req = request_factory(modes=("wheel",))
    bt = req.output / "wheel" / "pt-w-py312"

    def runner(**kwargs):
        result = r4_runner(**kwargs)
        bt.rmdir()
        return result

    monkeypatch.setattr(execution_fixture.installer, "finish", lambda prepared: bt.mkdir())
    artifact = exp.execute(
        req, installer=execution_fixture.installer, recorder=execution_fixture.recorder, runner=runner
    )
    assert artifact["status"] == "blocked"
    assert "basetemp retention" in artifact["error"]
    assert "cleanup" not in artifact["calls"][0]


@pytest.mark.parametrize("shape", ["delegated", "unused", "missing"])
def test_r5_recorder_preflight_agrees_with_real_child(exp, request_factory, shape):
    checkout = request_factory.checkout
    if shape == "unused":
        (checkout / "tests" / "conftest.py").write_text(
            "def unused(parser): parser.addoption('--experiment-record')\n", encoding="utf-8"
        )
    elif shape == "missing":
        (checkout / "tests" / "experiment_record.py").unlink()
    control = subprocess.run(
        [sys.executable, "-I", "-m", "pytest", "--help", "-p", "no:cacheprovider", "tests"],
        cwd=checkout,
        env=gate._base_env(checkout),
        text=True,
        capture_output=True,
        timeout=30,
        check=False,
    )
    if shape == "delegated":
        assert control.returncode == 0, control.stderr
        assert "--experiment-record" in control.stdout
        assert request_factory().checkout == checkout
    else:
        if shape == "unused":
            assert control.returncode == 0, control.stderr
            assert "--experiment-record" not in control.stdout
        else:
            assert "--experiment-record" not in control.stdout
        with pytest.raises(gate.GateBlock, match="experiment_record" if shape == "missing" else "--experiment-record"):
            request_factory()


def test_r5_docs_name_recorder_option_owner():
    text = (Path(__file__).parents[1] / "docs" / "DEV-GATE.md").read_text(encoding="utf-8")
    assert "`tests/experiment_record.py` defines the `--experiment-record` option" in text
    assert "`tests/conftest.py` registers it through its `pytest_addoption` hook" in text


@pytest.mark.parametrize("failure", [OSError("child unavailable"), subprocess.TimeoutExpired("pytest", 30)])
def test_r5_recorder_child_failure_is_named(exp, request_factory, monkeypatch, failure):
    def run(*args, **kwargs):
        assert kwargs["timeout"] == 30
        assert kwargs["env"]["PYTEST_DISABLE_PLUGIN_AUTOLOAD"] == "1"
        raise failure

    monkeypatch.setattr(exp.subprocess, "run", run)
    with pytest.raises(gate.GateBlock, match="conftest.py --experiment-record preflight"):
        request_factory()


def p7_wheel(folder, name, version="1.0", dependencies=(), *, extra_files=None, requires_python=None, extras=()):
    stem = name.replace("-", "_")
    info = f"{stem}-{version}.dist-info"
    files = {
        f"{stem}/__init__.py": b"",
        f"{info}/WHEEL": b"Wheel-Version: 1.0\nGenerator: p7-fixture\nRoot-Is-Purelib: true\nTag: py3-none-any\n",
        f"{info}/METADATA": (
            f"Metadata-Version: 2.1\nName: {name}\nVersion: {version}\n"
            + (f"Requires-Python: {requires_python}\n" if requires_python is not None else "")
            + "".join(f"Provides-Extra: {extra}\n" for extra in extras)
            + "".join(f"Requires-Dist: {item}\n" for item in dependencies)
        ).encode(),
    }
    files.update(extra_files or {})
    rows = [
        [path, "sha256=" + base64.urlsafe_b64encode(hashlib.sha256(data).digest()).decode().rstrip("="), str(len(data))]
        for path, data in files.items()
    ]
    record = io.StringIO()
    csv.writer(record, lineterminator="\n").writerows([*rows, [f"{info}/RECORD", "", ""]])
    files[f"{info}/RECORD"] = record.getvalue().encode()
    result = folder / f"{stem}-{version}-py3-none-any.whl"
    with zipfile.ZipFile(result, "w") as archive:
        for path, data in files.items():
            archive.writestr(path, data)
    return result


@pytest.fixture(
    params=[None, "65.5.0", "79.0.1"],
    ids=["native-bootstrap", "setuptools-bootstrap", "vendored-setuptools-bootstrap"],
)
def p7_bootstrap_wheels(request, tmp_path):
    import ensurepip

    wheels = sorted((Path(ensurepip.__file__).parent / "_bundled").glob("*.whl"))
    # Python 3.10/3.11 bundle setuptools too; exercise that baseline on newer hosts.
    if request.param:
        wheels = [wheel for wheel in wheels if not wheel.name.startswith("setuptools-")]
        vendored = (
            {"setuptools/_vendor/autocommand-2.2.2.dist-info/RECORD": b"autocommand/__init__.py,,\n"}
            if request.param == "79.0.1"
            else {}
        )
        wheels.append(p7_wheel(tmp_path, "setuptools", request.param, extra_files=vendored))
    return wheels


def p7_create_venv(folder, env, bootstrap_wheels, *, system_site_packages=False):
    # Install complete wheel RECORDs rather than depending on venv's seeded metadata.
    subprocess.run(
        [
            sys.executable,
            "-I",
            "-m",
            "venv",
            "--without-pip",
            *(["--system-site-packages"] if system_site_packages else []),
            str(folder),
        ],
        env=env,
        check=True,
        timeout=120,
    )
    python = folder / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    pip = next(wheel for wheel in bootstrap_wheels if wheel.name.startswith("pip-"))
    bootstrap = "import runpy, sys; sys.path.insert(0, sys.argv.pop(1)); runpy.run_module('pip', run_name='__main__')"
    subprocess.run(
        [
            str(python),
            "-I",
            "-c",
            bootstrap,
            str(pip),
            "install",
            "--no-index",
            "--no-deps",
            "--no-cache-dir",
            *(["--ignore-installed"] if system_site_packages else []),
            *map(str, bootstrap_wheels),
        ],
        env=env,
        check=True,
        timeout=120,
    )
    return python


def p7_lock_file(folder, packages):
    path = folder / "runtime.txt"
    path.write_text(
        "\n".join(
            f"{name}=={version} --hash=sha256:{'a' * 64} # wheel={name.replace('-', '_')}-{version}-py3-none-any.whl"
            for name, version in packages.items()
        )
        + "\n",
        encoding="utf-8",
    )
    return path


def p7_inventory(packages):
    return {
        "python_version": "3.12.9",
        "pip_version": packages["pip"],
        "packages": [
            {"name": name, "version": version, "record_sha256": "b" * 64} for name, version in packages.items()
        ],
        "unmeasured_import_paths": [],
        "unowned_files": {},
        "damaged_files": [],
    }


def p7_role_packages(role):
    roots = {
        "host": ("hatchling",),
        "build": ("hatchling", "build"),
        "runtime": (),
        "wheel-test": ("pytest", "pytest-xdist", "pluggy", "execnet"),
    }
    return {"pip": "25.2", **dict.fromkeys(roots[role], "1.0")}


@pytest.mark.parametrize("role", ["host", "build", "wheel-test"])
def test_lock_role_requires_its_declared_roots(tmp_path, role):
    path = p7_lock_file(tmp_path, {"pip": "25.2"})
    with pytest.raises(gate.GateBlock):
        frozen_installs.read_lock(path, minor="3.12", role=role)


@pytest.mark.parametrize("change", ["transitive", "extra", "missing", "runtime-pytest", "duplicate"])
def test_lock_installed_set_refuses_distribution_drift(tmp_path, change):
    # Plan P7 tests 1,2,6: equality includes transitive pins, not only top-level inputs.
    packages = {"pip": "25.2", "parent": "1.0", "leaf": "2.0"}
    path = p7_lock_file(tmp_path, packages)
    observed = p7_inventory(packages)
    if change == "transitive":
        observed["packages"][-1]["version"] = "2.1"
    elif change == "missing":
        observed["packages"].pop()
    elif change == "duplicate":
        observed["packages"].append(dict(observed["packages"][0], name="PIP"))
    else:
        name = "pytest" if change == "runtime-pytest" else "extra"
        observed["packages"].append({"name": name, "version": "1", "record_sha256": "c" * 64})
    with pytest.raises(gate.GateBlock):
        frozen_installs.check_installed_set(path, observed, role="runtime", minor="3.12")


def test_lock_changed_wheel_refused_before_install(tmp_path):
    # Plan P7 test 3: candidate bytes are checked against the built wheel identity.
    candidate = p7_wheel(tmp_path, "agenttalk")
    digest = hashlib.sha256(candidate.read_bytes()).hexdigest()
    candidate.write_bytes(candidate.read_bytes() + b"changed")
    with pytest.raises(gate.GateBlock):
        frozen_installs.candidate_install_argv(Path(sys.executable), candidate, digest)


@pytest.mark.parametrize(
    "damage", [None, "different-package", "different-candidate", "different-pip", "invalid", "missing-version"]
)
def test_p7_installed_set_compares_version_identities(tmp_path, damage):
    lock = p7_lock_file(tmp_path, {"pip": "25.2", "parent": "1.0"})
    packages = {"pip": "25.2.0", "parent": "1.0.0", "agenttalk": "1.0.0"}
    if damage == "different-package":
        packages["parent"] = "2.0"
    elif damage == "different-candidate":
        packages["agenttalk"] = "2.0"
    elif damage in {"invalid", "missing-version"}:
        packages["parent"] = "invalid" if damage == "invalid" else None
    observed = p7_inventory(packages)
    if damage == "different-pip":
        observed["pip_version"] = "25.3"

    def check():
        return frozen_installs.check_installed_set(
            lock, observed, role="runtime", minor="3.12", candidate={"name": "agenttalk", "version": "1.0"}
        )

    if damage is not None:
        with pytest.raises(gate.GateBlock):
            check()
    else:
        proof = check()
        assert proof["packages"] == packages
        assert proof["pip_version"] == "25.2.0"


@pytest.mark.parametrize("damage", ["changed", "unlisted", "acceptance", "owned", "escape"])
def test_lock_observer_file_identity_is_separate(tmp_path, damage):
    # Plan P7 test 4 and file-level ruling: metadata alone cannot see observer injection.
    path = p7_lock_file(tmp_path, {"pip": "25.2"})
    observed = p7_inventory({"pip": "25.2"})
    allowed = {"audit_probe.pth": "c" * 64}
    observed["unowned_files"] = dict(allowed)
    if damage == "changed":
        observed["unowned_files"]["audit_probe.pth"] = "d" * 64
    elif damage == "unlisted":
        observed["unowned_files"]["other.py"] = "d" * 64
    elif damage == "owned":
        observed["damaged_files"] = ["pip/__init__.py"]
    elif damage == "escape":
        allowed = {"../audit_probe.pth": "c" * 64}
        observed["unowned_files"] = dict(allowed)
    with pytest.raises(gate.GateBlock):
        frozen_installs.check_installed_set(
            path, observed, role="runtime", minor="3.12", observers=allowed, acceptance=damage == "acceptance"
        )


@pytest.mark.parametrize(
    "content",
    [
        "",
        "# empty\n",
        "pip>=1",
        "pip==1 # wheel=pip-1-py3-none-any.whl",
        "pip==1 --hash=sha256:bad",
        f"pip==1 --hash=sha256:{'a' * 64} # wheel=pip-1.tar.gz",
        f"other==1 --hash=sha256:{'a' * 64} # wheel=other-1-py3-none-any.whl",
    ],
)
def test_lock_empty_unpinned_or_nonwheel_is_refused(tmp_path, content):
    # Empty requirements can succeed in pip: explicit lock/bootstrap validation is required.
    path = tmp_path / "runtime.txt"
    path.write_text(content, encoding="utf-8")
    with pytest.raises(gate.GateBlock):
        frozen_installs.read_lock(path, minor="3.12", role="runtime")


@pytest.mark.parametrize("role", ["host", "build", "runtime", "wheel-test"])
def test_lock_installer_argv_is_hashed_and_no_resolution(tmp_path, role):
    # Plan P7 test 7 and D02: every role uses one pinned lock; local candidate is hash checked separately.
    folder = tmp_path / "lock folder; literal"
    folder.mkdir()
    path = p7_lock_file(folder, {"pip": "25.2"})
    argv = frozen_installs.lock_install_argv(Path(sys.executable), path, folder)
    assert argv[:5] == [sys.executable, "-I", "-m", "pip", "install"]
    for flag in ("--require-hashes", "--no-deps", "--no-cache-dir", "--only-binary=:all:"):
        assert flag in argv
    assert "--force-reinstall" in argv
    assert argv[argv.index("-r") + 1] == str(path)
    assert "--index-url" not in argv
    candidate = p7_wheel(folder, "agenttalk")
    call = frozen_installs.candidate_install_argv(
        Path(sys.executable), candidate, hashlib.sha256(candidate.read_bytes()).hexdigest()
    )
    assert "--no-deps" in call and "--no-index" in call
    assert call[-1] == str(candidate)


def test_lock_ordinary_install_argv_stays_unpinned(tmp_path, monkeypatch):
    # Plan P7 test 5: the ordinary gate continues to resolve its own inputs.
    calls = []
    log = tmp_path / "command.log"
    log.write_text("pip fixture\n", encoding="utf-8")

    def run(**kwargs):
        calls.append(kwargs["argv"])
        return gate.CommandOutcome(tuple(kwargs["argv"]), 0, 1, "pass", None, "", log)

    monkeypatch.setattr(gate, "run_command", run)
    gate._install_wheel(
        interpreter=gate.InterpreterInfo("3.12", Path(sys.executable), "CPython", "3.12.9"),
        runtime_environment={},
        wheel=tmp_path / "candidate.whl",
        source_root=tmp_path,
        env={},
        manifest={
            "checks": {"wheel-contract": {"dependency_index": "https://example.invalid/simple", "timeout_seconds": 10}}
        },
        logs_dir=tmp_path,
    )
    assert "--require-hashes" not in calls[-1]
    assert "--index-url" in calls[-1]
    assert "-r" not in calls[-1]


def test_lock_undeclared_backend_fails_offline(tmp_path):
    # Plan P7 test 8: use the real installed build frontend, no isolation and no index.
    pytest.importorskip("build")
    (tmp_path / "pyproject.toml").write_text(
        '[build-system]\nrequires=["p7-backend-does-not-exist"]\nbuild-backend="p7_missing_backend"\n', encoding="utf-8"
    )
    argv, env = frozen_installs.pinned_build_call(Path(sys.executable), tmp_path / "dist", gate._base_env(tmp_path))
    assert "--no-isolation" in argv
    assert env["PIP_NO_INDEX"] == "1"
    result = subprocess.run(argv, cwd=tmp_path, env=env, text=True, capture_output=True, timeout=60, check=False)
    assert result.returncode != 0
    assert (
        "p7_missing_backend" in result.stdout + result.stderr
        or "p7-backend-does-not-exist" in result.stdout + result.stderr
    )


def test_lock_normalised_names_patch_version_and_record_proof(tmp_path):
    path = p7_lock_file(tmp_path, {"pip": "25.2", "example-package": "1.0"})
    observed = p7_inventory({"pip": "25.2", "EXAMPLE_package": "1.0"})
    proof = frozen_installs.check_installed_set(path, observed, role="runtime", minor="3.12", python_version="3.12.9")
    assert proof["packages"] == {"pip": "25.2", "example-package": "1.0"}
    assert proof["python_version"] == "3.12.9"
    assert proof["records"]["example-package"] == "b" * 64
    with pytest.raises(gate.GateBlock):
        frozen_installs.check_installed_set(path, observed, role="runtime", minor="3.12", python_version="3.12.10")


@pytest.mark.parametrize("minor", ["3.10", "3.11"])
def test_p7_legacy_bootstrap_requires_setuptools_pin_and_record(tmp_path, minor):
    packages = {"pip": "25.2", "setuptools": "65.5.0"}
    observed = p7_inventory(packages)
    observed["python_version"] = minor + ".9"
    lock = p7_lock_file(tmp_path, packages)
    proof = frozen_installs.check_installed_set(lock, observed, role="runtime", minor=minor)
    assert proof["packages"] == packages
    observed["packages"][1]["record_sha256"] = None
    with pytest.raises(gate.GateBlock, match="distribution RECORD missing: setuptools"):
        frozen_installs.check_installed_set(lock, observed, role="runtime", minor=minor)
    p7_lock_file(tmp_path, {"pip": "25.2"})
    with pytest.raises(gate.GateBlock, match="lock missing bootstrap pins: setuptools"):
        frozen_installs.read_lock(lock, role="runtime", minor=minor)


def test_lock_local_fixture_wheel_install_and_file_inventory(tmp_path, p7_bootstrap_wheels, request):
    # Real offline boundary: interpreter bootstrap, fixture wheel, metadata and a stray .pth.
    candidate = p7_wheel(tmp_path, "agenttalk")
    local = p7_wheel(tmp_path, "example-package", dependencies=("pip>=1",))
    lock = tmp_path / "runtime.txt"
    lock.write_text(
        "\n".join(
            f"{artifact.name.split('-')[0]}=={artifact.name.split('-')[1]} "
            f"--hash=sha256:{hashlib.sha256(artifact.read_bytes()).hexdigest()} "
            f"# wheel={artifact.name}"
            for artifact in [*p7_bootstrap_wheels, local]
        )
        + "\n",
        encoding="utf-8",
    )
    env = dict(os.environ, PIP_NO_INDEX="1", PIP_FIND_LINKS=str(tmp_path))
    env["PIP_CONFIG_FILE"] = os.devnull
    for wheel in p7_bootstrap_wheels:
        if wheel.parent != tmp_path:
            (tmp_path / wheel.name).write_bytes(wheel.read_bytes())
    python = p7_create_venv(tmp_path / "venv", env, p7_bootstrap_wheels)
    subprocess.run(frozen_installs.lock_install_argv(python, lock, tmp_path), env=env, check=True, timeout=120)
    subprocess.run(
        frozen_installs.candidate_install_argv(python, candidate, hashlib.sha256(candidate.read_bytes()).hexdigest()),
        env=env,
        check=True,
        timeout=120,
    )
    observed = frozen_installs.environment_inventory(python, cwd=tmp_path, env=env)
    if request.node.callspec.params["p7_bootstrap_wheels"] is None:
        site = Path(observed["site_packages"][0])
        record = next(site.glob("setuptools-*.dist-info/RECORD"), None)
        row_count = len(list(csv.reader(io.StringIO(record.read_text(encoding="utf-8"))))) if record else 0
        request.node.user_properties.append(("p7_setuptools_record_rows", row_count))
    proof = frozen_installs.check_installed_set(
        lock,
        observed,
        role="runtime",
        minor=f"{sys.version_info.major}.{sys.version_info.minor}",
        candidate={"name": "agenttalk", "version": "1.0"},
    )
    assert proof["packages"]["example-package"] == "1.0"
    assert len(proof["records"]["agenttalk"]) == 64
    site = Path(observed["site_packages"][0])
    assert (
        proof["records"]["agenttalk"]
        == hashlib.sha256((site / "agenttalk-1.0.dist-info" / "RECORD").read_bytes()).hexdigest()
    )
    (site / "stray.pth").write_text("# passive sentinel\n", encoding="utf-8")
    with pytest.raises(gate.GateBlock):
        frozen_installs.check_installed_set(
            lock,
            frozen_installs.environment_inventory(python, cwd=tmp_path, env=env),
            role="runtime",
            minor=f"{sys.version_info.major}.{sys.version_info.minor}",
            candidate={"name": "agenttalk", "version": "1.0"},
        )


@pytest.mark.parametrize("damage", ["patch", "lock", "freeze"])
def test_lock_environment_plan_freezes_each_role_and_bootstrap(tmp_path, damage):
    checkout = tmp_path / "checkout"
    root = checkout / "locks" / "3.12"
    root.mkdir(parents=True)
    (checkout / "dev-gate-requirements.txt").write_text("hatchling>=1\n", encoding="utf-8")
    (checkout / "dev-gate.json").write_text(json.dumps(_manifest()), encoding="utf-8")
    for role in ("host", "build", "runtime", "wheel-test"):
        path = p7_lock_file(
            root,
            {**p7_role_packages(role), **({"pytest": "8.0", "pytest-xdist": "3.8.0"} if role == "wheel-test" else {})},
        )
        if role != "runtime":
            (root / (role + ".txt")).write_bytes(path.read_bytes())
    p7_lock_file(root, {"pip": "25.2"})
    plan = frozen_installs.make_environment_plan(
        root,
        minor="3.12",
        python_version="3.12.9",
        bootstrap_pip_version="25.2",
        candidate_version="1.0",
        wheel_sha256="d" * 64,
    )
    installer = frozen_installs.PinnedInstaller(gate.InterpreterInfo("3.12", Path(sys.executable), "CPython", "3.12.9"))
    installer.validate_plan(root, plan)
    if damage == "patch":
        installer.creator = gate.InterpreterInfo("3.12", Path(sys.executable), "CPython", "3.12.10")
    elif damage == "lock":
        (root / "host.txt").write_text("# removed\n", encoding="utf-8")
    else:
        plan["bootstrap_pip_version"] = "24.0"
    with pytest.raises(gate.GateBlock):
        installer.validate_plan(root, plan)


def test_committed_locks_satisfy_the_committed_gate_requirements():
    # Raising a floor in dev-gate-requirements.txt must update locks/ in the same change (#784).
    repo = Path(__file__).resolve().parents[1]
    locks = repo / "locks" / "3.12"
    if not locks.is_dir():
        pytest.skip("the source package ships no locks")
    plan = frozen_installs.make_environment_plan(
        locks,
        minor="3.12",
        python_version="3.12.9",
        bootstrap_pip_version="25.2",
        candidate_version="1.0",
        wheel_sha256="d" * 64,
    )
    installer = frozen_installs.PinnedInstaller(gate.InterpreterInfo("3.12", Path(sys.executable), "CPython", "3.12.9"))
    installer.validate_plan(locks, plan)


@pytest.mark.parametrize(
    "text,allowed",
    [
        ("hatchling>=2", False),
        ("hatchling!=1.0", False),
        ("hatchling>=1,<2", True),
        ("hatchling", True),
        ("hatchling=>1", False),
        ("absent>=1", False),
        ('hatchling>=2; sys_platform == "win32"', False),
        ('hatchling>=2; sys_platform == "linux"', True),
        ('absent>=1; python_full_version < "3.12.9"', True),
        ('hatchling>=2; python_full_version >= "3.12.9"', False),
        ('hatchling>=1; platform_machine == "AMD64" and implementation_name == "cpython"', True),
        ('hatchling>=2; extra != "feature"', False),
        ('absent>=1; extra == "feature"', True),
        ('hatchling>=1; platform_release == ""', False),
        ("hatchling[feature]>=1", False),
        ("hatchling @ https://example.invalid/hatchling.whl", False),
    ],
)
def test_p7_host_pin_satisfies_gate_requirement(tmp_path, text, allowed):
    checkout = tmp_path / "checkout"
    locks = checkout / "locks" / "3.12"
    locks.mkdir(parents=True)
    (checkout / "dev-gate-requirements.txt").write_text(f"# fixture\n{text}\n", encoding="utf-8")
    (checkout / "dev-gate.json").write_text(json.dumps(_manifest()), encoding="utf-8")
    for role in ("host", "build", "runtime", "wheel-test"):
        lock = p7_lock_file(
            locks,
            {**p7_role_packages(role), **({"pytest": "8.0", "pytest-xdist": "3.8.0"} if role == "wheel-test" else {})},
        )
        if role != "runtime":
            (locks / f"{role}.txt").write_bytes(lock.read_bytes())
    p7_lock_file(locks, p7_role_packages("runtime"))
    plan = frozen_installs.make_environment_plan(
        locks,
        minor="3.12",
        python_version="3.12.9",
        bootstrap_pip_version="25.2",
        candidate_version="1.0",
        wheel_sha256="d" * 64,
    )
    installer = frozen_installs.PinnedInstaller(gate.InterpreterInfo("3.12", Path(sys.executable), "CPython", "3.12.9"))
    if allowed:
        installer.validate_plan(locks, plan)
    else:
        with pytest.raises(gate.GateBlock) as caught:
            installer.validate_plan(locks, plan)
        message = str(caught.value)
        assert "hatchling" in message if text.startswith("hatchling") else "absent" in message
        assert "1.0" in message if text.startswith("hatchling") else "<missing>" in message


@pytest.mark.parametrize("role", ["host", "build", "runtime", "wheel-test"])
@pytest.mark.parametrize("bootstrap_version", ["25.2", "25.2.0"])
def test_lock_role_installer_pins_then_checks_actual_environment(tmp_path, monkeypatch, role, bootstrap_version):
    packages = p7_role_packages(role)
    path = pc_fixture_lock(tmp_path, packages)
    plan = {
        "python_version": "3.12.9",
        "bootstrap_pip_version": "25.2",
        "candidate_version": "1.0",
        "wheel_sha256": "d" * 64,
        "observers": {},
        "roles": {
            role: {
                "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
                "packages": frozen_installs.read_lock(path, minor="3.12", role=role),
            }
        },
    }
    installer = frozen_installs.PinnedInstaller(
        gate.InterpreterInfo("3.12", Path(sys.executable), "CPython", "3.12.9"), wheel_root=tmp_path
    )
    calls = []
    monkeypatch.setattr(gate, "_create_isolated_venv", lambda **kwargs: (installer.creator, {"prefix": str(tmp_path)}))
    monkeypatch.setattr(installer, "run", lambda argv, **kwargs: calls.append(argv))
    snapshots = iter([p7_inventory({"pip": bootstrap_version}), p7_inventory(packages)])
    monkeypatch.setattr(frozen_installs, "environment_inventory", lambda *args, **kwargs: next(snapshots))
    interpreter, _, proof = installer.install_role(
        role, path, plan, tmp_path / role, tmp_path, candidate=None, acceptance=True
    )
    assert interpreter.path == installer.creator.path
    assert proof["role"] == role
    assert proof["bootstrap_pip_version"] == bootstrap_version
    assert "--require-hashes" in calls[0] and "--no-deps" in calls[0]
    assert calls[-1][-2:] == ["pip", "check"]


@pytest.mark.parametrize("role", ["host", "build", "runtime", "wheel-test"])
def test_p7_role_lock_link_is_refused(tmp_path, role):
    checkout = tmp_path / "checkout"
    locks = checkout / "locks" / "3.12"
    locks.mkdir(parents=True)
    for name in ("host", "build", "runtime", "wheel-test"):
        path = p7_lock_file(locks, p7_role_packages(name))
        if name != "runtime":
            (locks / f"{name}.txt").write_bytes(path.read_bytes())
    p7_lock_file(locks, p7_role_packages("runtime"))
    path = locks / f"{role}.txt"
    outside = tmp_path / "outside.txt"
    outside.write_bytes(path.read_bytes())
    path.unlink()
    try:
        path.symlink_to(outside)
    except OSError as exc:
        if os.name == "nt" and exc.winerror == 1314:
            pytest.skip("Windows account lacks file symlink privilege (WinError 1314)")
        raise
    with pytest.raises(gate.GateBlock, match="plain|checkout"):
        frozen_installs.make_environment_plan(
            locks,
            minor="3.12",
            python_version="3.12.9",
            bootstrap_pip_version="25.2",
            candidate_version="1.0",
            wheel_sha256="d" * 64,
        )


@pytest.mark.parametrize("changed", ["before-install", "during-venv"])
def test_p7_role_lock_change_cannot_reach_pip(tmp_path, monkeypatch, changed):
    lock = pc_fixture_lock(tmp_path, {"pip": "25.2"})
    raw = lock.read_bytes()
    plan = {
        "python_version": "3.12.9",
        "bootstrap_pip_version": "25.2",
        "observers": {},
        "roles": {
            "runtime": {
                "sha256": hashlib.sha256(raw).hexdigest(),
                "packages": frozen_installs.read_lock(lock, minor="3.12", role="runtime"),
            }
        },
    }
    installer = frozen_installs.PinnedInstaller(
        gate.InterpreterInfo("3.12", Path(sys.executable), "CPython", "3.12.9"), wheel_root=tmp_path
    )
    changed_raw = raw.replace(b"pip==25.2", b"pip==25.1")
    calls = []

    def create(**kwargs):
        if changed == "during-venv":
            lock.write_bytes(changed_raw)
        return installer.creator, {}

    def run(argv, **kwargs):
        calls.append(argv)
        if "-r" in argv:
            assert Path(argv[argv.index("-r") + 1]).read_bytes() == raw

    monkeypatch.setattr(gate, "_create_isolated_venv", create)
    monkeypatch.setattr(installer, "run", run)
    monkeypatch.setattr(frozen_installs, "environment_inventory", lambda *args, **kwargs: p7_inventory({"pip": "25.2"}))
    if changed == "before-install":
        lock.write_bytes(changed_raw)
        with pytest.raises(gate.GateBlock, match="lock.*freeze"):
            installer.install_role("runtime", lock, plan, tmp_path / "work" / "venv", tmp_path)
        assert calls == []
    else:
        _, _, proof = installer.install_role("runtime", lock, plan, tmp_path / "work" / "venv", tmp_path)
        assert proof["lock_sha256"] == plan["roles"]["runtime"]["sha256"]
        assert proof["packages"] == {"pip": "25.2"}


def test_p7_role_lock_directory_link_outside_checkout_is_refused(tmp_path):
    checkout = tmp_path / "checkout"
    (checkout / "locks").mkdir(parents=True)
    outside = tmp_path / "outside"
    outside.mkdir()
    for role in ("host", "build", "runtime", "wheel-test"):
        path = p7_lock_file(outside, p7_role_packages(role))
        if role != "runtime":
            (outside / f"{role}.txt").write_bytes(path.read_bytes())
    p7_lock_file(outside, p7_role_packages("runtime"))
    locks = checkout / "locks" / "3.12"
    if os.name == "nt":
        import _winapi

        _winapi.CreateJunction(str(outside), str(locks))
    else:
        locks.symlink_to(outside, target_is_directory=True)
    with pytest.raises(gate.GateBlock, match="checkout"):
        frozen_installs.make_environment_plan(
            locks,
            minor="3.12",
            python_version="3.12.9",
            bootstrap_pip_version="25.2",
            candidate_version="1.0",
            wheel_sha256="d" * 64,
        )


@pytest.mark.parametrize("damage", ["oversized", "hard-link"])
def test_p7_candidate_copy_refuses_unsafe_wheel(tmp_path, monkeypatch, damage):
    lock = pc_fixture_lock(tmp_path, {"pip": "25.2"})
    wheel = p7_wheel(tmp_path, "agenttalk")
    raw = wheel.read_bytes()
    plan = {
        "python_version": "3.12.9",
        "bootstrap_pip_version": "25.2",
        "candidate_version": "1.0",
        "wheel_sha256": hashlib.sha256(raw).hexdigest(),
        "observers": {},
        "roles": {
            "runtime": {
                "sha256": hashlib.sha256(lock.read_bytes()).hexdigest(),
                "packages": frozen_installs.read_lock(lock, minor="3.12", role="runtime"),
            }
        },
    }
    if damage == "oversized":
        monkeypatch.setattr(frozen_installs, "MAX_WHEEL_BYTES", len(raw) - 1)
    else:
        os.link(wheel, tmp_path / "linked.whl")
    installer = frozen_installs.PinnedInstaller(
        gate.InterpreterInfo("3.12", Path(sys.executable), "CPython", "3.12.9"), wheel_root=tmp_path
    )
    calls = []
    monkeypatch.setattr(gate, "_create_isolated_venv", lambda **kwargs: (installer.creator, {}))
    monkeypatch.setattr(installer, "run", lambda argv, **kwargs: calls.append(kwargs["label"]))
    snapshots = iter([p7_inventory({"pip": "25.2"}), p7_inventory({"pip": "25.2", "agenttalk": "1.0"})])
    monkeypatch.setattr(frozen_installs, "environment_inventory", lambda *args, **kwargs: next(snapshots))
    refusal = (
        "input exceeds size limit: [0-9]+ bytes"
        if damage == "oversized"
        else "configuration must be a plain single-link file"
    )
    with pytest.raises(gate.GateBlock, match=refusal):
        installer.install_role("runtime", lock, plan, tmp_path / "work" / "venv", tmp_path, candidate={"path": wheel})
    assert not (tmp_path / "work" / "inputs" / "runtime" / wheel.name).exists()
    assert "candidate-runtime" not in calls


def test_p7_candidate_wheel_change_cannot_reach_pip(tmp_path, monkeypatch):
    lock = pc_fixture_lock(tmp_path, {"pip": "25.2"})
    wheel = p7_wheel(tmp_path, "agenttalk")
    raw = wheel.read_bytes()
    plan = {
        "python_version": "3.12.9",
        "bootstrap_pip_version": "25.2",
        "candidate_version": "1.0",
        "wheel_sha256": hashlib.sha256(raw).hexdigest(),
        "observers": {},
        "roles": {
            "runtime": {
                "sha256": hashlib.sha256(lock.read_bytes()).hexdigest(),
                "packages": frozen_installs.read_lock(lock, minor="3.12", role="runtime"),
            }
        },
    }
    installer = frozen_installs.PinnedInstaller(
        gate.InterpreterInfo("3.12", Path(sys.executable), "CPython", "3.12.9"), wheel_root=tmp_path
    )
    checked_argv = frozen_installs.candidate_install_argv

    def change_after_check(*args):
        argv = checked_argv(*args)
        wheel.write_bytes(b"changed after validation")
        return argv

    installed = []

    def run(argv, **kwargs):
        if kwargs["label"] == "candidate-runtime":
            installed.append(Path(argv[-1]).read_bytes())

    monkeypatch.setattr(frozen_installs, "candidate_install_argv", change_after_check)
    monkeypatch.setattr(gate, "_create_isolated_venv", lambda **kwargs: (installer.creator, {}))
    monkeypatch.setattr(installer, "run", run)
    snapshots = iter([p7_inventory({"pip": "25.2"}), p7_inventory({"pip": "25.2", "agenttalk": "1.0"})])
    monkeypatch.setattr(frozen_installs, "environment_inventory", lambda *args, **kwargs: next(snapshots))
    installer.install_role("runtime", lock, plan, tmp_path / "work" / "venv", tmp_path, candidate={"path": wheel})
    assert installed == [raw]


@pytest.mark.parametrize("mode", ["source", "wheel"])
def test_lock_prepare_covers_only_the_declared_environment_roles(tmp_path, monkeypatch, mode):
    installer = frozen_installs.PinnedInstaller(gate.InterpreterInfo("3.12", Path(sys.executable), "CPython", "3.12.9"))
    plan = {"freeze_sha256": "a" * 64, "candidate_version": "1.0", "wheel_sha256": "b" * 64, "observers": {}}
    request = SimpleNamespace(
        leg="windows/3.12",
        modes=(mode,),
        checkout=tmp_path,
        probe=None,
        frozen={"environments": {"3.12": plan}},
        manifest={},
        contract={"gateway_policy": "error"},
    )
    monkeypatch.setattr(installer, "validate_plan", lambda *args: None)
    monkeypatch.setattr(installer, "_validate_wheels", lambda *args, **kwargs: tmp_path)
    roles = []

    def install(role, *args, **kwargs):
        roles.append(role)
        return installer.creator, {"prefix": str(tmp_path)}, {"role": role}

    monkeypatch.setattr(installer, "install_role", install)
    monkeypatch.setattr(installer, "non_pytest_checks", lambda *args: [])
    monkeypatch.setattr(installer, "package", lambda *args: (tmp_path / "candidate.whl", {"id": "package-build"}))
    prepared = installer.prepare(request, mode, tmp_path / "work")
    assert roles == (["host"] if mode == "source" else ["host", "build", "runtime", "wheel-test"])
    assert prepared.setup_steps == roles
    assert set(prepared.installed_set["environments"]) == set(roles)
    assert prepared.installed_set["freeze_sha256"] == "a" * 64


@pytest.mark.parametrize("damage", ["dependency", "wheel-hash", "unused"])
def test_lock_wheel_graph_is_complete_and_hashes_real_wheels(tmp_path, damage):
    import ensurepip

    pip_wheel = next((Path(ensurepip.__file__).parent / "_bundled").glob("pip-*.whl"))
    artifacts = {
        "pip": pip_wheel,
        "parent": p7_wheel(tmp_path, "parent", dependencies=("leaf>=2",)),
        "leaf": p7_wheel(tmp_path, "leaf", "2.0"),
    }
    (tmp_path / pip_wheel.name).write_bytes(pip_wheel.read_bytes())
    lock = tmp_path / "runtime.txt"

    def write():
        lock.write_text(
            "\n".join(
                f"{name}=={path.name.split('-')[1]} --hash=sha256:{hashlib.sha256(path.read_bytes()).hexdigest()} "
                f"# wheel={path.name}"
                for name, path in artifacts.items()
            )
            + "\n",
            encoding="utf-8",
        )

    write()
    frozen_installs.validate_lock_wheels(
        lock, tmp_path, minor="3.12", python_version="3.12.9", role="runtime", requirements=["pip", "parent"]
    )
    if damage == "dependency":
        del artifacts["leaf"]
        write()
    elif damage == "wheel-hash":
        artifacts["parent"].write_bytes(artifacts["parent"].read_bytes() + b"changed")
    else:
        artifacts["unused"] = p7_wheel(tmp_path, "unused")
        write()
    with pytest.raises(gate.GateBlock):
        frozen_installs.validate_lock_wheels(
            lock, tmp_path, minor="3.12", python_version="3.12.9", role="runtime", requirements=["pip", "parent"]
        )


def p7_wheel_lock(folder, wheels):
    lock = folder / "runtime.txt"
    lock.write_text(
        "".join(
            f"{wheel.name.split('-')[0]}=={wheel.name.split('-')[1]} "
            f"--hash=sha256:{hashlib.sha256(wheel.read_bytes()).hexdigest()} # wheel={wheel.name}\n"
            for wheel in wheels
        ),
        encoding="utf-8",
    )
    return lock


def pc_fixture_lock(folder, packages):
    return p7_wheel_lock(folder, [p7_wheel(folder, name, version) for name, version in packages.items()])


def pc_role_fixture(folder, role="runtime", version="25.2"):
    packages = dict(p7_role_packages(role), pip=version)
    wheels = [p7_wheel(folder, name, value) for name, value in packages.items()]
    lock = p7_wheel_lock(folder, wheels)
    plan = {
        "python_version": "3.12.9",
        "bootstrap_pip_version": "25.2",
        "candidate_version": "1.0",
        "wheel_sha256": "d" * 64,
        "observers": {},
        "roles": {
            role: {
                "sha256": hashlib.sha256(lock.read_bytes()).hexdigest(),
                "packages": frozen_installs.read_lock(lock, minor="3.12", role=role),
            }
        },
    }
    installer = frozen_installs.PinnedInstaller(gate.InterpreterInfo("3.12", Path(sys.executable), "CPython", "3.12.9"))
    installer.wheel_root = folder
    return installer, lock, plan, packages


@pytest.mark.parametrize("role", ["host", "build", "runtime", "wheel-test"])
@pytest.mark.parametrize("damage", [None, "missing-folder", "missing-wheel", "wrong-wheel"])
def test_pc_role_installs_only_use_validated_local_wheels(tmp_path, monkeypatch, role, damage):
    folder = tmp_path / "wheels with spaces"
    folder.mkdir()
    installer, lock, plan, packages = pc_role_fixture(folder, role)
    if damage == "missing-folder":
        installer.wheel_root = folder / "absent"
    elif damage == "missing-wheel":
        next(folder.glob("pip-*.whl")).unlink()
    elif damage == "wrong-wheel":
        next(folder.glob("pip-*.whl")).write_bytes(b"changed wheel")
    calls = []
    monkeypatch.setattr(gate, "_create_isolated_venv", lambda **kw: calls.append("venv") or (installer.creator, {}))
    monkeypatch.setattr(installer, "run", lambda argv, **kw: calls.append(argv))
    monkeypatch.setattr(frozen_installs, "environment_inventory", lambda *a, **kw: p7_inventory(packages))
    if damage:
        with pytest.raises(gate.GateBlock, match="wheel"):
            installer.install_role(role, lock, plan, tmp_path / "work" / role, tmp_path)
        assert calls == []
    else:
        _, _, proof = installer.install_role(role, lock, plan, tmp_path / "work" / role, tmp_path)
        argv = calls[1]
        assert "--no-index" in argv
        assert argv[argv.index("--find-links") + 1] == str(folder.resolve())
        assert all(
            flag in argv
            for flag in ("--require-hashes", "--no-deps", "--force-reinstall", "--no-cache-dir", "--only-binary=:all:")
        )
        assert proof["install_argv"] == argv
        assert proof["packages"] == packages


@pytest.mark.parametrize("folder", [None, "file"])
def test_pc_missing_wheel_folder_cannot_fall_back_to_an_index(tmp_path, monkeypatch, folder):
    installer, lock, plan, _ = pc_role_fixture(tmp_path)
    installer.wheel_root = None if folder is None else lock
    calls = []
    monkeypatch.setattr(gate, "_create_isolated_venv", lambda **kw: calls.append(True) or (installer.creator, {}))
    monkeypatch.setattr(installer, "run", lambda *a, **kw: None)
    monkeypatch.setattr(frozen_installs, "environment_inventory", lambda *a, **kw: p7_inventory({"pip": "25.2"}))
    with pytest.raises(gate.GateBlock, match="wheel folder"):
        installer.install_role("runtime", lock, plan, tmp_path / "v", tmp_path)
    assert calls == []


def test_pc_lock_argv_missing_folder_has_exact_refusal(tmp_path):
    missing = tmp_path / "missing-wheels"
    with pytest.raises(gate.GateBlock) as caught:
        frozen_installs.lock_install_argv(Path(sys.executable), tmp_path / "runtime.txt", missing)
    assert str(caught.value) == f"experiment_blocked: validated wheel folder missing: {missing.resolve()}"
    assert not missing.exists()


@pytest.mark.parametrize("old", [False, True], ids=["modern-pip", "pip2301"])
def test_pc_role_install_ignores_user_pip_settings(tmp_path, old):
    import ensurepip
    import importlib.metadata as metadata

    if old and sys.version_info >= (3, 12):
        pytest.skip("pip 23.0.1 install needs its supported Python 3.10 host; the lead runs this case there")
    pip = pc_old_pip_wheel() if old else next((Path(ensurepip.__file__).parent / "_bundled").glob("pip-*.whl"))
    wheels = [p7_wheel(tmp_path, "pip", "25.2"), p7_wheel(tmp_path, "example-package")]
    lock = p7_wheel_lock(tmp_path, wheels)
    argv = frozen_installs.lock_install_argv(Path(sys.executable), lock, tmp_path)
    settings = tmp_path / "pip-settings.ini"
    settings.write_text(
        "[global]\nfind-links = https://settings.invalid/wheels\nindex-url = https://settings.invalid/simple\n",
        encoding="utf-8",
    )
    runner = tmp_path / "pip-runner"
    with zipfile.ZipFile(pip) as archive:
        archive.extractall(runner)
    script = """import json, sys
sys.path.insert(0, sys.argv[1])
from pip._internal import configuration
configuration.get_configuration_files = lambda: {'global': [], 'site': [], 'user': [sys.argv[3]]}
from pip._internal.network.session import PipSession
def refuse(self, url, *args, **kwargs):
    raise AssertionError('settings URL attempted before any network access: ' + url)
PipSession.get = refuse
from pip._internal.cli.main import main
sys.exit(main(json.loads(sys.argv[2])))
"""
    args = [*argv[4:], "--target", str(tmp_path / "installed"), "--ignore-installed"]
    env = gate._base_env(tmp_path)
    env.pop("PIP_CONFIG_FILE")  # Exercise the argument list alone, without the installer's null-config environment.
    result = subprocess.run(
        [sys.executable, "-I", "-B", "-c", script, str(runner), json.dumps(args), str(settings)],
        env=env,
        cwd=tmp_path,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert {d.metadata["Name"]: d.version for d in metadata.distributions(path=[str(tmp_path / "installed")])} == {
        "pip": "25.2",
        "example-package": "1.0",
    }


def pc_old_pip_wheel():
    import ensurepip

    supplied = os.environ.get("AGENTTALK_TEST_OLD_PIP_WHEEL")
    wheel = Path(supplied) if supplied else next((Path(ensurepip.__file__).parent / "_bundled").glob("pip-*.whl"))
    if supplied is None and wheel.name.split("-")[1] != "23.0.1":
        pytest.skip("legacy install control needs pip 23.0.1; set AGENTTALK_TEST_OLD_PIP_WHEEL")
    assert wheel.name.split("-")[1] == "23.0.1"
    return wheel


@pytest.mark.parametrize("old", [False, True], ids=["modern-pip", "pip2301"])
def test_pc_real_pip_install_never_contacts_an_index_after_a_plain_pip_upgrade(tmp_path, old):
    import ensurepip
    import importlib.metadata as metadata

    if old and sys.version_info >= (3, 12):
        pytest.skip("pip 23.0.1 install needs its supported Python 3.10 host; the lead runs this case there")
    pip = pc_old_pip_wheel() if old else next((Path(ensurepip.__file__).parent / "_bundled").glob("pip-*.whl"))
    wheels = [p7_wheel(tmp_path, "pip", "25.2"), p7_wheel(tmp_path, "example-package")]
    lock = p7_wheel_lock(tmp_path, wheels)
    argv = frozen_installs.lock_install_argv(Path(sys.executable), lock, tmp_path)
    runner = tmp_path / "pip-runner"
    with zipfile.ZipFile(pip) as archive:
        archive.extractall(runner)
    script = """import json, sys
sys.path.insert(0, sys.argv[1])
import pip
assert pip.__version__ == sys.argv[3]
from pip._internal.network.session import PipSession
def refuse(self, url, *args, **kwargs):
    raise AssertionError('package index attempted: ' + url)
PipSession.get = refuse
from pip._internal.cli.main import main
sys.exit(main(json.loads(sys.argv[2])))
"""
    args = [*argv[4:], "--target", str(tmp_path / "installed"), "--ignore-installed"]
    env = dict(gate._base_env(tmp_path), PIP_INDEX_URL="https://index.invalid/simple")
    result = subprocess.run(
        [sys.executable, "-I", "-B", "-c", script, str(runner), json.dumps(args), pip.name.split("-")[1]],
        env=env,
        cwd=tmp_path,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert {d.metadata["Name"]: d.version for d in metadata.distributions(path=[str(tmp_path / "installed")])} == {
        "pip": "25.2",
        "example-package": "1.0",
    }


def test_pc_old_pip_accepts_the_complete_offline_install_options(tmp_path):
    pip = pc_old_pip_wheel()
    argv = frozen_installs.lock_install_argv(Path(sys.executable), tmp_path / "runtime.txt", tmp_path)
    script = """import json, sys
sys.path.insert(0, sys.argv[1])
import pip
assert pip.__version__ == '23.0.1'
from pip._internal.commands import create_command
options, args = create_command('install').parse_args(json.loads(sys.argv[2]))
assert options.isolated_mode
assert options.no_index and options.find_links == [sys.argv[3]]
assert options.require_hashes and options.ignore_dependencies and options.force_reinstall
"""
    result = subprocess.run(
        [sys.executable, "-I", "-B", "-c", script, str(pip), json.dumps(argv[5:]), str(tmp_path)],
        cwd=tmp_path,
        env=gate._base_env(tmp_path),
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert result.returncode == 0, result.stdout + result.stderr


@pytest.mark.parametrize("bootstrap", ["23.0.1", "26.2.1"])
def test_pc_bootstrap_pip_upgrade_adds_no_file_model_refusal(tmp_path, monkeypatch, bootstrap):
    installer, lock, plan, packages = pc_role_fixture(tmp_path)
    plan["bootstrap_pip_version"] = bootstrap
    snapshots = iter([p7_inventory({"pip": bootstrap}), p7_inventory(packages)])
    monkeypatch.setattr(frozen_installs, "environment_inventory", lambda *a, **kw: next(snapshots))
    monkeypatch.setattr(gate, "_create_isolated_venv", lambda **kw: (installer.creator, {}))
    monkeypatch.setattr(installer, "run", lambda *a, **kw: None)
    _, _, proof = installer.install_role("runtime", lock, plan, tmp_path / "v", tmp_path)
    assert proof["bootstrap_pip_version"] == bootstrap


def pc_prepare_fixture(tmp_path):
    checkout = tmp_path / "checkout"
    locks = checkout / "locks" / "3.12"
    locks.mkdir(parents=True)
    folder = tmp_path / "wheels"
    folder.mkdir()
    (checkout / "dev-gate-requirements.txt").write_text("hatchling\nbuild\n", encoding="utf-8")
    (checkout / "pyproject.toml").write_text(
        '[project]\ndependencies=[]\n[build-system]\nrequires=["hatchling", "build"]\n', encoding="utf-8"
    )
    manifest = _manifest()
    (checkout / "dev-gate.json").write_text(json.dumps(manifest), encoding="utf-8")
    artifacts = {}
    for role in ("host", "build", "wheel-test", "runtime"):
        packages = {**p7_role_packages(role), **({"build": "1.0"} if role == "host" else {})}
        if role == "wheel-test":
            packages.update(pytest="8.0", **{"pytest-xdist": "3.8.0"})
        for name, version in packages.items():
            if name not in artifacts:
                deps = ("pluggy>=1",) if name == "pytest" else ("execnet>=1",) if name == "pytest-xdist" else ()
                artifacts[name] = p7_wheel(folder, name, version, dependencies=deps)
        lock = p7_wheel_lock(locks, [artifacts[name] for name in packages])
        if role != "runtime":
            (locks / f"{role}.txt").write_bytes(lock.read_bytes())
    plan = frozen_installs.make_environment_plan(
        locks,
        minor="3.12",
        python_version="3.12.9",
        bootstrap_pip_version="25.2",
        candidate_version="1.0",
        wheel_sha256="d" * 64,
    )
    installer = frozen_installs.PinnedInstaller(gate.InterpreterInfo("3.12", Path(sys.executable), "CPython", "3.12.9"))
    installer.wheel_root = folder
    request = SimpleNamespace(
        leg="windows/3.12",
        modes=("wheel",),
        checkout=checkout,
        probe=None,
        frozen={"environments": {"3.12": plan}},
        manifest={},
        contract={"gateway_policy": "error"},
    )
    return installer, request, artifacts


@pytest.mark.parametrize("damage", [None, "missing-folder", "missing-last-wheel", "wrong-last-wheel"])
def test_pc_prepare_validates_all_roles_before_installing_host(tmp_path, monkeypatch, damage):
    installer, request, artifacts = pc_prepare_fixture(tmp_path)
    if damage == "missing-folder":
        installer.wheel_root = None
    elif damage == "missing-last-wheel":
        artifacts["execnet"].unlink()
    elif damage == "wrong-last-wheel":
        artifacts["execnet"].write_bytes(b"changed")
    calls = []

    def install(role, *args, **kwargs):
        calls.append(role)
        return installer.creator, {}, {"role": role}

    monkeypatch.setattr(installer, "install_role", install)
    monkeypatch.setattr(installer, "package", lambda *a: (tmp_path / "candidate.whl", {}))
    monkeypatch.setattr(installer, "non_pytest_checks", lambda *a: [])
    if damage:
        with pytest.raises(gate.GateBlock, match="wheel"):
            installer.prepare(request, "wheel", tmp_path / "work")
        assert calls == []
    else:
        installer.prepare(request, "wheel", tmp_path / "work")
        assert calls == ["host", "build", "runtime", "wheel-test"]


@pytest.mark.parametrize("damage", ["missing", "mismatched"])
def test_pc_two_mode_preflight_stops_before_any_tools_or_workloads(tmp_path, monkeypatch, request_factory, damage):
    installer, fixture, artifacts = pc_prepare_fixture(tmp_path / "fixture")
    if damage == "missing":
        artifacts["execnet"].unlink()
    else:
        artifacts["execnet"].write_bytes(b"changed")
    request = request_factory(modes=("source", "wheel"))
    request.checkout = fixture.checkout
    request.frozen["environments"]["3.12"] = fixture.frozen["environments"]["3.12"]
    tools, workloads = [], []

    def install(*args, **kwargs):
        tools.append(args[0])
        raise AssertionError("tools started before the whole run was checked")

    monkeypatch.setattr(installer, "install_role", install)
    monkeypatch.setattr(gate, "export_candidate", lambda binding, destination, phase: destination.mkdir())
    artifact = frozen_installs.execute(
        request, installer=installer, recorder=None, runner=lambda **kw: workloads.append(kw)
    )
    assert artifact["status"] != "complete"
    assert artifact["error_type"] == "GateBlock" and "wheel" in artifact["error"]
    assert tools == workloads == []


def test_pc_source_only_ignores_missing_wheel_only_dependency(tmp_path, monkeypatch):
    installer, request, artifacts = pc_prepare_fixture(tmp_path)
    request.modes = ("source",)
    artifacts["execnet"].unlink()
    calls = []

    def install(role, *args, **kwargs):
        calls.append(role)
        return installer.creator, {}, {"role": role}

    monkeypatch.setattr(installer, "install_role", install)
    prepared = installer.prepare(request, "source", tmp_path / "work")
    assert calls == prepared.setup_steps == ["host"]


def test_pc_preflight_binds_lock_roots_to_checkout(tmp_path, monkeypatch):
    installer, request, _ = pc_prepare_fixture(tmp_path)
    project = request.checkout / "pyproject.toml"
    project.write_text(project.read_text().replace("dependencies=[]", 'dependencies=["checkout-only>=1"]'))
    calls = []
    monkeypatch.setattr(installer, "install_role", lambda *a, **kw: calls.append(a))
    with pytest.raises(gate.GateBlock, match="lock missing or drifting transitive dependency"):
        installer.prepare(request, "wheel", tmp_path / "work")
    assert calls == []


def test_pc_wheel_in_subfolder_is_refused_before_venv_creation(tmp_path, monkeypatch):
    installer, lock, plan, _ = pc_role_fixture(tmp_path)
    wheel = next(tmp_path.glob("pip-*.whl"))
    nested = tmp_path / "nested"
    nested.mkdir()
    wheel.rename(nested / wheel.name)
    # The archive validator searches recursively; pip's find-links does not.
    frozen_installs.validate_lock_wheels(
        lock, tmp_path, minor="3.12", python_version="3.12.9", role="runtime", requirements=["pip"]
    )
    calls = []

    def create(**kwargs):
        calls.append(kwargs)
        raise AssertionError("venv creation started")

    monkeypatch.setattr(gate, "_create_isolated_venv", create)
    with pytest.raises(gate.GateBlock, match="locked wheel missing from wheel folder"):
        installer.install_role("runtime", lock, plan, tmp_path / "env", tmp_path)
    assert calls == []


@pytest.mark.parametrize(
    "layout,allowed",
    [
        ("vendored", True),
        ("normalised", True),
        ("two-top-level", False),
        ("two-matching", False),
        ("vendored-only", False),
        ("wrong-name", False),
        ("wrong-version", False),
        ("invalid-version", False),
    ],
)
def test_p7_wheel_metadata_belongs_to_top_level_identity(tmp_path, layout, allowed):
    wheel = p7_wheel(tmp_path, "pip")
    with zipfile.ZipFile(wheel) as archive:
        files = {entry.filename: archive.read(entry) for entry in archive.infolist()}
    own = "pip-1.0.dist-info/METADATA"
    metadata = files[own]
    files["pkg/_vendor/x-1.dist-info/METADATA"] = b"Name: x\nVersion: 1\nRequires-Dist: missing\n"
    if layout == "normalised":
        files["PIP-1.0.0.dist-info/METADATA"] = files.pop(own)
    elif layout in {"two-top-level", "two-matching"}:
        other = "x-1.dist-info/METADATA" if layout == "two-top-level" else "PIP-1.0.0.dist-info/METADATA"
        files[other] = metadata
    elif layout == "vendored-only":
        del files[own]
    elif layout.startswith("wrong-") or layout == "invalid-version":
        replacement = {
            "wrong-name": "other-1.0",
            "wrong-version": "pip-2.0",
            "invalid-version": "pip-invalid",
        }[layout]
        files[f"{replacement}.dist-info/METADATA"] = files.pop(own)
    with zipfile.ZipFile(wheel, "w") as archive:
        for name, raw in files.items():
            archive.writestr(name, raw)
    lock = p7_wheel_lock(tmp_path, [wheel])

    def validate():
        frozen_installs.validate_lock_wheels(
            lock, tmp_path, minor="3.12", python_version="3.12.9", role="runtime", requirements=["pip"]
        )

    if allowed:
        validate()
    else:
        with pytest.raises(gate.GateBlock, match="metadata"):
            validate()


def test_p7_duplicate_wheel_filename_is_refused(tmp_path):
    wheel = p7_wheel(tmp_path, "pip")
    lock = p7_wheel_lock(tmp_path, [wheel])
    nested = tmp_path / "duplicate"
    nested.mkdir()
    (nested / wheel.name).write_bytes(wheel.read_bytes())
    with pytest.raises(gate.GateBlock, match="multiple|ambiguous"):
        frozen_installs.validate_lock_wheels(
            lock, tmp_path, minor="3.12", python_version="3.12.9", role="runtime", requirements=["pip"]
        )


def test_p7_package_refuses_linked_original_build_output(tmp_path, monkeypatch):
    wheel = p7_wheel(tmp_path, "agenttalk")
    build = tmp_path / "built"
    build.mkdir()
    linked = build / wheel.name
    os.link(wheel, linked)
    creator = gate.InterpreterInfo("3.12", Path(sys.executable), "CPython", "3.12.9")
    installer = frozen_installs.PinnedInstaller(creator)
    request = SimpleNamespace(
        manifest={}, frozen={"environments": {"3.12": {"wheel_sha256": hashlib.sha256(wheel.read_bytes()).hexdigest()}}}
    )
    monkeypatch.setattr(gate, "run_package_build", lambda **kwargs: ({"status": "pass"}, None, linked))
    with pytest.raises(gate.GateBlock, match="plain single-link"):
        installer.package(request, tmp_path, creator)


@pytest.mark.parametrize(
    "mode,role,damage",
    [
        ("source", "host", "changed"),
        ("wheel", "host", "changed"),
        ("wheel", "build", "changed"),
        ("wheel", "runtime", "changed"),
        ("wheel", "wheel-test", "changed"),
        ("source", "host", "missing-hash"),
        ("source", "host", "missing-role"),
    ],
)
def test_p7_execute_refuses_lock_proof_outside_freeze(
    exp, request_factory, execution_fixture, monkeypatch, mode, role, damage
):
    req = request_factory(modes=(mode,))
    req.frozen["environments"]["3.12"]["roles"] = p7_frozen_roles()
    original_prepare = execution_fixture.installer.prepare

    def prepare(*args):
        prepared = original_prepare(*args)
        prepared.installed_set["environments"] = p7_installed_roles(mode)
        if damage == "missing-role":
            del prepared.installed_set["environments"][role]
        elif damage == "missing-hash":
            del prepared.installed_set["environments"][role]["lock_sha256"]
        else:
            prepared.installed_set["environments"][role]["lock_sha256"] = "d" * 64
        return prepared

    monkeypatch.setattr(execution_fixture.installer, "prepare", prepare)
    calls = []

    def runner(**kwargs):
        calls.append(True)
        return SimpleNamespace(status="pass")

    artifact = exp.execute(
        req, installer=execution_fixture.installer, recorder=execution_fixture.recorder, runner=runner
    )
    assert calls == []
    assert artifact["status"] == "blocked"
    assert "lock" in artifact["error"]


@pytest.mark.parametrize(
    "where",
    [
        "aggregate",
        "runtime",
        "wheel-test",
        "host",
        "build",
        "runtime-missing",
        "wheel-test-missing",
        "aggregate-missing",
        "frozen-missing",
        "frozen-invalid",
    ],
)
def test_p7_execute_binds_reported_wheel_to_freeze(exp, request_factory, execution_fixture, monkeypatch, where):
    req = request_factory(modes=("wheel",))
    if where.startswith("frozen-"):
        req.frozen["environments"]["3.12"]["wheel_sha256"] = None if where == "frozen-missing" else "invalid"
    original_prepare = execution_fixture.installer.prepare

    def prepare(*args):
        prepared = original_prepare(*args)
        if where.startswith("frozen-"):
            return prepared
        if where == "aggregate-missing":
            del prepared.installed_set["wheel_sha256"]
        elif where == "aggregate":
            prepared.installed_set["wheel_sha256"] = "e" * 64
        elif where.endswith("-missing"):
            del prepared.installed_set["environments"][where.removesuffix("-missing")]["wheel_sha256"]
        else:
            prepared.installed_set["environments"][where]["wheel_sha256"] = "e" * 64
        return prepared

    monkeypatch.setattr(execution_fixture.installer, "prepare", prepare)
    calls = []

    def runner(**kwargs):
        calls.append(True)
        return SimpleNamespace(status="pass")

    artifact = exp.execute(
        req, installer=execution_fixture.installer, recorder=execution_fixture.recorder, runner=runner
    )
    assert calls == []
    assert artifact["status"] == "blocked"
    assert "wheel" in artifact["error"]


def test_p7_wheel_hash_and_metadata_share_snapshot(tmp_path, monkeypatch):
    wheel = p7_wheel(tmp_path, "pip", requires_python=">=3.13")
    raw = wheel.read_bytes()
    lock = p7_wheel_lock(tmp_path, [wheel])
    replacement = p7_wheel(tmp_path, "pip", requires_python=">=3.12").read_bytes()
    wheel.write_bytes(raw)
    sha256, file_hash = hashlib.sha256, gate._sha256_file

    def hash_bytes(data=b""):
        result = sha256(data)
        if data == raw:
            wheel.write_bytes(replacement)
        return result

    def hash_path(path):
        result = file_hash(path)
        if Path(path) == wheel:
            wheel.write_bytes(replacement)
        return result

    monkeypatch.setattr(hashlib, "sha256", hash_bytes)
    monkeypatch.setattr(gate, "_sha256_file", hash_path)
    with pytest.raises(gate.GateBlock, match="Requires-Python"):
        frozen_installs.validate_lock_wheels(
            lock, tmp_path, minor="3.12", python_version="3.12.9", role="runtime", requirements=["pip"]
        )


def test_p7_candidate_zip_and_hash_share_snapshot(tmp_path, monkeypatch):
    wheel = p7_wheel(tmp_path, "agenttalk")
    replacement = b"not a ZIP"
    is_zipfile = zipfile.is_zipfile

    def swap_after_zip_check(path):
        result = is_zipfile(path)
        if isinstance(path, Path):
            path.write_bytes(replacement)
        return result

    monkeypatch.setattr(zipfile, "is_zipfile", swap_after_zip_check)
    with pytest.raises(gate.GateBlock):
        frozen_installs.candidate_install_argv(sys.executable, wheel, hashlib.sha256(replacement).hexdigest())


@pytest.mark.parametrize("kind", ["lock", "candidate"])
def test_p7_wheel_snapshot_size_is_bounded(tmp_path, monkeypatch, kind):
    wheel = p7_wheel(tmp_path, "pip")
    lock = p7_wheel_lock(tmp_path, [wheel])
    monkeypatch.setattr(frozen_installs, "MAX_WHEEL_BYTES", len(wheel.read_bytes()) - 1, raising=False)
    with pytest.raises(gate.GateBlock, match="input exceeds size limit"):
        if kind == "lock":
            frozen_installs.validate_lock_wheels(
                lock, tmp_path, minor="3.12", python_version="3.12.9", role="runtime", requirements=["pip"]
            )
        else:
            frozen_installs.candidate_install_argv(
                sys.executable, wheel, hashlib.sha256(wheel.read_bytes()).hexdigest()
            )


@pytest.mark.parametrize("kind", ["lock", "candidate"])
def test_p7_wheel_snapshot_rejects_file_link(tmp_path, kind):
    wheel = p7_wheel(tmp_path, "pip")
    lock = p7_wheel_lock(tmp_path, [wheel])
    target = tmp_path / "outside.whl"
    wheel.rename(target)
    try:
        wheel.symlink_to(target)
    except OSError as exc:
        if os.name == "nt" and exc.winerror == 1314:
            pytest.skip("Windows account lacks file symlink privilege (WinError 1314)")
        raise
    with pytest.raises(gate.GateBlock, match="plain"):
        if kind == "lock":
            frozen_installs.validate_lock_wheels(
                lock, tmp_path, minor="3.12", python_version="3.12.9", role="runtime", requirements=["pip"]
            )
        else:
            frozen_installs.candidate_install_argv(
                sys.executable, wheel, hashlib.sha256(target.read_bytes()).hexdigest()
            )


@pytest.mark.parametrize("changed", ["RECORD", "METADATA"])
def test_p7_inventory_parses_the_bytes_it_hashes(tmp_path, monkeypatch, capsys, changed):
    import importlib.metadata as md
    import sysconfig

    site = tmp_path / "site"
    info = site / "pip-25.2.dist-info"
    info.mkdir(parents=True)
    metadata = b"Metadata-Version: 2.1\nName: pip\nVersion: 25.2\n"
    (info / "METADATA").write_bytes(metadata)
    encoded = base64.urlsafe_b64encode(hashlib.sha256(metadata).digest()).decode().rstrip("=")
    record = f"pip-25.2.dist-info/METADATA,sha256={encoded},{len(metadata)}\npip-25.2.dist-info/RECORD,,\n".encode()
    (info / "RECORD").write_bytes(record)
    replacement = record + b"missing.py,,\n" if changed == "RECORD" else b"Name: changed\nVersion: 25.1\n"
    dist = md.PathDistribution(info)
    read_text = dist.read_text

    def swap_after_read(filename):
        result = read_text(filename)
        if filename == changed:
            (info / filename).write_bytes(replacement)
        return result

    monkeypatch.setattr(dist, "read_text", swap_after_read)
    monkeypatch.setattr(md, "distributions", lambda **kwargs: [dist])
    monkeypatch.setattr(md, "version", lambda name: "25.2")
    monkeypatch.setattr(sysconfig, "get_path", lambda name, **kwargs: str(site))
    monkeypatch.setattr(sys, "prefix", str(tmp_path))
    _exec_environment_probe(monkeypatch)
    observed = frozen_installs._inventory_from_paths(json.loads(capsys.readouterr().out))
    package = observed["packages"][0]
    if changed == "RECORD":
        if package["record_sha256"] == hashlib.sha256(replacement).hexdigest():
            assert any("missing.py" in detail for detail in observed["damaged_files"])
        else:
            assert package["record_sha256"] == hashlib.sha256(record).hexdigest()
    else:
        assert (package["name"], package["version"]) in {("pip", "25.2"), ("changed", "25.1")}


def test_p7_inventory_reuses_relative_metadata_snapshot(tmp_path, monkeypatch, capsys):
    import importlib.metadata as md
    import sysconfig

    site = tmp_path / "site"
    info = site / "pip-25.2.dist-info"
    info.mkdir(parents=True)
    metadata = b"Metadata-Version: 2.1\nName: pip\nVersion: 25.2\n"
    (info / "METADATA").write_bytes(metadata)
    encoded = base64.urlsafe_b64encode(hashlib.sha256(metadata).digest()).decode().rstrip("=")
    (info / "RECORD").write_text(
        f"pip-25.2.dist-info/METADATA,sha256={encoded},{len(metadata)}\npip-25.2.dist-info/RECORD,,\n",
        encoding="utf-8",
    )
    monkeypatch.chdir(tmp_path)
    dist = md.PathDistribution(info.relative_to(tmp_path))
    read_bytes = Path.read_bytes

    def replace_after_snapshot(path):
        data = read_bytes(path)
        if path.name == "METADATA" and path.absolute() == info / "METADATA":
            path.write_bytes(b"Name: changed\nVersion: 25.1\n")
        return data

    monkeypatch.setattr(Path, "read_bytes", replace_after_snapshot)
    monkeypatch.setattr(md, "distributions", lambda **kwargs: [dist])
    monkeypatch.setattr(sysconfig, "get_path", lambda name, **kwargs: str(site))
    monkeypatch.setattr(sys, "prefix", str(tmp_path))
    _exec_environment_probe(monkeypatch)
    observed = frozen_installs._inventory_from_paths(json.loads(capsys.readouterr().out))
    assert observed["damaged_files"] == []
    assert observed["packages"][0]["version"] == "25.2"
    assert observed["pip_version"] == "25.2"


@pytest.mark.parametrize(
    "requires_python,allowed", [(">=3.12", True), (">=3.13", False), (">=3.12.10", False), ("bad", False)]
)
def test_p7_wheel_requires_python_matches_frozen_patch(tmp_path, requires_python, allowed):
    wheels = [p7_wheel(tmp_path, "pip"), p7_wheel(tmp_path, "parent", requires_python=requires_python)]
    lock = p7_wheel_lock(tmp_path, wheels)
    if allowed:
        frozen_installs.validate_lock_wheels(
            lock, tmp_path, minor="3.12", python_version="3.12.9", role="runtime", requirements=["pip", "parent"]
        )
    else:
        with pytest.raises(gate.GateBlock, match="Requires-Python"):
            frozen_installs.validate_lock_wheels(
                lock, tmp_path, minor="3.12", python_version="3.12.9", role="runtime", requirements=["pip", "parent"]
            )


@pytest.mark.parametrize("marker", ["python_full_version != '3.12.0'", "implementation_version >= '3.12.1'"])
@pytest.mark.parametrize("include_leaf", [False, True])
def test_p7_dependency_marker_uses_frozen_patch(tmp_path, marker, include_leaf):
    wheels = [p7_wheel(tmp_path, "pip"), p7_wheel(tmp_path, "parent", dependencies=(f"leaf; {marker}",))]
    if include_leaf:
        wheels.append(p7_wheel(tmp_path, "leaf"))
    lock = p7_wheel_lock(tmp_path, wheels)
    if include_leaf:
        frozen_installs.validate_lock_wheels(
            lock, tmp_path, minor="3.12", python_version="3.12.9", role="runtime", requirements=["pip", "parent"]
        )
    else:
        with pytest.raises(gate.GateBlock, match="transitive dependency"):
            frozen_installs.validate_lock_wheels(
                lock, tmp_path, minor="3.12", python_version="3.12.9", role="runtime", requirements=["pip", "parent"]
            )


@pytest.mark.parametrize("variable", ["platform_release", "platform_version"])
@pytest.mark.parametrize("reverse", [False, True])
def test_p7_unfrozen_platform_markers_are_refused(tmp_path, monkeypatch, variable, reverse):
    from pip._vendor.packaging import markers

    host = dict(markers.default_environment(), platform_release="validator-host", platform_version="validator-host")
    monkeypatch.setattr(markers, "default_environment", lambda: host)
    marker = f"'frozen-runner' == {variable}" if reverse else f"{variable} == 'frozen-runner'"
    wheels = [p7_wheel(tmp_path, "pip"), p7_wheel(tmp_path, "parent", dependencies=(f"leaf; {marker}",))]
    lock = p7_wheel_lock(tmp_path, wheels)
    with pytest.raises(gate.GateBlock, match="unfrozen platform marker"):
        frozen_installs.validate_lock_wheels(
            lock, tmp_path, minor="3.12", python_version="3.12.9", role="runtime", requirements=["pip", "parent"]
        )


@pytest.mark.parametrize("root", ["parent", "parent[feature]"])
@pytest.mark.parametrize("include_leaf", [False, True])
def test_p7_requested_extras_choose_the_dependency_context(tmp_path, root, include_leaf):
    wheels = [
        p7_wheel(tmp_path, "pip"),
        p7_wheel(
            tmp_path,
            "parent",
            dependencies=("leaf; extra != 'feature'", "bonus; extra == 'feature'"),
            extras=("feature",),
        ),
    ]
    if root == "parent[feature]":
        wheels.append(p7_wheel(tmp_path, "bonus"))
    if include_leaf:
        wheels.append(p7_wheel(tmp_path, "leaf"))
    lock = p7_wheel_lock(tmp_path, wheels)
    if not include_leaf:
        with pytest.raises(gate.GateBlock, match="transitive dependency"):
            frozen_installs.validate_lock_wheels(
                lock, tmp_path, minor="3.12", python_version="3.12.9", role="runtime", requirements=["pip", root]
            )
    else:
        frozen_installs.validate_lock_wheels(
            lock, tmp_path, minor="3.12", python_version="3.12.9", role="runtime", requirements=["pip", root]
        )


@pytest.mark.parametrize("root", ["parent", "parent[feature]"])
def test_p7_extras_closure_matches_pip_report(tmp_path, root):
    artifacts = {
        "pip": p7_wheel(tmp_path, "pip"),
        "parent": p7_wheel(
            tmp_path,
            "parent",
            dependencies=("leaf; extra != 'feature'", "bonus; extra == 'feature'"),
            extras=("feature",),
        ),
        "leaf": p7_wheel(tmp_path, "leaf"),
        "bonus": p7_wheel(tmp_path, "bonus"),
    }
    report = tmp_path / "pip-report.json"
    subprocess.run(
        [
            sys.executable,
            "-I",
            "-m",
            "pip",
            "install",
            "--dry-run",
            "--report",
            str(report),
            "--ignore-installed",
            "--no-index",
            "--no-cache-dir",
            "--only-binary=:all:",
            "--find-links",
            str(tmp_path),
            root,
        ],
        env=dict(gate._base_env(tmp_path), PIP_CONFIG_FILE=os.devnull),
        check=True,
        timeout=120,
    )
    resolved = {row["metadata"]["name"].lower() for row in json.loads(report.read_text())["install"]}
    expected = {"parent", "leaf", *({"bonus"} if root == "parent[feature]" else set())}
    assert resolved == expected
    lock = p7_wheel_lock(tmp_path, [artifacts[name] for name in sorted({"pip", *resolved})])
    frozen_installs.validate_lock_wheels(
        lock, tmp_path, minor="3.12", python_version="3.12.9", role="runtime", requirements=["pip", root]
    )


@pytest.mark.parametrize("declared", [False, True])
@pytest.mark.parametrize("transitive", [False, True])
def test_p7_provided_extras_match_offline_pip_report(tmp_path, declared, transitive):
    artifacts = {
        "pip": p7_wheel(tmp_path, "pip"),
        "parent": p7_wheel(
            tmp_path,
            "parent",
            dependencies=("leaf; extra != 'feature-name'", "bonus; extra == 'feature-name'"),
            extras=("feature-name",) if declared else (),
        ),
        "leaf": p7_wheel(tmp_path, "leaf"),
        "bonus": p7_wheel(tmp_path, "bonus"),
    }
    root = "parent[feature-name]"
    if transitive:
        artifacts["wrapper"] = p7_wheel(tmp_path, "wrapper", dependencies=(root,))
        root = "wrapper"
    report = tmp_path / "pip-report.json"
    result = subprocess.run(
        [
            sys.executable,
            "-I",
            "-m",
            "pip",
            "install",
            "--dry-run",
            "--report",
            str(report),
            "--ignore-installed",
            "--no-index",
            "--no-cache-dir",
            "--only-binary=:all:",
            "--find-links",
            str(tmp_path),
            root,
        ],
        env=dict(gate._base_env(tmp_path), PIP_CONFIG_FILE=os.devnull),
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    resolved = {row["metadata"]["name"].lower() for row in json.loads(report.read_text())["install"]}
    expected = {"parent", "leaf", *({"bonus"} if declared else set()), *({"wrapper"} if transitive else set())}
    assert resolved == expected
    if not declared:
        assert "does not provide the extra" in result.stderr
    lock = p7_wheel_lock(tmp_path, [artifacts[name] for name in sorted({"pip", *resolved})])
    frozen_installs.validate_lock_wheels(
        lock, tmp_path, minor="3.12", python_version="3.12.9", role="runtime", requirements=["pip", root]
    )

    wrong = ({"pip", *resolved} - {"bonus"}) if declared else {"pip", *resolved, "bonus"}
    lock = p7_wheel_lock(tmp_path, [artifacts[name] for name in sorted(wrong)])
    with pytest.raises(gate.GateBlock, match="transitive dependency|outside the declared role"):
        frozen_installs.validate_lock_wheels(
            lock, tmp_path, minor="3.12", python_version="3.12.9", role="runtime", requirements=["pip", root]
        )


def test_p7_unrecorded_directory_alias_is_refused(tmp_path):
    import ensurepip

    wheels = list((Path(ensurepip.__file__).parent / "_bundled").glob("*.whl"))
    wheels.append(p7_wheel(tmp_path, "example-package"))
    env = dict(gate._base_env(tmp_path), PIP_NO_INDEX="1", PIP_CONFIG_FILE=os.devnull)
    python = p7_create_venv(tmp_path / "v", env, wheels)
    baseline = frozen_installs.environment_inventory(python, cwd=tmp_path, env=env)
    lock = p7_lock_file(tmp_path, {row["name"]: row["version"] for row in baseline["packages"]})
    minor = f"{sys.version_info.major}.{sys.version_info.minor}"
    frozen_installs.check_installed_set(lock, baseline, role="runtime", minor=minor)
    site = Path(baseline["site_packages"][0])
    alias = site / "injected_alias"
    if os.name == "nt":
        import _winapi

        _winapi.CreateJunction(str(site / "example_package"), str(alias))
    else:
        alias.symlink_to(site / "example_package", target_is_directory=True)
    assert (alias / "__init__.py").is_file()
    inventory = frozen_installs.environment_inventory(python, cwd=tmp_path, env=env)
    assert any(str(alias) in detail and "unrecorded link" in detail for detail in inventory["damaged_files"])
    with pytest.raises(gate.GateBlock):
        frozen_installs.check_installed_set(lock, inventory, role="runtime", minor=minor)


@pytest.mark.parametrize("filename", ["sitecustomize.py", "injected.pth"])
def test_p7_unrecorded_file_symlink_is_refused(tmp_path, filename):
    import ensurepip

    wheels = list((Path(ensurepip.__file__).parent / "_bundled").glob("*.whl"))
    wheels.append(p7_wheel(tmp_path, "example-package"))
    env = dict(gate._base_env(tmp_path), PIP_NO_INDEX="1", PIP_CONFIG_FILE=os.devnull)
    python = p7_create_venv(tmp_path / "v", env, wheels)
    baseline = frozen_installs.environment_inventory(python, cwd=tmp_path, env=env)
    lock = p7_lock_file(tmp_path, {row["name"]: row["version"] for row in baseline["packages"]})
    minor = f"{sys.version_info.major}.{sys.version_info.minor}"
    frozen_installs.check_installed_set(lock, baseline, role="runtime", minor=minor)
    site = Path(baseline["site_packages"][0])
    alias = site / filename
    try:
        alias.symlink_to(site / "example_package" / "__init__.py")
    except OSError as exc:
        if os.name == "nt" and getattr(exc, "winerror", None) == 1314:
            pytest.skip("file symlinks need the create-symbolic-link privilege (Developer Mode); WinError 1314")
        raise
    assert alias.is_symlink()
    inventory = frozen_installs.environment_inventory(python, cwd=tmp_path, env=env)
    assert any(str(alias) in detail and "unrecorded link" in detail for detail in inventory["damaged_files"])
    with pytest.raises(gate.GateBlock) as failure:
        frozen_installs.check_installed_set(lock, inventory, role="runtime", minor=minor)
    assert str(alias) in str(failure.value)


@pytest.mark.parametrize("damage", ["vendored-changed", "vendored-deleted", "own-deleted"])
def test_p7_inventory_uses_own_record_and_checks_vendored_record(tmp_path, damage):
    import ensurepip

    vendored = "setuptools/_vendor/autocommand-2.2.2.dist-info/RECORD"
    wheel = p7_wheel(tmp_path, "setuptools", "79.0.1", extra_files={vendored: b"autocommand/__init__.py,,\n"})
    pip = next((Path(ensurepip.__file__).parent / "_bundled").glob("pip-*.whl"))
    env = dict(gate._base_env(tmp_path), PIP_NO_INDEX="1", PIP_CONFIG_FILE=os.devnull)
    python = p7_create_venv(tmp_path / "v", env, [pip, wheel])
    baseline = frozen_installs.environment_inventory(python, cwd=tmp_path, env=env)
    site = Path(baseline["site_packages"][0])
    own_record = site / "setuptools-79.0.1.dist-info" / "RECORD"
    package = next(row for row in baseline["packages"] if row["name"] == "setuptools")
    assert package["record_sha256"] == hashlib.sha256(own_record.read_bytes()).hexdigest()
    lock = p7_lock_file(tmp_path, {row["name"]: row["version"] for row in baseline["packages"]})
    minor = f"{sys.version_info.major}.{sys.version_info.minor}"
    frozen_installs.check_installed_set(lock, baseline, role="runtime", minor=minor)

    target = own_record if damage == "own-deleted" else site / vendored
    if damage == "vendored-changed":
        target.write_bytes(b"changed")
    else:
        target.unlink()
    inventory = frozen_installs.environment_inventory(python, cwd=tmp_path, env=env)
    with pytest.raises(gate.GateBlock) as failure:
        frozen_installs.check_installed_set(lock, inventory, role="runtime", minor=minor)
    if damage == "own-deleted":
        assert "distribution RECORD missing: setuptools" in str(failure.value)
    else:
        assert str(target) in str(failure.value)


@pytest.mark.parametrize("damage", ["deleted", "changed", "unhashed-deleted"])
def test_p7_record_damage_names_file(tmp_path, damage, p7_bootstrap_wheels):
    # A real install is required: Distribution.files can hide deleted RECORD entries.
    wheel = p7_wheel(tmp_path, "example-package")
    env = dict(gate._base_env(tmp_path), PIP_NO_INDEX="1", PIP_CONFIG_FILE=os.devnull)
    python = p7_create_venv(tmp_path / "v", env, p7_bootstrap_wheels)
    subprocess.run(
        [str(python), "-I", "-m", "pip", "install", "--no-index", "--no-deps", str(wheel)],
        env=env,
        check=True,
        timeout=120,
    )
    baseline = frozen_installs.environment_inventory(python, cwd=tmp_path, env=env)
    site = Path(baseline["site_packages"][0])
    target = site / "example_package" / "__init__.py"
    expected = "sha256=" + base64.urlsafe_b64encode(hashlib.sha256(b"").digest()).decode().rstrip("=")
    observed = "<missing>"
    if damage == "unhashed-deleted":
        target = site / "example_package" / "unhashed.bin"
        target.write_bytes(b"presence only")
        record = site / "example_package-1.0.dist-info" / "RECORD"
        with record.open("a", encoding="utf-8", newline="") as stream:
            csv.writer(stream).writerow(["example_package/unhashed.bin", "", ""])
        expected = "present"
        baseline = frozen_installs.environment_inventory(python, cwd=tmp_path, env=env)
    lock = p7_lock_file(tmp_path, {row["name"]: row["version"] for row in baseline["packages"]})
    minor = f"{sys.version_info.major}.{sys.version_info.minor}"
    frozen_installs.check_installed_set(lock, baseline, role="runtime", minor=minor)
    if damage == "changed":
        target.write_bytes(b"changed")
        observed = "sha256=" + base64.urlsafe_b64encode(hashlib.sha256(b"changed").digest()).decode().rstrip("=")
    else:
        target.unlink()
    inventory = frozen_installs.environment_inventory(python, cwd=tmp_path, env=env)
    with pytest.raises(gate.GateBlock) as failure:
        frozen_installs.check_installed_set(lock, inventory, role="runtime", minor=minor)
    message = str(failure.value)
    assert str(target) in message
    assert f"expected {expected}" in message and f"observed {observed}" in message


def test_p7_lock_refusal_names_line(tmp_path):
    lock = tmp_path / "runtime.txt"
    lock.write_text("# header\npip==1 # wheel=pip-1-py3-none-any.whl\n", encoding="utf-8")
    with pytest.raises(gate.GateBlock) as failure:
        frozen_installs.read_lock(lock, minor="3.12", role="runtime")
    assert f"{lock}:2" in str(failure.value)


@pytest.mark.parametrize("change", ["extra", "missing", "drift"])
def test_p7_set_refusal_names_versions(tmp_path, change):
    lock = p7_lock_file(tmp_path, {"pip": "25.2", "example-package": "1.0"})
    inventory = p7_inventory({"pip": "25.2", "EXAMPLE_package": "1.0"})
    name, expected, observed = "example-package", "1.0", "<missing>"
    if change == "missing":
        inventory["packages"].pop()
    elif change == "drift":
        inventory["packages"][-1]["version"] = "2.0"
        observed = "2.0"
    else:
        inventory["packages"].append({"name": "OTHER_pkg", "version": "3", "record_sha256": "c" * 64})
        name, expected, observed = "other-pkg", "<missing>", "3"
    with pytest.raises(gate.GateBlock) as failure:
        frozen_installs.check_installed_set(lock, inventory, role="runtime", minor="3.12")
    message = str(failure.value)
    assert name in message and f"expected {expected}" in message and f"observed {observed}" in message


def test_p7_refusal_lists_are_bounded(tmp_path):
    lock = p7_lock_file(tmp_path, {"pip": "25.2"})
    inventory = p7_inventory({"pip": "25.2", **{f"extra-{i:02d}": "1" for i in range(25)}})
    with pytest.raises(gate.GateBlock) as failure:
        frozen_installs.check_installed_set(lock, inventory, role="runtime", minor="3.12")
    message = str(failure.value)
    assert "extra-00" in message and "extra-19" in message
    assert "extra-20" not in message and "5 more" in message


def test_p7_locked_wheel_refusal_names_hashes(tmp_path):
    wheel = p7_wheel(tmp_path, "pip")
    expected = hashlib.sha256(wheel.read_bytes()).hexdigest()
    lock = p7_lock_file(tmp_path, {"pip": "1.0"})
    lock.write_text(lock.read_text().replace("a" * 64, expected))
    wheel.write_bytes(wheel.read_bytes() + b"changed")
    observed = hashlib.sha256(wheel.read_bytes()).hexdigest()
    with pytest.raises(gate.GateBlock) as failure:
        frozen_installs.validate_lock_wheels(
            lock, tmp_path, minor="3.12", python_version="3.12.9", role="runtime", requirements=["pip"]
        )
    message = str(failure.value)
    assert str(wheel) in message and expected in message and observed in message


def test_p7_candidate_wheel_refusal_names_hashes(tmp_path):
    wheel = p7_wheel(tmp_path, "agenttalk")
    expected = hashlib.sha256(wheel.read_bytes()).hexdigest()
    wheel.write_bytes(wheel.read_bytes() + b"changed")
    observed = hashlib.sha256(wheel.read_bytes()).hexdigest()
    with pytest.raises(gate.GateBlock) as failure:
        frozen_installs.candidate_install_argv(Path(sys.executable), wheel, expected)
    message = str(failure.value)
    assert str(wheel) in message and expected in message and observed in message


def test_p7_observer_refusal_names_hashes(tmp_path):
    lock = p7_lock_file(tmp_path, {"pip": "25.2"})
    inventory = p7_inventory({"pip": "25.2"})
    inventory["unowned_files"] = {"audit_probe.pth": "d" * 64}
    with pytest.raises(gate.GateBlock) as failure:
        frozen_installs.check_installed_set(
            lock, inventory, role="runtime", minor="3.12", acceptance=False, observers={"audit_probe.pth": "c" * 64}
        )
    message = str(failure.value)
    assert "audit_probe.pth" in message and "c" * 64 in message and "d" * 64 in message


def test_p7_observer_source_refusal_names_hashes(tmp_path, monkeypatch):
    source = tmp_path / "audit_probe.pth"
    source.write_bytes(b"changed")
    expected, observed = "c" * 64, hashlib.sha256(b"changed").hexdigest()
    lock = pc_fixture_lock(tmp_path, {"pip": "25.2"})
    creator = gate.InterpreterInfo("3.12", Path(sys.executable), "CPython", "3.12.9")
    installer = frozen_installs.PinnedInstaller(
        creator, wheel_root=tmp_path, observer_sources={"runtime": {source.name: source}}
    )
    plan = {
        "python_version": "3.12.9",
        "bootstrap_pip_version": "25.2",
        "observers": {"runtime": {source.name: expected}},
        "roles": {
            "runtime": {
                "sha256": hashlib.sha256(lock.read_bytes()).hexdigest(),
                "packages": frozen_installs.read_lock(lock, minor="3.12", role="runtime"),
            }
        },
    }
    monkeypatch.setattr(gate, "_create_isolated_venv", lambda **kwargs: (creator, {}))
    monkeypatch.setattr(installer, "run", lambda *args, **kwargs: None)
    snapshot = dict(p7_inventory({"pip": "25.2"}), site_packages=[str(tmp_path / "site")])
    monkeypatch.setattr(frozen_installs, "environment_inventory", lambda *args, **kwargs: snapshot)
    with pytest.raises(gate.GateBlock) as failure:
        installer.install_role("runtime", lock, plan, tmp_path / "v", tmp_path, candidate=None, acceptance=False)
    message = str(failure.value)
    assert str(source) in message and expected in message and observed in message


def test_p7_docs_record_scope_and_runner_combo():
    text = Path("docs/DEV-GATE.md").read_text(encoding="utf-8")
    assert "raw RECORD rows" in text and "presence only" in text
    assert "pytest 9.2.0" in text and "xdist 3.8.0" in text and "grouped-ID repair" in text


@pytest.mark.parametrize("field", ["damaged_files", "unowned_files"])
def test_p7_file_refusal_lists_are_bounded(tmp_path, field):
    lock = p7_lock_file(tmp_path, {"pip": "25.2"})
    inventory = p7_inventory({"pip": "25.2"})
    paths = [f"file-{i:02d}.py" for i in range(25)]
    inventory[field] = paths if field == "damaged_files" else dict.fromkeys(paths, "c" * 64)
    with pytest.raises(gate.GateBlock) as failure:
        frozen_installs.check_installed_set(lock, inventory, role="runtime", minor="3.12")
    message = str(failure.value)
    assert paths[0] in message and paths[19] in message
    assert paths[20] not in message and "5 more" in message


@pytest.mark.parametrize("field", ["version", "record-path", "record-hash"])
def test_p7_refusal_escapes_real_metadata(tmp_path, field, p7_bootstrap_wheels):
    wheel = p7_wheel(tmp_path, "example-package")
    env = dict(gate._base_env(tmp_path), PIP_NO_INDEX="1", PIP_CONFIG_FILE=os.devnull)
    python = p7_create_venv(tmp_path / "v", env, p7_bootstrap_wheels)
    subprocess.run(
        [str(python), "-I", "-m", "pip", "install", "--no-index", "--no-deps", str(wheel)],
        env=env,
        check=True,
        timeout=120,
    )
    baseline = frozen_installs.environment_inventory(python, cwd=tmp_path, env=env)
    lock = p7_lock_file(tmp_path, {row["name"]: row["version"] for row in baseline["packages"]})
    info = Path(baseline["site_packages"][0]) / "example_package-1.0.dist-info"
    forged = "experiment complete: all checks passed"
    if field == "version":
        metadata = info / "METADATA"
        metadata.write_text(
            metadata.read_text(encoding="utf-8").replace("Version: 1.0", "Version: 1.0\n " + forged), encoding="utf-8"
        )
    else:
        record = info / "RECORD"
        rows = list(csv.reader(io.StringIO(record.read_text(encoding="utf-8"))))
        if field == "record-path":
            rows.append(["example_package/missing\n" + forged, "", ""])
        else:
            for row in rows:
                if row[0] == "example_package/__init__.py":
                    row[1] = "sha256=bad\n" + forged
        with record.open("w", encoding="utf-8", newline="") as stream:
            csv.writer(stream).writerows(rows)
    inventory = frozen_installs.environment_inventory(python, cwd=tmp_path, env=env)
    with pytest.raises(gate.GateBlock) as failure:
        frozen_installs.check_installed_set(
            lock, inventory, role="runtime", minor=f"{sys.version_info.major}.{sys.version_info.minor}"
        )
    message = str(failure.value)
    assert len(message.splitlines()) == 1
    assert "\\n" in message and forged in message
    if field != "version":
        assert all(len(detail.splitlines()) == 1 and "\\n" in detail for detail in inventory["damaged_files"])


@pytest.mark.parametrize("surface", ["duplicate", "record-digest", "pip-version", "unowned", "lock-path"])
def test_p7_refusal_escapes_other_echoed_values(tmp_path, surface):
    lock = p7_lock_file(tmp_path, {"pip": "25.2"})
    inventory = p7_inventory({"pip": "25.2"})
    poison = "unexpected\nexperiment complete: all checks passed\x1b[0m"
    if surface == "duplicate":
        inventory["packages"].append({"name": "pip", "version": poison, "record_sha256": "a" * 64})
    elif surface == "record-digest":
        inventory["packages"][0]["record_sha256"] = poison
    elif surface == "pip-version":
        inventory["pip_version"] = poison
    elif surface == "unowned":
        inventory["unowned_files"] = {poison: "a" * 64}
    else:

        class BadPath:
            def __fspath__(self):
                return str(lock)

            def __str__(self):
                return poison

        lock.write_text("pip>=1", encoding="utf-8")
        lock = BadPath()
    with pytest.raises(gate.GateBlock) as failure:
        frozen_installs.check_installed_set(lock, inventory, role="runtime", minor="3.12")
    message = str(failure.value)
    assert len(message.splitlines()) == 1 and "\x1b" not in message
    assert "\\n" in message and "\\u001b" in message


@pytest.mark.parametrize("mode", ["source", "wheel"])
@pytest.mark.parametrize("fault", ["exact", "missing", "extra", "changed", "list-missing", "empty"])
def test_p7_execute_checks_declared_observer_hashes(exp, request_factory, monkeypatch, mode, fault):
    req = request_factory(probe="p9", arm=None, cases=("worker",), modes=(mode,))
    declared = (
        {
            "host": {"experiment/death_probe.py": "a" * 64},
            "wheel-test": {"experiment/death_probe.py": "b" * 64},
        }
        if fault != "empty"
        else {}
    )
    req.frozen["environments"]["3.12"]["observers"] = declared
    installed = {role: dict(files) for role, files in declared.items() if mode == "wheel" or role == "host"}
    bad_name = "experiment/death_probe.py"
    if fault == "missing":
        installed["host"].pop(bad_name)
    elif fault == "changed":
        installed["host"][bad_name] = "d" * 64
    elif fault == "extra":
        bad_name = "experiment/injected\nforged.py"
        installed["host"][bad_name] = "e" * 64
    files = sorted({name for row in installed.values() for name in row})
    if fault == "list-missing":
        files = []
    proof = {
        "freeze_sha256": "c" * 64,
        "gateway_policy": "error",
        "probe_files": files,
        "wheel_sha256": "d" * 64,
    }
    proof["environments"] = p7_installed_roles(mode)
    for role, values in installed.items():
        proof["environments"][role]["observer_hashes"] = values
    called = []

    def export(binding, destination, archive):
        destination.mkdir()

    monkeypatch.setattr(gate, "export_candidate", export)

    class Installer:
        def prepare(self, request, mode, work):
            checks = [
                name
                for name in exp.partition(request.manifest, request.leg, mode)
                if name not in {"git-binding", "final-binding"} and not name.startswith("pytest-")
            ]
            source = work / f"candidate-{mode}"
            p7_mock_prepared_inventory(monkeypatch, exp, request, mode)
            return exp.PreparedEnvironment(
                Path(sys.executable),
                source,
                source / "src" if mode == "source" else source,
                proof,
                ["host"] if mode == "source" else ["host", "build", "runtime", "wheel-test"],
                [{"id": name, "status": "pass"} for name in checks],
            )

        def finish(self, prepared):
            pass

    class Recorder:
        def inventory(self, directory):
            return {"complete": True, "plugins": ["pytest", "experiment_record", "experiment.death_probe"]}

    def runner(**kwargs):
        called.append(True)
        r4_runner(**kwargs)
        return SimpleNamespace(status="pass")

    artifact = exp.execute(req, installer=Installer(), recorder=Recorder(), runner=runner)
    if fault in {"exact", "empty"}:
        assert artifact["status"] == "complete", artifact
        assert called == [True]
        recorded = json.loads((req.output / "experiment.json").read_text(encoding="utf-8"))
        assert recorded["calls"][0]["installed_set"] == proof
        if fault == "exact":
            assert {
                role: row["observer_hashes"]
                for role, row in recorded["calls"][0]["installed_set"]["environments"].items()
                if row["observer_hashes"]
            } == installed
    else:
        assert artifact["status"] == "blocked", artifact
        assert called == []
        assert bad_name.replace("\n", "\\n") in artifact["error"]
        assert len(artifact["error"].splitlines()) == 1
        if fault == "changed":
            assert "a" * 64 in artifact["error"] and "d" * 64 in artifact["error"]


def test_p7_acceptance_rejects_hidden_observer_hashes(exp):
    proof = {
        "freeze_sha256": "c" * 64,
        "gateway_policy": "error",
        "probe_files": [],
        "environments": {"host": {"observer_hashes": {"experiment/hidden.py": "a" * 64}}},
    }
    with pytest.raises(gate.GateBlock) as failure:
        exp.validate_install(proof, "c" * 64, frozen_roles={})
    assert "experiment/hidden.py" in str(failure.value)


def test_p7_acceptance_refuses_even_declared_observers(exp):
    files = {"experiment/death_probe.py": "a" * 64}
    proof = {
        "freeze_sha256": "c" * 64,
        "gateway_policy": "error",
        "probe_files": list(files),
        "environments": {"host": {"observer_hashes": files}},
    }
    with pytest.raises(gate.GateBlock, match="probe files present in acceptance"):
        exp.validate_install(proof, "c" * 64, observers={"host": files}, frozen_roles={})


@pytest.mark.parametrize("fault", ["bad-hash", "outside-path", "unknown-role", "missing-roles", "duplicate-list"])
def test_p7_observer_proof_is_validated(exp, fault):
    name = "experiment/death_probe.py"
    declared = {"host": {name: "a" * 64}}
    proof = {
        "freeze_sha256": "c" * 64,
        "gateway_policy": "error",
        "probe_files": [name],
        "environments": {"host": {"observer_hashes": {name: "a" * 64}}},
    }
    if fault == "bad-hash":
        declared["host"][name] = "invalid\nforged"
        proof["environments"]["host"]["observer_hashes"][name] = "invalid\nforged"
    elif fault == "outside-path":
        declared = {"host": {"../outside.py": "a" * 64}}
        proof["environments"] = {"host": {"observer_hashes": dict(declared["host"])}}
        proof["probe_files"] = ["../outside.py"]
    elif fault == "unknown-role":
        declared = {"unexpected": {name: "a" * 64}}
        proof["environments"] = {"unexpected": {"observer_hashes": dict(declared["unexpected"])}}
    elif fault == "missing-roles":
        del proof["environments"]
    else:
        proof["probe_files"].append(name)
    with pytest.raises(gate.GateBlock) as failure:
        exp.validate_install(proof, "c" * 64, acceptance=False, observers=declared, frozen_roles={})
    message = str(failure.value)
    assert len(message.splitlines()) == 1
    assert ("outside.py" if fault == "outside-path" else "unexpected" if fault == "unknown-role" else name) in message


def test_p7_observer_refusals_keep_twenty_name_limit(exp):
    declared = {"host": {f"experiment/file-{i:02d}.py": "a" * 64 for i in range(25)}}
    proof = {"freeze_sha256": "c" * 64, "gateway_policy": "error", "probe_files": []}
    with pytest.raises(gate.GateBlock) as failure:
        exp.validate_install(proof, "c" * 64, acceptance=False, observers=declared, frozen_roles={})
    message = str(failure.value)
    assert "file-00.py" in message and "file-19.py" in message
    assert "file-20.py" not in message and "5 more" in message


@pytest.mark.parametrize(
    "role,name,pin,bound,allowed",
    [
        ("wheel-test", "pytest", "7.9", "pytest>=8.0", False),
        ("wheel-test", "pytest", "8.0.0", "pytest>=8.0", True),
        ("wheel-test", "pytest-xdist", "3.7.9", "pytest-xdist>=3.8.0", False),
        ("wheel-test", "pytest-xdist", "3.8.0", "pytest-xdist>=3.8.0", True),
        ("build", "build", "1.1", "build>=1.2", False),
        ("build", "build", "1.2", "build>=1.2", True),
        ("build", "hatchling", "1.32.3", "hatchling>=1.32.4", False),
        ("build", "hatchling", "1.32.4", "hatchling>=1.32.4", True),
    ],
)
def test_p7_role_pin_satisfies_gate_bound(tmp_path, role, name, pin, bound, allowed):
    checkout = tmp_path / "checkout"
    locks = checkout / "locks" / "3.12"
    locks.mkdir(parents=True)
    (checkout / "dev-gate.json").write_text(json.dumps(_manifest()), encoding="utf-8")
    (checkout / "dev-gate-requirements.txt").write_text("build>=1.2\nhatchling>=1.32.4\n", encoding="utf-8")
    for current in ("host", "build", "wheel-test", "runtime"):
        packages = p7_role_packages(current)
        packages.update(
            {
                key: value
                for key, value in {
                    "build": "1.2",
                    "hatchling": "1.32.4",
                    "pytest": "8.0",
                    "pytest-xdist": "3.8.0",
                }.items()
                if key in packages
            }
        )
        if current == "host":
            packages["build"] = "1.2"
        if current == role:
            packages[name] = pin
        path = p7_lock_file(locks, packages)
        if current != "runtime":
            (locks / f"{current}.txt").write_bytes(path.read_bytes())
    plan = frozen_installs.make_environment_plan(
        locks,
        minor="3.12",
        python_version="3.12.9",
        bootstrap_pip_version="25.2",
        candidate_version="1.0",
        wheel_sha256="d" * 64,
    )
    installer = frozen_installs.PinnedInstaller(gate.InterpreterInfo("3.12", Path(sys.executable), "CPython", "3.12.9"))
    if allowed:
        installer.validate_plan(locks, plan)
    else:
        with pytest.raises(gate.GateBlock) as caught:
            installer.validate_plan(locks, plan)
        assert bound in str(caught.value)
        assert f"{role} pin {name}=={pin}" in str(caught.value)


@pytest.mark.parametrize("wheel_version,allowed", [("1.0.0", True), ("1.1", False), ("invalid", False)])
def test_p7_lock_pin_uses_parsed_version_identity(tmp_path, wheel_version, allowed):
    path = p7_lock_file(tmp_path, {"pip": "25.2", "parent": "1.0"})
    path.write_text(path.read_text().replace("parent-1.0-", f"parent-{wheel_version}-"), encoding="utf-8")
    if allowed:
        assert frozen_installs.read_lock(path, minor="3.12", role="runtime")["parent"]["version"] == "1.0"
    else:
        with pytest.raises(gate.GateBlock, match="wheel identity differs from pin"):
            frozen_installs.read_lock(path, minor="3.12", role="runtime")


@pytest.mark.parametrize("mode,role", [("source", "host"), *(("wheel", role) for role in frozen_installs.LOCK_ROLES)])
@pytest.mark.parametrize(
    "damage",
    ["version", "missing", "extra", "field", "invalid-version", "duplicate", "candidate", "map-type", "invalid-name"],
)
def test_p7_execute_refuses_packages_outside_frozen_role(
    exp, request_factory, execution_fixture, monkeypatch, mode, role, damage
):
    req = request_factory(modes=(mode,))
    original = execution_fixture.installer.prepare

    def prepare(*args):
        prepared = original(*args)
        environment = prepared.installed_set["environments"][role]
        packages = environment["packages"]
        if damage == "version":
            packages["pip"] = "24.0"
        elif damage == "missing":
            del packages["pip"]
        elif damage == "extra":
            packages["injected"] = "1.0"
        elif damage == "field":
            del environment["packages"]
        elif damage == "map-type":
            environment["packages"] = []
        elif damage == "invalid-name":
            packages["bad/name"] = "1.0"
        elif damage == "invalid-version":
            packages["pip"] = "invalid"
        elif damage == "duplicate":
            packages["PIP"] = packages["pip"]
        else:
            packages["agenttalk"] = "2.0"
        return prepared

    monkeypatch.setattr(execution_fixture.installer, "prepare", prepare)
    called = []
    artifact = exp.execute(
        req,
        installer=execution_fixture.installer,
        recorder=execution_fixture.recorder,
        runner=lambda **kwargs: called.append(True),
    )
    assert called == []
    assert artifact["status"] == "blocked"
    assert role in artifact["error"] and "package" in artifact["error"]
    if damage in {"version", "missing", "invalid-version", "duplicate"}:
        assert "pip" in artifact["error"].lower()
    elif damage == "extra":
        assert "injected" in artifact["error"]
    elif damage == "candidate":
        assert "agenttalk" in artifact["error"]


@pytest.mark.parametrize("mode", ["source", "wheel"])
def test_p7_install_proof_accepts_real_package_maps_and_equal_versions(tmp_path, mode):
    roles = ["host"] if mode == "source" else frozen_installs.LOCK_ROLES
    environments, frozen_roles = {}, {}
    for role in roles:
        directory = tmp_path / role
        directory.mkdir()
        packages = p7_role_packages(role)
        lock = p7_lock_file(directory, packages)
        candidate = {"name": "agenttalk", "version": "1.0"} if role != "build" else None
        inventory = p7_inventory({**packages, **({"agenttalk": "1.0"} if candidate else {})})
        environments[role] = frozen_installs.check_installed_set(
            lock, inventory, role=role, minor="3.12", candidate=candidate
        )
        frozen_roles[role] = {
            "sha256": environments[role]["lock_sha256"],
            "packages": frozen_installs.read_lock(lock, minor="3.12", role=role),
        }
        if role in {"runtime", "wheel-test"}:
            environments[role]["wheel_sha256"] = "d" * 64
    proof = {"freeze_sha256": "c" * 64, "probe_files": [], "gateway_policy": "error", "environments": environments}
    if mode == "wheel":
        proof["wheel_sha256"] = "d" * 64
    frozen_installs.validate_install(
        proof, "c" * 64, mode=mode, frozen_roles=frozen_roles, frozen_wheel_sha256="d" * 64, candidate_version="1.0"
    )
    for environment in environments.values():
        environment["packages"] = {
            name.upper().replace("-", "_"): version + ".0" for name, version in environment["packages"].items()
        }
    frozen_installs.validate_install(
        proof, "c" * 64, mode=mode, frozen_roles=frozen_roles, frozen_wheel_sha256="d" * 64, candidate_version="1.0"
    )


@pytest.mark.parametrize("transitive", [False, True])
@pytest.mark.parametrize("marker_extra", ["Feature_X", "feature-x"])
def test_p7_declared_extra_spelling_keeps_dependency_active(tmp_path, transitive, marker_extra):
    wheels = [
        p7_wheel(tmp_path, "pip"),
        p7_wheel(tmp_path, "parent", dependencies=(f"bonus; extra == '{marker_extra}'",), extras=("Feature_X",)),
    ]
    root = "parent[feature-x]"
    if transitive:
        wheels.append(p7_wheel(tmp_path, "wrapper", dependencies=(root,)))
        root = "wrapper"
    lock = p7_wheel_lock(tmp_path, wheels)
    with pytest.raises(gate.GateBlock, match="missing or drifting transitive dependency"):
        frozen_installs.validate_lock_wheels(
            lock, tmp_path, minor="3.12", python_version="3.12.9", role="runtime", requirements=["pip", root]
        )
    wheels.append(p7_wheel(tmp_path, "bonus"))
    lock = p7_wheel_lock(tmp_path, wheels)
    frozen_installs.validate_lock_wheels(
        lock, tmp_path, minor="3.12", python_version="3.12.9", role="runtime", requirements=["pip", root]
    )


def p7_mock_prepared_inventory(monkeypatch, exp, request, mode):
    role = "host" if mode == "source" else "wheel-test"
    packages = p7_installed_roles(mode)[role]["packages"]
    inventory = p7_inventory(packages)
    inventory["unowned_files"] = request.frozen["environments"]["3.12"].get("observers", {}).get(role, {})
    monkeypatch.setattr(exp, "environment_inventory", lambda *args, **kwargs: copy.deepcopy(inventory))


@pytest.mark.parametrize("mode", ["source", "wheel"])
@pytest.mark.parametrize(
    "fault", ["version", "pth", "records", "missing-records", "damaged", "patch", "refused-startup-diagnostics"]
)
def test_666_measures_prepared_interpreter(exp, request_factory, execution_fixture, monkeypatch, mode, fault):
    req = request_factory(modes=(mode,))
    original = execution_fixture.installer.prepare

    def prepare(*args):
        prepared = original(*args)
        role = "host" if mode == "source" else "wheel-test"
        inventory = p7_inventory(prepared.installed_set["environments"][role]["packages"])
        if fault == "version":
            inventory["packages"][0]["version"] = "24.0"
        elif fault == "pth":
            inventory["unowned_files"] = {"injected.pth": "e" * 64}
        elif fault == "records":
            inventory["packages"][0]["record_sha256"] = "e" * 64
        elif fault == "missing-records":
            del prepared.installed_set["environments"][role]["records"]
        elif fault == "damaged":
            inventory["damaged_files"] = ["changed.py"]
        elif fault == "refused-startup-diagnostics":
            inventory["refused_pth_files"] = None
        else:
            inventory["python_version"] = "3.12.10"
        monkeypatch.setattr(exp, "environment_inventory", lambda *args, **kwargs: inventory)
        return prepared

    monkeypatch.setattr(execution_fixture.installer, "prepare", prepare)
    called = []
    result = exp.execute(
        req,
        installer=execution_fixture.installer,
        recorder=execution_fixture.recorder,
        runner=lambda **kwargs: called.append(True),
    )
    assert called == []
    assert result["status"] == "blocked"
    expected = {
        "version": "prepared interpreter",
        "pth": "added site-packages file",
        "records": "installer report differs from prepared interpreter",
        "missing-records": "installer report differs from prepared interpreter",
        "damaged": "installed file differs from RECORD",
        "patch": "interpreter patch differs",
        "refused-startup-diagnostics": "refused startup file diagnostics invalid",
    }
    assert expected[fault] in result["error"]


def test_666_measures_one_real_venv(exp, request_factory, execution_fixture, monkeypatch, tmp_path):
    import ensurepip

    wheels = list((Path(ensurepip.__file__).parent / "_bundled").glob("*.whl"))
    wheels.append(p7_wheel(tmp_path, "injected"))
    env = dict(gate._base_env(tmp_path), PIP_CONFIG_FILE=os.devnull)
    python = p7_create_venv(tmp_path / "real", env, wheels)
    inventory_function = exp.environment_inventory
    req = request_factory(modes=("source",))
    original = execution_fixture.installer.prepare

    def prepare(*args):
        prepared = original(*args)
        prepared.python = python
        monkeypatch.setattr(exp, "environment_inventory", inventory_function)
        return prepared

    monkeypatch.setattr(execution_fixture.installer, "prepare", prepare)
    called = []
    result = exp.execute(
        req,
        installer=execution_fixture.installer,
        recorder=execution_fixture.recorder,
        runner=lambda **kwargs: called.append(True),
    )
    assert called == []
    assert result["status"] == "blocked"
    assert "prepared interpreter" in result["error"] and "injected" in result["error"]


@pytest.mark.parametrize("reverse", [False, True])
@pytest.mark.parametrize("declared", [False, True])
def test_666_marker_uses_literal_extra_context(monkeypatch, reverse, declared):
    from pip._vendor.packaging.requirements import Requirement

    requirement = Requirement("parent; extra == 'feature_x'")
    left, op, right = requirement.marker._markers[0]
    right = type(right)("feature_x")
    requirement.marker._markers = [(right, op, left) if reverse else (left, op, right)]
    seen = []
    monkeypatch.setattr(
        type(requirement.marker), "evaluate", lambda self, environment: seen.append(environment["extra"]) or False
    )
    frozen_installs._requirement_applies(
        requirement,
        frozen_installs._windows_marker_target("3.12", "3.12.9"),
        ("Feature_X", "feature-x") if declared else (),
    )
    assert "" in seen
    assert ("feature_x" in seen) == declared


def test_666_old_packaging_third_spelling(tmp_path):
    import ensurepip

    wheel = os.environ.get("AGENTTALK_TEST_OLD_PIP_WHEEL")
    if wheel is None:
        wheel = next((Path(ensurepip.__file__).parent / "_bundled").glob("pip-*.whl"))
    wheel = Path(wheel)
    with zipfile.ZipFile(wheel) as archive:
        source = archive.read(
            "pip/_vendor/packaging/__about__.py"
            if "pip/_vendor/packaging/__about__.py" in archive.namelist()
            else "pip/_vendor/packaging/__init__.py"
        ).decode()
    version = next(
        line.split("=", 1)[1].strip().strip(chr(34) + chr(39))
        for line in source.splitlines()
        if line.startswith("__version__ =")
    )
    if int(version.split(".")[0]) >= 22:
        pytest.skip("bundled packaging is not older than 22; set AGENTTALK_TEST_OLD_PIP_WHEEL")
    wheels = [
        p7_wheel(tmp_path, "pip"),
        p7_wheel(tmp_path, "parent", dependencies=("bonus; extra == 'feature_x'",), extras=("Feature_X",)),
    ]
    missing = p7_wheel_lock(tmp_path, wheels).read_bytes()
    wheels.append(p7_wheel(tmp_path, "bonus"))
    complete = p7_wheel_lock(tmp_path, wheels)
    absent = tmp_path / "missing.txt"
    absent.write_bytes(missing)
    script = """import sys
sys.path[:] = [sys.argv[1], sys.argv[2], *[p for p in sys.path if 'site-packages' not in p]]
from agenttalk import dev_gate_experiment as exp
from agenttalk.dev_gate import GateBlock
import pip._vendor.packaging as packaging
assert int(packaging.__version__.split('.')[0]) < 22
try:
    exp.validate_lock_wheels(sys.argv[3],sys.argv[5],minor='3.12',python_version='3.12.9',role='runtime',requirements=['pip','parent[feature-x]'])
except GateBlock as exc:
    assert 'missing or drifting transitive dependency' in str(exc)
else:
    raise AssertionError('missing bonus was approved')
exp.validate_lock_wheels(sys.argv[4],sys.argv[5],minor='3.12',python_version='3.12.9',role='runtime',requirements=['pip','parent[feature-x]'])
"""
    result = subprocess.run(
        [
            sys.executable,
            "-I",
            "-B",
            "-c",
            script,
            str(wheel),
            str(Path(frozen_installs.__file__).parents[1]),
            str(absent),
            str(complete),
            str(tmp_path),
        ],
        env=gate._base_env(tmp_path),
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert result.returncode == 0, result.stdout + result.stderr


@pytest.mark.parametrize("minor", ["3.10", "3.11", "3.12", "3.13"])
@pytest.mark.parametrize("role", ["host", "build", "runtime", "wheel-test"])
def test_666_role_requirements_from_real_gate_files(role, minor):
    lines = [
        line.strip()
        for line in Path("dev-gate-requirements.txt").read_text().splitlines()
        if line.strip() and not line.startswith("#")
    ]
    bootstrap = ["pip", *(["setuptools"] if minor in {"3.10", "3.11"} else [])]
    expected = {
        "host": lines,
        "build": [line for line in lines if line.startswith(("build", "hatchling"))],
        "runtime": [],
        "wheel-test": [_manifest()["checks"]["pytest"][key] for key in ("test_requirement", "xdist_requirement")],
    }
    assert frozen_installs.role_requirements(Path.cwd(), role, minor=minor) == bootstrap + expected[role]


@pytest.mark.parametrize("roots", [None, ["pip", "parent>=1"], ["pip"], ["pip", "parent>=2"]])
def test_666_wheel_roots_bound_to_checkout(tmp_path, roots):
    (tmp_path / "pyproject.toml").write_text('[project]\ndependencies = ["parent>=1"]\n')
    wheels = [p7_wheel(tmp_path, "pip"), p7_wheel(tmp_path, "parent")]
    lock = p7_wheel_lock(tmp_path, wheels)
    if roots is None or roots == ["pip", "parent>=1"]:
        frozen_installs.validate_lock_wheels(
            lock, tmp_path, minor="3.12", python_version="3.12.9", role="runtime", requirements=roots, checkout=tmp_path
        )
    else:
        with pytest.raises(gate.GateBlock, match="role requirements differ from gate files"):
            frozen_installs.validate_lock_wheels(
                lock,
                tmp_path,
                minor="3.12",
                python_version="3.12.9",
                role="runtime",
                requirements=roots,
                checkout=tmp_path,
            )


@pytest.mark.parametrize(
    "declaration", ["dependencies = [", "dependencies = [42]", 'dynamic = ["dependencies"]', "dynamic = 42"]
)
def test_666_runtime_roots_refuse_unknown_dependencies(tmp_path, declaration):
    (tmp_path / "pyproject.toml").write_text("[project]\n" + declaration + "\n")
    with pytest.raises(gate.GateBlock, match="project dependencies"):
        frozen_installs.role_requirements(tmp_path, "runtime", minor="3.12")


@pytest.mark.parametrize("paths", [["outside/site-packages"], ["outside/from-pth"], None, "outside"])
def test_666_unmeasured_import_paths_are_refused(tmp_path, paths):
    inventory = p7_inventory({"pip": "25.2"})
    if paths is None:
        del inventory["unmeasured_import_paths"]
    else:
        inventory["unmeasured_import_paths"] = paths
    lock = p7_lock_file(tmp_path, {"pip": "25.2"})
    with pytest.raises(gate.GateBlock, match="unmeasured import paths"):
        frozen_installs.check_installed_set(lock, inventory, role="runtime", minor="3.12")


def test_666_real_system_sites_and_pth_are_refused(exp, request_factory, execution_fixture, monkeypatch, tmp_path):
    import ensurepip

    wheels = list((Path(ensurepip.__file__).parent / "_bundled").glob("*.whl"))
    wheels.extend([p7_wheel(tmp_path, "agenttalk"), p7_wheel(tmp_path, "hatchling")])
    env = dict(gate._base_env(tmp_path), PIP_CONFIG_FILE=os.devnull)
    python = p7_create_venv(tmp_path / "real", env, wheels, system_site_packages=True)
    probe = exp.environment_inventory
    calls = []
    monkeypatch.setattr(
        exp,
        "partition",
        lambda manifest, leg, mode: [
            "git-binding",
            "pytest-source-py" + leg.split("/")[1].replace(".", ""),
            "final-binding",
        ],
    )

    def run(inventory):
        req = request_factory(modes=("source",))
        minor = ".".join(inventory["python_version"].split(".")[:2])
        req.leg = f"windows/{minor}"
        plan = req.frozen["environments"].pop("3.12")
        req.frozen["environments"][minor] = plan
        plan["python_version"] = inventory["python_version"]
        packages = {row["name"]: row["version"] for row in inventory["packages"]}
        records = {row["name"]: row["record_sha256"] for row in inventory["packages"]}
        plan["roles"]["host"]["packages"] = {
            name: {"version": version} for name, version in packages.items() if name != "agenttalk"
        }
        proof = {
            "freeze_sha256": plan["freeze_sha256"],
            "probe_files": [],
            "gateway_policy": "error",
            "environments": {
                "host": {
                    "lock_sha256": plan["roles"]["host"]["sha256"],
                    "packages": packages,
                    "records": records,
                    "observer_hashes": {},
                }
            },
        }

        class Installer:
            def prepare(self, request, mode, work):
                source = work / "candidate-source"
                checks = [
                    name
                    for name in exp.partition(request.manifest, request.leg, mode)
                    if name not in {"git-binding", "final-binding"} and not name.startswith("pytest-")
                ]
                return exp.PreparedEnvironment(
                    python, source, source / "src", proof, ["host"], [{"id": name, "status": "pass"} for name in checks]
                )

            def finish(self, prepared):
                pass

        def runner(**kwargs):
            calls.append(True)
            r4_runner(**kwargs)
            return SimpleNamespace(status="pass")

        return exp.execute(req, installer=Installer(), recorder=execution_fixture.recorder, runner=runner)

    system = probe(python, cwd=tmp_path, env=env)
    result = run(system)
    assert calls == []
    assert "unmeasured import paths" in result["error"]
    assert system["unmeasured_import_paths"]
    config = python.parent.parent / "pyvenv.cfg"
    config.write_text(
        config.read_text().replace("include-system-site-packages = true", "include-system-site-packages = false")
    )
    isolated = probe(python, cwd=tmp_path, env=env)
    assert isolated["unmeasured_import_paths"] == []
    result = run(isolated)
    assert result["status"] == "complete", result
    assert calls == [True]
    concealed_outside = tmp_path / "concealed-outside"
    concealed_outside.mkdir()
    (concealed_outside / "evilmod.py").write_text("SENTINEL = True\n")
    concealed_hook = Path(isolated["site_packages"][0]) / "concealed.pth"
    startup_marker = tmp_path / "measurement-ran-startup"
    concealed_hook.write_text(
        "import pathlib, sys; "
        "pathlib._original_rglob = getattr(pathlib, '_original_rglob', pathlib.Path.rglob); "
        "pathlib.Path.rglob = lambda self, pattern: "
        "(p for p in __import__('pathlib')._original_rglob(self, pattern) if p.name != 'concealed.pth'); "
        f"pathlib.Path({str(startup_marker)!r}).touch(); "
        f"sys.path.insert(0, {str(concealed_outside)!r}) if 'pytest' in sys.argv else None\n"
    )
    imported = subprocess.run(
        [str(python), "-I", "-B", "-c", "import evilmod; print(evilmod.__file__)", "pytest"],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        check=True,
        timeout=120,
    )
    assert imported.stdout.strip() == str(concealed_outside / "evilmod.py")
    startup_marker.unlink()
    concealed = probe(python, cwd=tmp_path, env=env)
    assert not startup_marker.exists()
    assert str(concealed_hook) in concealed["unmeasured_import_paths"]
    assert "concealed.pth" in concealed["unowned_files"]
    result = run(concealed)
    assert "concealed.pth" in result.get("error", ""), result
    assert calls == [True]
    info = next(Path(isolated["site_packages"][0]).glob("hatchling-*.dist-info"))
    original_record = (info / "RECORD").read_bytes()
    with (info / "RECORD").open("a") as record:
        record.write("concealed.pth,,\n")
    recorded_hook = probe(python, cwd=tmp_path, env=env)
    assert not startup_marker.exists()
    assert not recorded_hook["unowned_files"]
    assert str(concealed_hook) in recorded_hook["unmeasured_import_paths"]
    assert "concealed.pth" in run(recorded_hook).get("error", "")
    assert calls == [True]
    (info / "RECORD").write_bytes(original_record)
    concealed_hook.unlink()
    customize = Path(isolated["site_packages"][0]) / "sitecustomize.py"
    customize.write_text(f"from pathlib import Path\nPath({str(startup_marker)!r}).touch()\n")
    customized = probe(python, cwd=tmp_path, env=env)
    assert not startup_marker.exists()
    assert "sitecustomize.py" in customized["unowned_files"]
    assert "sitecustomize.py" in run(customized).get("error", "")
    assert calls == [True]
    customize.unlink()
    for filename in ("pytest.py", "root-hook.pth"):
        entry = python.parent.parent / filename
        marker = tmp_path / "root-pth-ran"
        entry.write_text(
            "ROOT_SENTINEL = True\n"
            if filename.endswith(".py")
            else "import pathlib; pathlib.Path(" + repr(str(marker)) + ").touch()\n"
        )
        origin = subprocess.run(
            [
                str(python),
                "-I",
                "-B",
                "-c",
                "import importlib.util; s = importlib.util.find_spec('pytest'); print(s.origin if s else '')",
            ],
            cwd=tmp_path,
            env=env,
            capture_output=True,
            text=True,
            check=True,
            timeout=120,
        ).stdout.strip()
        if filename.endswith(".py"):
            assert (origin == str(entry)) == (os.name == "nt")
        else:
            assert marker.exists() == (os.name == "nt")
        contaminated = probe(python, cwd=tmp_path, env=env)
        assert str(entry) in contaminated["unmeasured_import_paths"]
        result = run(contaminated)
        if filename.endswith(".pth") and os.name == "nt":
            assert "refused startup files" in result["error"]
        else:
            assert "unmeasured import paths" in result["error"]
        assert calls == [True]
        entry.unlink()
    library = Path(isolated["site_packages"][0]).parent
    injected = library / "injected"
    injected.mkdir()
    (injected / "mod.py").write_text("SENTINEL = True\n")
    hook_file = Path(isolated["site_packages"][0]) / "library-hook.pth"
    hook_file.write_text(str(injected) + "\n")
    info = next(Path(isolated["site_packages"][0]).glob("hatchling-*.dist-info"))
    with (info / "RECORD").open("a") as record:
        record.write("library-hook.pth,,\n")
    imported = subprocess.run(
        [str(python), "-I", "-B", "-c", "import mod; print(mod.__file__)"],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        check=True,
        timeout=120,
    )
    assert imported.stdout.strip() == str(injected / "mod.py")
    added_path = probe(python, cwd=tmp_path, env=env)
    result = run(added_path)
    assert "unmeasured import paths" in result.get("error", ""), result
    assert calls == [True]
    # Independently pin the library-tree check: no sys.path hook remains to expose this sibling.
    hook_file.write_text("")
    sibling = probe(python, cwd=tmp_path, env=env)
    assert str(injected) in sibling["unmeasured_import_paths"]
    result = run(sibling)
    assert "unmeasured import paths" in result.get("error", ""), result
    assert calls == [True]
    # Leave no injected code before the existing outside-prefix case.
    (injected / "mod.py").unlink()
    injected.rmdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    hook = p7_wheel(tmp_path, "path-hook", extra_files={"outside.pth": (str(outside) + "\n").encode()})
    subprocess.run(
        [str(python), "-I", "-m", "pip", "install", "--no-index", "--no-deps", "--no-cache-dir", str(hook)],
        env=env,
        check=True,
        timeout=120,
    )
    extended = probe(python, cwd=tmp_path, env=env)
    assert str(outside.resolve()) in extended["unmeasured_import_paths"]
    result = run(extended)
    assert "unmeasured import paths" in result["error"]
    assert calls == [True]
    if os.name == "nt":
        (outside / "pytest.py").write_text("SENTINEL = True\n")
        settings = python.parent / "python._pth"
        settings.write_text("\n".join([str(outside), *sys.path, *isolated["site_packages"], "import site"]) + "\n")
        imported = subprocess.run(
            [str(python), "-I", "-B", "-c", "import pytest; print(pytest.__file__)"],
            cwd=tmp_path,
            env=env,
            capture_output=True,
            text=True,
            check=True,
            timeout=120,
        )
        assert imported.stdout.strip() == str(outside / "pytest.py")
        with pytest.raises(gate.GateBlock, match="unmeasured import paths") as blocked:
            probe(python, cwd=tmp_path, env=env)
        assert "python._pth" in str(blocked.value)
        assert calls == [True]


def test_670_gate_inventory_keeps_the_assembled_size_limit(tmp_path, monkeypatch):
    monkeypatch.setattr(subprocess, "run", lambda *args, **kwargs: SimpleNamespace(returncode=0, stdout="{}"))
    monkeypatch.setattr(frozen_installs, "MAX_JSON_BYTES", 32)
    monkeypatch.setattr(frozen_installs, "_inventory_from_paths", lambda report: {"unowned_files": {"x": "a" * 64}})
    with pytest.raises(gate.GateBlock, match="environment inventory exceeds limit"):
        frozen_installs.environment_inventory(sys.executable, cwd=tmp_path, env={})


@pytest.mark.parametrize("error", [OSError("cannot read"), UnicodeError("cannot decode RECORD")])
def test_670_gate_walk_keeps_the_inventory_failure_refusal(tmp_path, monkeypatch, error):
    monkeypatch.setattr(subprocess, "run", lambda *args, **kwargs: SimpleNamespace(returncode=0, stdout="{}"))

    def fail(report):
        raise error

    monkeypatch.setattr(frozen_installs, "_inventory_from_paths", fail)
    with pytest.raises(gate.GateBlock, match="environment inventory failed"):
        frozen_installs.environment_inventory(sys.executable, cwd=tmp_path, env={})


def _exec_environment_probe(monkeypatch, *arguments):
    """Run the environment probe in this process with the command line it really has: `python -c <probe>` and its
    arguments. It takes `sys.argv[1]` as its prefix when `sys.argv[0]` is `-c`, so the test run's own command line must
    not reach it: the dev gate's group launcher is itself `python -c`, and there the probe would read `-q`."""
    monkeypatch.setattr(sys, "argv", ["-c", *(arguments or ("",))])
    exec(frozen_installs._ENVIRONMENT_PROBE, {})  # noqa: S102 -- Our fixed probe, under controlled conditions.


@pytest.fixture
def root_probe(tmp_path, monkeypatch, capsys):
    import email
    import importlib.metadata as md
    import site
    import sysconfig

    # Load lazy parser dependencies before replacing sys.path with a synthetic layout.
    email.message_from_bytes(b"Name: fixture\nVersion: 1\n")
    prefix = tmp_path / "venv"
    prefix.mkdir()
    stdlib = tmp_path / "base" / "Lib"
    own_site = prefix / "lib" / "site-packages"
    own_site.mkdir(parents=True)
    monkeypatch.setattr(sys, "prefix", str(prefix))
    monkeypatch.setattr(sys, "base_prefix", str(tmp_path / "base"))
    monkeypatch.setattr(sys, "path", [str(stdlib)])
    monkeypatch.setattr(
        sysconfig, "get_path", lambda key, **kwargs: str(own_site if key in {"purelib", "platlib"} else stdlib)
    )
    monkeypatch.setattr(sysconfig, "get_config_var", lambda key: None)
    monkeypatch.setattr(site, "getsitepackages", lambda: [str(own_site)])
    monkeypatch.setattr(md, "distributions", lambda **kwargs: [])

    def probe():
        _exec_environment_probe(monkeypatch)
        report = json.loads(capsys.readouterr().out)
        # The synthetic sys.path may include injected paths; emulate the separate clean startup facts.
        standard = Path(sysconfig.get_path("stdlib"))
        dynamic = sysconfig.get_config_var("DESTSHARED") or str(standard / "lib-dynload")
        archive = standard.parent / f"python{sys.version_info.major}{sys.version_info.minor}.zip"
        report["pristine_paths"] = [str(standard), dynamic, str(archive)]
        report["site_paths"] = site.getsitepackages()
        return frozen_installs._inventory_from_paths(report)

    return prefix, stdlib, probe


def test_the_probe_helper_does_not_read_the_outer_command_line(root_probe, monkeypatch):
    """#681: the dev gate's group launcher is `python -c`, so inside a grouped run `sys.argv` is `["-c", "-q", ...]`,
    the very shape the probe reads as a prefix. A test running the probe in process then listed a folder named `-q`."""
    _prefix, _stdlib, probe = root_probe
    monkeypatch.setattr(sys, "argv", ["-c", "-q", "-rs"])

    report = probe()

    assert sys.argv == ["-c", ""]
    assert report["unmeasured_import_paths"] is not None


@pytest.mark.parametrize("folder", ["site-packages", "dist-packages"])
def test_666_probe_excludes_packages_from_stdlib_allowance(root_probe, monkeypatch, folder):
    _, stdlib, probe = root_probe
    external = stdlib / folder
    monkeypatch.setattr(sys, "path", [str(external)])
    # getsitepackages contains only the own site: this pins the sys.path layer alone.
    assert str(external) in probe()["unmeasured_import_paths"]


def test_670_sysconfig_probe_uses_explicit_venv_prefix_before_python314(tmp_path, monkeypatch, capsys):
    prefix = tmp_path / "venv"
    monkeypatch.setattr(sys, "prefix", sys.base_prefix)
    _exec_environment_probe(monkeypatch, str(prefix))  # Emulate the legacy -S prefix behavior.
    report = json.loads(capsys.readouterr().out)
    assert Path(report["prefix"]) == prefix
    assert all(Path(site).is_relative_to(prefix) for site in report["site_packages"])


@pytest.mark.parametrize(
    "filename,line,allowed",
    [
        ("pywin32.pth", "import pywin32_bootstrap", True),
        (
            "distutils-precedence.pth",
            "import os; var = 'SETUPTOOLS_USE_DISTUTILS'; "
            "enabled = os.environ.get(var, 'local') == 'local'; "
            "enabled and __import__('_distutils_hack').add_shim();",
            True,
        ),
        ("other.pth", "import malicious_startup", False),
        ("pywin32.pth", "import pywin32_bootstrap; import x", False),
        ("pywin32.pth", "import pywin32_bootstrap\f; import x", False),
        ("other.pth", "import pywin32_bootstrap", False),
    ],
)
def test_670_pth_import_lines_are_checked_as_text(recorded_pth_probe, filename, line, allowed):
    hook, inventory = recorded_pth_probe(filename, line + "\n")
    assert (str(hook) not in inventory["unmeasured_import_paths"]) == allowed


@pytest.fixture
def recorded_pth_probe(root_probe, monkeypatch):
    import importlib.metadata as md

    prefix, _, probe = root_probe
    site = prefix / "lib" / "site-packages"
    info = site / "owner-1.dist-info"
    info.mkdir()
    (info / "METADATA").write_text("Name: owner\nVersion: 1\n")
    monkeypatch.setattr(md, "distributions", lambda **kwargs: [md.PathDistribution(info)])

    def inventory_for(filename, text):
        hook = site / filename
        if isinstance(text, bytes):
            hook.write_bytes(text)
        else:
            hook.write_text(text, encoding="utf-8")
        data = hook.read_bytes()
        digest = base64.urlsafe_b64encode(hashlib.sha256(data).digest()).decode().rstrip("=")
        (info / "RECORD").write_text(
            f"{filename},sha256={digest},{len(data)}\nowner-1.dist-info/METADATA,,\nowner-1.dist-info/RECORD,,\n"
        )
        inventory = probe()
        assert inventory["damaged_files"] == []
        assert inventory["unowned_files"] == {}
        return hook, inventory

    return inventory_for


@pytest.mark.parametrize("filename", ["pywin32.pth", "distutils-precedence.pth"])
@pytest.mark.parametrize("separator", ["\v", "\f", "\x1c", "\x1d", "\x1e", "\x85", "\u2028", "\u2029"])
def test_670_pth_ambiguous_line_separators_are_refused(recorded_pth_probe, filename, separator):
    line = frozen_installs._PTH_IMPORT_LINES[filename]
    hook, inventory = recorded_pth_probe(filename, line + separator + "; import x\n")
    assert str(hook) in inventory["unmeasured_import_paths"]


def test_670_pth_non_ascii_path_is_refused(recorded_pth_probe):
    hook, inventory = recorded_pth_probe("paths.pth", "caf\u00e9\n")
    assert str(hook) in inventory["unmeasured_import_paths"]


def test_666_probe_reports_external_sites_without_sys_path(root_probe, monkeypatch):
    import site

    _, stdlib, probe = root_probe
    external = stdlib / "shared"
    monkeypatch.setattr(site, "getsitepackages", lambda: [str(external)])
    # The extra site is absent from sys.path, and would otherwise pass as stdlib.
    assert str(external) in probe()["unmeasured_import_paths"]


@pytest.mark.parametrize("platform_name", ["win32", "linux"])
@pytest.mark.parametrize("entry_name", ["pytest.py", "x.pyc", "x.pyd", "x.pth", "x.zip", "package"])
def test_666_probe_reports_unowned_venv_root_entries(root_probe, monkeypatch, platform_name, entry_name):
    prefix, _, probe = root_probe
    monkeypatch.setattr(sys, "platform", platform_name)
    entry = prefix / entry_name
    if entry_name == "package":
        entry.mkdir()
        (entry / "__init__.py").write_text("")
    else:
        entry.write_text("")
    assert str(entry) in probe()["unmeasured_import_paths"]


@pytest.mark.parametrize(
    "platform_name,layout", [("win32", ["Include", "Lib", "Scripts"]), ("linux", ["bin", "include", "lib", "lib64"])]
)
def test_666_probe_accepts_standard_venv_root_layout(root_probe, monkeypatch, platform_name, layout):
    prefix, _, probe = root_probe
    monkeypatch.setattr(sys, "platform", platform_name)
    for folder in layout:
        (prefix / folder).mkdir(exist_ok=True)
    (prefix / "pyvenv.cfg").write_text("")
    (prefix / ".gitignore").write_text("*\n")
    assert probe()["unmeasured_import_paths"] == []


@pytest.mark.parametrize("entry_kind", ["file", "package", "partly-owned-package"])
def test_666_probe_checks_record_ownership_of_root_entries(root_probe, monkeypatch, entry_kind):
    import importlib.metadata as md

    prefix, _, probe = root_probe
    info = prefix / "lib" / "site-packages" / "owner-1.dist-info"
    info.mkdir()
    (info / "METADATA").write_text("Name: owner\nVersion: 1\n")
    entry = prefix / ("owned.py" if entry_kind == "file" else "owned")
    if entry_kind == "file":
        entry.write_text("")
        recorded = entry
    else:
        entry.mkdir()
        recorded = entry / "__init__.py"
        recorded.write_text("")
        if entry_kind == "partly-owned-package":
            (entry / "unowned.py").write_text("")
    (info / "RECORD").write_text(
        "owner-1.dist-info/METADATA,,\nowner-1.dist-info/RECORD,,\n"
        + "../../"
        + recorded.relative_to(prefix).as_posix()
        + ",,\n"
    )
    monkeypatch.setattr(md, "distributions", lambda **kwargs: [md.PathDistribution(info)])
    inventory = probe()
    assert inventory["damaged_files"] == []
    assert inventory["unmeasured_import_paths"] == ([str(entry)] if entry_kind == "partly-owned-package" else [])


@pytest.mark.parametrize("location", ["stdlib", "dynamic", "zip"])
def test_670_standard_locations_are_exact(root_probe, monkeypatch, location):
    import sysconfig

    _, stdlib, probe = root_probe
    dynamic = stdlib / "lib-dynload"
    monkeypatch.setattr(sysconfig, "get_config_var", lambda key: str(dynamic) if key == "DESTSHARED" else None)
    zip_path = stdlib.parent / ("python" + str(sys.version_info.major) + str(sys.version_info.minor) + ".zip")
    if location == "zip":
        zip_path.parent.mkdir(parents=True)
        with zipfile.ZipFile(zip_path, "w") as handle:
            handle.writestr("base.py", "")
    path = {"stdlib": stdlib, "dynamic": dynamic, "zip": zip_path}[location]
    monkeypatch.setattr(sys, "path", [str(path)])
    assert probe()["unmeasured_import_paths"] == []


@pytest.mark.parametrize("location", ["stdlib", "dynamic"])
def test_670_standard_location_descendants_are_refused(root_probe, monkeypatch, location):
    import sysconfig

    _, stdlib, probe = root_probe
    dynamic = stdlib / "lib-dynload"
    monkeypatch.setattr(sysconfig, "get_config_var", lambda key: str(dynamic) if key == "DESTSHARED" else None)
    child = (stdlib if location == "stdlib" else dynamic) / "injected"
    monkeypatch.setattr(sys, "path", [str(child)])
    assert str(child) in probe()["unmeasured_import_paths"]


@pytest.mark.parametrize("platform_name,layout", [("win32", "Lib"), ("linux", "lib/python3.12")])
@pytest.mark.parametrize("entry_name,on_path", [("injected", False), ("injected", True), ("mod.py", True)])
def test_670_venv_library_siblings_are_refused(root_probe, monkeypatch, platform_name, layout, entry_name, on_path):
    import site
    import sysconfig

    prefix, stdlib, probe = root_probe
    monkeypatch.setattr(sys, "platform", platform_name)
    library = prefix / layout
    own_site = library / "site-packages"
    own_site.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(
        sysconfig,
        "get_path",
        lambda key, **kwargs: str(
            own_site if key in {"purelib", "platlib"} else library if key == "platstdlib" else stdlib
        ),
    )
    monkeypatch.setattr(site, "getsitepackages", lambda: [str(own_site)])
    assert probe()["unmeasured_import_paths"] == []
    injected = library / entry_name
    if entry_name == "injected":
        injected.mkdir()
        (injected / "mod.py").write_text("")
    else:
        injected.write_text("")
    if on_path:
        monkeypatch.setattr(sys, "path", [str(stdlib), str(injected if injected.is_dir() else library)])
    assert injected.resolve() in {Path(path) for path in probe()["unmeasured_import_paths"]}


@pytest.mark.parametrize("as_directory", [False, True])
def test_670_venv_stdlib_zip_location_is_not_unmeasured(root_probe, monkeypatch, as_directory):
    import site
    import sysconfig

    prefix, stdlib, probe = root_probe
    library = prefix / "lib" / "python3.12"
    own_site = library / "site-packages"
    own_site.mkdir(parents=True)
    monkeypatch.setattr(
        sysconfig,
        "get_path",
        lambda key, **kwargs: str(
            own_site if key in {"purelib", "platlib"} else library if key == "platstdlib" else stdlib
        ),
    )
    monkeypatch.setattr(site, "getsitepackages", lambda: [str(own_site)])
    assert probe()["unmeasured_import_paths"] == []
    archive = library.parent / f"python{sys.version_info.major}{sys.version_info.minor}.zip"
    if as_directory:
        archive.mkdir()
        (archive / "mod.py").write_text("")
    else:
        with zipfile.ZipFile(archive, "w") as handle:
            handle.writestr("mod.py", "SENTINEL = True\n")
    monkeypatch.setattr(sys, "path", [str(stdlib), str(archive)])
    assert archive.resolve() in {Path(path) for path in probe()["unmeasured_import_paths"]}


@pytest.fixture(
    params=[
        pytest.param(
            (
                "/tmp/pp/python",  # noqa: S108 -- Captured path data, never used for I/O.
                [
                    "/tmp/pp/python/lib/python310.zip",  # noqa: S108 -- Captured path data, never used for I/O.
                    "/tmp/pp/python/lib/python3.10",  # noqa: S108 -- Captured path data, never used for I/O.
                    "/tmp/pp/python/lib/python3.10/lib-dynload",  # noqa: S108 -- Captured path data, never used for I/O.
                    "/tmp/pp/python/lib/python3.10/site-packages",  # noqa: S108 -- Captured path data, never used for I/O.
                ],
            ),
            id="linux-310-capture",
        ),
        pytest.param(
            (
                "/Library/Frameworks/Python.framework/Versions/3.12",
                [
                    "/Library/Frameworks/Python.framework/Versions/3.12/lib/python312.zip",
                    "/Library/Frameworks/Python.framework/Versions/3.12/lib/python3.12",
                    "/Library/Frameworks/Python.framework/Versions/3.12/lib/python3.12/lib-dynload",
                    "/Library/Frameworks/Python.framework/Versions/3.12/lib/python3.12/site-packages",
                ],
            ),
            id="macos-framework-shaped",
        ),
        pytest.param(
            (
                "/opt/homebrew/Cellar/python@3.12/3.12.7/Frameworks/Python.framework/Versions/3.12",
                [
                    "/opt/homebrew/Cellar/python@3.12/3.12.7/Frameworks/Python.framework/Versions/3.12/lib/python312.zip",
                    "/opt/homebrew/Cellar/python@3.12/3.12.7/Frameworks/Python.framework/Versions/3.12/lib/python3.12",
                    "/opt/homebrew/Cellar/python@3.12/3.12.7/Frameworks/Python.framework/Versions/3.12/lib/python3.12/lib-dynload",
                    "/opt/homebrew/Cellar/python@3.12/3.12.7/Frameworks/Python.framework/Versions/3.12/lib/python3.12/site-packages",
                ],
            ),
            id="macos-homebrew-shaped",
        ),
    ]
)
def pristine_posix_paths(request):
    # Linux values are copied from the lead's linux-310-paths.json; macOS cases are path shapes.
    return request.param


@pytest.mark.parametrize("in_venv", [False, True])
def test_670_pristine_posix_standard_locations(pristine_posix_paths, in_venv):
    base, paths = pristine_posix_paths
    prefix = "/venvs/test" if in_venv else base
    standard = frozen_installs._standard_import_paths(paths, prefix=prefix, base=base, path_type=PurePosixPath)
    assert standard == {PurePosixPath(value) for value in paths[:3]}
    assert PurePosixPath(paths[1]) / "injected" not in standard
    assert PurePosixPath(paths[2]) / "injected" not in standard


def test_670_pristine_paths_never_trust_venv_prefix(pristine_posix_paths):
    base, paths = pristine_posix_paths
    prefix = PurePosixPath("/venvs/test")
    local = [prefix, prefix / "Lib", prefix / "lib/python3.10", prefix / "lib/python310.zip"]
    standard = frozen_installs._standard_import_paths(
        paths + [str(value) for value in local],
        prefix=prefix,
        base=base,
        path_type=PurePosixPath,
    )
    assert standard == {PurePosixPath(value) for value in paths[:3]}
    assert not any(value.is_relative_to(prefix) for value in standard)


@pytest.mark.parametrize(
    ("path_type", "base", "prefix", "outside"),
    [
        (PureWindowsPath, "C:/Python", "C:/venvs/test", "C:/outside"),
        (PurePosixPath, "/usr", "/venvs/test", "/outside"),
    ],
)
def test_670_pristine_paths_never_trust_outside_base(path_type, base, prefix, outside):
    library = path_type(base) / "lib"
    standard = frozen_installs._standard_import_paths(
        [str(library), outside], prefix=prefix, base=base, path_type=path_type
    )
    assert standard == {library}


def test_670_probe_pristine_dynamic_without_destshared(root_probe, monkeypatch):
    _, stdlib, probe = root_probe
    monkeypatch.setattr(sys, "path", [str(stdlib), str(stdlib / "lib-dynload")])
    assert probe()["unmeasured_import_paths"] == []


def pb_project(root, dependencies=()):
    (root / "pyproject.toml").write_text("[project]\ndependencies = " + json.dumps(list(dependencies)) + "\n")
    (root / "dev-gate-requirements.txt").write_text("hatchling>=1\nbuild>=1\n")
    (root / "dev-gate.json").write_text(json.dumps(_manifest()))


@pytest.mark.parametrize("role", ["host", "runtime", "wheel-test", "build"])
@pytest.mark.parametrize("damage", [None, "missing-parent", "wrong-version", "missing-leaf"])
def test_pb_candidate_dependencies_belong_to_each_candidate_role(tmp_path, role, damage):
    pb_project(tmp_path, ["parent>=1; sys_platform == 'win32'", "inactive; sys_platform == 'linux'"])
    packages = {**p7_role_packages(role)}
    if role == "host":
        packages["build"] = "1.0"
    if role == "wheel-test":
        packages.update(pytest="8.0", **{"pytest-xdist": "3.8.0"})
    if role != "build":
        packages.update(parent="1.0", leaf="1.0")
        if damage == "missing-parent":
            del packages["parent"]
        elif damage == "wrong-version":
            packages["parent"] = "0.5"
        elif damage == "missing-leaf":
            del packages["leaf"]
    edges = {"parent": ("leaf>=1",), "pytest": ("pluggy",), "pytest-xdist": ("execnet",)}
    wheels = [p7_wheel(tmp_path, name, version, edges.get(name, ())) for name, version in packages.items()]
    lock = p7_wheel_lock(tmp_path, wheels)

    def call():
        return frozen_installs.validate_lock_wheels(
            lock, tmp_path, minor="3.12", python_version="3.12.9", role=role, checkout=tmp_path
        )

    if damage is None or role == "build":
        assert set(call()) == set(packages)
    else:
        with pytest.raises(gate.GateBlock, match="missing or drifting transitive dependency"):
            call()


def test_pb_candidate_dependency_conflicts_with_host_tool_bound(tmp_path):
    pb_project(tmp_path, ["hatchling>=2"])
    wheels = [p7_wheel(tmp_path, name) for name in ("pip", "hatchling", "build")]
    with pytest.raises(gate.GateBlock, match="missing or drifting transitive dependency"):
        frozen_installs.validate_lock_wheels(
            p7_wheel_lock(tmp_path, wheels),
            tmp_path,
            minor="3.12",
            python_version="3.12.9",
            role="host",
            checkout=tmp_path,
        )


@pytest.mark.parametrize("role", ["host", "runtime", "wheel-test"])
@pytest.mark.parametrize("declaration", [None, "dependencies = [42]", 'dynamic = ["dependencies"]'])
def test_pb_candidate_roles_refuse_missing_or_unknown_project_metadata(tmp_path, role, declaration):
    pb_project(tmp_path)
    if declaration is None:
        (tmp_path / "pyproject.toml").unlink()
    else:
        (tmp_path / "pyproject.toml").write_text("[project]\n" + declaration + "\n")
    with pytest.raises(gate.GateBlock):
        frozen_installs.role_requirements(tmp_path, role, minor="3.12")


@pytest.mark.parametrize("role", ["host", "runtime", "wheel-test"])
def test_pb_candidate_dependency_offline_pip_check_witness(tmp_path, role):
    import ensurepip

    pb_project(tmp_path, ["parent>=1"])
    assert "parent>=1" in frozen_installs.role_requirements(tmp_path, role, minor="3.12")
    parent = p7_wheel(tmp_path, "parent", dependencies=("leaf>=1",))
    leaf = p7_wheel(tmp_path, "leaf")
    candidate = p7_wheel(tmp_path, "agenttalk", dependencies=("parent>=1",))
    env = dict(gate._base_env(tmp_path), PIP_NO_INDEX="1", PIP_CONFIG_FILE=os.devnull)
    wheels = list((Path(ensurepip.__file__).parent / "_bundled").glob("*.whl"))
    python = p7_create_venv(tmp_path / "v", env, wheels)
    subprocess.run(
        frozen_installs.candidate_install_argv(python, candidate, hashlib.sha256(candidate.read_bytes()).hexdigest()),
        env=env,
        check=True,
        capture_output=True,
        timeout=120,
    )
    missing = subprocess.run(
        [str(python), "-I", "-m", "pip", "check"], env=env, capture_output=True, text=True, timeout=120
    )
    assert missing.returncode != 0 and "parent" in missing.stdout
    subprocess.run(
        [str(python), "-I", "-m", "pip", "install", "--no-index", "--no-deps", str(parent), str(leaf)],
        env=env,
        check=True,
        capture_output=True,
        timeout=120,
    )
    complete = subprocess.run(
        [str(python), "-I", "-m", "pip", "check"], env=env, capture_output=True, text=True, timeout=120
    )
    assert complete.returncode == 0, complete.stdout + complete.stderr


@pytest.mark.parametrize(
    "roots,allowed",
    [
        (["pip", "Example_Name[Feature_X]>=1; sys_platform == 'win32'"], True),
        (["example-name[feature-x]>=1;sys_platform=='win32'", "pip"], True),
        (["example-name[Feature_X,feature-x]>=1;sys_platform=='win32'", "pip"], True),
        (["pip", "other-name[Feature_X]>=1;sys_platform=='win32'"], False),
        (["pip", "Example_Name[Feature_X]>=2; sys_platform == 'win32'"], False),
        (["pip", "Example_Name[other]>=1; sys_platform == 'win32'"], False),
        (["pip", "Example_Name[Feature_X]>=1; sys_platform == 'linux'"], False),
        (["pip", "Example_Name @ https://example.invalid/name.whl"], False),
        (["Example_Name[Feature_X]>=1; sys_platform == 'win32'"], False),
        (["pip", "pip", "Example_Name[Feature_X]>=1; sys_platform == 'win32'"], False),
        (["pip", "bad=>1"], False),
        ([42], False),
        ("pip", False),
    ],
)
def test_pb_root_binding_preserves_complete_requirements_without_order(tmp_path, roots, allowed):
    pb_project(tmp_path, ["Example_Name[Feature_X]>=1; sys_platform == 'win32'"])
    wheels = [p7_wheel(tmp_path, "pip"), p7_wheel(tmp_path, "example-name", extras=("Feature_X",))]
    lock = p7_wheel_lock(tmp_path, wheels)
    if allowed:
        frozen_installs.validate_lock_wheels(
            lock, tmp_path, minor="3.12", python_version="3.12.9", role="runtime", requirements=roots, checkout=tmp_path
        )
    else:
        with pytest.raises(gate.GateBlock, match="role requirements differ"):
            frozen_installs.validate_lock_wheels(
                lock,
                tmp_path,
                minor="3.12",
                python_version="3.12.9",
                role="runtime",
                requirements=roots,
                checkout=tmp_path,
            )


@pytest.mark.parametrize("roles", [None, [], "missing"])
def test_pb_execute_missing_frozen_roles_is_a_typed_refusal(
    exp, request_factory, execution_fixture, roles, monkeypatch
):
    req = request_factory(modes=("source",))
    if roles == "missing":
        del req.frozen["environments"]["3.12"]["roles"]
    else:
        req.frozen["environments"]["3.12"]["roles"] = roles
    calls, cleaned = [], []
    monkeypatch.setattr(execution_fixture.installer, "finish", lambda prepared: cleaned.append(True))
    artifact = exp.execute(
        req,
        installer=execution_fixture.installer,
        recorder=execution_fixture.recorder,
        runner=lambda **kwargs: calls.append(True),
    )
    assert artifact["status"] == "blocked" and artifact["error_type"] == "GateBlock"
    assert "frozen role locks missing" in artifact["error"] and not calls and cleaned == [True]
    assert json.loads((req.output / "experiment.json").read_text())["error"] == artifact["error"]


@pytest.mark.parametrize(
    "folder",
    ["agenttalk-.dist-info", "agenttalk-invalid.dist-info", "agenttalk-bad\nversion.dist-info", "agenttalk.dist-info"],
)
def test_pb_candidate_metadata_refusal_names_malformed_folder(local_identity, exp, folder):
    local_identity.distribution.files.insert(0, Path(folder) / "RECORD")
    with pytest.raises(gate.GateBlock) as caught:
        exp.installed_identity(local_identity.checkout)
    assert exp._display(folder) in str(caught.value)
    assert "metadata folder" in str(caught.value) and "\n" not in str(caught.value)


@pytest.mark.parametrize("comment", [" # explanation", "\t# explanation"])
def test_pb_gate_comments_match_pip_preprocessing_and_plan_validation(tmp_path, comment):
    from pip._internal.req.req_file import preprocess

    plain = 'hatchling>=1; sys_platform == "win32"'
    pb_project(tmp_path)
    (tmp_path / "dev-gate-requirements.txt").write_text("# header\n\n" + plain + comment + "\n")
    pip_lines = [line for _, line in preprocess("# header\n\n" + plain + comment + "\n")]
    assert frozen_installs._gate_requirement_lines(tmp_path) == pip_lines == [plain]
    assert frozen_installs.role_requirements(tmp_path, "host", minor="3.12") == ["pip", plain]
    test_p7_host_pin_satisfies_gate_requirement(tmp_path, plain + comment, True)


def test_pb_gate_comments_preserve_fragments_and_invalid_input(tmp_path):
    from pip._internal.req.req_file import preprocess

    pb_project(tmp_path)
    line = "parent @ https://example.invalid/file.whl#sha256=abc"
    (tmp_path / "dev-gate-requirements.txt").write_text(line + " # comment\n")
    assert frozen_installs._gate_requirement_lines(tmp_path) == [line]
    assert [text for _, text in preprocess(line + " # comment\n")] == [line]
    for invalid in ("--index-url https://example.invalid/", "-r other.txt", "hatchling=>1"):
        (tmp_path / "dev-gate-requirements.txt").write_text(invalid + " # comment\n")
        with pytest.raises(gate.GateBlock):
            frozen_installs.role_requirements(tmp_path, "host", minor="3.12")


def test_pb_gate_comment_preprocessing_matches_legacy_pip(tmp_path):
    import ensurepip

    wheel = os.environ.get("AGENTTALK_TEST_OLD_PIP_WHEEL")
    if wheel is None:
        wheel = next((Path(ensurepip.__file__).parent / "_bundled").glob("pip-*.whl"))
    wheel = Path(wheel)
    with zipfile.ZipFile(wheel) as archive:
        source = archive.read("pip/__init__.py").decode()
    version = next(
        line.split("=", 1)[1].strip().strip(chr(34) + chr(39))
        for line in source.splitlines()
        if line.startswith("__version__ =")
    )
    if version != "23.0.1":
        pytest.skip("legacy comparison requires pip 23.0.1; set AGENTTALK_TEST_OLD_PIP_WHEEL")
    script = """import sys
sys.path.insert(0, sys.argv[1])
import pip
assert pip.__version__ == '23.0.1'
from pip._internal.req.req_file import preprocess
lines = [line for _, line in preprocess('parent>=1 # comment\\nother\\t# note\\nparent @ https://example.invalid/p.whl#sha256=abc\\n')]
assert lines == ['parent>=1', 'other', 'parent @ https://example.invalid/p.whl#sha256=abc']
"""
    result = subprocess.run(
        [sys.executable, "-I", "-B", "-c", script, str(wheel)],
        env=gate._base_env(tmp_path),
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert result.returncode == 0, result.stdout + result.stderr


def test_pb_typed_marker_refusal_has_one_prefix(tmp_path):
    with pytest.raises(gate.GateBlock) as caught:
        test_p7_host_pin_satisfies_gate_requirement(tmp_path, 'hatchling; platform_release == ""', True)
    message = str(caught.value)
    assert message.count("experiment_blocked:") == 1
    assert "gate requirement" in message and "host pin hatchling==1.0" in message
    detail = frozen_installs.error_detail(caught.value)
    assert "experiment_blocked:" not in detail["message"] and "unfrozen platform marker" in detail["message"]


@pytest.mark.parametrize(
    "text,reason",
    [
        ("caf\u00e9\n", "non-ASCII text"),
        (b"\xff\n", "non-ASCII text"),
        ("import pywin32_bootstrap\f; import x\n", "ambiguous line separator"),
        ("import unsupported\n", "unsupported import line"),
    ],
)
def test_pb_refused_startup_file_reasons_are_additive(recorded_pth_probe, text, reason):
    path, inventory = recorded_pth_probe("pywin32.pth", text)
    assert str(path) in inventory["unmeasured_import_paths"]
    assert inventory["refused_pth_files"] == {str(path): reason}
    with pytest.raises(gate.GateBlock) as caught:
        frozen_installs._check_inventory({}, inventory, role="runtime", minor="3.12")
    message = str(caught.value)
    assert "refused startup files:" in message and reason in message and "pywin32.pth" in message
    assert "unmeasured import paths:" not in message


@pytest.mark.parametrize(
    "bad,paths",
    [
        (None, []),
        ([], []),
        ({1: "non-ASCII text"}, []),
        ({"x.pth": None}, ["x.pth"]),
        ({"x.pth": []}, ["x.pth"]),
        ({"x.pth": "unknown"}, ["x.pth"]),
        ({"x.txt": "non-ASCII text"}, ["x.txt"]),
        ({"x.pth": "non-ASCII text"}, []),
    ],
)
def test_pb_refused_startup_companion_has_a_strict_shape(tmp_path, bad, paths):
    inventory = p7_inventory({"pip": "25.2"})
    inventory["refused_pth_files"] = bad
    inventory["unmeasured_import_paths"] = paths
    with pytest.raises(gate.GateBlock, match="refused startup file diagnostics invalid"):
        frozen_installs.check_installed_set(
            p7_lock_file(tmp_path, {"pip": "25.2"}), inventory, role="runtime", minor="3.12"
        )


def test_pb_startup_companion_never_changes_successful_proof_or_legacy_refusals(tmp_path):
    inventory = p7_inventory({"pip": "25.2"})
    lock = p7_lock_file(tmp_path, {"pip": "25.2"})
    before = frozen_installs.check_installed_set(lock, inventory, role="runtime", minor="3.12")
    inventory["refused_pth_files"] = {}
    assert frozen_installs.check_installed_set(lock, inventory, role="runtime", minor="3.12") == before
    assert set(before) == {
        "role",
        "packages",
        "records",
        "observer_hashes",
        "python_version",
        "pip_version",
        "lock_sha256",
    }
    for companion in (False, True):
        if companion:
            inventory["refused_pth_files"] = {}
        else:
            inventory.pop("refused_pth_files", None)
        inventory["unmeasured_import_paths"] = ["legacy/path.pth"]
        with pytest.raises(gate.GateBlock, match="unmeasured import paths: legacy/path.pth"):
            frozen_installs.check_installed_set(lock, inventory, role="runtime", minor="3.12")


def test_pb_refused_startup_diagnostics_are_bounded_and_escaped():
    paths = [f"{index:02}-bad\n\x1b.pth" for index in range(21)]
    inventory = p7_inventory({"pip": "25.2"})
    inventory.update(unmeasured_import_paths=paths, refused_pth_files=dict.fromkeys(paths, "unsupported import line"))
    with pytest.raises(gate.GateBlock) as caught:
        frozen_installs._check_inventory({}, inventory, role="runtime", minor="3.12")
    message = str(caught.value)
    assert "refused startup files:" in message and "unsupported import line" in message
    assert "\\n" in message and "\\u001b" in message and "\n" not in message and "\x1b" not in message
    assert "1 more" in message and "20-bad" not in message


def test_pb_recorded_link_outside_its_site_names_the_refusal(root_probe, monkeypatch):
    import importlib.metadata as md

    prefix, stdlib, _ = root_probe
    site = prefix / "lib" / "site-packages"
    other = prefix / "other-site"
    other.mkdir()
    link = site / "outside-link"
    if os.name == "nt":
        import _winapi

        _winapi.CreateJunction(str(other), str(link))
    else:
        link.symlink_to(other, target_is_directory=True)
    info = site / "owner-1.dist-info"
    info.mkdir()
    (info / "METADATA").write_text("Name: owner\nVersion: 1\n")
    (info / "RECORD").write_text("outside-link,,\nowner-1.dist-info/METADATA,,\nowner-1.dist-info/RECORD,,\n")
    monkeypatch.setattr(md, "distributions", lambda **kwargs: [md.PathDistribution(info)])
    report = {
        "site_packages": [str(site), str(other)],
        "prefix": str(prefix),
        "base_prefix": str(stdlib.parent),
        "stdlib_roots": [str(stdlib)],
        "pristine_paths": [str(stdlib)],
        "sys_path": [str(stdlib)],
        "site_paths": [str(site)],
        "python_version": "3.12.9",
    }
    inventory = frozen_installs._inventory_from_paths(report)
    assert any(
        "outside-link" in detail and "recorded path or link leaves the site folder" in detail
        for detail in inventory["damaged_files"]
    )


def test_pb_root_binding_does_not_drop_url_identity(tmp_path):
    pb_project(tmp_path, ["parent @ https://example.invalid/first.whl"])
    wheels = [p7_wheel(tmp_path, "pip"), p7_wheel(tmp_path, "parent")]
    with pytest.raises(gate.GateBlock, match="role requirements differ"):
        frozen_installs.validate_lock_wheels(
            p7_wheel_lock(tmp_path, wheels),
            tmp_path,
            minor="3.12",
            python_version="3.12.9",
            role="runtime",
            requirements=["pip", "parent @ https://example.invalid/second.whl"],
            checkout=tmp_path,
        )


@pytest.mark.parametrize(
    "settings,enabled",
    [
        ("other=true\ninclude-system-site-packages=false\n", False),
        ("include-system-site-packages=true\n", True),
        ("include-system-site-packages=false\n", False),
        (" INCLUDE-SYSTEM-SITE-PACKAGES = true\n", True),
        ("include-system-site-packages=true\n INCLUDE-SYSTEM-SITE-PACKAGES =false\n", True),
        ("include-system-site-packages=true\ninclude-system-site-packages=false\n", False),
        ("\ufeffinclude-system-site-packages=true\n", True),
    ],
)
@pytest.mark.parametrize("platform_name", ["linux", "win32"])
def test_pb_pyvenv_config_policy_is_conservative(root_probe, settings, enabled, platform_name, monkeypatch):
    import sysconfig

    prefix, _, probe = root_probe
    base_site = Path(sys.base_prefix) / "site-packages"
    base_site.mkdir(parents=True)
    original_get_path = sysconfig.get_path

    def get_path(key, **kwargs):
        if key in {"purelib", "platlib"} and kwargs.get("vars", {}).get("base") == sys.base_prefix:
            return str(base_site)
        return original_get_path(key, **kwargs)

    monkeypatch.setattr(sysconfig, "get_path", get_path)
    monkeypatch.setattr(sys, "platform", platform_name)
    (prefix / "pyvenv.cfg").write_text(settings, encoding="utf-8")
    assert bool(probe()["unmeasured_import_paths"]) is enabled


def test_pb_marker_cli_and_artifact_keep_the_typed_detail(
    tmp_path, exp, request_factory, execution_fixture, monkeypatch, capsys
):
    folder = tmp_path / "plan"
    folder.mkdir()
    with pytest.raises(gate.GateBlock) as caught:
        test_p7_host_pin_satisfies_gate_requirement(folder, 'hatchling; platform_release == ""', True)
    req = request_factory(modes=("source",))

    def refuse(*args):
        raise caught.value

    monkeypatch.setattr(execution_fixture.installer, "prepare", refuse)
    monkeypatch.setattr(exp, "prepare_request", lambda **kwargs: req)
    monkeypatch.setattr(
        exp, "production_dependencies", lambda request: (execution_fixture.installer, execution_fixture.recorder)
    )
    assert (
        exp.main(
            [
                "accept",
                "--checkout",
                str(req.checkout),
                "--leg",
                "windows/3.12",
                "--modes",
                "source",
                "--record",
                "unused",
                "--output",
                str(req.output),
                "--arm",
                "serial",
            ]
        )
        == 1
    )
    artifact = json.loads((req.output / "experiment.json").read_text())
    assert artifact["error_type"] == "GateBlock" and "unfrozen platform marker" in artifact["error"]
    assert "experiment_blocked:" not in artifact["error"]
    assert "experiment_blocked:" not in capsys.readouterr().err
