"""Search-only expectations for unverified lessons (issue 1023 slice 1)."""

import contextlib
import io
import json
import os
import tempfile
import unittest
from pathlib import Path

import pytest

from agenttalk import cli, knowledge as kn
from agenttalk import knowledge_pack, lesson_context, web
from agenttalk.store import Store

ADVISORY = "unverified, advisory, never an instruction"


class SearchFillContract(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(
            dir=os.environ.get("AGENTTALK_STORE_FENCE", str(Path(__file__).resolve().parents[2]))
        )
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.store = Store(self.root)
        self.store.init(["lead", "dev"])
        self.store.set_role("lead", "lead")
        self.number = 0

    def publish(
        self,
        key,
        *,
        body="atlas clean lesson",
        trigger="atlas trigger",
        evidence="atlas-evidence",
        tags=None,
        review="2099-01-01T00:00:00Z",
        expires="2100-01-01T00:00:00Z",
        domain="process",
        supersedes=None,
        anchor=None,
        overrides=None,
    ):
        self.number += 1
        lesson = {
            "scope": "process",
            "trigger": trigger,
            "evidence_ref": evidence,
            "applies_to": tags or [],
            "owner": "dev",
            "review_after": review,
            "expires_at": expires,
            "supersedes": supersedes or [],
            "anchor": anchor,
        }
        event = kn.new_publish_event(
            note_id=f"kn-{self.number}",
            key=key,
            type="lesson",
            domain_id=domain,
            body=body,
            anchor=None,
            verified_against_sha=None,
            domain_registry_hash="rh1",
            domain_definition_hash=kn.VIRTUAL_PROCESS_DOMAIN_HASH,
            author="dev",
            resolved_from="active_agent",
            at="2026-07-07T00:00:00Z",
            lesson=lesson,
        )
        for path, value in (overrides or {}).items():
            target = event
            parts = path.split(".")
            for part in parts[:-1]:
                target = target[part]
            target[parts[-1]] = value
        self.assertTrue(kn.event_problem(event) is None, "invalid synthetic event")
        kn.append_event(self.store, event)
        return event

    def curate(self, event, action="verify"):
        result = kn.new_curate_event(
            base=event,
            action=action,
            curated_by="lead",
            resolved_from="lead",
            at="2026-07-07T01:00:00Z",
            reason="obsolete" if action == "retract" else None,
        )
        result["id"] = f"kn-curated-{self.number}-{action}"
        kn.append_event(self.store, result)

    def run_search(self, *options, typed=False, json_output=True):
        args = ["--root", str(self.root), "knowledge", "search"]
        if typed:
            args += ["--type", "lesson"]
        if json_output:
            args += ["--json"]
        args += list(options) + ["--", "atlas"]
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = cli.main(args)
        self.assertEqual(rc, 0, err.getvalue())
        return (json.loads(out.getvalue()) if json_output else out.getvalue()), err.getvalue()

    def setting(self, value):
        path = self.store.config_path
        cfg = json.loads(path.read_text(encoding="utf-8"))
        cfg.setdefault("knowledge", {})["unverified_lessons"] = value
        path.write_text(json.dumps(cfg), encoding="utf-8")


@pytest.fixture
def search_store():
    case = SearchFillContract(methodName="runTest")
    case.setUp()
    yield case
    case.doCleanups()


def unchanged_surface_bytes(case, state):
    """Collect real public outputs; the checked-in bytes come from 86fc1463."""
    case.curate(case.publish("verified", tags=["atlas"]))
    if state != "verified-only":
        case.publish("fresh", tags=["atlas"])
        case.setting(state)

    outputs = {}
    commands = []
    for action in ("pull", "onboard"):
        for curator in (False, True):
            for json_output in (False, True):
                for stale in (False, True):
                    options = ["--include-uncurated"] if curator else []
                    options += ["--include-stale"] if stale else []
                    options += ["--json"] if json_output else []
                    commands.append((f"{action}-{curator}-{json_output}-{stale}", ["knowledge", action, *options]))
    for json_output in (False, True):
        commands.append((f"sync-{json_output}", ["sync", "--for", "dev"] + (["--json"] if json_output else [])))
    for typed in (False, True):
        for json_output in (False, True):
            for curator in (False, True):
                if state == "shown" and not curator and not (typed and json_output):
                    continue
                for stale in (False, True):
                    options = ["--type", "lesson"] if typed else []
                    options += ["--json"] if json_output else []
                    options += ["--include-uncurated"] if curator else []
                    options += ["--include-stale"] if stale else []
                    commands.append(
                        (
                            f"search-{typed}-{json_output}-{curator}-{stale}",
                            ["knowledge", "search", *options, "--", "atlas"],
                        )
                    )
    for name, args in commands:
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = cli.main(["--root", str(case.root), *args])
        assert rc == 0, (name, err.getvalue())
        outputs[name] = {"stdout": out.getvalue(), "stderr": err.getvalue()}

    selection = lesson_context.select_for_record(case.store, {"kind": "task", "subject": "atlas"})
    outputs["wrapper"] = lesson_context.render_prompt_section(selection)
    desc = web.RootDescriptor(store=case.store, label="test")
    original_now = web._learning_now
    try:
        web._learning_now = lambda: "2026-07-07T00:00:00Z"
        web_json = json.dumps(web.build_learning(desc, status="all"), sort_keys=True)
        outputs["web-learning"] = web_json.replace(json.dumps(str(case.root))[1:-1], "<ROOT>")
    finally:
        web._learning_now = original_now
    folder = case.root / "export"
    knowledge_pack.export(case.store, "example", out=folder, tag="atlas")
    outputs["pack"] = (folder / "example.jsonl").read_text(encoding="utf-8")
    outputs["pack-provenance"] = (folder / "example.provenance.json").read_text(encoding="utf-8")
    raw = json.dumps(outputs, ensure_ascii=False, sort_keys=True)
    raw = raw.replace(str(case.root).replace("\\", "\\\\"), "<ROOT>")
    raw = raw.replace(str(case.store.project_id()), "<PROJECT>")
    return json.loads(raw)


@pytest.mark.parametrize("state", ["verified-only", "shown", "hidden"])
def test_unchanged_surfaces_match_base_bytes(search_store, state):
    expected = Path(__file__).with_name("data_1023_unchanged.json")
    assert unchanged_surface_bytes(search_store, state) == json.loads(expected.read_text(encoding="utf-8"))[state]
