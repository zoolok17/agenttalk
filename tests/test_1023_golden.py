"""Golden checks for the surfaces unchanged by the unverified-lesson hint."""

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

    def publish(self, key, *, tags=None):
        self.number += 1
        lesson = {
            "scope": "process",
            "trigger": "atlas trigger",
            "evidence_ref": "atlas-evidence",
            "applies_to": tags or [],
            "owner": "dev",
            "review_after": "2099-01-01T00:00:00Z",
            "expires_at": "2100-01-01T00:00:00Z",
            "supersedes": [],
            "anchor": None,
        }
        event = kn.new_publish_event(
            note_id=f"kn-{self.number}",
            key=key,
            type="lesson",
            domain_id="process",
            body="atlas clean lesson",
            anchor=None,
            verified_against_sha=None,
            domain_registry_hash="rh1",
            domain_definition_hash=kn.VIRTUAL_PROCESS_DOMAIN_HASH,
            author="dev",
            resolved_from="active_agent",
            at="2026-07-07T00:00:00Z",
            lesson=lesson,
        )
        self.assertTrue(kn.event_problem(event) is None, "invalid synthetic event")
        kn.append_event(self.store, event)
        return event

    def curate(self, event):
        result = kn.new_curate_event(
            base=event,
            action="verify",
            curated_by="lead",
            resolved_from="lead",
            at="2026-07-07T01:00:00Z",
            reason=None,
        )
        result["id"] = f"kn-curated-{self.number}-verify"
        kn.append_event(self.store, result)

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
    """Compare public outputs with the baseline captured before the hint."""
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
