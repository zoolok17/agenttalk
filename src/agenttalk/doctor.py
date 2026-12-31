"""Health check command: did the user wire everything up correctly?

`agenttalk doctor` runs a series of small checks and reports
each as ``ok`` / ``warn`` / ``error``, with a remediation hint when
something is off. Designed so a fresh user can self-diagnose
"why isn't the bus working?" without reading the code.
"""

from __future__ import annotations

import contextlib
import filecmp
import json
import os
import re
import shutil
import stat
# subprocess is used ONLY for timeout-bounded diagnostic runtime probes; never shell.
import subprocess  # nosec B404
import sys
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path, PurePath

from agenttalk import __version__
from agenttalk import barrier_advice
from agenttalk import codex_config as cxc
from agenttalk import git_index_safety
from agenttalk import install_skills as iskl
from agenttalk import janitor as janitormod
from agenttalk import signing as _signing
from agenttalk import supervisor as sup
from agenttalk import wrapper_runtime
from agenttalk import powershell_host as psh
from agenttalk import printed_commands as pc
from agenttalk import store as store_mod
from agenttalk import supervisor_lifecycle
from agenttalk.store import (
    _ID_RE,
    _SESSION_ID_RE,
    STORE_SCHEMA_CAPABILITIES,
    NoHardLinks,
    PublicationOrderDamage,
    Store,
    _is_dead_letter_payload,
    _is_reparse_point,
    find_root,
    find_stores_upward,
    hard_link_refusal,
    store_fence_allows,
    validate_agent_name,
)


_TASK_QUERY_SENTINEL = "AGENTTALK_TASK_QUERY_V1:"
_TASK_QUERY_COMMAND = (
    "$ErrorActionPreference='Stop';"
    "$items=@(Get-ScheduledTask -ErrorAction Stop | ForEach-Object {"
    "$actions=@($_.Actions | ForEach-Object { [ordered]@{"
    "execute=[string]$_.Execute;arguments=[string]$_.Arguments;"
    "working_directory=[string]$_.WorkingDirectory} });"
    "[ordered]@{name=[string]$_.TaskName;path=[string]$_.TaskPath;"
    "state=[string]$_.State;actions=$actions} });"
    "$out=[ordered]@{sentinel='agenttalk-task-query-v1';tasks=$items};"
    f"Write-Output ('{_TASK_QUERY_SENTINEL}'+($out|ConvertTo-Json -Compress -Depth 6))"
)
_TASK_FILE_ARGUMENT_RE = re.compile(
    r"(?:^|\s)-File\s+(?:\"([^\"]+)\"|'([^']+)'|(\S+))",
    re.IGNORECASE,
)


@dataclass
class Check:
    name: str
    status: str          # "ok" | "warn" | "error"
    details: str = ""
    fix: str = ""        # one-line remediation hint, optional
    data: dict | None = None  # optional structured payload (JSON only)


@dataclass
class Report:
    agenttalk_version: str
    python_version: str
    project_root: str
    # #37 Fix 2: discriminate the RUNNING code when two writers report the same
    # --version. module_path distinguishes a PYTHONPATH=src checkout from an
    # installed wheel; schema_capabilities names what the running store supports,
    # so a capability-deficient writer (the one that can corrupt the store's
    # ordering invariant) is visible by comparing agents' `doctor` output.
    agenttalk_module_path: str = ""
    store_schema_capabilities: list[str] = field(default_factory=list)
    checks: list[Check] = field(default_factory=list)

    @property
    def overall(self) -> str:
        if any(c.status == "error" for c in self.checks):
            return "error"
        if any(c.status == "warn" for c in self.checks):
            return "warn"
        return "ok"

    def to_dict(self) -> dict:
        return {
            # Root FIRST (0.14.0, #13): the wrong-root footgun is diagnosed
            # by reading exactly one key, on both output surfaces.
            "project_root": self.project_root,
            "agenttalk_version": self.agenttalk_version,
            "agenttalk_module_path": self.agenttalk_module_path,
            "store_schema_capabilities": self.store_schema_capabilities,
            "python_version": self.python_version,
            "overall": self.overall,
            "checks": [
                {"name": c.name, "status": c.status,
                 "details": c.details, "fix": c.fix or None,
                 "data": c.data}
                for c in self.checks
            ],
        }


def run(project_root: Path | None = None, *, settings_file: Path | None = None) -> Report:
    """Run every check and return a structured report.

    Both ``agenttalk doctor`` and ``agenttalk doctor --json`` consume
    the same Report; rendering is the caller's job.
    """
    root = (project_root or find_root()).resolve()
    py = f"{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}"
    import agenttalk as _agenttalk_pkg
    report = Report(
        agenttalk_version=__version__,
        python_version=py,
        project_root=str(root),
        agenttalk_module_path=str(Path(_agenttalk_pkg.__file__).resolve().parent),
        store_schema_capabilities=list(STORE_SCHEMA_CAPABILITIES),
    )

    store = Store(root)
    init_check = _check_init(store)
    report.checks.append(init_check)
    # Multi-store detection runs UNCONDITIONALLY (not gated on an
    # initialized store): the split-brain layout (#13) is most dangerous
    # exactly when the user is confused about which store they're on —
    # including when the resolved root has no store at all.
    report.checks.append(_check_multi_store(root))
    # Source-content currency of the BUNDLED skill files - runs UNCONDITIONALLY (reads the
    # package's bundled skills, independent of any project store), distinct from the install-
    # freshness checks (_check_skills / _check_devkit).
    report.checks.append(_check_skill_currency())
    refusal = hard_link_refusal(store.dir) if store.dir.is_dir() else None
    if refusal is not None:
        report.checks.append(Check(name="hard_links", status="error", details=str(refusal)))
    report.checks.append(_check_powershell_host(store))
    artifact_check = _check_powershell_artifacts(store)
    if artifact_check is not None:
        report.checks.append(artifact_check)
    if (store.dir / "supervisor.ps1").exists():
        try:
            source_mode = sup.recorded_source_mode(store)
            if source_mode:
                python_exe = _read_supervisor_ps1_pin(store) or _read_agenttalk_cmd_pin(store) or sys.executable
                try:
                    sup._require_source_checkout(store, python_exe)
                except sup.ArtifactValidationError as exc:
                    report.checks.append(Check(name="supervisor_runtime_mode", status="error",
                                               details=f"Source mode is recorded, but {exc}",
                                               fix="Regenerate supervisor scripts with a working Python "
                                                   "and source checkout."))
                else:
                    report.checks.append(Check(name="supervisor_runtime_mode", status="ok",
                                               details="supervisor runtime mode: source (recorded in supervisor.ps1)"))
            else:
                report.checks.append(Check(name="supervisor_runtime_mode", status="ok",
                                           details="supervisor runtime mode: installed (recorded in supervisor.ps1)"))
        except (sup.ArtifactValidationError, OSError, UnicodeError) as exc:
            report.checks.append(Check(name="supervisor_runtime_mode", status="error",
                                       details=f"Cannot read the supervisor runtime mode: {exc}"))
    # Scratch hygiene (#148) runs UNCONDITIONALLY, like multi-store detection:
    # scratch root resolution works without an initialized store, so the
    # warning should too.
    scratch_check = _check_scratch_hygiene(root)
    if scratch_check is not None:
        report.checks.append(scratch_check)
    # Config-dependent checks are gated on a LOADABLE config: `_check_init`
    # already reports a corrupt config as an `error` (e.g. an active∩retired
    # overlap, #19), so running these would just re-raise the same
    # ValueError and crash `doctor` instead of returning a report. The init
    # error IS the registry-hygiene finding for that case.
    if init_check.status != "error" and store.initialized():
        try:
            report.checks.append(_check_operator_facing(store, settings_file=settings_file))
        except OSError:
            report.checks.append(Check(name="operator_facing", status="warn", details="Cannot inspect operator status.",
                                       fix="Check file access and try again."))
        esc_target = _check_escalation_target(store)
        if esc_target is not None:  # additive: absent for solo/healthy rosters
            report.checks.append(esc_target)
        report.checks.append(_check_identity_registry(store))
        history = _read_history(store)
        try:
            report.checks.append(_check_store_hygiene(store, history))
        except OSError as exc:
            if exc.filename and Path(exc.filename) != store.messages_dir:
                raise
            report.checks.append(Check(name="store_hygiene", status="error",
                                       details=f"Cannot read message folder {pc.line(str(store.messages_dir))}.",
                                       fix="Check permissions on the messages folder and try again."))
        deadman_config = _check_deadman_config_source(store)
        if deadman_config is not None:
            report.checks.append(deadman_config)
        report.checks.extend(_check_skills())
        report.checks.append(_check_devkit())
        report.checks.append(_check_codex_config(root))
        report.checks.append(_check_hmac(store, root, history))
        observed = {}
        valid = history[0] if history and not history[1][1] and len(history[0] or ()) == len(history[1][0]) else None
        unopened = _check_unopened_requests(store, valid, observed=observed)
        if unopened is not None:  # additive: absent unless a request needs a look
            report.checks.append(unopened)
        history = None  # free it: later checks read the messages again
        report.checks.extend(_check_heartbeats(store, observed=observed))
        waiters = _check_active_waiters(store)
        if waiters is not None:  # additive: absent unless a live waiter exists
            report.checks.append(waiters)
        coordination = _check_coordination_stalls(store)
        if coordination is not None:
            report.checks.append(coordination)
        codex_vis = _check_supervised_codex(store, runtime_checker=_check_agenttalk_runtime)
        if codex_vis is not None:  # additive: absent unless a supervised codex agent
            report.checks.append(codex_vis)
        supervisor_script = _check_supervisor_script_guard(store)
        if supervisor_script is not None:  # additive: absent unless stale/unreadable
            report.checks.append(supervisor_script)
        qwen_gateway = _check_ovh_qwen_gateway(store)
        if qwen_gateway is not None:
            report.checks.append(qwen_gateway)
        holds = _check_config_blocked_holds(store)
        if holds is not None:  # additive: absent unless a valid config-blocked hold exists
            report.checks.append(holds)
        parks = _check_usage_limit_parks(store)
        if parks is not None:  # additive: absent unless a seat is parked on a usage limit
            report.checks.append(parks)
        lock_waits = _check_lock_waits(store)
        if lock_waits is not None:  # additive: absent unless a seat reports a long lock wait
            report.checks.append(lock_waits)
        report.checks.append(_check_detection_commit_gate(store))
        external_gate = _check_external_worker_commit_gate(store)
        if external_gate is not None:
            report.checks.append(external_gate)
        report.checks.append(_check_publication_order(store))
        report.checks.append(_check_half_finished_sends(store))
        kn_check = _check_knowledge(store)
        if kn_check is not None:  # additive: absent unless a knowledge store exists
            report.checks.append(kn_check)
        dl_check = _check_dead_letter(store)
        if dl_check is not None:  # additive: absent unless dead-letters exist
            report.checks.append(dl_check)
        if any(store.dir.glob("*.reset-*")):      # status shows nothing of this by itself (#1312)
            report.checks.append(Check(
                name="reset", status="warn",
                details=f"a reset was cut short; folders it set aside still lie in {store.dir}",
                fix=f"{store_mod.RESET_CLOSE}{store_mod.RESET_FINISH} A new message under one of its request "
                    "numbers can then be refused (#1381)."))
        ir_check = _check_invalid_requests(store)
        if ir_check is not None:  # additive: absent unless damaged dashboard requests were put aside
            report.checks.append(ir_check)
        rr_check = _check_reply_refused(store)
        if rr_check is not None:  # additive: absent unless unresolved reply-refusals exist
            report.checks.append(rr_check)
        ad_check = _check_attention_dispositions(store)
        if ad_check is not None:  # additive: absent unless torn disposition lines exist
            report.checks.append(ad_check)
        thread_state = _check_thread_states(store)
        if thread_state is not None:  # additive: absent unless a thread-state file cannot be read whole
            report.checks.append(thread_state)
        esc_check = _check_dead_letter_escalations(store)
        if esc_check is not None:  # additive: absent unless an unrouted backstop exists
            report.checks.append(esc_check)
        lead_check = _check_lead_unarmed(store)
        if lead_check is not None:  # additive: absent unless a lead-loop concern exists
            report.checks.append(lead_check)
        journal_check = _check_turn_journal(store)
        if journal_check is not None:  # additive: absent unless the project uses the journal
            report.checks.append(journal_check)
        task_avail = _check_task_kind_availability(store)
        if task_avail is not None:  # additive: absent unless no agent can send a task
            report.checks.append(task_avail)
        declined_tasks = _check_declined_lead_tasks(store)
        if declined_tasks is not None:  # additive: absent unless a declined/stale task exists
            report.checks.append(declined_tasks)
    return report


def _order_location_files(folder: Path):
    """List a location without hiding an inspection error."""
    def linked(path):
        info = path.lstat()
        return stat.S_ISLNK(info.st_mode) or _is_reparse_point(info)

    try:
        if not stat.S_ISDIR(folder.stat().st_mode):
            raise OSError(f"not a directory: {folder}")
    except FileNotFoundError:
        if os.path.lexists(folder):
            raise OSError(f"link target not available: {folder}") from None
        return []

    def fail(error):
        raise error

    result, skipped = [], []
    for root, dirs, files in os.walk(folder, onerror=fail):
        for names in (dirs, files):
            for name in list(names):
                try:
                    if linked(Path(root, name)):
                        skipped.append(f"linked entry {Path(root, name)}")
                        names.remove(name)
                except FileNotFoundError:
                    pass  # A listed file may have moved; missing IDs are checked again.
        result.append((root, files))
    if skipped:
        error = OSError("; ".join(skipped))
        error.entries = result
        raise error
    return result


def _unlocated_order_ids(store: Store, order: dict) -> set[str]:
    """Find ordered IDs absent from all payload locations, without creating locks."""
    missing = set(order["messages"])
    problems = []
    archived = store.dir / "archived"
    locations = ((store.messages_dir, "live"), (archived, "archive"),
                 (store.dead_letter_dir, "dead"), (store.dir / "dead-letter-archive", "dead"),
                 (store.quarantine_dir, "archive"))
    for folder, kind in locations:
        if not missing:
            break
        try:
            entries = _order_location_files(folder)
        except (OSError, ValueError) as exc:
            problems.append(f"{folder}: {type(exc).__name__}: {exc}")
            entries = getattr(exc, "entries", [])
        for root, files in entries:
            here = Path(root)
            if kind == "live" and here != folder:
                continue
            # In archived/ only compacted messages and a reset's <session>/messages[.<time>] folders hold messages:
            # a file of another kind with a message's name (an archived launch request) is not the message (#1169).
            in_session = (folder == archived and here.parent.parent == archived
                          and _SESSION_ID_RE.match(here.parent.name) is not None
                          and here.name.partition(".")[0] == "messages")
            if folder == archived and here != store.compacted_dir and not in_session:
                continue
            for filename in files:
                if kind == "dead":
                    if not _is_dead_letter_payload(filename):
                        continue
                    ident = filename.split(".", 1)[0]
                elif kind == "live" and filename.startswith(".") and filename.endswith(".pending"):
                    ident = filename[1:].split(".", 1)[0]
                else:
                    ident, sep, suffix = filename.partition(".json")
                    if not sep or (suffix and (kind == "live" or in_session or not suffix.startswith("."))):
                        continue
                missing.discard(ident)
    if missing and problems:
        raise OSError("; ".join(problems))
    return missing


def _check_publication_order(store: Store) -> Check:
    """Surface the publication-order sidecar's integrity state (#37).

    Serves the diagnostics the self-heal relies on: an absent tamper-anchor is a
    WARN (transient after a crash; the next send re-anchors), and a genuine
    corruption (digest mismatch / anchor-ahead / lone anchor) is an ERROR naming
    the cause — so an operator sees the state that a shared `--version` hides,
    rather than discovering it as a comms outage.
    """
    name = "publication order"
    order_path = store.state_dir / "message-publication-order.json"
    anchor_path = store.state_dir / "message-publication-order.anchor.json"
    if not order_path.exists():
        if anchor_path.exists():
            return Check(
                name=name, status="error",
                details="sidecar is missing while its tamper-anchor exists "
                        "(the durable order file was lost or removed)",
                fix="investigate; do not delete the anchor to work around this",
            )
        return Check(name=name, status="ok",
                     details="no durable order yet (legacy or empty store)")
    try:
        try:
            order = store._read_message_publication_order()
        except ValueError as exc:
            if not isinstance(exc.__cause__, (OSError, json.JSONDecodeError)):
                raise
            time.sleep(0.05)
            order = store._read_message_publication_order()
    except ValueError as exc:
        return Check(
            name=name, status="error",
            details=f"integrity check failed: {exc}",
            fix="investigate before writing; do not delete the sidecar/anchor blindly",
        )
    anchor_missing = not anchor_path.exists()
    try:
        missing = _unlocated_order_ids(store, order) if order is not None else set()
        changed = order is None
        if missing:
            again, now = _unlocated_order_ids(store, order), store._read_message_publication_order()
            changed = now is None
            if now is not None and (again != missing or now != order):
                # The store is in use: look once more, only for the ids that a look missed and the order still has.
                doubtful, missing = ({i for i in ids if i in now["messages"]} for ids in (missing | again, again))
                changed = _unlocated_order_ids(store, {"messages": doubtful}) != missing
                final = store._read_message_publication_order()
                if final is None:
                    changed = True
                else:
                    changed = changed or not doubtful.issubset(final["messages"])
                    missing.intersection_update(final["messages"])
    except PublicationOrderDamage as exc:
        return Check(name=name, status="error", details=f"integrity check failed: {exc}",
                     fix="investigate before writing; do not delete the sidecar/anchor blindly")
    except (OSError, ValueError) as exc:
        incomplete = f"at {store.dir}: {exc}"
    else:
        incomplete = f"at {store.dir}: files or order changed during inspection; try again" if changed else ""
    if incomplete:
        return Check(name=name, status="warn", details=f"order inspection incomplete {incomplete}"
                     + ("; anchor absent" if anchor_missing else ""),
                     fix="Check that the store locations can be read; do not edit the order.", data={})
    if missing:
        ids = sorted(missing)
        more = f" and {len(ids) - 5} more (doctor --json lists all)" if len(ids) > 5 else ""
        return Check(name=name, status="warn",
                     details=f"{len(ids)} ordered message(s) not found: {', '.join(ids[:5])}{more}"
                     + ("; anchor absent" if anchor_missing else ""),
                     fix="Check a backup; do not edit the order. "
                         "It may also be a send that never finished; doctor cannot tell which.",
                     data={"missing_count": len(ids), "missing_ids": ids})
    if anchor_missing:
        return Check(name=name, status="warn",
                     details="sidecar present but its tamper-evidence anchor is absent "
                             "(expected transiently after a crash; the next send re-anchors)",
                     fix="run any send to re-anchor, or investigate if this persists")
    return Check(name=name, status="ok", details="durable order and anchor present")


_HALF_FINISHED_PAUSE = 1.0  # seconds between the two looks: a normal send's file lives far shorter (#1220)
_PENDING_NAME_RE = re.compile(r"\A\.([^.]+)\.[0-9a-f]{32}\.pending\Z")  # exactly what Store.send writes


def _half_finished_ids(folder: Path, *, absent_is_empty: bool = False) -> dict[str, str]:
    """The staged files in ``folder`` by name, each with its message id. Reads names only, never a payload.

    Only a folder that cannot be opened because it is absent can count as empty, and only when asked; any failure
    after opening (while listing or checking an entry) is raised."""
    found = {}
    try:
        listing = os.scandir(folder)
    except FileNotFoundError:
        if absent_is_empty:
            return found
        raise
    with listing as entries:
        for entry in entries:
            match = _PENDING_NAME_RE.match(entry.name)
            if match and _ID_RE.match(match.group(1)) and entry.is_file(follow_symlinks=False):
                found[entry.name] = match.group(1)
    return found


def _check_half_finished_sends(store: Store) -> Check:
    """#1220, #1233: staged message files seen at both of two looks. Read-only: no lock, no write, no clean-up.

    Every send has such a file for a moment, so one look alone never warns. A file that stays may be a send that is
    still running or one that stopped; doctor cannot tell which, and never says that an answer was lost."""
    name = "half-finished sends"
    try:
        first = _half_finished_ids(store.messages_dir, absent_is_empty=True)  # no folder yet: nothing is staged
        if first:
            time.sleep(_HALF_FINISHED_PAUSE)
            first = {n: i for n, i in _half_finished_ids(store.messages_dir).items() if n in first}
    except OSError as exc:
        return Check(name=name, status="warn",
                     details=f"inspection incomplete ({type(exc).__name__}); no conclusion about half-finished sends",
                     fix="Check that the message folder can be read, then run doctor again.", data={})
    if not first:
        return Check(name=name, status="ok", details="nothing half-finished")
    ids = sorted(first.values())
    more = f" and {len(ids) - 5} more (doctor --json lists all)" if len(ids) > 5 else ""
    return Check(name=name, status="warn",
                 details=f"{len(ids)} message file(s) stayed half-finished during this check: {', '.join(ids[:5])}"
                         f"{more}; a send may still be running, or it may have stopped",
                 fix="Before you send again, look at every stored message: agenttalk tail --from-start --timeout 1",
                 data={"half_finished_count": len(ids), "half_finished_ids": ids})


@dataclass(frozen=True)
class _SupervisorCommitGateAgent:
    launch_cwd: object
    policy_override: object
    has_policy_override: bool


def _supervisor_env_override(env: object, key: str) -> tuple[bool, object]:
    """Read a supervisor env override with Windows environment semantics."""
    if not isinstance(env, dict):
        return False, None
    wanted = key.casefold()
    found = False
    value: object = None
    for candidate, candidate_value in env.items():
        if isinstance(candidate, str) and candidate.casefold() == wanted:
            found = True
            value = candidate_value
    return found, value


def _supervisor_commit_gate_facts(
    store: Store,
    policy_env: str,
) -> tuple[set[str], dict[str, _SupervisorCommitGateAgent]]:
    """Best-effort external-worker identities and supervisor launch inputs."""
    external_workers: set[str] = set()
    supervisor_agents: dict[str, _SupervisorCommitGateAgent] = {}
    supervisor_path = store.dir / "supervisor.json"
    if supervisor_path.exists():
        try:
            supervisor = json.loads(supervisor_path.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError, json.JSONDecodeError):
            supervisor = None
        entries = supervisor.get("agents") if isinstance(supervisor, dict) else None
        if isinstance(entries, dict):
            for name, entry in entries.items():
                if not isinstance(entry, dict):
                    continue
                agent = str(name)
                if entry.get("trust_class") == "external-worker":
                    external_workers.add(agent)
                env = entry.get("env")
                has_policy_override, policy_override = _supervisor_env_override(
                    env,
                    policy_env,
                )
                supervisor_agents[agent] = _SupervisorCommitGateAgent(
                    launch_cwd=entry.get("cwd"),
                    policy_override=policy_override,
                    has_policy_override=has_policy_override,
                )
    return external_workers, supervisor_agents


def _commit_gate_policy_snapshot(
    configured: object,
    agent: str,
    *,
    project_root: Path | None = None,
    launch_cwd: object = None,
):
    """Resolve one operator policy path without letting diagnostics crash."""
    from agenttalk.wrapper.obligations import PolicySnapshot, ResolverState

    if configured is None or configured == "":
        return PolicySnapshot.inactive(agent=agent)
    try:
        if not isinstance(configured, str):
            raise TypeError("policy path must be a string")
        path = Path(configured).expanduser()
        if not path.is_absolute() and project_root is not None:
            if launch_cwd is None or launch_cwd == "":
                worker_cwd = project_root
            elif isinstance(launch_cwd, str):
                worker_cwd = Path(launch_cwd).expanduser()
                if not worker_cwd.is_absolute():
                    worker_cwd = project_root / worker_cwd
            else:
                raise TypeError("launch cwd must be a string")
            path = worker_cwd / path
        path = path.resolve()
    except (OSError, RuntimeError, TypeError, ValueError) as exc:
        return PolicySnapshot(
            ResolverState.BLOCKED_POLICY,
            "unreadable",
            reason=f"operator policy path invalid: {type(exc).__name__}",
            agent=agent,
        )
    return PolicySnapshot.from_path(path, agent)


def _effective_commit_gate_policy(
    store: Store,
    agent: str,
    ambient_path: str | None,
    supervisor_agents: dict[str, _SupervisorCommitGateAgent],
):
    """Resolve the policy path from the environment the worker actually receives."""
    supervisor_agent = supervisor_agents.get(agent)
    if supervisor_agent is None:
        configured = ambient_path
        return configured, _commit_gate_policy_snapshot(configured, agent)
    configured = (
        supervisor_agent.policy_override
        if supervisor_agent.has_policy_override
        else ambient_path
    )
    return configured, _commit_gate_policy_snapshot(
        configured,
        agent,
        project_root=store.root,
        launch_cwd=supervisor_agent.launch_cwd,
    )


def _check_external_worker_commit_gate(store: Store) -> Check | None:
    """Warn when an external worker can use the legacy ungated commit path."""
    from agenttalk.wrapper.obligations import POLICY_ENV, ResolverState

    try:
        roster = store.load_config()
        roster_agents = {str(agent) for agent in roster.get("agents", []) or []}
        trust_classes = roster.get("trust_classes")
        if not isinstance(trust_classes, dict):
            trust_classes = {}
        roster_external = {
            str(agent)
            for agent, trust_class in trust_classes.items()
            if trust_class == "external-worker"
        }
    except (OSError, TypeError, ValueError):
        roster_agents = set()
        roster_external = set()
    supervisor_external, supervisor_agents = _supervisor_commit_gate_facts(
        store,
        POLICY_ENV,
    )
    external_workers = sorted(roster_external | supervisor_external)
    if not external_workers:
        return None

    process_path = os.environ.get(POLICY_ENV)
    ungated: list[str] = []
    missing_or_disabled: list[str] = []
    unusable: list[str] = []
    stronger_errors: list[str] = []
    rows: list[dict] = []
    for agent in external_workers:
        configured, policy = _effective_commit_gate_policy(
            store,
            agent,
            process_path,
            supervisor_agents,
        )
        if policy.status != ResolverState.ACTIVE:
            ungated.append(agent)
            if policy.status in {ResolverState.NOT_OWED, ResolverState.INACTIVE}:
                missing_or_disabled.append(agent)
            else:
                unusable.append(agent)
            if (
                policy.status == ResolverState.BLOCKED_POLICY
                and agent in roster_agents
            ):
                stronger_errors.append(agent)
        rows.append({
            "agent": agent,
            "policy_path": configured,
            "policy_status": policy.status.value,
            "grade": policy.grade,
            "reason": policy.reason,
        })

    if not ungated:
        return Check(
            name="external_worker_commit_gate",
            status="ok",
            details=(
                "external-worker commit-gate policy configured: "
                + ", ".join(external_workers)
            ),
            data={
                "external_workers": external_workers,
                "ungated_agents": [],
                "unusable_policy_agents": [],
                "stronger_error_agents": stronger_errors,
                "policies": rows,
            },
        )

    policy_statuses = {
        str(row["agent"]): str(row["policy_status"])
        for row in rows
    }

    def describe(agents: list[str]) -> str:
        return ", ".join(
            f"{agent} (policy_status={policy_statuses[agent]})"
            for agent in agents
        )

    detail_parts = []
    if missing_or_disabled:
        detail_parts.append(
            "external-worker agent(s) without enabled commit-gate policy: "
            + describe(missing_or_disabled)
        )
    if unusable:
        detail_parts.append(
            "external-worker agent(s) with present but unusable commit-gate policy: "
            + describe(unusable)
        )
    return Check(
        name="external_worker_commit_gate",
        status="warn",
        details="; ".join(detail_parts),
        fix=(
            f"configure or repair an operator-owned {POLICY_ENV} policy with "
            "an enabled detection-grade entry for each listed agent"
        ),
        data={
            "external_workers": external_workers,
            "ungated_agents": ungated,
            "unusable_policy_agents": unusable,
            "stronger_error_agents": stronger_errors,
            "policies": rows,
        },
    )


def _check_detection_commit_gate(store: Store) -> Check:
    """Report the operator launch-policy snapshot and durable breaker state."""
    from agenttalk.wrapper.obligations import (
        POLICY_ENV,
        POSITION_UNSAVED,
        DetectionCommitGate,
        ResolverState,
        damaged_records_text,
    )

    roster = store.load_config().get("agents", []) or []
    _, supervisor_agents = _supervisor_commit_gate_facts(store, POLICY_ENV)
    process_path = os.environ.get(POLICY_ENV)
    rows: list[dict] = []
    has_error = False
    has_warn = False
    has_legacy_broadcast = False
    for agent in roster:
        configured, policy = _effective_commit_gate_policy(
            store,
            agent,
            process_path,
            supervisor_agents,
        )
        gate = DetectionCommitGate(store, agent, policy, fence="doctor-read-only")
        status = gate.status()
        status["policy_path"] = configured
        rows.append(status)
        has_error = has_error or policy.status == ResolverState.BLOCKED_POLICY
        has_warn = has_warn or status["status"] == "BLOCKED"
        # #1342: a plain message leaves no question to name; an unsaved position holds the agent at the next unread one
        if status.get("reason") == POSITION_UNSAVED and not status.get("stuck_questions"):
            with contextlib.suppress(OSError, ValueError):
                status["stuck_messages"] = store.messages_for(agent, since_id=store.cursor(agent))[:1]
        has_warn = has_warn or status.get("breaker", {}).get("tripped") is True
        legacy = status.get("legacy_broadcast", {})
        has_warn = has_warn or bool(status.get("stuck_questions"))
        has_legacy_broadcast = has_legacy_broadcast or int(
            legacy.get("unenforced_total", 0)
        ) > 0
    has_warn = has_warn or has_legacy_broadcast
    # The record file is one for all agents; when it cannot be read, a close by hand closes nothing (#1165).
    broken = next((row for row in rows if row.get("ledger_error")), None)
    busy = bool(broken and broken.get("ledger_busy"))  # #1351: the system refused the read; free again soon
    what = broken and damaged_records_text(store, broken.get("ledger_files"), busy=busy)
    damaged = broken and (f"{what}; " if busy else f"{what} ({broken['ledger_error']}); ")
    has_warn = has_warn or bool(damaged)
    waiting = [q for row in rows for q in row.get("stuck_questions") or []]
    named = {id(q) for q in waiting[:3]}  # --json keeps them all (#1363)
    more = f"; and {len(waiting) - 3} more waiting questions: agenttalk doctor --json lists them all"
    details = (damaged or "") + "; ".join(
        f"{row['agent']}={row['status']}"
        + (
            f" legacy_unenforced={row['legacy_broadcast']['unenforced_total']}"
            if int(row.get("legacy_broadcast", {}).get("unenforced_total", 0)) > 0
            else ""
        )
        + "".join(
            pc.line(f" stopped at question {q['request_id']} from {q['requester']} ({q['reason']})")
            for q in row.get("stuck_questions") or [] if id(q) in named
        )
        + "".join(pc.line(f" stopped at message {m.id} from {m.sender} ({row['reason']})")
                  for m in row.pop("stuck_messages", []))
        for row in rows
    ) + (more if len(waiting) > 3 else "")
    return Check(
        name="wrapped_commit_gate",
        status="error" if has_error else ("warn" if has_warn else "ok"),
        details=details or "no active agents",
        fix=(
            f"repair the operator-owned {POLICY_ENV} snapshot before dispatch"
            if has_error else (
                "run `agenttalk doctor` again in a moment" if busy else
                "agenttalk changes nothing in the record files, on purpose; while one cannot be read, "
                "`agenttalk ack --to-request` closes no thread that has a question. A good copy can come from a "
                "backup made with `agenttalk backup`"
                if damaged else
                "audit and reset the tripped compliance breaker before paid dispatch"
                if any(
                    row.get("breaker", {}).get("tripped") is True for row in rows
                )
                else (
                    "audit legacy broadcast records; they were logged without "
                    "owed-action enforcement"
                    if has_legacy_broadcast else ""
                )
            )
        ),
        data={"agents": rows, "security_grade": False},
    )


def _check_ovh_qwen_gateway(store: Store) -> Check | None:
    path = store.dir / "supervisor.json"
    if not path.is_file():
        return None
    try:
        config = sup.load_supervisor_config(path)
    except (OSError, ValueError):
        return None
    agents = config.get("agents") if isinstance(config.get("agents"), dict) else {}
    profile_agents = [
        name
        for name, spec in agents.items()
        if isinstance(spec, dict) and spec.get("backend_profile") == "ovh-qwen"
    ]
    if not profile_agents:
        return None
    from agenttalk import ovh_gateway_service as service

    try:
        status = service.gateway_status(store.root)
    except Exception as exc:  # noqa: BLE001 - doctor must report, never crash
        status = {
            "ready": False,
            "errors": [f"status_unavailable:{type(exc).__name__}"],
        }
    problems = list(status.get("errors") or [])
    config_trust = store.trust_classes()
    for name in profile_agents:
        spec = agents[name]
        if spec.get("trust_class") != "external-worker":
            problems.append(f"{name}:supervisor_trust_class")
        if config_trust.get(name) != "external-worker":
            problems.append(f"{name}:roster_trust_class")
    if any(os.environ.get(key) for key in ("OVH_KEY", "ANTHROPIC_API_KEY")):
        problems.append("supervisor_ambient_provider_key")
    problems = sorted(set(problems))
    return Check(
        name="ovh_qwen_gateway",
        status="error" if problems else "ok",
        details=(
            "gateway ready with constrained external-worker profile(s)"
            if not problems
            else "gateway/profile check failed: " + ", ".join(problems)
        ),
        fix=(
            "run `agenttalk gateway status`; remove ambient provider keys and repair "
            "the reported install/task/ledger/trust condition"
            if problems
            else ""
        ),
        data=status,
    )


_HOST_USERS = "the supervisor and the hang watchdog of a continuous Codex wrapper use the selected host"
# How to get the exact path of a found file whose display is escaped. Both print plain strings, one per line, so a
# long value is never cut with an ellipsis (a table such as `Get-Command pwsh -All` or `Get-ChildItem Env:` is), and
# each shows only the one thing it is about: never a listing of the environment, which holds credentials.
# The expression that prints, one full path per line, every pwsh.exe on the PATH that passes the search's entry rules.
# It reads each entry exactly as the search does: PATH split on the separator; each entry trimmed of the same
# explicit set (space and tab) and then of surrounding double quotes (a quoted entry is legal on Windows); an entry
# kept only if it starts with an ASCII drive letter, a colon and a slash (the search's own rule, so empty, relative
# and network-share entries drop out); a file printed only if it exists, with Test-Path on the literal text so no
# wildcard in a folder name is expanded. It uses only cmdlets, operators and string methods, so it behaves the same
# in Constrained Language mode (which refuses calls to static .NET methods such as [IO.Path]::IsPathFullyQualified:
# the expression would run, print nothing and exit 0). Plain strings, so nothing is cut with an ellipsis. It reads
# only the PATH variable.
# Its list can be longer than the search's: the search also drops WindowsApps aliases and files on drives that are
# not fixed, and pwsh lists its own folder first; the reader finds the line that matches the path shown above.
PATH_LOOKUP = (
    "$env:PATH -split ';' | ForEach-Object { $e = $_.Trim(' ', [char]9).Trim('\"'); "
    "if ($e -cmatch '^[A-Za-z]:[\\\\/]') "
    "{ $p = Join-Path $e 'pwsh.exe'; if (Test-Path -LiteralPath $p -PathType Leaf) { $p } } }"
)


def env_root_lookup(variable: str) -> str:
    """The PowerShell expression that prints the full path of PowerShell\\7\\pwsh.exe under ONE Program Files
    variable. ``variable`` is one of the four fixed names, never a stored value; the braces let a name with
    parentheses, such as ProgramFiles(x86), be read as a variable. The value is trimmed of the same explicit set as the
    search (space and tab) and then of surrounding double quotes, so a quoted root is read as the folder it names. Only
    cmdlets and string methods, so it behaves the same in Constrained Language mode."""
    return f"Join-Path (${{env:{variable}}}.Trim(' ', [char]9).Trim('\"')) 'PowerShell\\7\\pwsh.exe'"


def _found_pwsh_fix() -> str:
    """The fix text when a PowerShell 7 file is found but none is selected, else "".

    Looks in the places `agenttalk supervise --select-pwsh` looks (its standard Program Files
    search, then the PATH hints it prints). A file-existence test only: nothing is executed, so
    the file is reported as found, never as a working install; `--select-pwsh` is what checks it.

    The rule for a found path (the safety point): it came from the machine, so it is never put in a
    command the reader is told to paste. No quoting is right in every shell (cmd.exe expands `%` even
    inside double quotes, PowerShell runs `$(...)` inside them, and an unquoted `&` starts a second
    command), and the printed-commands rule is the same: a value that is not a plain token is not
    printed in a command. A real absolute path is never a plain token, so the PATH-only text shows the
    command with a `<path>` placeholder, says in words that it is not ready to paste and why, and tells
    the reader to type the path themselves. The path is only echoed for reading, through `pc.line`
    (never able to start a line of its own); when that display differs from the real path (an unusual
    character is written as a \\uXXXX code) the text says so and says how to get the real value FOR THE SOURCE THE
    FILE CAME FROM: a PATH entry is printed in full by PATH_LOOKUP; a file under a Program Files variable is not on
    the PATH, so that one gets `env_root_lookup(variable)`, which prints only that variable's folder joined with the
    fixed place. The rule for both (security): the lookup prints plain strings, one per line, so a long value is not
    cut with an ellipsis (a table is), and it shows ONLY the one thing named: never `Get-ChildItem Env:`, which
    prints every environment variable, credentials included, into text people copy and share.
    Only a plain token is shown as a command to run."""
    try:
        for candidate in psh.program_files_candidates():
            if os.path.isfile(candidate):
                return (
                    f"PowerShell 7 found at {pc.line(candidate)}; run `agenttalk supervise --select-pwsh` "
                    f"to check and select it ({_HOST_USERS})"
                )
        path, source = next(iter(psh.path_candidate_sources()), ("", ""))
    except (OSError, ValueError):
        return ""
    if not path:
        return ""
    command, note = psh.select_pwsh_commands(path)
    if note is None:
        return f"PowerShell 7 found at {pc.line(path)}; run `{command}` to check and select it ({_HOST_USERS})"
    text = (
        f"PowerShell 7 found at {pc.line(path)}; it is checked and selected by "
        "`agenttalk supervise --select-pwsh --pwsh <path>`, where <path> is that file's full path. "
        "That line is not ready to paste: a path is not a plain token, and a character in it such as "
        "& | ^ % $ ; ( ) or a backtick would be read by your shell as part of a command, so agenttalk "
        "does not print the path for you to paste. Type the path yourself, in the quotes your shell needs "
        f"({_HOST_USERS})"
    )
    if pc.line(path) != path:
        text += (
            ". The path shown above writes an unusual character as a \\uXXXX code, so it is not the exact file name; "
        )
        if source == "PATH":
            text += f"the real path is printed in full, one per line, by `{PATH_LOOKUP}`"
        else:
            # not on the PATH, so the PATH lookup does not list it: name the one variable that found it, and print only
            # that variable's folder joined with the fixed place; never a listing of the environment
            text += (
                f"it was found under the folder named by the environment variable {source}, as "
                f"PowerShell\\7\\pwsh.exe inside that folder; this prints the full path: `{env_root_lookup(source)}`"
            )
    return text


_NA_HOST_DETAILS = (
    "N/A: no PowerShell host is selected, and no supervisor setup files or continuous Codex wrapper markers were "
    "found here. The supervisor and the hang watchdog for a continuous Codex wrapper on Windows need a selected host. "
    "Scheduled-task state was not checked."
)
_NA_HOST_FIX = (
    "If you use either feature, install PowerShell 7 if needed, then run `agenttalk supervise --select-pwsh`."
)
_SETUP_FILES_UNKNOWN = (
    "Cannot check the local supervisor or host-selection files; PowerShell host readiness is unknown.",
    "Check access to the store folder, then run agenttalk doctor again.",
)
_HEALTH_RECORDS_UNKNOWN = "Cannot check wrapper health records; PowerShell host readiness is unknown."
_HEALTH_RECORDS_FIX = "Check the team configuration and wrapper health records, then run agenttalk doctor again."
_MARKER_MAX_BYTES = 64 * 1024
# Markers of seats that are not on the roster (retired, renamed or force-removed ones leave theirs behind): the file
# name the wrapper writes, how many are read at most, and how their names are shown. See `_off_roster_marker_evidence`.
_MARKER_SUFFIX = ".health.json"
_OFF_ROSTER_MARKER_LIMIT = 256
_OFF_ROSTER = " (not on the roster)"
# What a wrapper health marker can really say (see cli.py, where the launcher sets the mode, and wrapper/run.py): the
# two wrappable CLIs, and one of four modes. Anything else is not something the wrapper wrote, so it is unknown.
_MARKER_CLIS = frozenset({"claude", "codex"})
_MARKER_MODES = frozenset({"wrapper", "wrapper-one-shot", "wrapper-loop", "lead-loop"})
# A Codex marker in one of these modes is a continuous loop: its turn watchdog is on by default for Codex and runs
# through the same wrapper drive (a managed lead loop included), and on Windows that watchdog needs a selected host.
# A one-shot or plain wrapper, and a Claude loop of either kind, need none by default.
_CODEX_LOOP_MODES = frozenset({"wrapper-loop", "lead-loop"})

# What a look at one file system entry established. "absent" ONLY when the entry is not found (FileNotFoundError): any
# other failure (access denied, a part of the path that is not a folder, an I/O error) leaves the question open.
_ABSENT, _PRESENT, _UNKNOWN = "absent", "present", "unknown"


def _is_link(info: os.stat_result) -> bool:
    """A symbolic link or, on Windows, any reparse point (a junction is one)."""
    return stat.S_ISLNK(info.st_mode) or bool(
        getattr(info, "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)
    )


def _entry_state(path: Path) -> str:
    """present (anything is there: a file, a folder, a link whose target is gone), absent (not found), or unknown."""
    try:
        os.lstat(path)
    except FileNotFoundError:
        return _ABSENT
    except (OSError, ValueError):
        return _UNKNOWN
    return _PRESENT


def _setup_entry_state(store_dir: Path, relative: str) -> str:
    """`_entry_state` of a file kept under the store folder, judged together with the folder it is in. A file that is
    not found is reliably absent only when its parent is itself reliably absent or a plain folder: under a link (it
    may be dangling), a file or a folder that cannot be looked at, "not found" says nothing about the file."""
    target = store_dir / Path(relative)
    state = _entry_state(target)
    if state != _ABSENT:
        return state
    parent = target.parent
    while True:
        try:
            info = os.lstat(parent)
        except FileNotFoundError:
            if parent == store_dir or parent == parent.parent:
                return _ABSENT
            parent = parent.parent  # a missing folder: judge the one above it, down to the store folder
            continue
        except (OSError, ValueError):
            return _UNKNOWN
        return _UNKNOWN if _is_link(info) or not stat.S_ISDIR(info.st_mode) else _ABSENT


def _wrapper_loop_evidence(store: Store) -> tuple[list[str], list[str], bool]:
    """What the roster's wrapper health markers say, as (agents with a continuous Codex wrapper marker, agents whose
    marker could not be read, whether the roster itself could not be read). A marker is advisory, so none is not proof
    that no wrapper runs; a marker that is there and cannot be read as one, or holds a value the wrapper never writes,
    is unknown, never absent. A marker with cli `codex` and mode `wrapper-loop` or `lead-loop` counts whatever its age
    or state. Other well-formed markers (a Claude loop, a Codex one-shot) need no host by default. A marker is "absent"
    only when it is not found AND the folders above it are reliably there (or reliably missing): `store.read_health_raw`
    cannot tell "missing" from "damaged", and a "not found" under a link that cannot be followed says nothing."""
    try:
        agents = store.load_config().get("agents") or []
    except (OSError, ValueError, RecursionError):  # a damaged config.json may be too deeply nested
        return [], [], True
    loops: list[str] = []
    unknown: list[str] = []
    for agent in agents:
        path = store.health_path(agent)
        state = _setup_entry_state(store.dir, str(path.relative_to(store.dir)))
        if state == _ABSENT:
            continue
        if state == _UNKNOWN:
            unknown.append(agent)
            continue
        kind = _read_marker_kind(path)
        if kind == "loop":
            loops.append(agent)
        elif kind == "unknown":
            unknown.append(agent)
    off_loops, off_unknown, listing_failed = _off_roster_marker_evidence(store, agents)
    return sorted(loops) + off_loops, sorted(unknown) + off_unknown, listing_failed


def _seat_label(name: str) -> str:
    """A seat name as shown, the "(not on the roster)" note kept apart from the name that is cleaned for display."""
    if name.endswith(_OFF_ROSTER):
        return pc.line(name[: -len(_OFF_ROSTER)]) + _OFF_ROSTER
    return pc.line(name)


def _read_marker_kind(path: Path, *, plain_file_only: bool = False) -> str:
    """"loop" (a continuous Codex wrapper), "other" (a well-formed marker that needs no host by default) or "unknown"
    (it cannot be read as a marker the wrapper wrote). With `plain_file_only`, anything but a regular file (a link, a
    folder, a device) is unknown and is never opened, so a link cannot be followed."""
    if plain_file_only:
        try:
            info = os.lstat(path)
        except (OSError, ValueError):
            return "unknown"
        if _is_link(info) or not stat.S_ISREG(info.st_mode):
            return "unknown"
    try:
        with open(path, "rb") as handle:
            raw = handle.read(_MARKER_MAX_BYTES + 1)
        marker = json.loads(raw.decode("utf-8")) if 0 < len(raw) <= _MARKER_MAX_BYTES else None
    except (OSError, ValueError, RecursionError):  # UnicodeDecodeError and json.JSONDecodeError are ValueErrors
        marker = None
    cli_name = marker.get("cli") if isinstance(marker, dict) else None
    mode = marker.get("mode") if isinstance(marker, dict) else None
    if not (isinstance(cli_name, str) and isinstance(mode, str)
            and cli_name in _MARKER_CLIS and mode in _MARKER_MODES):
        return "unknown"
    return "loop" if cli_name == "codex" and mode in _CODEX_LOOP_MODES else "other"


def _off_roster_marker_evidence(store: Store, roster: list) -> tuple[list[str], list[str], bool]:
    """The same evidence for seats that are NOT on the roster, as (loops, unknown, listing failed). Retiring, renaming
    or force-removing a seat only edits the configuration: the seat's wrapper keeps running if it was, and its
    `state/<seat>.health.json` stays, so the roster alone can say "no host needed" while a loop still needs one.
    What counts as a marker of such a seat: a file in the store's state folder named exactly
    `<safe agent name>.health.json` (the name the wrapper writes, as `validate_agent_name` judges it, so a temporary
    file, a lock or any other name is ignored), whose seat is not on the roster (compared without regard to case), read
    by the same rules as a roster marker and, on top of them, only as a regular file (a link or folder there is
    "unknown", never followed). Names come back with " (not on the roster)" after them. More than
    `_OFF_ROSTER_MARKER_LIMIT` of them, or a state folder that cannot be listed, is a failed listing: it is not known
    that none of them is a loop."""
    try:
        info = os.lstat(store.state_dir)
    except FileNotFoundError:
        return [], [], False
    except (OSError, ValueError):
        return [], [], True
    if _is_link(info) or not stat.S_ISDIR(info.st_mode):
        return [], [], True
    on_roster = {str(name).casefold() for name in roster}
    seats: list[str] = []
    try:
        with os.scandir(store.state_dir) as entries:
            for entry in entries:
                if not entry.name.endswith(_MARKER_SUFFIX):
                    continue
                seat = entry.name[: -len(_MARKER_SUFFIX)]
                try:
                    validate_agent_name(seat)
                except ValueError:
                    continue  # not a name the wrapper could have written a marker for
                if seat.casefold() in on_roster:
                    continue
                seats.append(seat)
                if len(seats) > _OFF_ROSTER_MARKER_LIMIT:
                    return [], [], True
    except (OSError, ValueError):
        return [], [], True
    loops: list[str] = []
    unknown: list[str] = []
    for seat in sorted(seats):
        kind = _read_marker_kind(store.health_path(seat), plain_file_only=True)
        if kind == "loop":
            loops.append(seat + _OFF_ROSTER)
        elif kind == "unknown":
            unknown.append(seat + _OFF_ROSTER)
    return loops, unknown, False


def _host_unknown_check(details: str, fix: str) -> Check:
    return Check(
        name="powershell_host",
        status="error",
        details=details,
        fix=fix,
        data={"status": "error", "task_status": "unknown"},
    )


def _check_powershell_host(store: Store) -> Check:
    if not sys.platform.startswith("win"):
        return Check(
            name="powershell_host",
            status="ok",
            details="N/A: generated PowerShell supervisor and Scheduled Tasks are Windows-only",
            data={"status": "n/a", "task_status": "n/a"},
        )
    codex_loops: list[str] = []
    try:
        config_state = _setup_entry_state(store.dir, store.config_path.name)
        if config_state == _UNKNOWN:
            return _host_unknown_check(*_SETUP_FILES_UNKNOWN)
        if config_state == _PRESENT:
            # An initialized store: the selection, the setup files and the markers are looked at under the selection
            # lock, and the selection is read in the same hold (never `read_selected_host`, which takes the lock again).
            with store._powershell_selection_lock():
                early = _powershell_host_without_selection(store, initialized=True)
                if isinstance(early, Check):
                    return early
                codex_loops = early
                record = supervisor_lifecycle.read_selected_host_locked(store)
        else:
            # A diagnostic must not create a store just to lock an absent selection.
            early = _powershell_host_without_selection(store, initialized=False)
            if isinstance(early, Check):
                return early
            codex_loops = early
            record = supervisor_lifecycle.read_selected_host_locked(store)
    except NoHardLinks:
        return Check(name="powershell_host", status="warn", details="not checked: see the hard_links finding")
    except TimeoutError as exc:
        return _host_unknown_check(str(exc), "Run agenttalk doctor again when the lock is free.")
    except (OSError, supervisor_lifecycle.SupervisorLifecycleError) as exc:
        message = str(exc)
        fix = psh.INSTALL_REMEDIATION
        found_fix = _found_pwsh_fix()
        if found_fix:
            # A PowerShell 7 file is already there; "install it" would send the reader the wrong way.
            fix = found_fix
            message = message.removesuffix(f"; {psh.INSTALL_REMEDIATION}")
        loops = ""
        if codex_loops:
            names = ", ".join(_seat_label(name) for name in codex_loops)
            loops = f". A continuous Codex wrapper ran here for: {names}. Its hang watchdog needs a selected host"
            if any(name.endswith(_OFF_ROSTER) for name in codex_loops):
                # Retiring, renaming or removing a seat neither stops its wrapper nor removes its marker, and nothing
                # else removes a marker: it stays after the wrapper has ended. A marker is advisory, and a wrapper that
                # still runs writes its marker again, so removing it is safe once no wrapper runs for that seat.
                loops += (". A seat that is not on the roster keeps its marker file after it is retired, renamed or "
                          "removed, and its wrapper may still be running")
                fix += (". If no wrapper runs for that seat any more, remove its marker file, "
                        "state/<seat>.health.json in the store folder (a wrapper that is still running writes it "
                        "again, but health writes are best effort and can be delayed), then run agenttalk doctor "
                        "again")
        return Check(
            name="powershell_host",
            status="error",
            details=f"{psh.HANG_EFFECT} because {message}{loops}. Task status UNKNOWN",
            fix=fix,
            data={"status": "error", "task_status": "unknown"},
        )
    warning = record.get("_warning")
    public = psh.selection_public_view(record)
    task = _inspect_selected_task(store, record)
    public.update({
        "age_seconds": record.get("_age_seconds"),
        "warning": warning,
        "task_status": task["status"],
        "task": task,
    })
    task_error = task["status"] not in {"not_configured", "ok"}
    task_name = str(record.get("task_name") or "agenttalk-supervisor")
    fix = ""
    if task["status"] == "orphan":
        names = ", ".join(repr(item["name"]) for item in task.get("tasks", []))
        fix = (
            f"stop and uninstall orphan Scheduled Task binding(s) {names} before "
            "installing or starting the recorded binding"
        )
    elif task_error:
        fix = sup.task_recovery_remediation(store, str(record["path"]), task_name)
    elif warning:
        fix = pc.cmd(
            "agenttalk supervise --select-pwsh --pwsh {p}", p=str(record["path"]),
            shown_limit=pc.PATH_SHOWN_MAX_CHARACTERS, source="is on the details line of this check",
        )
    return Check(
        name="powershell_host",
        status="error" if task_error else ("warn" if warning else "ok"),
        details=(
            f"{pc.line(str(record['path']))} ({record['source']}, {record['edition']} "
            f"{record['_version'].display}, age={record['_age_seconds']:.0f}s)"
            + (f"; {warning}" if warning else "")
            + (f"; task {task['status']}: {task.get('detail', '')}" if task_error else "")
        ),
        fix=fix,
        data=public,
    )


def _powershell_host_without_selection(store: Store, *, initialized: bool) -> Check | list[str]:
    """The part of the host check that decides whether "no host is selected" is a problem at all.

    Returns a finished Check (N/A, or an error because something could not be established), or the list of agents with a
    continuous Codex wrapper marker (empty unless the selection is absent and such markers exist) for the caller to
    explain in the missing-host error. Only a selection that is reliably absent can lead to N/A; a selection that is
    there (valid or not) goes to the existing reader, and so does an absent one next to a footprint. The scheduled
    task is never asked about here: it is external state that local files cannot rule out, so it stays unknown."""
    selection = _setup_entry_state(store.dir, supervisor_lifecycle.selection_path(store).name)
    if selection == _UNKNOWN:
        return _host_unknown_check(*_SETUP_FILES_UNKNOWN)
    if selection == _PRESENT:
        return []
    setup = [
        _setup_entry_state(store.dir, relative) for relative in ("supervisor.json", *sup.ARTIFACT_RELATIVE_PATHS)
    ]
    if _UNKNOWN in setup:
        return _host_unknown_check(*_SETUP_FILES_UNKNOWN)
    if _PRESENT in setup:
        return []  # a supervisor was set up here: the missing host is the error it always was
    if initialized:
        loops, unknown, roster_unknown = _wrapper_loop_evidence(store)
    else:
        # No config.json, so no roster to read the markers of. A store folder with state in it but no config is half
        # made: what its markers say cannot be found out. No store folder at all is the plain "nothing set up" case.
        state = _setup_entry_state(store.dir, store.state_dir.name)
        loops, unknown, roster_unknown = [], [], state != _ABSENT
    if loops:
        return loops
    if roster_unknown or unknown:
        affected = ""
        if unknown:
            affected = " Affected: " + ", ".join(_seat_label(name) for name in unknown) + "."
        return _host_unknown_check(f"{_HEALTH_RECORDS_UNKNOWN}{affected}", _HEALTH_RECORDS_FIX)
    # The plain doctor output prints a fix only for a check that is not ok, so on this N/A line the optional next step
    # (and the found-file advice) is in the `--json` output only; the details line carries the explanation itself.
    return Check(
        name="powershell_host",
        status="ok",
        details=_NA_HOST_DETAILS,
        fix=_found_pwsh_fix() or _NA_HOST_FIX,
        data={"status": "n/a", "task_status": "unknown"},
    )


def _parse_task_query(stdout: str) -> list[dict]:
    rows = [
        line[len(_TASK_QUERY_SENTINEL):]
        for line in stdout.splitlines()
        if line.startswith(_TASK_QUERY_SENTINEL)
    ]
    if len(rows) != 1:
        raise ValueError("task query did not emit exactly one sentinel record")
    value = json.loads(rows[0])
    if not isinstance(value, dict) or set(value) != {"sentinel", "tasks"}:
        raise ValueError("task query schema mismatch")
    if value.get("sentinel") != "agenttalk-task-query-v1":
        raise ValueError("task query sentinel mismatch")
    tasks = value.get("tasks")
    if not isinstance(tasks, list):
        raise ValueError("task query tasks must be an array")
    for task in tasks:
        if not isinstance(task, dict) or set(task) != {"name", "path", "state", "actions"}:
            raise ValueError("task query task schema mismatch")
        if any(not isinstance(task.get(key), str) for key in ("name", "path", "state")):
            raise ValueError("task query task fields must be strings")
        actions = task.get("actions")
        if not isinstance(actions, list):
            raise ValueError("task query actions must be an array")
        for action in actions:
            if not isinstance(action, dict) or set(action) != {
                "execute", "arguments", "working_directory"
            }:
                raise ValueError("task query action schema mismatch")
            if any(not isinstance(action.get(key), str) for key in action):
                raise ValueError("task query action fields must be strings")
    return tasks


def _inspect_selected_task(
    store: Store,
    record: dict,
    *,
    runner=subprocess.run,
) -> dict:
    task_name = record.get("task_name")
    env = os.environ.copy()
    env["POWERSHELL_UPDATECHECK"] = "Off"
    try:
        with supervisor_lifecycle.selected_host_for_spawn(store) as current:
            if (
                current["selection_revision"] != record["selection_revision"]
                or current["selection_fingerprint"] != record["selection_fingerprint"]
            ):
                raise ValueError("selection changed before task query")
            completed = runner(  # noqa: S603  # nosec B603
                [str(current["path"]), "-NoLogo", "-NoProfile", "-NonInteractive",
                 "-Command", _TASK_QUERY_COMMAND],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=5.0,
                check=False,
                env=env,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        if completed.returncode != 0:
            raise ValueError(f"selected-host task query exited {completed.returncode}")
        tasks = _parse_task_query(completed.stdout or "")
    except (OSError, ValueError, subprocess.SubprocessError,
            supervisor_lifecycle.SupervisorLifecycleError) as exc:
        return {"status": "unknown", "detail": str(exc)}
    supervisor_path = store.dir / "supervisor.ps1"

    def targets_checkout(task: dict) -> bool:
        for action in task["actions"]:
            match = _TASK_FILE_ARGUMENT_RE.search(action["arguments"])
            if match is None:
                continue
            file_arg = next((value for value in match.groups() if value is not None), "")
            if psh.normalized_path_key(file_arg) == psh.normalized_path_key(supervisor_path):
                return True
        return False

    targeted = [task for task in tasks if targets_checkout(task)]
    orphans = [
        task for task in targeted
        if not isinstance(task_name, str) or not task_name or task["name"] != task_name
    ]
    if orphans:
        names = ", ".join(repr(task["name"]) for task in orphans)
        return {
            "status": "orphan",
            "detail": f"task binding(s) {names} also target this checkout",
            "tasks": orphans,
        }
    if not isinstance(task_name, str) or not task_name:
        return {"status": "not_configured", "detail": "no task binding is recorded"}
    named = [task for task in tasks if task["name"] == task_name]
    if not named:
        return {"status": "missing", "detail": f"recorded task {task_name!r} is absent"}
    if len(named) != 1:
        return {
            "status": "ambiguous",
            "detail": f"{len(named)} tasks match recorded name {task_name!r}",
            "tasks": named,
        }
    task = named[0]
    actions = task["actions"]
    if len(actions) != 1:
        return {
            "status": "mismatch",
            "detail": f"registered task has {len(actions)} actions; expected exactly one",
            "task": task,
        }
    action = actions[0]
    expected = sup.expected_task_action(store)
    mismatches: list[str] = []
    if psh.normalized_path_key(action["execute"]) != psh.normalized_path_key(str(record["path"])):
        mismatches.append("Execute")
    if action["arguments"] != expected["arguments"]:
        mismatches.append("Arguments")
    if psh.normalized_path_key(action["working_directory"]) != psh.normalized_path_key(
        expected["working_directory"]
    ):
        mismatches.append("WorkingDirectory")
    if task["name"] != task_name:
        mismatches.append("TaskName")
    if mismatches:
        return {
            "status": "mismatch",
            "detail": "registered task fields differ: " + ", ".join(mismatches),
            "task": task,
        }
    return {"status": "ok", "detail": f"{task_name} is {task['state']}", "task": task}


def _check_powershell_artifacts(store: Store) -> Check | None:
    if not any((store.dir / Path(relative)).exists() for relative in sup.ARTIFACT_RELATIVE_PATHS):
        return None
    result = sup.inspect_artifact_bundle(store)
    if result["ok"]:
        marker = next(iter(result["markers"].values()), {})
        return Check(
            name="powershell_artifacts",
            status="ok",
            details=(
                "all four generated artifacts match schema/generation/content "
                f"({marker.get('generator_generation', 'unknown')})"
            ),
            data=result,
        )
    return Check(
        name="powershell_artifacts",
        status="error",
        details="generated PowerShell artifacts are stale or mixed: " + "; ".join(result["errors"]),
        fix=psh.REFRESH_REMEDIATION,
        data=result,
    )


def _check_coordination_stalls(store: Store) -> Check | None:
    """Surface explicit-edge stalls and malformed observational evidence."""
    try:
        from agenttalk import coordination_stall

        snapshot = coordination_stall.build_snapshot(store)
    except Exception as exc:  # noqa: BLE001 - doctor never crashes
        return Check(
            name="coordination_stall",
            status="warn",
            details=f"coordination stall evidence could not be read: {exc}",
            fix="Inspect .agenttalk/state coordination records.",
        )
    items = snapshot.get("items") or []
    diagnostics = snapshot.get("diagnostics") or []
    if not items and not diagnostics:
        return None
    details = [
        str(item.get("reason"))
        for item in items
        if isinstance(item, dict) and item.get("reason")
    ]
    details.extend(
        f"invalid coordination evidence: {row.get('code', 'unknown')}"
        for row in diagnostics
        if isinstance(row, dict)
    )
    actions = [
        str(item.get("action"))
        for item in items
        if isinstance(item, dict) and item.get("action")
    ]
    return Check(
        name="coordination_stall",
        status="warn",
        details="; ".join(details),
        fix=actions[0] if actions else "Inspect .agenttalk/state coordination records.",
        data=snapshot,
    )


def _check_lead_unarmed(store) -> Check | None:
    """Surface a lead-loop identity not armed to consume its team mailbox.

    MANAGED identities (managed_lead_loop = the wrapped controller) MUST be
    continuously armed: NOT armed is an ERROR - the controller is down and team
    messages pile up unhandled. armed = a present managed lease that is NOT stealable
    (the exact complement of the steal predicate), i.e. NOT confirmed-dead AND NOT
    (EXPIRED *and* heartbeat-stale). The failure cases are: no lease, a CONFIRMED-dead
    owner, or a lease that is expired AND heartbeat-stale. An UNKNOWN-liveness owner
    (uncertain probe) is NOT confirmed-dead, so it is treated as probably-alive and is
    ARMED within TTL (WP1: only a definitive dead signal unarms on liveness). NOTE:
    neither expiry NOR a lapsed heartbeat ALONE is an error - an expired-but-
    heartbeating lease and a within-TTL lease whose heartbeat merely lapsed (a long
    healthy turn) are both still ARMED; only the BOTH-stale case is a genuinely down
    controller. The heartbeat window is the agent's resolved threshold (the supervisor
    stuck_after for a wrapped agent via lead_loop_runtime.resolve_timing, else the
    120s store default), so a wrapped controller is judged against its OWN window.
    LEGACY identities (a manual role=lead / operator_facing
    liaison that is NOT managed) get a NON-GATING WARN, and only when they have OPEN
    team work AND are not currently live (no fresh heartbeat or waiter). The legacy
    path is best-effort: a free-form liaison that does not run the heartbeat hook
    writes no heartbeat, so this can over-warn - hence WARN, never ERROR, so it never
    false-blocks a busy liaison. Absent (None) when there is nothing to flag."""
    import time as _time
    from . import lead_loop_runtime as _llr
    from . import threads as _th
    try:
        cfg = store.load_config()
    except Exception:  # noqa: BLE001 - doctor never crashes
        return None
    roster = cfg.get("agents", []) or []
    roles = cfg.get("roles", {}) or {}
    liaison = store.operator_facing()
    now = _time.time()
    # Resolve the lead-loop heartbeat window from supervisor.json (if present) so a
    # WRAPPED managed agent is judged against its supervisor stuck threshold, not the
    # 120s store default - else doctor would false-ERROR a within-window wrapped
    # controller before the supervisor (or a duplicate) would call it stuck (WP1).
    sup_cfg: dict = {}
    try:
        _sp = store.dir / "supervisor.json"
        if _sp.exists():
            _data = json.loads(_sp.read_text(encoding="utf-8-sig"))
            sup_cfg = _data if isinstance(_data, dict) else {}
    except (ValueError, OSError):
        sup_cfg = {}
    errors: list[str] = []
    warns: list[str] = []
    data: dict = {"managed": [], "legacy": []}

    def _open_work(a: str) -> int:
        try:
            closed = {rid: e.get("closed_through") for rid, e in store.read_threadstate(a).items()
                      if isinstance(e, dict) and e.get("closed") is True}
            ths = _th.derive_threads(store.valid_messages(), agent=a,
                                     cursor=store.cursor_unknown(a)[0] or "",
                                     closed_rids=closed,
                                     retired=set(store.retired_agents()))
        except Exception:  # noqa: BLE001 - best-effort; never crash doctor
            return 0
        return sum(1 for t in ths if getattr(t, "state", None) in _th.ACTIONABLE_STATES)

    for a in roster:
        if store.is_managed_lead_loop(a):
            hsa = _llr.resolve_timing(
                store, a, supervisor_config=sup_cfg or None)["heartbeat_stale_after"]
            st = store.lead_loop_state(a, now=now, heartbeat_stale_after=hsa)
            data["managed"].append({"agent": a, "armed": st["armed"], "reason": st["reason"]})
            if not st["armed"]:
                errors.append(f"{a}: managed lead-loop NOT armed ({st['reason']})")
            continue
        is_lead = isinstance(roles.get(a), str) and roles[a].casefold() == "lead"
        if not (is_lead or a == liaison):
            continue
        if store.agent_active(a, now=now):
            continue  # fresh heartbeat or fresh waiter -> live, do not warn
        open_work = _open_work(a)
        if open_work:
            warns.append(f"{a}: legacy lead/liaison looks un-armed with {open_work} open "
                         f"actionable thread(s) (no fresh heartbeat or waiter)")
            data["legacy"].append({"agent": a, "open_work": open_work})
    if not errors and not warns:
        return None
    return Check(
        name="lead_loop",
        status="error" if errors else "warn",
        details="; ".join(errors + warns),
        fix=("A MANAGED lead-loop must be running its wrapped controller (it owns the "
             "mailbox via a renewable lease) - start/restart it, then check "
             "`agenttalk managed-lead-loop list` + `agenttalk status`. A LEGACY "
             "lead/liaison warning is advisory: run the heartbeat hook so armed-vs-idle "
             "is distinguishable, or migrate it to a managed lead-loop."),
        data=data)


def _check_task_kind_availability(store: Store) -> Check | None:
    """(#163) WARN when nobody in the roster can send a `task` right now -
    zero or 2+ leads (ambiguous - see ``Store.sole_lead()``'s own
    fail-closed doc) AND no ``operator_facing`` liaison. ``agenttalk task``
    already reports this at the point of use with a clear message
    (reviewer-3's non-blocking note); doctor surfaces it ambiently too, so
    it is visible before anyone tries to send one. Absent when a lead or
    liaison exists, or the roster is empty."""
    try:
        cfg = store.load_config()
    except Exception:  # noqa: BLE001 - doctor never crashes
        return None
    roster = cfg.get("agents", []) or []
    if not roster:
        return None
    if store.sole_lead() is not None or store.operator_facing() is not None:
        return None
    roles = cfg.get("roles") or {}
    lead_count = sum(1 for a in roster
                     if isinstance(roles.get(a), str) and roles[a].casefold() == "lead")
    reason = (f"{lead_count} agents hold role=lead (ambiguous)" if lead_count > 1
             else "no agent holds role=lead")
    return Check(
        name="task_kind_availability",
        status="warn",
        details=f"no agent can send a `task` work order right now - {reason}, and no "
                f"operator_facing liaison is configured.",
        fix="`agenttalk roster set-role <agent> lead` or "
            "`agenttalk roster set-operator-facing <agent>`.",
    )


# (#163) task threads open-outbound/reply-waiting past this age are treated
# as unanswered for `_check_declined_lead_tasks` - the failure mode the
# issue was opened over (a work order neither accepted, declined, nor done,
# with nothing structured recording that it was ever seen). Deliberately
# the SAME number as the composing-extension cap (cli._COMPOSING_MAX_EXTEND
# _SECONDS) and store.COMPOSING_INTENT_STALE_SECONDS: if a genuinely-working
# assignee could not have held a waiter open past this horizon via
# `composing` pings, a task should not look silently fine past it either.
_STALE_TASK_SECONDS = 1800.0


def _check_declined_lead_tasks(store: Store) -> Check | None:
    """(#163) Surface task-response outcomes doctor could not see at all
    before this kind existed.

    ``declined`` is informational (WARN, not ERROR) - an assignee said no
    with a reason, the system working as designed. A `task` thread with NO
    `task-response` past ``_STALE_TASK_SECONDS`` is the actual failure mode
    #163 was opened over (ERROR): neither accepted, declined, nor done -
    and worth naming plainly, the two codex refusals that opened this issue
    were plain PROSE in an ordinary reply, invisible to any structured scan
    like this one; this check is what a `task-response` contract makes
    possible going forward, not a retroactive fix for messages that predate
    it. Absent when there is nothing to report."""
    from . import threads as _th
    try:
        messages = store.valid_messages()
        roster = store.load_config().get("agents", []) or []
    except Exception:  # noqa: BLE001 - doctor never crashes
        return None
    declined = [
        {
            "request_id": (m.meta or {}).get("request_id"),
            "from": m.sender,
            "to": m.recipient,
            "reason": (m.meta or {}).get("reason"),
        }
        for m in messages
        if m.kind == "task-response" and (m.meta or {}).get("status") == "declined"
    ]
    stale: list[dict] = []
    seen_rids: set[str] = set()
    for a in roster:
        try:
            closed = {rid: e.get("closed_through") for rid, e in store.read_threadstate(a).items()
                     if isinstance(e, dict) and e.get("closed") is True}
            ths = _th.derive_threads(
                messages, agent=a, cursor=store.cursor_unknown(a)[0] or "",
                closed_rids=closed, retired=set(store.retired_agents()))
        except Exception:  # noqa: BLE001, S112  # nosec - best-effort; never crash doctor
            continue
        for t in ths:
            if (t.opener_kind == "task" and t.role == "opener"
                    and t.state in ("open-outbound", "reply-waiting")
                    and t.request_id not in seen_rids
                    and (t.age_seconds or 0.0) >= _STALE_TASK_SECONDS):
                seen_rids.add(t.request_id)
                stale.append({"request_id": t.request_id, "from": a, "to": t.peer,
                             "age_seconds": round(t.age_seconds or 0.0, 1)})
    if not declined and not stale:
        return None
    details = []
    if stale:
        details.append(
            f"{len(stale)} task(s) unanswered past {_STALE_TASK_SECONDS:.0f}s - "
            f"neither accepted, declined, nor done")
    if declined:
        details.append(f"{len(declined)} task(s) declined")
    return Check(
        name="declined_lead_tasks",
        status="error" if stale else "warn",
        details="; ".join(details),
        fix="Review stale task threads via `agenttalk threads` - a silent "
            "non-response to a lead task is the exact failure #163 was "
            "opened to catch.",
        data={"stale": stale, "declined": declined},
    )


def _check_dead_letter_escalations(store) -> Check | None:
    """LOUD signal for a high-attempt backstop escalation that did NOT route (no
    operator_facing/sole_lead resolved). A known-infra message NEVER auto-dead-letters, so
    without this it could loop under backoff forever with no operator-visible signal
    (codex P2 / lead F2). Absent unless such a record exists."""
    try:
        unrouted = store.list_unrouted_escalations()
    except Exception as e:  # noqa: BLE001 - doctor never crashes
        return Check(name="dead_letter_escalation", status="warn",
                     details=f"could not scan attempt ledgers: {e}")
    if not unrouted:
        return None
    summary = "; ".join(f"{pc.meta_text(u['agent'])}/{pc.meta_text(u['message_id'])} "
                        f"(class={u.get('last_failure_class')}, attempts={u.get('attempts')})"
                        for u in unrouted[:5])
    return Check(
        name="dead_letter_escalation", status="error",
        details=(f"{len(unrouted)} message(s) hit the dead-letter escalation backstop but "
                 f"the operator notice could NOT route (no operator_facing liaison and no "
                 f"sole lead) - a stuck/infra message is retrying with no operator signal. "
                 f"{summary}"),
        fix=("Set a liaison (`agenttalk roster --set-operator-facing <agent>`) or a single "
             "role=lead so the wrapper's dead-letter escalation reaches the operator."),
        data={"unrouted": unrouted})


def _check_turn_journal(store) -> Check | None:
    """What the optional turn journal is doing per wrapped agent. Absent unless the
    project has a journal folder. WARN when a live writer stopped responding or a
    start failed; never errors, never crashes doctor."""
    try:
        from agenttalk import turn_events as _te
        from agenttalk import wrapper_runtime as _wr

        problem = _te.turn_events_dir_problem()
        in_use = _te.journal_in_use(store.root)
        labels: dict[str, str] = {}
        for agent in store.load_config().get("agents") or []:
            marker = store.read_health_raw(agent)
            mode = marker.get("mode") if isinstance(marker, dict) else None
            if not isinstance(mode, str):
                continue
            runtime = _wr.read_runtime(store.state_dir, agent)
            record = runtime.get("record") if runtime.get("status") == _wr.STATUS_VALID else None
            label = _te.status_label(
                store.root,
                agent,
                health_mode=mode,
                runtime_record=record,
                health_warnings=marker.get("warnings") if isinstance(marker.get("warnings"), list) else None,
            )
            if label in ("off (start_failed)", "off (start_timeout)") or (
                in_use and (label != _te.LABEL_OFF or _te.newest_status(
                    _te.default_turn_events_root(store.root) / agent
                ))
            ):
                labels[agent] = label
    except Exception as e:  # noqa: BLE001 - doctor never crashes
        return Check(name="turn_journal", status="warn",
                     details=f"could not read the turn journal status: {type(e).__name__}")
    if not labels and not problem:
        return None
    worrying = {a: v for a, v in labels.items()
                if v == _te.LABEL_NOT_RESPONDING or v in ("off (start_failed)", "off (start_timeout)")}
    details = "; ".join(f"{a}: {v}" for a, v in sorted(labels.items()))
    if problem:
        details = "; ".join(part for part in (problem, details) if part)
    return Check(name="turn_journal", status="warn" if worrying or problem else "ok",
                 details=details,
                 fix=("a journal that did not start means turns were not observed; "
                      "see `agenttalk status`, then restart the wrapper") if worrying else "",
                 data={"agents": labels})


def _check_thread_states(store: Store) -> Check | None:
    """A seat's thread-state file that is there but cannot be read whole (#1165). A close by hand that needs it waits
    until it can. Reported only, never repaired; absent when every such file reads whole or is missing."""
    try:
        damaged = [agent for agent in store.load_config().get("agents") or []
                   if isinstance(agent, str) and store._threadstate_or_none(agent) is None]
    except Exception as e:  # noqa: BLE001 - doctor never crashes
        return Check(name="thread_state", status="warn",
                     details=f"could not check the thread-state files: {type(e).__name__}")
    if not damaged:
        return None
    return Check(name="thread_state", status="warn",
                 details="; ".join(f"{pc.line(agent)}: {pc.line(store.threadstate_shown_path(agent))} cannot be read "
                                   "whole, so a close by hand on its threads waits" for agent in damaged),
                 fix="if no command is writing it right now, restore that file from a copy or remove it "
                     "(removing it reopens that seat's closed threads)",
                 data={"agents": damaged})


def _check_attention_dispositions(store) -> Check | None:
    """Surface torn/invalid lines in the attention disposition log (0.56.0). WARN-only and
    additive (absent when the log is clean or missing): a torn line is skipped by the
    fail-safe reader and never hides an active item, but the operator should know the log
    has damage. Never errors/crashes doctor."""
    try:
        from agenttalk import attention as _attn
        _valid, problems = _attn.read_dispositions(store)
    except Exception as e:  # noqa: BLE001 - doctor never crashes
        return Check(name="attention_dispositions", status="warn",
                     details=f"could not read the attention disposition log: {e}")
    if not problems:
        return None
    sample = "; ".join(f"line {p.get('line')}: {p.get('error')}" for p in problems[:3])
    return Check(name="attention_dispositions", status="warn",
                 details=f"{len(problems)} torn/invalid disposition line(s) (skipped, never "
                         f"hide an active item): {sample}",
                 fix="inspect .agenttalk/attention/dispositions.jsonl; the log is append-only "
                     "+ skip-invalid, so a torn tail is safe but worth noting",
                 data={"problems": problems})


def _check_reply_refused(store) -> Check | None:
    """Warn about answers not confirmed as sent. Report an error if a sender has nobody else to notify."""
    try:
        from agenttalk import reply_refusals
        items = reply_refusals.list_reply_refusals(store)
    except Exception as e:  # noqa: BLE001 - doctor never crashes
        return Check(name="reply_refused", status="warn",
                     details=f"could not scan the reply-refusals sink: {e}")
    unresolved = [
        m for m in items
        if not reply_refusals.is_resolved(store, m.get("_agent"), m.get("original_message_id"))
    ]
    if not unresolved:
        return None
    n = len(unresolved)
    summary = "; ".join(
        f"{pc.meta_text(m.get('_agent'))}/{pc.meta_text(m.get('original_message_id'))} "
        f"(reason={pc.line(str(m.get('reason') or '')[:40])})" for m in unresolved[:5])
    target = store.operator_facing() or store.sole_lead()
    details = f"{n} answer(s) not confirmed as sent. The saved copies are available for review."
    data = {"count": n, "messages": unresolved}
    if any(not store.stopped_agent_notice_recipient(m.get("_agent")) for m in unresolved):  # the sender's rule
        why = ("No liaison or sole lead is set to receive the notice." if target is None
               else f"{target} cannot notify itself. No other recipient is set.")
        return Check(
            name="reply_refused", status="error",
            details=f"{details} {why} {summary}",
            fix=("Choose a different liaison with `agenttalk roster set-operator-facing <other-agent>`, "
                 "then review `agenttalk reply-refusal list`."),
            data=data)
    return Check(
        name="reply_refused", status="warn",
        details=f"{details} {summary}",
        fix="Review with `agenttalk reply-refusal list`; `reply-refusal show --agent A "
            "--id ID` for the reason, draft path and a re-publish recipe; "
            "`reply-refusal resolve --reason ...` once handled to quiet this warning.",
        data=data)


def _drop_resolved_dead_letters(store, items: list) -> list:
    """Filter out operator-RESOLVED dead-letters (0.56.0). The central disposition log is
    authoritative. Fail-safe: any read/parse error returns the list UNCHANGED (treat all as
    unresolved) so resolved-awareness can never hide a real dead-letter or crash doctor."""
    try:
        from agenttalk import attention as _attn
        folded = _attn.fold_dispositions(_attn.read_dispositions(store)[0])
        resolved = {
            tuple(iid.split(":", 2)[1:]) for iid, fams in folded.items()
            if iid.startswith(_attn.SOURCE_DEAD_LETTER + ":")
            and fams.get("dead_letter_resolution", {}).get("action")
            == _attn.ACTION_RESOLVE_DEAD_LETTER
        }
    except Exception:  # noqa: BLE001 - resolved-awareness must never crash doctor
        return items
    return [m for m in items
            if (m.get("agent"), m.get("message_id")) not in resolved]


def _check_invalid_requests(store) -> Check | None:
    """Damaged dashboard requests that were put aside; absent when there are none (#1311)."""
    folder = store.control_audit_dir / "intents-invalid"
    n = sum(1 for p in folder.glob("*.json") if not p.name.endswith(".meta.json"))
    if not n:
        return None
    return Check(name="invalid_requests", status="warn",
                 details=f"{n} damaged dashboard request file(s) lie in {folder}",
                 fix="Open them if you want to know what they were, then delete them.")


def _check_dead_letter(store) -> Check | None:
    """Surface dead-lettered (poison) messages; absent when there are none. WARN that
    valid messages were dropped (recoverable via `dead-letter list/requeue`), and go to
    a LOUD ERROR when dead-letters exist but NO escalation target resolves
    (operator_facing / sole_lead both unset) - the operator notice could not route, so
    the only signal must not be a silent count."""
    try:
        raw_n = store.dead_lettered_count()
    except Exception as e:  # noqa: BLE001 - doctor never crashes
        return Check(name="dead_letter", status="warn",
                     details=f"could not scan dead-letter sink: {e}")
    if not raw_n:
        return None
    items: list = []
    list_ok = True
    try:
        items = store.list_dead_letters()
    except Exception:  # noqa: BLE001
        list_ok = False
        items = []
    if list_ok:
        # Resolved-aware (0.56.0): an operator-RESOLVED dead-letter is no longer nagged.
        # Central disposition log is authoritative; fail-safe (a read error keeps all items).
        items = _drop_resolved_dead_letters(store, items)
        if not items:
            return None       # nothing unresolved left to nag about
        n = len(items)
    else:
        n = raw_n             # unreadable sink -> LOUD path below with the raw count
    summary = "; ".join(
        f"{pc.meta_text(m.get('agent'))}/{pc.meta_text(m.get('message_id'))} "
        f"(class={pc.meta_text(m.get('class'))}, attempts={m.get('attempts')})" for m in items[:5])
    target = store.operator_facing() or store.sole_lead()
    # Mirror the notifier's reachability (cli._dead_letter_notifier): an agent CANNOT escalate
    # to ITSELF, so a dead-lettering agent that is the only resolvable target gets a notice
    # that never routes - a SILENT disposal. Go LOUD when no target resolves at all OR when
    # any agent in the sink could only "escalate" to itself (lead C5, no-silent-disposal).
    dl_agents = sorted({m.get("agent") for m in items if m.get("agent")})
    self_only = [a for a in dl_agents if target == a]
    # If the sink has dead-letters but we could NOT enumerate them (list raised -> items=[]),
    # we cannot verify any of them routed - fail LOUD rather than infer a benign WARN (a silent
    # disposal we just can't see is still a silent disposal). C5/verify P1.
    unreadable = bool(n) and not items
    data = {"count": n, "messages": items}
    if target is None or self_only or unreadable:
        if target is None:
            why = ("NO escalation target resolves (no operator_facing liaison and no sole "
                   "lead) - the dead-letter notice cannot route.")
        elif self_only:
            why = (f"the only escalation target ({target}) is the dead-lettering agent "
                   f"itself for {', '.join(self_only)} - an agent cannot escalate to itself, "
                   "so the notice does not route.")
        else:
            why = ("the dead-letter sink could not be enumerated to verify the operator "
                   "notices routed (the list read failed) - routing is unverifiable.")
        return Check(
            name="dead_letter", status="error",
            details=(f"{n} dead-lettered poison message(s) but {why} " + summary),
            fix=("Set a DIFFERENT liaison (`agenttalk roster --set-operator-facing "
                 "<other-agent>`) or add a second non-disposing lead, then review "
                 "`agenttalk dead-letter list`."),
            data=data)
    return Check(
        name="dead_letter", status="warn",
        details=(f"{n} dead-lettered poison message(s) (valid messages the model could "
                 f"not process; moved out of the inbox, recoverable). {summary}"),
        fix="Review with `agenttalk dead-letter list`; recover with `dead-letter requeue` "
            "(re-injects a fresh copy but keeps the original here), then `dead-letter resolve "
            "--reason ...` once handled to quiet this warning.",
        data=data)


KNOWLEDGE_PROBLEMS_SHOWN = 5


_COMMAND_SAFE_MARKS = frozenset(" -_./:\\~+@,=")


def full_list_hint(root: Path | str) -> str:
    """Where the whole ledger-problem list is: the doctor's JSON, whose `knowledge_notes` check holds
    every problem in `data.problems`, for the store it was read from.

    The root is never put inside a command line, whatever it holds (#727: a folder is not a plain token, and no
    quoting is right in every shell and launcher; PowerShell reads U+2018, U+2019, U+201A and U+201B as quotes
    too), so the root is named in prose,
    with every character outside the allowed set, and every backslash, written as a code that cannot be
    run: \\u and four hex digits, or \\U and eight hex digits above U+FFFF. Every backslash in the
    printed name starts such a code, so two different roots never print the same text and the name
    can be read back exactly. Both forms name the project, whether it was chosen with --root,
    AGENTTALK_ROOT or the folder."""
    text = root.as_posix() if isinstance(root, PurePath) else Path(root).as_posix()
    # #727: a project folder is never a plain token, so no ready command carries it, whatever characters it holds.
    shown = "".join(c if c.isalnum() or c in _COMMAND_SAFE_MARKS - {"\\"} else
                    (f"\\u{ord(c):04x}" if ord(c) <= 0xFFFF else f"\\U{ord(c):08x}") for c in text)
    return ('full list: agenttalk doctor --json, run with --root set to the project at '
            f'"{shown}", with every other character, and every backslash, written as '
            '\\uXXXX with four hex digits, or \\UXXXXXXXX with eight above U+FFFF')


def details_for_text(check: Check, root: Path | str) -> str:
    """The check's details for the human report. A shortened ledger-problem list says where the
    rest is; the JSON report keeps `details` as it is and carries every problem in `data`."""
    if check.name.startswith("heartbeat.") and check.data and "turn_facts" in check.data:
        return check.details + " " + check.data["turn_facts"]["text"]
    problems = check.data.get("problems") if isinstance(check.data, dict) else None
    if check.name == "knowledge_notes" and isinstance(problems, list):
        more = len(problems) - KNOWLEDGE_PROBLEMS_SHOWN
        if more > 0:
            return f"{check.details}; and {more} more ({full_list_hint(root)})"
    return check.details


def _check_knowledge(store) -> Check | None:
    """Surface corrupt/torn lines in the knowledge notes.jsonl (fail-safe reader);
    absent unless the store exists."""
    from agenttalk import knowledge as kn
    if not kn.notes_path(store).exists():
        return None
    try:
        events, problems = kn.read_events(store)
        _views, semantic_problems = kn.resolve_views_with_problems(events)
        problems = [*problems, *semantic_problems]
    except Exception as e:  # noqa: BLE001 - doctor never crashes
        return Check(name="knowledge_notes", status="warn",
                     details=f"could not scan notes.jsonl: {e}")
    if problems:
        return Check(
            name="knowledge_notes", status="warn",
            details=(f"{len(problems)} ledger problem(s) in notes.jsonl: "
                     + "; ".join(f"line {p['line']}: {p['error']}" for p in problems[:KNOWLEDGE_PROBLEMS_SHOWN])),
            data={"valid": len(events), "problems": problems},
        )
    return Check(name="knowledge_notes", status="ok",
                 details=f"{len(events)} valid knowledge event(s), no ledger problems")


# ---------------------------------------------------------- individual checks

def _check_multi_store(resolved_root: Path, *, cwd: Path | None = None) -> Check:
    """Split-brain detection (#13): name every store from CWD upward.

    The production "--root gotcha" was two ``init``s at different depths:
    both stores valid, neither erroring, two windows silently resolving
    to different roots. One store: quiet OK. Two or more: WARN naming all
    of them in walk order, with the join remediation. WARN, not error — a
    deliberately nested store (``init --force``, e.g. a test sandbox) is
    legitimate; the human decides. Also flags (informationally) a pinned
    root (flag/env) that differs from what the walk would have chosen.
    """
    cwd = (cwd or Path.cwd()).resolve()
    stores = find_stores_upward(cwd)
    data = {
        "cwd": str(cwd),
        "stores": [str(p / ".agenttalk") for p in stores],
        "resolved_root": str(resolved_root),
        "walk_choice": str(stores[0]) if stores else None,
    }
    pinned_note = ""
    if stores and stores[0] != resolved_root:
        # Not a failure: the operator pinned a root the walk wouldn't
        # have chosen. Surface it so "why is my window elsewhere?" has
        # an answer.
        pinned_note = (f" · NOTE: root pinned to {resolved_root} by "
                       f"--root/AGENTTALK_ROOT; the walk from {cwd} would "
                       f"have chosen {stores[0]}")
    if len(stores) >= 2:
        listing = ", ".join(str(p / ".agenttalk") for p in stores)
        return Check(
            name="multi_store",
            status="warn",
            details=(f"{len(stores)} stores on the path from {cwd} upward: "
                     f"{listing} — windows at different depths may resolve "
                     f"to DIFFERENT stores and silently talk past each "
                     f"other{pinned_note}"),
            fix=("make every window agree: pass --root <intended> or set "
                 "AGENTTALK_ROOT; if the nesting was deliberate "
                 "(init --force sandbox), ignore this"),
            data=data,
        )
    if len(stores) == 1:
        return Check(
            name="multi_store",
            status="ok",
            details=f"one store: {stores[0] / '.agenttalk'}{pinned_note}",
            data=data,
        )
    return Check(
        name="multi_store",
        status="ok",
        details=f"no store found from {cwd} upward{pinned_note or ' (rootless cwd)'}",
        data=data,
    )


def _is_wrapped_or_managed_lead(store: Store, agent: str) -> bool:
    if store.is_managed_lead_loop(agent):
        return True
    p = store.dir / "supervisor.json"
    try:
        cfg = json.loads(p.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return False
    if not isinstance(cfg, dict):
        return False
    agents = cfg.get("agents")
    if not isinstance(agents, dict):
        return False
    entry = agents.get(agent)
    return isinstance(entry, dict) and bool(entry.get("wrapped"))


def _interactive_hook_warning(
    *,
    target: str,
    descriptor: str,
    heartbeat_state: str,
    hook_state: str,
    settings_file: Path = Path(".claude/settings.json"),
    custom_settings: bool = False,
    no_heartbeat_read: bool = False,
) -> Check:
    base = f"{descriptor} {heartbeat_state}; pending escalations may sit unread; checked {pc.line(str(settings_file))}"
    def install_command(token: str) -> str:
        template = "agenttalk supervise --install-activity-hook --interactive-for {" + token + "}"
        if custom_settings:
            from agenttalk.cli import _shell_word  # the one rule for a quoted word; cli imports this module
            word = _shell_word(str(settings_file))
            values = {token: target} | ({} if word else {"p": str(settings_file)})
            return pc.cmd(template + f" --settings-file {word or '{p}'}", **values,
                          shown_limit=pc.PATH_SHOWN_MAX_CHARACTERS,
                          source="is in the selected settings path or the roster")
        return pc.cmd(template, **{token: target})

    # #1005: the next step every liaison can take comes first; the hook is one way for an interactive Claude liaison,
    # not something every team needs
    listen = (
        f"start {pc.meta_text(target)} listening so messages can be seen "
        f"(`{pc.cmd('agenttalk wait --for {n}', n=target)}`)"
    )
    interactive_fix = (
        f"{listen}; for an interactive Claude liaison, "
        f"`{install_command('n')}` is another "
        "option: it installs a project hook that records Claude's activity as the liaison's heartbeat"
    ) if no_heartbeat_read else (  # a stale heartbeat keeps its fix as before: the hook command first
        f"run `{install_command('n')}` "
        f"in the interactive Claude project, or have {pc.meta_text(target)} start listening "
        f"(`{pc.cmd('agenttalk wait --for {n}', n=target)}`)"
    )

    def listening_first(hook_step: str, otherwise: str) -> str:
        # #1005 fix round: with no heartbeat read at all, every hook state offers listening first and its own hook
        # step after it; a stale heartbeat keeps its fix as before
        return f"{listen}; then, for the interactive Claude hook: {hook_step}" if no_heartbeat_read else otherwise

    if hook_state == "neutral":
        step = (
            f"{pc.cmd('set AGENTTALK_SELF={t}', t=target)} before launching this window, "
            f"or run `{install_command('t')}`"
        )
        return Check(
            name="operator_facing",
            status="warn",
            details=(f"{base}; neutral Claude activity heartbeat hook needs "
                     "AGENTTALK_SELF in this window"),
            fix=listening_first(step, step),
        )
    if hook_state == "fallback-other":
        step = (
            f"run `{install_command('t')}` "
            f"to bind the hook to {pc.meta_text(target)}"
        )
        return Check(
            name="operator_facing",
            status="warn",
            details=(f"{base}; Claude activity heartbeat hook is bound to the "
                     "wrong identity"),
            fix=listening_first(step, step),
        )
    if hook_state == "fallback-matching":
        return Check(
            name="operator_facing",
            status="warn",
            details=(f"{base}; fallback hook is installed but no fresh "
                     "heartbeat arrived"),
            fix=listening_first(
                "reload or restart the interactive Claude window, then run a tool call",
                "reload or restart the interactive Claude window, then run a "
                f"tool call; otherwise have {pc.meta_text(target)} start listening "
                f"(`{pc.cmd('agenttalk wait --for {n}', n=target)}`)",
            ),
        )
    if hook_state == "unreadable":
        return Check(
            name="operator_facing",
            status="warn",
            details=(f"{base}; {pc.line(str(settings_file))} is unreadable, so doctor "
                     "could not inspect the heartbeat hook"),
            fix=interactive_fix,
        )
    return Check(
        name="operator_facing",
        status="warn",
        # #1005: with no heartbeat read at all, a missing hook says nothing new: not every liaison needs one
        details=base if no_heartbeat_read else f"{base}; no Claude activity heartbeat hook is installed",
        fix=interactive_fix,
    )


def _check_operator_facing(store: Store, *, settings_file: Path | None = None) -> Check:
    """Liaison designation health (#18). Advisory routing metadata only —
    diagnostics phrase routing/visibility facts, never enforcement."""
    raw = store.operator_facing_raw()
    resolved = store.operator_facing()
    sole = store.sole_lead()
    if raw is None and sole is None:
        # Legitimate for pairs/single-window teams — INFO. But once
        # escalation traffic exists, workers are asking for an operator
        # channel that has no contracted owner: WARN. One pass over the
        # validated set; cheap at production scale.
        has_escalations = any(
            (m.meta or {}).get("needs_operator")
            for m in store.valid_messages()
        )
        if has_escalations:
            return Check(
                name="operator_facing",
                status="warn",
                details=("not configured, but operator escalations exist in "
                         "the log — they route to whoever was targeted, "
                         "with no liaison contract"),
                fix="run `agenttalk roster set-operator-facing <agent>`",
            )
        return Check(
            name="operator_facing",
            status="ok",
            details="not configured (fine for a pair; teams with one "
                    "human operator should designate a liaison)",
        )
    if resolved is None:
        if raw is None and sole is not None:
            resolved = sole
            descriptor = f"sole lead {resolved}"
        else:
            return Check(
                name="operator_facing",
                status="error",
                details=f"configured liaison {raw!r} is NOT in the roster — "
                        f"escalations will refuse",
                fix=("run `agenttalk roster set-operator-facing <agent>` with a "
                     "rostered name, or `... set-operator-facing --clear`"),
            )
    else:
        descriptor = f"liaison {resolved}"
    if _is_wrapped_or_managed_lead(store, resolved):
        return Check(
            name="operator_facing",
            status="ok",
            details=f"{descriptor}: wrapped/managed lead loop handles liveness",
        )
    if store.agent_active(resolved):
        return Check(
            name="operator_facing",
            status="ok",
            details=f"{descriptor}: active",
        )
    hook_file = Path(settings_file) if settings_file is not None else store.root / ".claude" / "settings.json"
    hook_state = sup.classify_claude_activity_hook_state(store.root, resolved, hook_file)
    hb = store.read_heartbeat(resolved)
    if hb is None:
        # No heartbeat, or an unreadable/corrupt one: read_heartbeat collapses
        # them to None, so doctor says what it knows (#1005: not "has never
        # listened"). This is the exact scenario this check exists to catch,
        # escalations routed to a liaison nobody is reading, so it must WARN,
        # not fall through to OK (review).
        return _interactive_hook_warning(
            target=resolved,
            descriptor=descriptor,
            heartbeat_state="has no readable heartbeat yet",
            hook_state=hook_state,
            settings_file=hook_file,
            custom_settings=settings_file is not None,
            no_heartbeat_read=True,
        )
    age = (datetime.now(timezone.utc) - hb).total_seconds()
    if age > 300:  # same 5-min rule as the heartbeat checks
        return _interactive_hook_warning(
            target=resolved,
            descriptor=descriptor,
            heartbeat_state=f"last seen {int(age)}s ago",
            hook_state=hook_state,
            settings_file=hook_file,
            custom_settings=settings_file is not None,
        )
    return Check(
        name="operator_facing",
        status="ok",
        details=f"liaison: {resolved}",
    )


def _check_escalation_target(store: Store) -> Check | None:
    """No-human-facing-target nudge (0.24.0, feedback 3.1).

    Warns a MULTI-agent team that has neither a resolvable liaison nor a sole
    lead: `agenttalk escalate` would have nowhere to route an operator question.
    Returns None — the check is ABSENT — for a solo roster, or when a liaison OR
    a sole lead exists, so healthy and single-window setups stay quiet. Advisory
    only; it can only push the report to `warn`, never `error`.

    Distinct from `_check_operator_facing`, which is about liaison freshness and
    fires only once escalation traffic exists; this one is proactive and fires
    on the structural gap before any escalation is attempted.
    """
    cfg = store.load_config()
    agents = cfg.get("agents", []) or []
    if len(agents) < 2:
        return None  # solo: nothing to escalate between; never warn
    if store.operator_facing() is not None or store.sole_lead() is not None:
        return None  # a liaison OR a lead is a valid escalation target
    return Check(
        name="escalation_target",
        status="warn",
        details=("no human-facing escalation target: this team has neither a "
                 "liaison nor a lead, so `agenttalk escalate` has nowhere to go"),
        fix=("designate one: `agenttalk roster set-operator-facing <agent>` "
             "(liaison) or `agenttalk roster set-role <agent> lead`"),
        data={"agents": len(agents)},
    )


def _check_identity_registry(store: Store) -> Check:
    """Identity registry health (#19 Phase A). Reports active/retired counts and
    flags a dangling rename lineage. Trusted-team metadata only — advisory,
    never an authorization boundary (config.json is no more trustworthy than the
    roster). load_config already fail-closes on an active∩retired overlap or an
    unsafe name, so a corrupt registry shows up as the init check erroring; this
    check assumes a loadable config and surfaces the softer findings."""
    cfg = store.load_config()
    active = cfg.get("agents", []) or []
    retired = store._retired_names(cfg)
    data = {"active": len(active), "retired": len(retired)}
    if not retired:
        return Check(name="identity_registry", status="ok",
                     details=f"{len(active)} active, 0 retired", data=data)
    # Dangling lineage: a renamed_to that points at neither an active identity
    # nor another tombstone. Not an error — the tombstone is still valid and its
    # history stays readable; the named successor is simply absent (e.g. later
    # force-removed). WARN so an operator notices.
    known = set(active) | set(retired)
    dangling = []
    for e in cfg.get("retired") or []:
        rn = e.get("renamed_to") if isinstance(e, dict) else None
        if isinstance(rn, str) and rn and rn not in known:
            dangling.append(f"{e.get('name')}->{rn}")
    if dangling:
        return Check(
            name="identity_registry", status="warn",
            details=(f"{len(active)} active, {len(retired)} retired; dangling "
                     f"rename lineage: {', '.join(dangling)} (successor not in "
                     f"the roster)"),
            fix="informational — the tombstone stays valid; the successor is absent",
            data={**data, "dangling": dangling})
    return Check(
        name="identity_registry", status="ok",
        details=(f"{len(active)} active, {len(retired)} retired "
                 f"(tombstones permanent; history stays valid)"),
        data=data)


# #1005 fix round 3 (the maintainers' decision): under an active store fence Git is not started for the listing.
_LISTING_FENCE_LIMITED = "doctor does not start Git under a store fence"
# Amendment 2's words for a list Git could not give for an unknown reason: what may be true, and what to check.
_LISTING_GENERIC = (
    "the registered checkouts could not be checked: Git could not list registered worktrees for this team folder. If "
    "the folder is not in a Git repository, there may be no team worktrees to list. If it should be in a repository, "
    "check that Git can open it and that its repository information is healthy"
)
_LISTING_FAILED = re.compile(r"git worktree list failed, rc=-?\d+: ")


def _listing_reason(why: str) -> str:
    """#1005 fix round 4: a failed listing's reason in doctor's words, for a place that repeats it (the `.worktrees`
    folder scratch discovery could not trust): a known Git failure keeps its own plain words, Git's generic failure
    gets amendment 2's, and Git's own text is never repeated (it can name paths). Reasons janitor and doctor word
    themselves (a fence, an override, a listing that could not be read) are kept."""
    if why.startswith("git is not resolvable"):
        return "could not run Git (it was not found)"
    if why.startswith("git could not be run"):  # the rest is the failure's own text, which can name a path
        return "Git could not be run"
    failed = _LISTING_FAILED.match(why)
    if not failed or git_index_safety.git_repository_override():
        return why
    said = why[failed.end() :].lower()
    if "dubious ownership" in said:
        return "Git reported dubious ownership of the repository"
    if "permission denied" in said or "access is denied" in said:
        return "Git was denied permission to read the repository"
    return "Git could not list registered worktrees for this team folder"


def _listing_unknown(why: str, *, fence_limited: bool) -> tuple[str, str]:
    """#1005: what doctor says about a list of the registered checkouts it could not have, and the next step. The list
    stays unknown and the check a warning in every case. A known reason keeps words of its own (a fence, Git missing,
    dubious ownership, permission, and every reason janitor words itself); Git's generic failure gets amendment 2's
    conditional words, never "does not apply", because it does not show that the folder is outside a repository.
    Nothing here repeats Git's own output: it can name paths."""
    if fence_limited:
        return (
            "the registered checkouts could not be checked within the current store fence (doctor does not start Git "
            "under a store fence); scratch folders were checked only where safe. If the team folder is not in a Git "
            "repository, there may be no team worktrees to list; if it is in one, they are checked where no store "
            "fence is active",
            "a person can review the team setup and run doctor in an environment without a store fence",
        )
    if why.startswith("git is not resolvable"):
        return ("the registered checkouts could not be checked: could not run Git (it was not found)",
                "if the team folder is in a Git repository, install Git 2.36 or newer, or put it on PATH")
    if why.startswith("git could not be run"):  # the rest is the failure's own text, which can name a path
        return ("the registered checkouts could not be checked: Git could not be run",
                janitormod._listing_next_step(why))
    failed = _LISTING_FAILED.match(why)
    if failed and not git_index_safety.git_repository_override():  # an override's words are agenttalk's own, kept
        said = why[failed.end():].lower()
        if "dubious ownership" in said:
            return ("the registered checkouts could not be checked: Git reported dubious ownership of the repository",
                    janitormod._listing_next_step(why))
        if "permission denied" in said or "access is denied" in said:
            return ("the registered checkouts could not be checked: Git was denied permission to read the repository",
                    "check that this account can read the repository's files")
        return (_LISTING_GENERIC,
                "if the team folder should be in a Git repository, check that Git can open it there "
                "(`git worktree list --porcelain -z`, Git 2.36 or newer, must work)")
    return (f"the registered checkouts could not be checked ({why}), so none outside the scratch root were looked for",
            janitormod._listing_next_step(why))


def _check_scratch_hygiene(project_root: Path) -> Check | None:
    """Registered worktrees or scratch-family sprawl outside the scratch
    root (#148). Runs unconditionally - scratch resolution needs no init.
    """
    try:
        cfg = janitormod.JanitorConfig.load(project_root)
        # One strict list of the registered checkouts, shared by discovery and the outside-checkout count (#901).
        # #1005 fix round 3 (the maintainers' decision): under an active store fence Git is not started for the listing
        # at all, so no pointer file Git reads after a check (`.git`, `commondir` or the next) can take it outside the
        # fence; the list is unknown, never "none", and the scratch checks below still run.
        fence_limited = store_mod._fence() is not None
        listing = (None, _LISTING_FENCE_LIMITED) if fence_limited else janitormod._strict_listing(project_root)
        candidates, access_errors = janitormod.find_candidates(cfg, listing, walk_tasks=False)
    except OSError as exc:  # a check it could not finish is reported, never left out (#901)
        return Check(name="scratch_hygiene", status="warn",
                     details=f"the scratch folders and registered checkouts could not be checked "
                             f"({janitormod._os_error_text(exc)})",
                     fix="look at the failure named above; then run `agenttalk janitor` to report",
                     data={"outside_worktrees": None, "outside_candidates": None, "scratch_root": None})
    registered, unknown_why = listing
    if registered is None:
        # Discovery reports a `.worktrees` folder it could not trust with the listing's own reason (janitor keeps its
        # words for its own report); doctor names it in its words, as for the listing itself (#1005 fix round 4).
        access_errors = [
            (path, _listing_reason(reason) if reason == unknown_why else reason) for path, reason in access_errors
        ]
    # A list that could not be had is UNKNOWN, not "none outside": the count is None (JSON null), never 0.
    outside_worktrees = None if registered is None else [
        w for w in registered
        if w != project_root and cfg.scratch_root not in w.parents
    ]
    # "scratch-stale" candidates already live under the scratch root (just
    # past keep_days) - not sprawl outside it, so they don't count here.
    outside_candidates = [c for c in candidates if c.reason != "scratch-stale"]
    if outside_worktrees is not None and not outside_worktrees and not outside_candidates and not access_errors:
        return None
    parts = []
    next_step = ""
    if outside_worktrees is None:
        said, next_step = _listing_unknown(unknown_why, fence_limited=fence_limited)
        parts.append(said)
    elif outside_worktrees:
        parts.append(f"{len(outside_worktrees)} registered worktree(s) outside the scratch root")
    if outside_candidates:
        parts.append(f"{len(outside_candidates)} scratch-family candidate(s) outside the scratch root")
    # #148 acceptance: a directory the janitor can't even list is reported
    # as FAILED, never silently skipped - doctor must not swallow it either.
    if access_errors:
        parts.append(f"{len(access_errors)} location(s) could not be listed or trusted: "
                      + ", ".join(f"{p} ({reason})" for p, reason in access_errors))
    # The scratch root is named where something was found against it; an unknown list alone names no folder (#1005).
    where = (f" (scratch root: {cfg.scratch_root})" if outside_worktrees or outside_candidates or access_errors
             else "")
    return Check(
        name="scratch_hygiene",
        status="warn",
        details="; ".join(parts) + where,
        fix=("run `agenttalk janitor` to report, `agenttalk janitor --apply` to clean up" if registered is not None
             else f"{next_step}; then run `agenttalk janitor` to report"),
        data={"outside_worktrees": None if outside_worktrees is None else len(outside_worktrees),
              "outside_candidates": len(outside_candidates),
              "scratch_root": str(cfg.scratch_root)},
    )


# #1249: a project's identity comes from its folder, so after a move or a copy its messages claim another one. The
# only sign is what the message files say about themselves, and anyone who can write them can fake it: advice only.
MOVED_HINT = "this project was probably moved or copied"
MOVED_FIX = ("use the project from its original folder, with its key (for example, restore its "
             "backup there); do not set them aside with `agenttalk prune --invalid`")


def signed_elsewhere(reasons) -> int:
    """How many of these refusal reasons say that a message is signed for another project id (#1249)."""
    return sum(1 for reason in reasons if reason.startswith(_signing.KEY_ID_MISMATCH))


def _read_history(store: Store):
    """One read of all messages for store_hygiene and hmac: ``(valid, raw scan)``, or None when it fails."""
    try:
        valid, _, _, rows, failures = store._validated_message_snapshot(collect_problems=True)
    except (OSError, ValueError, RecursionError):
        return None  # each check then reads for itself and handles the failure its own way
    if any(reason.startswith("cannot read file: ") for _, _, reason in failures):
        valid = None  # a busy file: keep this scan for the invalid report, read again for the other checks
    return valid, (rows, failures)


def signed_elsewhere_unchecked(store: Store) -> int:
    """With signing off here: how many readable messages carry a signature for another project id (#1249)."""
    return _signed_elsewhere(store, store.valid_messages)


def _signed_elsewhere(store: Store, read) -> int:
    """The count over what ``read`` returns; a read that fails counts none.

    Only a message with every field signing adds counts: key_id alone is an ordinary metadata field."""
    project_id = store.project_id()

    def signed_elsewhere_meta(meta: dict) -> bool:
        return (isinstance(meta.get("signature"), str) and isinstance(meta.get("signed_at"), str)
                and meta.get("signature_version") == _signing.SIGNATURE_VERSION
                and meta.get("signature_alg") == _signing.SIGNATURE_ALG
                and isinstance(meta.get("key_id"), str) and meta["key_id"] and meta["key_id"] != project_id)

    try:
        return sum(1 for m in read() if signed_elsewhere_meta(m.meta or {}))
    except (OSError, ValueError, RecursionError):
        return 0  # The optional warning must not prevent normal commands from running.


def _check_store_hygiene(store: Store, history=None) -> Check:
    """Store debris visibility (0.15.0, #17): invalid + quarantined counts.

    Counts come from the SAME store methods every other surface uses
    (list_invalid_messages / quarantined_count) - never a re-implemented
    scan. Quarantine is recoverable, so its count is informational; only
    live invalid files draw a warn, with the inspect-first remediation
    (--dry-run before the move - the install-skills --force lesson).
    """
    valid, raw_scan = history or (None, None)
    invalid_files = store._invalid_file_entries(scan_result=raw_scan)
    invalid = len(invalid_files)
    quarantined = store.quarantined_count()
    idless = [f"{message.id}.json" for message in (store.valid_messages() if valid is None else valid)
              if message.kind == "rescind" and not message.meta.get("request_id")]
    data = {"invalid": invalid, "quarantined": quarantined, "idless_rescinds": idless}
    idless_details = (f"{len(idless)} rescind(s) without a request id: "
                      + ", ".join(pc.line(name) for name in idless)) if idless else ""
    idless_fix = "inspect the sender and history before moving a valid rescind; do not prune it as invalid"
    if invalid:
        details = f"{invalid} INVALID message file(s) in messages/"
        details += ": " + ", ".join(pc.line(path.name) for path, _, _ in invalid_files[:3])
        if quarantined:
            details += f" (+{quarantined} already quarantined)"
        moved = signed_elsewhere(reason for _, _, reason in invalid_files)
        if moved:
            details += f"; {moved} of them were signed for another folder: {MOVED_HINT}"
        if idless:
            details += f"; {idless_details}"
        fix = MOVED_FIX if moved else barrier_advice.damaged_barrier_steps()  # #1271: also check and lanes
        if idless:
            fix += f"; {idless_fix}"
        return Check(
            name="store_hygiene",
            status="warn",
            details=details,
            fix=fix,
            data=data,
        )
    if idless:
        details = idless_details
        if quarantined:
            details += f" (+{quarantined} already quarantined)"
        return Check(name="store_hygiene", status="warn", details=details, fix=idless_fix, data=data)
    if quarantined:
        return Check(
            name="store_hygiene",
            status="ok",
            details=(f"clean; {quarantined} quarantined file(s) held in "
                     f".agenttalk/quarantine/ (recoverable)"),
            data=data,
        )
    return Check(name="store_hygiene", status="ok", details="clean", data=data)


def _check_deadman_config_source(store: Store) -> Check | None:
    """Warn when deadman settings are placed in the ignored supervisor config."""
    supervisor_path = store.dir / "supervisor.json"
    try:
        config = sup.load_supervisor_config(supervisor_path)
    except (OSError, ValueError):
        return None  # the supervisor config health checks own malformed files
    if "deadman" not in config:
        return None
    return Check(
        name="deadman_config_source",
        status="warn",
        details=(
            "supervisor.json contains a deadman block that is ignored; "
            "deadman config is read from config.json"
        ),
        fix=(
            "move the deadman block to .agenttalk/config.json, then remove it "
            "from .agenttalk/supervisor.json"
        ),
        data={
            "ignored_path": str(supervisor_path),
            "active_path": str(store.config_path),
        },
    )


def _check_init(store: Store) -> Check:
    try:
        initialized = store._init_config_exists()
    except OSError as exc:
        return Check(name="store.initialized", status="error", details=str(exc), fix="check rights first")
    if not initialized:
        # `agenttalk init` refuses to start a team folder inside another one (two teams at different depths talk
        # past each other), so the init advice below would be refused there: name the folder above instead.
        above = find_stores_upward(store.root.parent)
        if above:
            refusal = (
                "`agenttalk init` refuses to start a team folder here while that one exists, on purpose, so that "
                "two teams at different depths do not talk past each other"
            )
            if not store_fence_allows(above[0]):
                # Opening a store the fence cannot vouch for (outside it, or holding an unreadable or linked
                # entry) is refused and reported, so doctor does not look inside: it names the folder instead.
                return Check(
                    name="store.initialized",
                    status="error",
                    details=(
                        f"not set up yet: .agenttalk/config.json not found at {pc.line(str(store.root))}; "
                        f"a .agenttalk folder exists above it, at {pc.line(str(above[0]))}, which the store "
                        "fence (AGENTTALK_STORE_FENCE) does not let doctor open safely (it lies outside the fence, "
                        "or holds something the fence cannot vouch for), so doctor did not look inside it"
                    ),
                    fix=(
                        "check that folder from a shell whose store fence includes it: if it is a team folder, "
                        "use it as the root; if it is left over, look at what it holds before you move it away. "
                        f"{refusal}"
                    ),
                )
            # Look at the folder above once, and keep what happened: an error here (a permission refusal, say) must
            # not escape and hide doctor's whole report. "Could not look" is kept apart from "looked, and the file
            # cannot be read", so neither is described as the other.
            state = "bare"  # a .agenttalk folder with no config.json
            try:
                parent = Store(above[0])
                has_config = parent._init_config_exists()
            except OSError:  # the reason is not repeated: it is the system's wording, and may carry a path
                state = "not examined"
            else:
                if has_config:
                    state = "team"
                    try:
                        parent.load_config()
                    except (ValueError, OSError):  # the same errors _check_init reports for a store's own config
                        # the reason is not repeated here: some reasons carry their own init advice, which is meant
                        # for that folder, not this one; doctor run there shows it in the right place
                        state = "unreadable"
            if state == "not examined":
                found = (
                    f"a .agenttalk folder exists above it, at {pc.line(str(above[0]))}, but doctor could not look "
                    "inside it: the system returned an error while doctor tried to inspect that folder"
                )
                fix = (
                    "check that you are allowed to read that folder, then run `agenttalk doctor` with that folder as "
                    "its root (the --root option, or the AGENTTALK_ROOT setting; --root wins over AGENTTALK_ROOT) "
                    f"to see what is there. {refusal}"
                )
            elif state == "unreadable":
                found = (
                    f"a team folder exists above it, at {pc.line(str(above[0]))}, but its config.json cannot be "
                    "read or is not valid"
                )
                fix = (
                    "that team cannot be used until its config.json is readable and valid: run `agenttalk doctor` "
                    "with that folder as its root (the --root option, or the AGENTTALK_ROOT setting; --root wins "
                    f"over AGENTTALK_ROOT) to see what is wrong there. {refusal}"
                )
            elif state == "team":
                found = f"a team folder already exists above it, at {pc.line(str(above[0]))}"
                fix = (
                    "to use that team, give agenttalk that folder as its root: the --root option, or the "
                    "AGENTTALK_ROOT setting (--root wins over AGENTTALK_ROOT, and both win over the folder you run "
                    f"from, so running agenttalk from that folder uses it only when neither is set). {refusal}"
                )
            else:
                # only a .agenttalk folder, no config.json: not a team anyone can use, yet init still sees it
                found = (
                    f"a .agenttalk folder exists above it, at {pc.line(str(above[0]))}, but it is not set up "
                    "either (it has no config.json)"
                )
                fix = (
                    "check that folder: if it was meant to be the team folder, set it up there; if it is left "
                    f"over, look at what it holds before you move it away. {refusal}"
                )
            return Check(
                name="store.initialized",
                status="error",
                details=f"not set up yet: .agenttalk/config.json not found at {pc.line(str(store.root))}; {found}",
                fix=fix,
            )
        return Check(
            name="store.initialized",
            status="error",
            details=f"not set up yet: .agenttalk/config.json not found at {store.root}",
            fix=(
                "from the project root, run `agenttalk init --here --agents claude-dev,codex-rev` with your own "
                "agent names in place of claude-dev,codex-rev: one name per assistant, separated by commas, no spaces"
            ),
        )
    try:
        cfg = store.load_config()
    except OSError as e:
        return Check(name="store.initialized", status="error", details=str(e), fix="check rights first")
    except ValueError as e:
        return Check(
            name="store.initialized",
            status="error",
            details=str(e),
            fix="re-init with `agenttalk init --here --agents <name>,<name> --force`",
        )
    agents = cfg.get("agents", [])
    return Check(
        name="store.initialized",
        status="ok",
        details=f"agents: {', '.join(agents)} · session_id: {cfg.get('session_id')}",
    )


def _check_skills() -> list[Check]:
    """Compare bundled skill files against the global install locations.

    Both Claude commands and Codex skills need to be installed and
    in sync with the bundled package for `/agenttalk.*` skills to
    work as documented.
    """
    out: list[Check] = []
    for label, side, target in (
        ("claude_skills", "claude", iskl.default_claude_dir()),
        ("codex_skills", "codex", iskl.default_codex_dir()),
    ):
        out.append(_compare_skill_side(label, side, target))
    return out


def _compare_skill_side(name: str, side: str, target: Path) -> Check:
    """Check that all bundled <side> skill files exist and match the install."""
    pairs = iskl._claude_pairs(target) if side == "claude" else iskl._codex_pairs(target)
    if not pairs:
        return Check(
            name=name,
            status="error",
            details=f"no bundled {side} skills found in package",
            fix="reinstall agenttalk",
        )
    missing: list[str] = []
    differs: list[str] = []
    for src, dst in pairs:
        if not dst.exists():
            missing.append(dst.name)
            continue
        try:
            if not filecmp.cmp(src, dst, shallow=False):
                differs.append(dst.name)
        except OSError:
            differs.append(dst.name)
    total = len(pairs)
    side_flag = " --claude-only" if side == "claude" else " --codex-only"
    if missing:
        return Check(
            name=name,
            status="error",
            details=(
                f"{len(missing)}/{total} missing under {target}"
                f" ({', '.join(missing)})"
            ),
            fix=f"run `agenttalk install-skills{side_flag}`",
            data={"target": str(target), "missing": missing, "differs": differs,
                  "total": total},
        )
    if differs:
        return Check(
            name=name,
            status="warn",
            details=(
                f"{len(differs)}/{total} differ from bundled version under {target}"
                f" ({', '.join(differs)})"
            ),
            # Lead the user to inspect first, then overwrite. The
            # previous fix line jumped straight to --force, which
            # destroys any local edits without warning. --dry-run
            # --force is a no-write preview of what --force would do.
            fix=(
                f"inspect with `agenttalk install-skills{side_flag} --dry-run --force`, "
                f"then overwrite with `agenttalk install-skills{side_flag} --force` "
                f"(local edits will be lost)"
            ),
            data={"target": str(target), "missing": missing, "differs": differs,
                  "total": total},
        )
    return Check(
        name=name,
        status="ok",
        details=f"{total}/{total} in sync at {target}",
        data={"target": str(target), "missing": [], "differs": [],
              "total": total},
    )


def _check_skill_currency() -> Check:
    """Source-content currency of the BUNDLED skill files (distinct from ``_check_skills`` /
    ``_check_devkit``, which check INSTALL freshness). Mechanical lint only: frontmatter
    well-formedness + ``reviewed-against`` ratchet + CLI-token validity vs the live argparse
    surface (``cli.build_parser()``). It proves referenced commands/flags exist and metadata
    is present; it does NOT prove the prose is semantically correct.

    Severity is WARN: stale skill prose is serious but must not make the bus unusable. CI and
    the release gate treat bundled-source regressions as failures via the source-tree test.
    """
    from agenttalk import skill_currency as skc
    try:
        findings = skc.check_bundled_skills(iskl.SKILLS_ROOT, __version__)
    except Exception as e:  # noqa: BLE001 - a lint failure must never crash doctor
        return Check(name="skill_currency", status="warn",
                     details=f"skill-currency lint could not run: {e}",
                     fix="report this; the lint should degrade, not crash")
    if not findings:
        return Check(name="skill_currency", status="ok",
                     details="bundled skills pass currency lint (frontmatter + stamps + CLI tokens)")
    # split by severity: errors are real drift (red the source-tree gate); warnings are
    # advisory (e.g. a reviewed-against version lag). Doctor stays WARN when EITHER exists.
    errors = skc.blocking_findings(findings)
    warnings = skc.warning_findings(findings)
    lead = errors or warnings
    sample = "; ".join(f"{f.file}:{f.line} {f.reason}" for f in lead[:5])
    more = "" if len(lead) <= 5 else f" (+{len(lead) - 5} more)"
    data = {"findings": [{"file": f.file, "line": f.line, "token": f.token,
                          "reason": f.reason, "level": f.level} for f in findings]}
    if not errors:
        # Only version-lag notes: they are for the people who maintain the bundled skills.
        return Check(
            name="skill_currency", status="warn",
            details=f"{len(warnings)} bundled skills were last reviewed against an older agenttalk "
                    f"version ({sample}{more})",
            # still a text fix, so the JSON `fix` keeps its type
            fix="nothing to do: this is a note for the maintainers of the bundled skills",
            data=data,
        )
    return Check(
        name="skill_currency", status="warn",
        details=f"{len(errors)} blocking + {len(warnings)} advisory skill-currency "
                f"issue(s): {sample}{more}",
        fix="report it to the agenttalk maintainers: the problem is in the bundled skills of the "
            "agenttalk package, not in your project. For the maintainers: fix blocking drift "
            "(stamps/CLI tokens/parity); re-stamp reviewed-against on review "
            "(see docs/skill-devkit-evolution-design.md)",
        data=data,
    )


def _check_devkit() -> Check:
    """Freshness of the dev-discipline pack (devkit) against BOTH Agent-Skills
    dirs (~/.claude/skills + ~/.codex/skills).

    The pack installs by default but is OPT-OUT (`--no-devkit`), so a FULL
    absence is reported OK (the user may have opted out) — just surfaced with
    the install hint rather than silently passing. A PARTIAL or STALE install
    (e.g. an upgrade that didn't re-run install-skills) is a real problem and
    WARNs. Distinct from the bus skills, whose absence is an error.
    """
    pairs = iskl._devkit_pairs(
        iskl.default_claude_skills_dir(), iskl.default_codex_skills_dir(),
    )
    if not pairs:
        return Check(name="devkit_skills", status="ok",
                     details="no devkit pack bundled in this build")
    missing: list[str] = []
    differs: list[str] = []
    for src, dst in pairs:
        if not dst.exists():
            missing.append(str(dst))
            continue
        try:
            if not filecmp.cmp(src, dst, shallow=False):
                differs.append(str(dst))
        except OSError:
            differs.append(str(dst))
    total = len(pairs)
    data = {"total": total, "missing": missing, "differs": differs}
    if len(missing) == total:
        return Check(
            name="devkit_skills", status="ok",
            details=("dev-discipline pack not installed (optional). Add it with "
                     "`agenttalk install-skills --devkit-only` — or this is "
                     "expected if you used --no-devkit."),
            data=data,
        )
    if missing:
        return Check(
            name="devkit_skills", status="warn",
            details=f"{len(missing)}/{total} devkit files missing (incomplete install)",
            fix="run `agenttalk install-skills --devkit-only`",
            data=data,
        )
    if differs:
        return Check(
            name="devkit_skills", status="warn",
            details=(f"{len(differs)}/{total} devkit files differ from the bundled "
                     f"version (stale after upgrade?)"),
            fix=("inspect with `agenttalk install-skills --devkit-only --dry-run --force`, "
                 "then overwrite with `agenttalk install-skills --devkit-only --force` "
                 "(local edits will be lost)"),
            data=data,
        )
    return Check(
        name="devkit_skills", status="ok",
        details=f"{total}/{total} devkit files in sync",
        data=data,
    )


def _check_codex_config(project_root: Path) -> Check:
    """Look at ~/.codex/config.toml for the per-project sandbox block."""
    try:
        st = cxc.status(cxc.default_config_path(), project_root)
    except OSError as e:
        return Check(
            name="codex_config",
            status="warn",
            details=f"could not read {cxc.default_config_path()}: {e}",
        )
    if not st["config_exists"]:
        return Check(
            name="codex_config",
            status="warn",
            details="no ~/.codex/config.toml — Codex is likely not installed on this machine",
        )
    if not st["section_present"]:
        return Check(
            name="codex_config",
            status="warn",
            details=f"no per-project block for {st['project_dir']}",
            fix="run `agenttalk codex-config --enable` to let Codex call agenttalk from its sandbox",
        )
    if st.get("duplicate_sections"):
        return Check(
            name="codex_config",
            status="warn",
            details=(f"{st['duplicate_sections']} duplicate [projects] table(s) for "
                     f"{st['project_dir']} — invalid TOML the codex CLI rejects "
                     "(pre-0.75.3 BOM corruption)"),
            fix="run `agenttalk codex-config --enable` to collapse the duplicates",
        )
    keys = st["keys"]
    missing_keys = [k for k, v in keys.items() if v is None]
    if missing_keys:
        return Check(
            name="codex_config",
            status="warn",
            details=f"per-project block exists but missing: {', '.join(missing_keys)}",
            fix="run `agenttalk codex-config --enable` to set them",
        )
    return Check(
        name="codex_config",
        status="ok",
        details="per-project block present with all three managed keys",
    )


def _check_hmac(store: Store, project_root: Path, history=None) -> Check:
    """Verify HMAC signing setup.

    Both the project_id (path-derived) and the enforcement signal
    (per-user key file's existence) live OUTSIDE attacker-writable
    ``.agenttalk/`` — neither can be tampered with via config edits.
    If the key file exists for this project's path-derived ID, this
    check reports its health; otherwise signing is reported as
    disabled.
    """
    project_id = store.project_id()  # always returns (path-derived)
    health = _signing.inspect_key(project_id, project_root)
    if not health.exists:
        moved = (signed_elsewhere_unchecked(store) if history is None or history[0] is None
                 else _signed_elsewhere(store, lambda: history[0]))
        if moved:
            return Check(
                name="hmac", status="warn",
                details=(f"disabled here (no key file at {health.path}), but {moved} stored message(s) are signed "
                         f"for another folder: {MOVED_HINT}"),
                fix=("use the project from its original folder, with its key; `agenttalk hmac-init` here "
                     "would hide those messages"),
            )
        return Check(
            name="hmac", status="ok",
            details=f"disabled (no key file at {health.path}; run `agenttalk hmac-init` to enable)",
        )
    # in_project_dir is checked BEFORE readability/validity: a key committed
    # inside the project defeats the whole threat model, so surface that
    # specific misconfiguration even if the file is also unreadable/invalid.
    if health.in_project_dir:
        return Check(
            name="hmac", status="error",
            details=f"key file is INSIDE the project at {health.path}",
            fix="move it under the per-user keys dir (defeats the threat model otherwise)",
        )
    if not health.readable:
        return Check(
            name="hmac", status="error",
            details=f"key file at {health.path} is not readable by this process",
        )
    if not health.valid:
        # File exists and is readable but does not parse as a >=16-byte hex
        # key. signing_enforced() is existence-only, so without this branch
        # doctor would report enabled-OK while every signed read is refused
        # (garbage key) or forgeable (the old empty/short-key gap) — review C*.
        return Check(
            name="hmac", status="error",
            details=f"key file at {health.path} is invalid: {health.key_error}",
            fix="regenerate it with `agenttalk hmac-init --force`",
        )
    if health.mode_warning:
        return Check(
            name="hmac", status="warn",
            details=health.mode_warning,
        )
    return Check(
        name="hmac", status="ok",
        details=f"enabled · key at {health.path}",
    )


def _unopened_look(store: Store, agent: str, config: dict, now: datetime, observed: dict) -> tuple[bool | None, str]:
    agent_cfg = (config.get("agents") or {}).get(agent) or {}
    skew = sup.resolve_health_timing(config, agent_cfg)["heartbeat_skew_seconds"]
    age = sup.authoritative_heartbeat_age_seconds(
        store.read_heartbeat_status(agent)[0], now_epoch=now.timestamp(), heartbeat_skew_seconds=skew)
    if age is None or age <= sup.resolve_stuck_after(config, agent_cfg):
        return (False, "no sign of life can be measured") if age is None else (None, "")
    view, facts = observed[agent] = wrapper_runtime.observe_turn(store.state_dir, agent)
    turn = (facts or {}).get("state")
    if turn in ("running", "starting", "waiting", "finished"):
        return (turn in ("waiting", "finished") or None), f"its wrapper shows: {facts['text']}"
    record = view.get("record") if view.get("status") == wrapper_runtime.STATUS_VALID else None
    if turn != "ended" and record and store_mod._start_token_kind(record.get("wrapper_start")):
        gone = store_mod._probe_owner_identity(record["wrapper_pid"], record["wrapper_start"])
        if (gone in (store_mod.OWNER_IDENTITY_DEAD, store_mod.OWNER_IDENTITY_PID_REUSED)
                and wrapper_runtime.read_runtime(store.state_dir, agent).get("record") == record):
            return True, "its recorded wrapper was not observed"
    return False, ("the started program ended; another may go on" if turn == "ended"
                   else "whether its wrapper is working cannot be told")


def _check_unopened_requests(store: Store, valid, now: datetime | None = None, observed=None) -> Check | None:
    from agenttalk import deadman, threads as th

    if valid is None:
        return Check(name="unopened_requests", status="warn", fix="Check the store_hygiene line.",
                     details="unknown: the message history could not be read completely; see store_hygiene.")
    found: dict[bool, list[dict]] = {True: [], False: []}  # True: named, False: unknown
    try:
        observed = observed if observed is not None else {}
        now, sup_path = now or datetime.now(timezone.utc), store.dir / "supervisor.json"
        limit, config = deadman.resolve_options(store)["threshold_seconds"], (
            sup.load_supervisor_config(sup_path) if sup_path.exists() else {})
        grouped, retired = th.group_messages_by_request_id(valid), set(store.retired_agents())
        for agent in store.load_config().get("agents") or []:
            marks, look = store._threadstate_or_none(agent), None
            cursor, _ = store.cursor_unknown(agent)
            cursor_ok, cursor = cursor is not None, cursor or ""
            table = marks or {}
            for row in th.derive_threads(valid, agent=agent, cursor=cursor if cursor_ok else "", now=now,
                                         closed_rids=th.closed_rids(store, agent), retired=retired, grouped=grouped):
                opener = max((m for m in grouped.get(row.request_id, []) if m.recipient == agent
                              and (m.kind, m.sender) == (row.opener_kind, row.opener_sender)), key=lambda m: m.id,
                             default=None)
                try:
                    issued = deadman._parse_ts(opener.ts) if opener else None
                    age = round((now - issued).total_seconds()) if issued else None
                except (TypeError, ValueError, OverflowError):
                    age = None
                mark = table.get(row.request_id, {})  # a read mark counts only when it is a message id
                seen = mark.get("seen_msg_id", "") if isinstance(mark, dict) else None  # raw: 0 or [] stays damage
                seen_ok = marks is not None and isinstance(seen, str) and (not seen or bool(_ID_RE.fullmatch(seen)))
                if (row.state != "owed-inbound" or opener is None or (cursor_ok and opener.id <= cursor)
                        or (seen_ok and opener.id <= seen) or (age is not None and age < limit)):
                    continue
                if cursor_ok and seen_ok and age is not None:
                    answer = look = look or _unopened_look(store, agent, config, now, observed)
                else:
                    answer = (False, "its age cannot be measured" if age is None
                              else "whether it was opened cannot be told")
                if answer[0] is not None:
                    when = "age unknown" if age is None else f"{age // 60} min"
                    text = f"{row.request_id} to {agent} ({when}): {answer[1]}"
                    found[answer[0]].append({"request_id": row.request_id, "message_id": opener.id, "receiver": agent,
                                             "age_seconds": age, "text": text})
    except (OSError, ValueError, TypeError, AttributeError, RecursionError, OverflowError) as exc:
        return Check(name="unopened_requests", status="warn", fix="Run doctor again.",
                     details=f"unknown: requests nobody opened could not be looked for ({type(exc).__name__})")
    parts = [f"{label}: " + "; ".join(i["text"] for i in found[key]) for key, label in (
        (True, "not opened, and its receiver was not seen working"), (False, "not opened, unknown")) if found[key]]
    return Check(name="unopened_requests", status="warn", details=". ".join(parts),
                 fix="Look at the named receivers (agenttalk status); check an unknown one by hand.",
                 data={"named": found[True], "unknown": found[False]}) if parts else None


def _check_heartbeats(store: Store, observed=None) -> list[Check]:
    """One check per agent — is anyone actually listening right now?

    #105: a fresh heartbeat alone is the WRAPPER'S OWN self-report - it
    cannot notice its own CLI child dying, so it keeps ticking "ok" after the
    child is gone. When the supervisor has an independently-verified strict
    verdict for this agent (auto_restart-managed agents only) that does NOT
    confirm it healthy, that overrides "ok" regardless of how fresh the
    heartbeat looks: a verdict the CLI-child-or-wrapper-is-GONE predicate
    recognizes downgrades to ``error``; any OTHER not-confirmed-healthy
    verdict (an operational state like CONFIG_BLOCKED/LAUNCHING, or a future
    state neither bucket recognizes yet) downgrades to at least ``warn`` -
    fail-closed by construction, never falls through to "ok". The heartbeat
    detail is kept, not dropped, as secondary context.

    round-3 review minor: CLI_CHILD_STARTING falls inside the gone family's
    CLI_CHILD_* prefix match (which the planner's own bookkeeping depends on
    and this display layer does not touch), but it is the SAME lifecycle
    moment as LAUNCHING - display-only, it downgrades to ``warn`` like
    LAUNCHING instead of ``error``, via cli_child_verdict_is_launching().
    """
    cfg = store.load_config()
    now = datetime.now(timezone.utc)
    verdicts = sup.strict_child_verdicts(store, now_epoch=now.timestamp())
    out: list[Check] = []
    for a in cfg.get("agents", []):
        hb = store.read_heartbeat(a)
        if hb is None:
            status = "warn"
            details = "no heartbeat can be read"
        else:
            age = (now - hb).total_seconds()
            if age > 300:  # 5 min
                status = "warn"
                details = f"stale (last seen {int(age)}s ago); peer probably not listening"
            else:
                status = "ok"
                details = f"last seen {int(age)}s ago"
        verdict_state = verdicts.get(a, {}).get("state")
        if isinstance(verdict_state, str) and not sup.cli_child_verdict_is_healthy(verdict_state):
            if (sup.cli_child_verdict_is_gone(verdict_state)
                    and not sup.cli_child_verdict_is_launching(verdict_state)):
                status = "error"
                details = (f"supervisor confirms the CLI child is {verdict_state} "
                           f"(heartbeat alone is not proof of life: {details})")
            else:
                if status == "ok":
                    status = "warn"
                details = (f"supervisor does not confirm this agent healthy "
                           f"({verdict_state}); heartbeat: {details}")
        _, facts = (observed or {}).get(a) or wrapper_runtime.observe_turn(store.state_dir, a)
        out.append(Check(name=f"heartbeat.{a}", status=status, details=details,
                         data={"turn_facts": facts} if facts else None))
    return out


# A shorter wait for a busy store lock is ordinary and clears by itself.
_LOCK_WAIT_WARN_AFTER_SECONDS = 30


def _check_lock_waits(store: Store) -> Check | None:
    """Warn about each agent whose wrapper has reported a wait for a busy store lock (#1270).

    Reads what ``status`` reads, with the same time bounds. Only the time between the wait's start and the wrapper's
    last report counts: one report followed by silence never grows into a warning."""
    from agenttalk.wrapper.loop import LOCK_CONTENTION_REASON

    now = time.time()
    try:
        sup_cfg = sup.load_supervisor_config(store.dir / "supervisor.json")
    except Exception:  # noqa: BLE001 - doctor never crashes; the supervisor checks report a bad file
        sup_cfg = {}
    sup_agents = sup_cfg.get("agents") if isinstance(sup_cfg.get("agents"), dict) else {}
    waits: list[dict] = []
    lines: list[str] = []
    for agent in store.load_config().get("agents") or []:
        try:
            timing = sup.resolve_health_timing(sup_cfg, sup_agents.get(agent))
            health = store.read_health(agent, now_epoch=now, heartbeat=store.read_heartbeat(agent), **timing)
            if (health.get("reason_code") != LOCK_CONTENTION_REASON
                    or health["state"] != "rate_limited_or_outage"):
                continue
            since, reported = (datetime.fromisoformat(health[k].replace("Z", "+00:00"))
                               for k in ("since", "updated_at"))
            waited = (reported - since).total_seconds()
            if waited < _LOCK_WAIT_WARN_AFTER_SECONDS:
                continue
            seconds, ago = int(waited), int(health["age_seconds"])
            lock = health.get("reason_detail") or ""
            lock = " ".join(lock.replace("_", " ").split()) if any(c.isalnum() for c in lock) else None
            phase = next((w.removeprefix("lock_contention_") for w in health["warnings"]
                          if w.startswith("lock_contention_")), None)
        except Exception:  # noqa: BLE001, S112  # nosec B112 - doctor never crashes on one seat's state files
            continue
        where = f"the {lock}" if lock else "a store lock (not named)"
        lines.append(f"{agent}: reported waiting {seconds} s for {where}" + (f" ({phase} step)" if phase else "")
                     + f", last report {ago} s ago")
        waits.append({"agent": agent, "lock": lock, "phase": phase, "seconds": seconds, "last_report_seconds": ago})
    if not waits:
        return None
    return Check(
        name="lock_wait",
        status="warn",
        details="; ".join(lines),
        fix=("If the wrapper is still running, it tries again by itself and handles no further messages meanwhile. "
             "After six failed tries, check the agent's wrapper log for the blocked step and any lock name. Look for "
             "the program holding that lock."),
        data={"agents": waits},
    )


def _check_active_waiters(store: Store) -> Check | None:
    """Report which agents currently have a LIVE `.waiting` marker, with the
    owning PID (0.18.0, FR-009). Returns None — the check is ABSENT — when no
    agent has a live waiting marker (a malformed/dead/missing marker reads as
    no waiter), so a quiet store adds nothing to the report.

    Advisory only. One window per agent is the assumed model; a marker whose
    PID is alive means a process is actively waiting as that agent right now.
    This is NOT a complete duplicate-detection registry — a single per-agent
    marker can only name the CURRENT owner, not every concurrent window — so
    the wording says "currently waiting", never "all duplicates". `doctor`'s
    exit code is unaffected (this never errors).
    """
    from agenttalk.store import _process_alive  # local: avoid import churn
    cfg = store.load_config()
    live: list[dict] = []
    for a in cfg.get("agents", []) or []:
        marker = store.read_waiting(a)  # None on absent/corrupt — never raises
        if not isinstance(marker, dict):
            continue
        pid = marker.get("pid")
        if isinstance(pid, int) and _process_alive(pid):
            live.append({"agent": a, "pid": pid})
    if not live:
        return None  # additive: no advisory when nobody is actively waiting
    listing = ", ".join(f"{w['agent']} (PID {w['pid']})" for w in live)
    return Check(
        name="active_waiters",
        status="ok",
        details=(f"active waiting marker(s): {listing}. The PID is alive, but "
                 f"PID reuse means this is advisory — a marker owner, not a "
                 f"guaranteed live `agenttalk wait`; it is not a complete "
                 f"duplicate check."),
        data={"live_waiters": live},
    )


_SHIM_EXTENSIONS = frozenset({".cmd", ".bat", ".ps1"})
_AGENTTALK_CMD_PIN_RE = re.compile(
    r'^\s*(?:if\s+not\s+defined\s+AGENTTALK_PYTHON\s+)?'
    r'set\s+"AGENTTALK_PYTHON=([^"]+)"\s*$',
    re.IGNORECASE | re.MULTILINE,
)
_SUPERVISOR_PS1_PIN_RE = re.compile(
    r"^\s*\$AgenttalkPython\s*=\s*'((?:''|[^'])*)'\s*$",
    re.MULTILINE,
)


def _resolve_configured_executable(raw: object, *, label: str) -> tuple[str | None, str, str]:
    """Resolve a configured executable enough for doctor observability.

    Returns (candidate, status, reason). Candidate is retained for display even
    when it is not runnable; callers only probe when status == "ok".
    """
    if not isinstance(raw, str) or not raw.strip():
        return None, "warn", f"{label} is missing"
    text = raw.strip()
    if text.startswith("REPLACE"):
        return text, "warn", f"{label} is still a REPLACE placeholder"
    resolved = shutil.which(text) or text
    suffix = Path(resolved).suffix.lower()
    if suffix in _SHIM_EXTENSIONS:
        return resolved, "warn", f"{label} resolves to shim {resolved}"
    p = Path(resolved)
    if not p.exists() or not p.is_file():
        return resolved, "warn", f"{label} was not found"
    return str(p), "ok", "resolved"


def _wrapped_base_tail(agent_cfg: dict) -> tuple[object | None, str | None]:
    launch = agent_cfg.get("launch") if isinstance(agent_cfg.get("launch"), dict) else {}
    args = launch.get("windows_args")
    if not isinstance(args, list):
        return None, "wrapped launch.windows_args is missing or not a list"
    if "--" not in args:
        return None, "wrapped launch is missing -- before the real Codex executable"
    tail = args[args.index("--") + 1:]
    if not tail:
        return None, "wrapped launch has no real CLI tail after --"
    return tail[0], None


def _read_agenttalk_cmd_pin(store: Store) -> str | None:
    p = store.dir / "bin" / "agenttalk.cmd"
    try:
        text = p.read_text(encoding="utf-8")
    except (OSError, UnicodeError):
        return None
    m = _AGENTTALK_CMD_PIN_RE.search(text)
    return m.group(1).strip() if m else None


def _read_supervisor_ps1_pin(store: Store) -> str | None:
    p = store.dir / "supervisor.ps1"
    try:
        text = p.read_text(encoding="utf-8-sig")
    except (OSError, UnicodeError):
        return None
    m = _SUPERVISOR_PS1_PIN_RE.search(text)
    return m.group(1).replace("''", "'").strip() if m else None


def _check_supervisor_script_guard(store: Store) -> Check | None:
    p = store.dir / "supervisor.ps1"
    if not p.exists():
        return None
    try:
        text = p.read_text(encoding="utf-8-sig")
    except (OSError, UnicodeError) as e:
        return Check(
            name="supervisor_script",
            status="warn",
            details=f"could not read supervisor.ps1 to verify singleton guard: {e}",
            fix="regenerate the supervisor script with `agenttalk supervise --init --force`",
        )
    has_claim = "--claim-instance" in text
    has_release = "--release-instance" in text
    if has_claim and has_release:
        return None
    missing = []
    if not has_claim:
        missing.append("--claim-instance")
    if not has_release:
        missing.append("--release-instance")
    return Check(
        name="supervisor_script",
        status="warn",
        details=(
            "supervisor.ps1 is missing the singleton guard "
            f"({', '.join(missing)}); multiple old supervisors can run concurrently"
        ),
        fix="regenerate it with `agenttalk supervise --init --force`",
        data={"path": str(p), "missing": missing},
    )


def _resolve_agenttalk_pin(store: Store | None, *, wrapped: bool,
                           wrapper_python: str | None) -> tuple[str, str, str | None]:
    if wrapped and wrapper_python:
        return wrapper_python, "launch.windows_file", None
    if store is not None:
        cmd_pin = _read_agenttalk_cmd_pin(store)
        if cmd_pin:
            return cmd_pin, "agenttalk.cmd", None
        ps_pin = _read_supervisor_ps1_pin(store)
        if ps_pin:
            return ps_pin, "supervisor.ps1", "agenttalk pin fell back to supervisor.ps1 parse"
    return sys.executable, "sys.executable", "agenttalk pin fell back to doctor sys.executable"


def _codex_home_info(store: Store | None, agent: str, agent_cfg: dict) -> tuple[str | None, str, str | None]:
    if store is None:
        return None, "not_checked", None
    isolation = bool(agent_cfg.get("codex_home_isolation", True))
    if not isolation:
        return None, "not_expected", None
    p = store.dir / "codex-home" / agent
    if p.is_dir():
        return str(p), "existing", None
    return str(p), "missing_expected", f"expected seeded CODEX_HOME is missing for {agent}"


def _source_checkout_src(root: Path) -> Path | None:
    src = root / "src"
    return src if (src / "agenttalk" / "__init__.py").exists() else None


_CRITICAL_LAUNCH_ENV_KEYS = frozenset({"AGENTTALK_ROOT", "AGENTTALK_PY", "PYTHONPATH", "CODEX_HOME"})


def _set_env_case_insensitive(env: dict[str, str], key: str, value: str) -> None:
    for existing in list(env):
        if existing.casefold() == key.casefold() and existing != key:
            env.pop(existing, None)
    env[key] = value


def _probe_env(store: Store, launch: dict, agent_cfg: dict,
               supervisor_config: dict | None = None) -> tuple[dict[str, str], list[str]]:
    env = os.environ.copy()
    managed = {
        "AGENTTALK_ROOT": str(store.root),
        "AGENTTALK_PY": str(launch["agenttalk_py"]),
    }
    if sup.resolve_window_style(supervisor_config or {}, agent_cfg)[0] == "Hidden":
        managed[sup._NO_CHILD_WINDOW_ENV] = "1"
    from agenttalk.supervisor import recorded_source_mode
    src = _source_checkout_src(store.root) if recorded_source_mode(store) else None
    if src is not None:
        old = env.get("PYTHONPATH")
        managed["PYTHONPATH"] = str(src) + (os.pathsep + old if old else "")
    if launch.get("codex_home_status") == "existing" and launch.get("codex_home_path"):
        managed["CODEX_HOME"] = str(launch["codex_home_path"])
    for key, value in managed.items():
        _set_env_case_insensitive(env, key, value)

    warnings: list[str] = []
    managed_by_casefold = {key.casefold(): key for key in managed}
    overrides = agent_cfg.get("env") if isinstance(agent_cfg.get("env"), dict) else {}
    for key, raw_value in overrides.items():
        if not isinstance(key, str):
            continue
        value = "" if raw_value is None else str(raw_value)
        managed_key = managed_by_casefold.get(key.casefold())
        target_key = managed_key or key
        _set_env_case_insensitive(env, target_key, value)
        if managed_key in _CRITICAL_LAUNCH_ENV_KEYS and managed[managed_key] != value:
            warnings.append(f"agent.env overrides managed {managed_key}; doctor probes the effective override")
    return env, warnings


def resolve_supervised_codex_launch(agent: str, agent_cfg: dict,
                                    store: Store | None = None) -> dict:
    """Structured doctor view of the launch facts for one supervised Codex agent."""
    launch_cfg = agent_cfg.get("launch") if isinstance(agent_cfg.get("launch"), dict) else {}
    wrapped = bool(agent_cfg.get("wrapped"))
    warnings: list[str] = []

    wrapper_python = None
    wrapper_python_status = "not_wrapped"
    wrapper_python_reason = ""
    if wrapped:
        wrapper_python, wrapper_python_status, wrapper_python_reason = _resolve_configured_executable(
            launch_cfg.get("windows_file"), label="wrapped launch.windows_file",
        )
        if wrapper_python_status != "ok":
            warnings.append(wrapper_python_reason)
        raw_base, tail_warning = _wrapped_base_tail(agent_cfg)
        if tail_warning:
            base_cli, base_cli_status, base_cli_reason = None, "warn", tail_warning
        else:
            base_cli, base_cli_status, base_cli_reason = _resolve_configured_executable(
                raw_base, label="wrapped Codex tail",
            )
    else:
        base_cli, base_cli_status, base_cli_reason = _resolve_configured_executable(
            launch_cfg.get("windows_file"), label="launch.windows_file",
        )
    if base_cli_status != "ok":
        warnings.append(base_cli_reason)

    codex_home_path, codex_home_status, codex_home_warning = _codex_home_info(store, agent, agent_cfg)
    if codex_home_warning:
        warnings.append(codex_home_warning)
    agenttalk_py, pin_provenance, pin_warning = _resolve_agenttalk_pin(
        store, wrapped=wrapped, wrapper_python=wrapper_python if wrapper_python_status == "ok" else None,
    )
    env_mirror = "full"
    if codex_home_status == "missing_expected":
        env_mirror = "partial"
    if pin_provenance == "sys.executable":
        env_mirror = "doctor_fallback"
    if pin_warning:
        warnings.append(pin_warning)

    return {
        "agent": agent,
        "wrapped": wrapped,
        "wrapper_python": wrapper_python,
        "wrapper_python_status": wrapper_python_status,
        "wrapper_python_reason": wrapper_python_reason,
        "base_cli": base_cli,
        "base_cli_status": base_cli_status,
        "base_cli_reason": base_cli_reason,
        "codex_home_path": codex_home_path,
        "codex_home_status": codex_home_status,
        "agenttalk_py": agenttalk_py,
        "agenttalk_py_provenance": pin_provenance,
        "env_mirror": env_mirror,
        "warnings": warnings,
    }


def _resolve_supervised_codex_exe(agent_cfg: dict) -> str | None:
    """Compatibility adapter for the old private str/None contract."""
    rec = resolve_supervised_codex_launch("agent", agent_cfg, None)
    return rec["base_cli"] if rec["base_cli_status"] == "ok" else None


def _default_codex_runner(exe: str, args: list[str], timeout: float,
                          cwd: str | Path | None = None, env: dict[str, str] | None = None):
    """Run exe args best-effort; return (returncode, combined_output) or
    (None, reason) on any failure. Timeout-bounded so doctor never hangs; never
    shell (operator-configured exe path)."""
    try:
        # operator-configured codex exe path; argv is a list, never shell.
        p = subprocess.run(  # noqa: S603  # nosec B603
            [exe, *args], capture_output=True, text=True,
            timeout=timeout, encoding="utf-8", errors="replace",
            cwd=str(cwd) if cwd is not None else None, env=env,
        )
        return p.returncode, (p.stdout or "") + (p.stderr or "")
    except (OSError, subprocess.SubprocessError) as e:
        return None, type(e).__name__


def _check_agenttalk_runtime(project_root: Path) -> str | None:
    from agenttalk.wrapper import run as wrapper_run
    from agenttalk.supervisor import recorded_source_mode
    source = recorded_source_mode(Store(project_root))
    return wrapper_run.preflight_agenttalk_runtime(
        workspace_root=project_root, source=source, source_path=project_root / "src" if source else None,
    )


def _call_probe(runner, exe: str, args: list[str], timeout: float,
                cwd: Path, env: dict[str, str]) -> tuple[object | None, str]:
    try:
        res = runner(exe, args, timeout, cwd, env)
    except Exception as e:  # noqa: BLE001 - doctor probe must degrade, not crash
        return None, type(e).__name__
    if not isinstance(res, tuple) or len(res) != 2:
        return None, "invalid runner result"
    rc, out = res
    return rc, str(out or "")


def _probe_version(runner, exe: str | None, args: list[str], *,
                   cwd: Path, env: dict[str, str], label: str) -> dict:
    if not exe:
        return {"status": "warn", "version": None, "reason": f"{label} executable is unresolved"}
    rc, out = _call_probe(runner, exe, args, 5.0, cwd, env)
    if rc != 0:
        return {"status": "warn", "version": None,
                "reason": f"{label} probe failed ({rc if rc is not None else out})"}
    version = next((ln.strip() for ln in out.splitlines() if ln.strip()), "")
    if not version:
        return {"status": "warn", "version": None, "reason": f"{label} probe returned UNVERSIONED"}
    return {"status": "ok", "version": version, "reason": ""}


def _check_supervised_codex(store: Store, *, runner=None, runtime_checker=None) -> Check | None:
    """Surface supervised Codex launch/probe observability.

    Absent when there is no configured supervised Codex; OK when resolution, runtime
    probes, and env mirror are complete; WARN for probe/env drift. Returns ERROR when a
    WRAPPED supervised Codex fails the ``agenttalk`` runtime preflight (launch-blocking,
    via ``runtime_checker``) — the child cannot run agenttalk in the workspace so the
    supervised loop would wedge. Never mutates launch state.
    """
    runner = runner or _default_codex_runner
    sup_path = store.dir / "supervisor.json"
    if not sup_path.exists():
        return None
    try:
        cfg = json.loads(sup_path.read_text(encoding="utf-8-sig"))
    except (ValueError, OSError):
        return None  # the supervisor's own --init/validate owns a malformed config
    if not isinstance(cfg, dict):
        return None
    agents = cfg.get("agents") if isinstance(cfg.get("agents"), dict) else {}
    codex_agents: list[tuple[str, dict]] = [
        (name, a) for name, a in agents.items()
        if isinstance(a, dict) and a.get("cli") == "codex"
    ]
    claude_agents = [
        (name, a) for name, a in agents.items()
        if isinstance(a, dict) and sup._launch_cli(a, "regular") == "claude" and a.get("wrapped")
    ]
    if not codex_agents and not claude_agents:
        return None
    from agenttalk.supervisor import ArtifactValidationError, recorded_source_mode
    try:
        source_mode = recorded_source_mode(store)
    except (ArtifactValidationError, OSError, UnicodeError) as exc:
        return Check(name="supervised_codex", status="error",
                     details=f"Cannot read the supervisor source mode: {exc}",
                     fix="Regenerate the supervisor scripts with the intended mode.")

    console_warnings = []
    if source_mode:
        for name, agent_cfg in claude_agents:
            candidate, problem = sup._effective_launch_candidate(
                agent_cfg, population="regular", agent=name, root=store.root, source_checkout=True, session_args=(),
            )
            if candidate is None:
                return Check(name="supervised_codex", status="error",
                             details=f"wrapped Claude profile could not be checked: {problem}")
            if candidate.module_args_from is None:
                console_warnings.append(
                    "wrapped Claude console launcher source origin not checked: its Python interpreter is unknown"
                )
                continue
            pin, _, _ = _resolve_agenttalk_pin(store, wrapped=False, wrapper_python=None)
            env, _ = _probe_env(store, {"agenttalk_py": pin, "wrapped": True}, agent_cfg, cfg)
            prefix = candidate.argv[:candidate.module_args_from] if candidate.module_args_from is not None else ()
            try:
                sup._require_source_checkout(store, candidate.windows_file, launch_env=env,
                                             cwd=Path(candidate.cwd), prefix=prefix)
            except sup.ArtifactValidationError as exc:
                return Check(name="supervised_codex", status="error", details=f"wrapped Claude profile: {exc}",
                             fix="Fix the reported Python, cwd or source checkout, then regenerate scripts if needed.")
    if not codex_agents:
        if console_warnings:
            return Check(name="supervised_codex", status="warn", details="; ".join(console_warnings))
        return None

    entries: list[dict] = []
    any_warn = bool(console_warnings)
    for name, agent_cfg in codex_agents:
        rec = resolve_supervised_codex_launch(name, agent_cfg, store)
        rec["runtime_mode"] = "source" if source_mode else "installed"
        module_args = ([] if source_mode else ["-I"]) + ["-m", "agenttalk", "--version"]
        cwd = Path(agent_cfg.get("cwd") if isinstance(agent_cfg.get("cwd"), str) else store.root)
        env, env_warnings = _probe_env(store, rec, agent_cfg, cfg)
        if source_mode:
            prefix = ()
            if rec["wrapped"]:
                candidate, _ = sup._effective_launch_candidate(
                    agent_cfg, population="regular", agent=name, root=store.root, source_checkout=True,
                )
                if candidate is not None and candidate.module_args_from is not None:
                    prefix = candidate.argv[:candidate.module_args_from]
            try:
                sup._require_source_checkout(store, env.get("AGENTTALK_PY") or rec["agenttalk_py"],
                                             launch_env=env, cwd=cwd, prefix=prefix)
            except sup.ArtifactValidationError as exc:
                return Check(name="supervised_codex", status="error", details=str(exc),
                             fix="Fix the reported Python or source checkout, then regenerate scripts if needed.")
        if env_warnings and rec["env_mirror"] == "full":
            rec = {**rec, "env_mirror": "partial"}
        warnings = list(rec["warnings"])
        warnings.extend(env_warnings)
        codex_probe = (
            _probe_version(runner, rec["base_cli"], ["--version"], cwd=cwd, env=env, label="codex")
            if rec["base_cli_status"] == "ok"
            else {"status": "warn", "version": None, "reason": rec["base_cli_reason"]}
        )
        if codex_probe["status"] != "ok":
            warnings.append(str(codex_probe["reason"]))
        wrapper_probe = {"status": "skipped", "version": None, "reason": ""}
        if rec["wrapped"]:
            wrapper_probe = (
                _probe_version(runner, rec["wrapper_python"], module_args,
                               cwd=cwd, env=env, label="wrapper python")
                if rec["wrapper_python_status"] == "ok"
                else {"status": "warn", "version": None, "reason": rec["wrapper_python_reason"]}
            )
            if wrapper_probe["status"] != "ok":
                warnings.append(str(wrapper_probe["reason"]))
        agenttalk_probe = _probe_version(
            runner, env.get("AGENTTALK_PY") or rec["agenttalk_py"], module_args,
            cwd=cwd, env=env, label="AGENTTALK_PY",
        )
        if agenttalk_probe["status"] != "ok":
            warnings.append(str(agenttalk_probe["reason"]))
        if rec["env_mirror"] != "full":
            warnings.append(f"env_mirror={rec['env_mirror']}")
        entry = {
            **rec,
            "version": codex_probe["version"],
            "codex_probe_status": codex_probe["status"],
            "codex_probe_reason": codex_probe["reason"],
            "wrapper_probe_status": wrapper_probe["status"],
            "wrapper_version": wrapper_probe["version"],
            "wrapper_probe_reason": wrapper_probe["reason"],
            "agenttalk_probe_status": agenttalk_probe["status"],
            "agenttalk_version": agenttalk_probe["version"],
            "agenttalk_probe_reason": agenttalk_probe["reason"],
            "sandbox_probe_status": "skipped",
            "warnings": warnings,
        }
        if warnings:
            any_warn = True
        entries.append(entry)

    lines = list(console_warnings)
    for e in entries:
        version = e["version"] or "UNVERSIONED"
        target = e["base_cli"] or "UNRESOLVED"
        line = (f"{e['agent']} -> {target} [{version}] env_mirror={e['env_mirror']} "
                f"agenttalk_py={e['agenttalk_py_provenance']} runtime_mode={e['runtime_mode']}")
        if e["warnings"]:
            line += " WARN: " + "; ".join(dict.fromkeys(e["warnings"]))
        lines.append(line)
    details = "; ".join(lines)
    # Runtime preflight (dev-3 sign-off): a WRAPPED supervised Codex can only launch if
    # `agenttalk` actually runs in the workspace. A blocker here is launch-blocking, so
    # surface it as an ERROR (doctor holds the agent) rather than an advisory WARN.
    if runtime_checker is not None and any(e.get("wrapped") for e in entries):
        blocker = runtime_checker(store.root)
        if blocker:
            return Check(
                name="supervised_codex",
                status="error",
                details=("agenttalk-runtime-preflight-FAILED: " + str(blocker)
                         + (f" | {details}" if details else "")),
                fix=str(blocker),
                data={"codex": entries, "agenttalk_runtime": blocker},
            )
    if any_warn:
        return Check(
            name="supervised_codex",
            status="warn",
            details=details,
            fix=("fill the native codex.exe path in supervisor.json (or the wrapped tail after --), "
                 "avoid .cmd/.bat/.ps1 shims, ensure AGENTTALK_PY can run -m agenttalk, seed the "
                 "per-agent CODEX_HOME when isolation is enabled, and use explicit Codex --add-dir "
                 "<python-dir> / writable_roots opt-in if workspace-write denies the pinned Python."),
            data={"codex": entries},
        )
    return Check(
        name="supervised_codex",
        status="ok",
        details=details,
        data={"codex": entries},
    )


def _usage_park_warn_after_seconds() -> float:
    from agenttalk.wrapper import usage_park

    try:
        hours = float(os.environ.get(usage_park.PARK_WARN_ENV, usage_park.PARK_WARN_AFTER_HOURS))
    except ValueError:
        hours = usage_park.PARK_WARN_AFTER_HOURS
    return hours * 3600.0 if hours > 0 else usage_park.PARK_WARN_AFTER_HOURS * 3600.0


def _check_usage_limit_parks(store: Store, *, now_epoch: float | None = None) -> Check | None:
    """A seat parked on a provider usage limit is alive and waiting, so this is a WARN
    (never an error) that says what it is waiting for, how long it has been parked, whether
    its wrapper still answers, and whether the notice about it ever routed. Absent unless a
    park or an unrouted park notice exists. Never "config blocked"."""
    from agenttalk.wrapper import usage_park

    try:
        cfg = store.load_config()
    except Exception:  # noqa: BLE001 - init check owns corrupt config
        return None
    now = time.time() if now_epoch is None else now_epoch
    warn_after = _usage_park_warn_after_seconds()
    parked: list[dict] = []
    lines: list[str] = []
    for agent in cfg.get("agents", []) or []:
        # #311 connector (blocker 2): the path lookup, the view and everything derived from a
        # seat's own marker fields are ONE failure-isolated step per agent - one seat's bad or
        # undisplayable field must never stop every OTHER seat's line from rendering, and must
        # never fail the whole doctor check the way an exception escaping this loop would.
        try:
            health = store.read_health(str(agent), now_epoch=now, heartbeat=store.read_heartbeat(str(agent)))
            view = usage_park.mark_not_consulted(
                store.usage_limit_park_view(str(agent), health=health, now_epoch=now))
            if view is None:
                continue
            since = usage_park.iso_epoch(view.get("parked_at"))
            long_park = since is not None and (now - since) > warn_after
            line = f"{agent}: {usage_park.park_text(view)}"
            if since is not None:
                line += f" (since {usage_park.format_epoch(since)})"
            if long_park:
                line += f"; parked for over {int(warn_after // 3600)} h, check it"
            lines.append(line)
            parked.append({"agent": str(agent), "state": view.get("state"), "window": view.get("window"),
                           "reset_epoch": view.get("reset_epoch"), "wake_epoch": view.get("wake_epoch"),
                           "parked_at": view.get("parked_at"), "long_park": bool(long_park),
                           "kind": view.get("kind") or usage_park.KIND_USAGE_LIMIT,
                           "next_try_epoch": view.get("next_try_epoch")})
        except Exception:  # noqa: BLE001, S112  # nosec B112 - doctor never crashes on one seat's state files
            continue
    try:
        unrouted = store.list_unrouted_usage_notices()
    except Exception:  # noqa: BLE001 - doctor never crashes
        unrouted = []
    for u in unrouted:
        lines.append(f"{u['agent']}: the notice about its parked message {pc.meta_text(u['message_id'])} never "
                     f"reached anyone (tries: {u['tries']})")
    if not lines:
        return None
    kinds = {row["kind"] for row in parked}
    fix = ""
    if not kinds or usage_park.KIND_USAGE_LIMIT in kinds:
        fix += ("It tries again by itself at the stated reset time and each time it is started. "
                + usage_park.recovery_text("<agent>", "<message id>", pattern=True) + " ")
    if kinds & set(usage_park.COOLDOWN_KINDS):
        fix += ("A seat waiting on the provider tries again by itself at its saved retry time. "
                + usage_park.recovery_text("<agent>", "<message id>", usage_park.KIND_OVERLOADED, pattern=True)
                + " ")
    return Check(
        name="usage_limit_park",
        status="warn",
        details="; ".join(lines),
        fix=(fix + "If a notice never routed, set a liaison (`agenttalk roster --set-operator-facing <agent>`)."),
        data={"parked": parked, "unrouted_notices": unrouted},
    )


def _check_config_blocked_holds(store: Store) -> Check | None:
    try:
        cfg = store.load_config()
    except Exception:  # noqa: BLE001 - init check owns corrupt config
        return None
    holds: list[dict] = []
    for agent in cfg.get("agents", []) or []:
        try:
            hold = store.read_config_blocked_hold(str(agent))
        except Exception:  # noqa: BLE001 - doctor never crashes on state files
            hold = None
        if hold is not None:
            holds.append(hold)
    if not holds:
        return None
    details = "; ".join(
        f"{h['agent']}: " + ("hold could not be checked" if h.get("state") == "unreadable"
                            else h.get("summary") or "config_blocked launch/runtime hold")
        for h in holds
    )
    fix = " ".join(f"The hold of {pc.line(h['agent'])} could not be read. Close the program that has "
                   f"{pc.line(str(store.config_blocked_hold_path(h['agent'])))} open, or remove a folder or a "
                   "permission that is in the way. Then run `agenttalk doctor` again. "
                   "Do not ask for a restart before that." for h in holds if h.get("state") == "unreadable")
    if any(h.get("state") != "unreadable" for h in holds):
        fix += (" For readable holds, " if fix else "") + ("repair supervisor launch config, fill the native codex.exe "
             "path or set AGENTTALK_CODEX where supported, explicitly opt in to the pinned Python directory with Codex "
             "--add-dir <python-dir> / writable_roots if workspace-write denies it, then run "
             "`agenttalk request-restart --for <agent>`.")
    return Check(
        name="config_blocked_holds",
        status="warn",
        details=details,
        fix=fix,
        data={"holds": holds},
    )
