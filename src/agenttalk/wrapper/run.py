"""The wrapper's I/O shell: launch a CLI in structured-stream mode, read its
stdout, parse + adapt each line to normalized events, and drive the engine
(heartbeat / render / degraded). This is the ONLY wrapper module that touches a
subprocess, the console, or the store - everything else is pure and unit-tested
without it.

Testability: the stream SOURCE and all three sinks are injectable. Tests pass a
fake line iterator (no subprocess) and fake sinks; production defaults spawn the
real CLI and wire heartbeat -> store.write_heartbeat and degraded-escalation ->
a restart-request marker.
"""

from __future__ import annotations

import codecs
import contextlib
import errno
import hashlib
import io
import json
import os
from pathlib import Path
import re
import shlex
import shutil
# subprocess spawns ONLY the operator-provided CLI launch command; never shell=True.
import subprocess  # nosec B404
import sys
import tempfile
import threading
import time
import uuid
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .turn_watchdog import TurnWatchdogConfig
from datetime import datetime, timezone
from functools import partial

from agenttalk import health as health_model
from agenttalk import lane_occupancy, launch_admission
from agenttalk import threads as _threads
from agenttalk.interpreter_path import launch_path
from agenttalk.redaction import normalize_child_output_tail
from agenttalk.store import LEAD_LOOP_LEASE_ENV, fresh_request_id, write_observation

from . import claude_adapter, codex_adapter
from . import usage_park as _usage_park
from .conversation_reading import DispatchFold as _DispatchFold
from .degraded import DegradedConfig, DegradedDetector
from .events import Event, EventType
from .framework import WrapperEngine
from .health import WrapperHealthWriter, provider_wait_detail

# cli -> event mapper.
_ADAPTERS: dict[str, Callable[[object], list[Event]]] = {
    "codex": codex_adapter.map_event,
    "claude": claude_adapter.map_event,
}
# #683: the stream event that ends a whole CLI invocation. Claude reports turn_finished for every
# assistant message, tool-use ones too, so the exit grace waits for its final result instead.
_INVOCATION_END_TYPES = {"claude": frozenset({"result"}), "codex": frozenset({"turn.completed", "turn.failed"})}


def _ends_invocation(cli: str, raw: object) -> bool:
    kind = raw.get("type") if isinstance(raw, dict) else None  # any JSON value: a list or object never ends it
    return isinstance(kind, str) and kind in _INVOCATION_END_TYPES.get(cli, ())
# Codex has no observed real tool-call-leak signature yet -> detect + log, never
# escalate. Claude's leak (tool-call markup as assistant text) is the cataloged
# high-confidence signature -> escalation-enabled.
_TELEMETRY_ONLY = {"codex": True, "claude": False}
_NO_CHILD_WINDOW_ENV = "AGENTTALK_NO_CHILD_WINDOW"
WRAPPER_GENERATION_ENV = "AGENTTALK_WRAPPER_GENERATION"
INBOUND_REQUEST_ID_ENV = "AGENTTALK_INBOUND_REQUEST_ID"
_WRAPPER_LOG_ENV_NAMES = {
    "AGENTTALK_WRAPPER_STDOUT_LOG",
    "AGENTTALK_WRAPPER_STDERR_LOG",
    "AGENTTALK_WRAPPER_LOG_MAX_BYTES",
    "AGENTTALK_WRAPPER_LOG_SEGMENTS",
    "AGENTTALK_WRAPPER_LOG_NONCE",
}
OVH_QWEN_CLAUDE_MAX_OUTPUT = "32768"
_BENIGN_PIPE_TEARDOWN_ERRNOS = {errno.EINVAL, errno.EPIPE}
_WATCHDOG_STREAM_POLL_SECONDS = 0.05
_WATCHDOG_STREAM_READ_BYTES = 64 * 1024
# #683: how long the wrapper keeps reading after the model child exited and its turn finished; then
# a leftover process that inherited the pipe no longer keeps it waiting, even while it still writes.
OUTPUT_GRACE_AFTER_EXIT_SECONDS = 2.0


class _GatewayChildCapUnavailable(RuntimeError):
    """The wrapper could not durably issue a scoped paid-child credential.

    ``transient`` marks an operator-resolvable gateway HOLD (a durable accounting hold, an
    unresolved prior attempt, or a clock rollback awaiting reconcile - i.e. any ``LedgerHold``).
    A transient cause classifies CLASS_GATEWAY_HELD: the head is parked WITHOUT persisting an
    attempt and re-drives every poll, so a worker blocked only because the gateway is held
    self-heals when the hold clears, instead of sticky-parking as config_blocked forever (#62).
    A NON-transient cause (missing message id, a local exec/config denial, ChildTurnCapExceeded
    - which is a LedgerBlocked, deliberately NOT a LedgerHold) stays config_blocked."""

    def __init__(self, message: str, *, transient: bool = False) -> None:
        super().__init__(message)
        self.transient = transient

# Legacy infra-like text markers. These are low-confidence hints only; they deliberately
# no longer classify known_global_infra without a structured CLI status/rate-limit fact.
# NOTE: bare "blocked" is DELIBERATELY excluded - it would shadow the content-policy
# poison markers ("blocked by safety" / "blocked by content policy").
_INFRA_ERROR_MARKERS = (
    "rate limit", "rate_limit", "ratelimit", "too many requests", "429", "529",
    "overloaded", "quota", "usage limit", "capacity",
    "timeout", "timed out", "deadline exceeded",
    "unavailable", "service unavailable", "temporarily", "try again",
    "internal server error", "bad gateway", "gateway timeout", " 500", " 502", " 503",
    " 504", "http 5", "5xx",
    "connection", "network", "econn", "reset by peer", "broken pipe",
    "unauthorized", "authentication", "invalid api key", "api key", "credential",
    "401", "403",
    # edge / WAF / reverse-proxy block (lead C4(b)): a gateway/proxy/firewall block is an
    # outage signature, not message-content - err toward INFRA (retry + escalate, never DL@3).
    "forbidden", "waf", "firewall", "proxy", "upstream",
    # token/quota RATE windows (lead 4th-verify P1 #2 + codex expansion): "maximum number of
    # tokens per minute exceeded" / "...per day" / "TPM" is a rate/quota LIMIT (outage), NOT
    # this message being too big - infra-first so it never false-DLs a healthy message during a
    # rate window. ("quota" + "usage limit" are already infra markers above.)
    "per minute", "per day", "per hour", "tokens per", "tpm", "daily token",
)
# #145: a NARROW, HIGH-CONFIDENCE subset of the above, trusted as CLASS_INFRA on TEXT
# ALONE - unlike _INFRA_ERROR_MARKERS (which is deliberately never authoritative without
# a structured CLI status/rate-limit fact; see the comment above it). This narrower set
# exists for the one place where no structured fact can EVER be available in principle:
# a launch-time failure before the child has emitted a single parseable JSON line (a
# spawn-time OSError, or a child that exits in well under a second printing only prose -
# the wrap-loop-survival incidents this fixes: 0.29s/2.81s child lifetimes, no TURN_STARTED
# event, so no adapter ever ran to produce a structured fact at all). Deliberately excludes
# every generic/broad marker from the legacy list above (timeouts, connection/network,
# 401/403/auth, 5xx, WAF/proxy) - those have real false-positive risk on raw pre-JSON text
# and already have their own dedicated classifiers elsewhere; only phrasing that is
# essentially unambiguous evidence of a rate/usage/quota limit is trusted here.
_UNSTRUCTURED_RATE_LIMIT_MARKERS = (
    "rate limit", "rate_limit", "ratelimit", "too many requests",
    "usage limit", "quota", "overloaded", "429", "529",
    "per minute", "per day", "per hour", "tokens per", "tpm", "daily token",
)
_STRUCTURED_API_INFRA_STATUSES = frozenset({429, 529})
_STRUCTURED_AUTH_STATUSES = frozenset({401, 403})
_STRUCTURED_AUTH_MARKERS = (
    "auth", "authentication", "unauthorized", "credential", "api_key", "api key",
)


_AGENTTALK_COMMAND_TOKENS = frozenset({"agenttalk", "agenttalk.cmd", "agenttalk.exe"})
_PYTHON_COMMAND_TOKENS = frozenset({"python", "python.exe", "python3", "python3.exe", "py", "py.exe"})
_PYTHON_ENV_COMMAND_TOKENS = frozenset({
    "$env:agenttalk_py",
    "%agenttalk_py%",
    "$agenttalk_py",
    "${agenttalk_py}",
    # PowerShell's braced env form. The bash `${agenttalk_py}` spelling was already
    # here, so omitting this one left `& ${env:AGENTTALK_PY} -m agenttalk reply`
    # unrecognized -- the same silent-loss class as the parenthesized form.
    "${env:agenttalk_py}",
})
_PY_LAUNCHER_COMMAND_TOKENS = frozenset({"py", "py.exe"})
_PYTHON_VERSIONED_BASENAME_RE = re.compile(
    r"^python\d+(?:\.\d+)*(?:\.exe)?$",
    re.IGNORECASE,
)
_POWERSHELL_COMMAND_TOKENS = frozenset({"pwsh", "pwsh.exe", "powershell", "powershell.exe"})
_CMD_COMMAND_TOKENS = frozenset({"cmd", "cmd.exe"})
_POSIX_SHELL_COMMAND_TOKENS = frozenset({"sh", "sh.exe", "bash", "bash.exe"})
_REQUIRED_BUS_WRITE_VERBS = frozenset({"reply", "send", "escalate", "relay operator-answer", "relay operator-command"})
_BEST_EFFORT_BUS_VERBS = frozenset({"composing"})
_CHECK_BUS_VERBS = frozenset({"check"})
_CLASSIFIED_BUS_VERBS = _REQUIRED_BUS_WRITE_VERBS | _BEST_EFFORT_BUS_VERBS | _CHECK_BUS_VERBS
_BUS_GLOBAL_OPTIONS_WITH_VALUE = frozenset({"--root"})
BUS_KIND_OK_OR_NO_SIGNAL = "ok_or_no_signal"
BUS_KIND_CONFIG_BLOCKED = "config_blocked"
BUS_KIND_SEMANTIC_FAILURE = "bus_write_semantic_failure"
BUS_KIND_UNKNOWN_FAILURE = "bus_write_unknown_failure"
BUS_KIND_AMBIGUOUS_TRANSIENT = "ambiguous_transient"
SETUP_KIND_FAILURE = "setup_failure"
SETUP_WORKTREE_BRANCH_ALREADY_CHECKED_OUT = "worktree_branch_already_checked_out"
_FAILED_TOOL_STATUSES = frozenset({
    "failed", "failure", "error", "errored", "cancelled", "canceled",
    "timeout", "timed_out",
})
_INTERPRETER_NOT_FOUND_RE = re.compile(
    r"(?<![\w.])(?:python(?:3)?|py)(?:\.exe)?\b.*"
    r"(not recognized|command not found|no such file|"
    r"filenotfounderror|winerror 2|createprocess error 2|could not be started)|"
    r"(not recognized|command not found|no such file).*"
    r"(?<![\w.])(?:python(?:3)?|py)(?:\.exe)?\b",
    re.IGNORECASE,
)
_AGENTTALK_ARGPARSE_RE = re.compile(
    r"usage:\s*(?:python\s+-m\s+)?agenttalk\s+[a-z0-9_-]+.*"
    r"(error:|invalid choice|unrecognized arguments)",
    re.IGNORECASE | re.DOTALL,
)
# #1299: more refusals made before anything is written (the #1257 kinds below are handled there). Matched only as the
# opening words of the output: exit status 2 and a word somewhere in the text also follow a failure AFTER the write.
_CLI_REFUSED_BEFORE_WRITE = re.compile(
    r"agenttalk reply: (?:--to-id \S+ not found: |no messages in |--kind task |--na |request \S+ was rescinded by )"
    r"|agenttalk (?:reply|send|escalate): refusing - "
    r"|agenttalk send: (?:--kind \S+ is not allowed |'[^'\n]*' is retired )"
    r"|agenttalk escalate: (?:--origin-request and |invalid typed attention )"
    r"|agenttalk: (?:no peer identity: |unknown kind |(?:task|review|proposal)-\w+ status(?: must |=))"
    r"|usage: agenttalk \[-h\].*?\nagenttalk: error: unrecognized arguments: ", re.DOTALL)
_AGENTTALK_CHECK_SAFETY_MARKERS = (
    "rescinded",
    "superseded",
    "unknown request",
    "unknown request id",
)
_EXEC_DENIAL_MARKERS = (
    "access is denied",
    "permission denied",
    "winerror 5",
    "win error 5",
    "createprocess error 5",
    "eacces",
)
_EXEC_DENIAL_CODE_RE = re.compile(r"\b(?:os error|error)\s+5\b", re.IGNORECASE)
_AGENTTALK_RUNTIME_RE = re.compile(
    r"\b(import\s+agenttalk|agenttalk\.__file__|agenttalk runtime|agenttalk source|"
    r"agenttalk package|src[\\/]+agenttalk[\\/]+__init__\.py|"
    r"agenttalk[\\/]+__init__\.py)\b",
    re.IGNORECASE,
)
_OUT_OF_WORKSPACE_SOURCE_MARKERS = (
    "out-of-workspace",
    "outside the workspace",
    "outside workspace",
    "sibling source",
)
_AGENTTALK_IMPORT_PROBE = (
    "import agenttalk,json; "
    "print(json.dumps({'file': getattr(agenttalk, '__file__', None)}))"
)
# Both start-up checks (#714). Without saved compiled files Python recompiles agenttalk on every start: measured
# up to 3.7 s for `-m agenttalk --version` (Windows, Python 3.14) and 5.1 s on a contributor's machine, against
# about 0.3 s warm. 30 s clears that several times over and still ends a check that hangs (one exception on Windows:
# see _run_startup_check).
STARTUP_CHECK_TIMEOUT = 30.0
_AGENTTALK_MISSING_MODULE_RE = re.compile(
    r"(modulenotfounderror:.*no module named ['\"]?agenttalk['\"]?|"
    r"no module named ['\"]?agenttalk['\"]?)",
    re.IGNORECASE,
)
_AGENTTALK_BROKEN_IMPORT_RE = re.compile(
    r"(syntaxerror|importerror|traceback).*"
    r"(agenttalk[\\/]+__init__\.py|src[\\/]+agenttalk[\\/]+__init__\.py|"
    r"import\s+agenttalk)",
    re.IGNORECASE | re.DOTALL,
)
_WINDOWS_SHIM_EXTENSIONS = frozenset({".cmd", ".bat", ".ps1"})
_SPAWN_CONFIG_WINERRORS = frozenset({2, 3, 193, 267})
_NPM_CODEX_WIN32_X64_TRIPLES = frozenset({"x86_64-pc-windows-msvc"})


@dataclass(frozen=True)
class LaunchPreflightResult:
    argv: list[str]
    blocked: str | None = None


def _compact_text(value: object, limit: int = 240) -> str:
    return " ".join(str(value or "").split())[:limit]


def _format_argv(argv: list[str]) -> str:
    return " ".join(str(part) for part in argv)


def _command_text(command: object) -> str:
    if isinstance(command, (list, tuple)):
        return " ".join(str(part) for part in command)
    return str(command or "")


def _split_command_string(text: str) -> list[str] | None:
    tokens: list[str] = []
    buf: list[str] = []
    quote: str | None = None
    in_token = False
    idx = 0
    while idx < len(text):
        ch = text[idx]
        if quote is not None:
            if ch == "\\" and idx + 1 < len(text) and text[idx + 1] == quote:
                buf.append(text[idx + 1])
                idx += 2
                continue
            if ch == quote:
                if idx + 1 < len(text) and text[idx + 1] == quote:
                    buf.append(ch)
                    idx += 2
                    continue
                quote = None
            else:
                buf.append(ch)
            idx += 1
            continue
        if ch in ("'", '"'):
            quote = ch
            in_token = True
        elif ch.isspace():
            if in_token:
                tokens.append("".join(buf))
                buf = []
                in_token = False
        else:
            buf.append(ch)
            in_token = True
        idx += 1
    if quote is not None:
        return None
    if in_token:
        tokens.append("".join(buf))
    return tokens


def _command_tokens(command: object) -> list[str] | None:
    if isinstance(command, (list, tuple)):
        return [str(part) for part in command]
    return _split_command_string(str(command or ""))


def _clean_argument_token(token: str) -> str:
    return token.strip().strip("'\"").strip("),;")


def _clean_program_token(token: str) -> str:
    clean = _clean_argument_token(token).lstrip("&")
    if "(" in clean:
        clean = clean.rsplit("(", 1)[-1]
    return clean.strip("'\"()[]{}")


def _program_basename(token: str) -> str:
    clean = _clean_program_token(token)
    return clean.replace("\\", "/").rsplit("/", 1)[-1].casefold()


def _python_program_kind(token: str) -> str | None:
    env_token = _clean_argument_token(token).lstrip("&").casefold()
    base = _program_basename(token)
    # A PowerShell call tail can parenthesize the interpreter (`& ($env:AGENTTALK_PY)`),
    # leaving a leading paren that `_clean_argument_token()` does not strip -- so compare
    # the fully cleaned program form too. Missing this makes `_bus_command_verb()` return
    # None for a real `agenttalk reply`, and a failed bus write then goes unattributed:
    # exactly the commit-without-a-durable-reply this module exists to prevent.
    if env_token in _PYTHON_ENV_COMMAND_TOKENS or base in _PYTHON_ENV_COMMAND_TOKENS:
        return "python"
    if base in _PY_LAUNCHER_COMMAND_TOKENS:
        return "py"
    if base in _PYTHON_COMMAND_TOKENS or _PYTHON_VERSIONED_BASENAME_RE.fullmatch(base):
        return "python"
    return None


def _is_agenttalk_program(token: str) -> bool:
    return _program_basename(token) in _AGENTTALK_COMMAND_TOKENS


def _drop_shell_call_prefix(tokens: list[str]) -> list[str]:
    while tokens and _clean_argument_token(tokens[0]) == "&":
        tokens = tokens[1:]
    return tokens


def _bus_command_verb_after_agenttalk(args: list[str]) -> str | None:
    idx = 0
    while idx < len(args):
        token = _clean_argument_token(args[idx])
        if not token:
            idx += 1
            continue
        low = token.casefold()
        if any(low.startswith(f"{opt}=") for opt in _BUS_GLOBAL_OPTIONS_WITH_VALUE):
            idx += 1
            continue
        if low in _BUS_GLOBAL_OPTIONS_WITH_VALUE:
            if idx + 1 >= len(args):
                return None
            idx += 2
            continue
        if low.startswith("-"):
            return None
        if any(
            _clean_argument_token(arg).casefold() in {"-h", "--help"}
            for arg in args[idx + 1:]
        ):
            # argparse treats either token as the help action even when it
            # follows a write-shaped subcommand. Help never attempts a write.
            return None
        if low == "relay" and idx + 1 < len(args):
            subcommand = _clean_argument_token(args[idx + 1]).casefold()
            if subcommand in {"operator-answer", "operator-command"}:
                return f"relay {subcommand}"
        return low
    return None


def _python_module_agenttalk_verb(args: list[str], program_kind: str) -> str | None:
    module_argv = launch_admission.python_agenttalk_module_argv(
        [_clean_argument_token(argument) for argument in args],
        program_kind=program_kind,
    )
    if module_argv is None:
        return None
    return _bus_command_verb_after_agenttalk(list(module_argv))


def _launcher_payload_tokens(program: str, args: list[str]) -> list[str] | None:
    base = _program_basename(program)
    if base in _POWERSHELL_COMMAND_TOKENS:
        switches = {"-command", "-c"}
    elif base in _CMD_COMMAND_TOKENS:
        switches = {"/c"}
    elif base in _POSIX_SHELL_COMMAND_TOKENS:
        switches = {"-c", "-lc", "-cl"}
    else:
        return None
    for idx, arg in enumerate(args):
        if _clean_argument_token(arg).casefold() in switches:
            return args[idx + 1:] or None
    return None


def _bus_command_verb_from_tokens(tokens: list[str], depth: int = 0) -> str | None:
    tokens = _drop_shell_call_prefix(tokens)
    if not tokens:
        return None
    program, args = tokens[0], tokens[1:]
    if _is_agenttalk_program(program):
        return _bus_command_verb_after_agenttalk(args)
    python_kind = _python_program_kind(program)
    if python_kind is not None:
        return _python_module_agenttalk_verb(args, python_kind)
    if depth >= 3:
        return None
    payload = _launcher_payload_tokens(program, args)
    if payload is None:
        return None
    if len(payload) == 1:
        payload = _split_command_string(payload[0])
        if payload is None:
            return None
    # Recognition completeness line: standard direct/python -m/py/one-level launcher
    # forms with --root and normal \" / "" quoting are classified. Unknown globals,
    # unknown interpreters, multi-level mixed escaping, pathological quotes, and
    # launcher payloads that only echo/search an agenttalk string deliberately fail
    # open; a masked odd reply is safer than false-disposing a healthy message.
    return _bus_command_verb_from_tokens(payload, depth + 1)


def _agenttalk_py() -> str:
    # As the process was started, not resolved through links (#493): a linked virtual environment
    # on Linux/macOS only finds agenttalk when its own python path is used. Windows is unchanged.
    return launch_path()


def runtime_module_args(*, source: bool) -> list[str]:
    return ([] if source else ["-I"]) + ["-m", "agenttalk"]


def select_runtime_mode(python: str, cwd: Path, env: dict[str, str]) -> str:
    """Compare the already loaded package with the isolated interpreter's package."""
    import agenttalk

    bound = Path(agenttalk.__file__).resolve(strict=True)
    source = False
    for entry in env.get("PYTHONPATH", "").split(os.pathsep):
        if not entry:
            continue
        path = Path(entry).resolve()
        if path == cwd.resolve():
            continue
        if path.name == "src" and (path.parent / "pyproject.toml").is_file() and (
            path / "agenttalk" / "__init__.py"
        ).is_file():
            try:
                if os.path.samefile(path / "agenttalk" / "__init__.py", bound):
                    source = True
            except OSError:
                continue
    try:
        rc, output = _run_startup_check([python, "-I", "-c", _AGENTTALK_IMPORT_PROBE], str(cwd), env,
                                        STARTUP_CHECK_TIMEOUT)
        if rc == 0:
            for line in reversed(output.splitlines()):
                try:
                    file = json.loads(line).get("file")
                except (ValueError, AttributeError):
                    continue
                if file:
                    if os.path.samefile(bound, file):
                        return "installed"
                    if source:
                        return "source"
                break
        elif source and _AGENTTALK_MISSING_MODULE_RE.search(output):
            return "source"
    except (OSError, subprocess.SubprocessError) as exc:
        raise ValueError("the isolated agenttalk identity probe could not run") from exc
    raise ValueError(
        "cannot verify the pinned installed agenttalk; -I cannot see pip --user installs; "
        "install it in this Python environment or select a deliberate source PYTHONPATH"
    )


def _ovh_qwen_claude_config_dir(workspace: Path) -> str:
    profile = (workspace / ".agenttalk" / "gateway" / "claude-profile").resolve()
    try:
        profile.relative_to(workspace)
    except ValueError as exc:
        raise ValueError(
            "ovh-qwen Claude profile must resolve inside the project workspace"
        ) from exc
    return str(profile)


def child_claude_config_dir(
    workspace_root: str | os.PathLike[str] | None = None, backend_profile: str | None = None,
) -> str | None:
    """The Claude config folder a wrapped claude child uses: the ovh-qwen
    workspace profile, else the inherited ``CLAUDE_CONFIG_DIR`` (None means the
    default ``~/.claude``). Capacity readings bind to this same folder (#301)."""
    if backend_profile == "ovh-qwen":
        workspace = Path(workspace_root).resolve() if workspace_root else _workspace_root()
        return _ovh_qwen_claude_config_dir(workspace)
    return os.environ.get("CLAUDE_CONFIG_DIR") or None


def _child_env(
    workspace_root: str | os.PathLike[str] | None = None,
    *,
    wrapper_generation: str | None = None,
    inbound_request_id: str | None = None,
    backend_profile: str | None = None,
    profile_env: dict[str, str] | None = None,
    gateway_capability: str | None = None,
    agent: str | None = None,
) -> dict[str, str]:
    """The environment a model child starts with. ``agent`` (#354) is the seat the wrapper serves, and it is
    AUTHORITATIVE for the child's identity: the child's AGENTTALK_SELF is that seat, whatever the wrapper itself
    inherited (nothing, an empty value, or another seat's name from the launching shell). Progress, composing and
    ordinary sends resolve their identity from this variable, so a stale value would send them under the wrong
    name or stop them. Without ``agent`` the environment is left exactly as inherited."""
    workspace = Path(workspace_root).resolve() if workspace_root else _workspace_root()
    if backend_profile == "ovh-qwen":
        from agenttalk.ovh_gateway import MODEL_ALIAS

        allowed_names = {
            "path",
            "systemroot",
            "windir",
            "temp",
            "tmp",
            "pythonutf8",
            "pythonioencoding",
        }
        env = {
            key: value
            for key, value in os.environ.items()
            if key.casefold() in allowed_names or key.upper().startswith("AGENTTALK_")
        }
        injected = dict(profile_env or {})
        allowed_injected = {
            "ANTHROPIC_BASE_URL",
            "ANTHROPIC_AUTH_TOKEN",
            "ANTHROPIC_MODEL",
            "CLAUDE_CODE_MAX_OUTPUT_TOKENS",
        }
        unexpected = set(injected) - allowed_injected
        if unexpected:
            raise ValueError(f"ovh-qwen profile env contains unsupported keys: {sorted(unexpected)}")
        if injected.get("ANTHROPIC_BASE_URL") != "http://127.0.0.1:4000":
            raise ValueError("ovh-qwen requires the pinned loopback gateway URL")
        if not injected.get("ANTHROPIC_AUTH_TOKEN"):
            raise ValueError("ovh-qwen requires an injected front token")
        if injected.get("ANTHROPIC_MODEL") not in {None, MODEL_ALIAS}:
            raise ValueError("ovh-qwen requires the pinned model alias")
        injected["ANTHROPIC_MODEL"] = MODEL_ALIAS
        if injected.get("CLAUDE_CODE_MAX_OUTPUT_TOKENS") not in {
            None,
            OVH_QWEN_CLAUDE_MAX_OUTPUT,
        }:
            raise ValueError("ovh-qwen requires the pinned output-token cap")
        injected["CLAUDE_CODE_MAX_OUTPUT_TOKENS"] = (
            OVH_QWEN_CLAUDE_MAX_OUTPUT
        )
        injected["MAX_THINKING_TOKENS"] = "0"
        # The front token is a controller-only mint credential. It must not
        # reach executable preflight or the model child. A paid child receives
        # only the scoped capability minted immediately before its spawn.
        injected.pop("ANTHROPIC_AUTH_TOKEN")
        if gateway_capability is not None:
            from agenttalk.ovh_gateway import child_capability_from_header

            if child_capability_from_header(f"Bearer {gateway_capability}") is None:
                raise ValueError("ovh-qwen child turn capability is malformed")
            injected["ANTHROPIC_AUTH_TOKEN"] = gateway_capability
        # Never inherit provider credentials or an ambient Claude token. The
        # controller starts with the issuer token; the real paid child gets
        # only its message-scoped capability instead.
        for key in list(env):
            if key.casefold() in {
                "anthropic_api_key",
                "anthropic_auth_token",
                "ovh_key",
            }:
                env.pop(key, None)
        for key in (
            LEAD_LOOP_LEASE_ENV,
            WRAPPER_GENERATION_ENV,
            INBOUND_REQUEST_ID_ENV,
            *_WRAPPER_LOG_ENV_NAMES,
        ):
            env.pop(key, None)
        env.update(injected)
        # Claude Code must not discover the operator's normal ~/.claude profile
        # through the same-user OS home fallback. This workspace-scoped profile
        # is disposable with the watched-trial clone and contains no operator
        # credentials or history.
        env["CLAUDE_CONFIG_DIR"] = child_claude_config_dir(workspace, backend_profile)
        # The allowlist above drops HOME/USERPROFILE/LOCALAPPDATA/APPDATA, so a bus
        # command the child shells out to (e.g. `agenttalk reply`) cannot resolve
        # Path.home() and crashes in signing.default_keys_dir() BEFORE it can even
        # decide signing is off ("RuntimeError: Could not determine home directory").
        # Point the full home set at the disposable workspace clone: gives the child a
        # resolvable home WITHOUT leaking the operator's real home to the paid external
        # worker. LOCALAPPDATA is what agenttalk's own path resolution reads today;
        # APPDATA (Roaming) is included so Windows-native child tooling that consults
        # %APPDATA% (npm, credential helpers, Python user site) also stays scoped
        # to the clone instead of falling back to the operator profile. If HMAC signing
        # is later enforced, wire the child's key via AGENTTALK_HMAC_KEY_FILE rather than
        # widening this to the operator's LOCALAPPDATA.
        _scoped_home = str(workspace)
        env["HOME"] = _scoped_home
        env["USERPROFILE"] = _scoped_home
        env["LOCALAPPDATA"] = str(workspace / "AppData" / "Local")
        env["APPDATA"] = str(workspace / "AppData" / "Roaming")
    elif backend_profile is not None:
        raise ValueError(f"unsupported backend_profile {backend_profile!r}")
    else:
        # Preserve the historical environment for every ordinary backend except
        # controller-only ownership/diagnostic markers. Wrapper-log paths and the
        # launch nonce belong to this process; model children must not reopen or
        # truncate the ring, or learn an operator-local diagnostic path.
        env = {
            k: v
            for k, v in os.environ.items()
            if k not in {
                LEAD_LOOP_LEASE_ENV,
                WRAPPER_GENERATION_ENV,
                INBOUND_REQUEST_ID_ENV,
                *_WRAPPER_LOG_ENV_NAMES,
            }
        }
    env["AGENTTALK_PY"] = _agenttalk_py()
    env["AGENTTALK_ROOT"] = str(workspace)
    if isinstance(agent, str) and agent:
        env["AGENTTALK_SELF"] = agent
        env["AGENTTALK_TURN_STORE"] = str((workspace / ".agenttalk").resolve())
    if isinstance(wrapper_generation, str) and wrapper_generation:
        env[WRAPPER_GENERATION_ENV] = wrapper_generation
    if isinstance(inbound_request_id, str) and inbound_request_id:
        env[INBOUND_REQUEST_ID_ENV] = inbound_request_id
    return env


def _child_creationflags(
    env: dict[str, str] | None = None,
    *,
    is_windows: bool | None = None,
    create_no_window: int | None = None,
) -> int:
    """Windows creation flags for wrapper-spawned CLI children.

    The supervisor uses ``Start-Process -WindowStyle Hidden`` for the wrapper
    process and sets ``AGENTTALK_NO_CHILD_WINDOW=1`` so the wrapper's own Popen
    child cannot create a visible console.
    """
    if is_windows is None:
        is_windows = os.name == "nt"
    if not is_windows:
        return 0
    marker = (env or os.environ).get(_NO_CHILD_WINDOW_ENV)
    if str(marker or "").strip().lower() not in {"1", "true", "yes", "on"}:
        return 0
    flag = create_no_window if create_no_window is not None else getattr(subprocess, "CREATE_NO_WINDOW", 0)
    return int(flag or 0)


def _child_window_kwargs(env: dict[str, str] | None = None) -> dict[str, int]:
    flags = _child_creationflags(env)
    return {"creationflags": flags} if flags else {}


def _is_benign_pipe_teardown_error(exc: OSError) -> bool:
    """Windows overlapped stdout pipes can raise during EOF teardown."""
    return exc.errno in _BENIGN_PIPE_TEARDOWN_ERRNOS


def _iter_suppressing_benign_pipe_teardown(lines: Iterable[str]) -> Iterator[str]:
    try:
        yield from lines
    except OSError as exc:
        if not _is_benign_pipe_teardown_error(exc):
            raise


def _close_pipe_suppressing_benign_pipe_teardown(pipe) -> None:
    if pipe is None:
        return
    if getattr(pipe, "closed", False):
        return
    try:
        pipe.close()
    except OSError as exc:
        if not _is_benign_pipe_teardown_error(exc):
            raise


def _read_ready_pipe_chunk(pipe, *, peek=False) -> bytes | None:
    """Read one available binary chunk without waiting for a line or pipe EOF.

    ``None`` means the pipe is still open but has no bytes ready; ``b""`` means
    EOF.  The watchdog stream uses this instead of a blocking TextIO iterator so
    an inherited writer cannot strand a reader thread after the protected root
    has exited.
    """
    buffered = getattr(pipe, "buffer", pipe)
    raw = getattr(buffered, "raw", buffered)
    fd = raw.fileno()
    if os.name == "nt":
        import _winapi
        import msvcrt

        try:
            available, _message_left = _winapi.PeekNamedPipe(
                msvcrt.get_osfhandle(fd), 0
            )
        except BrokenPipeError:
            return b""
        if available <= 0:
            return None
        size = min(int(available), _WATCHDOG_STREAM_READ_BYTES)
    else:
        import select

        poller = select.poll()  # not select.select: it refuses a descriptor at or above FD_SETSIZE (1024)
        poller.register(fd, select.POLLIN)
        ready = poller.poll(0)
        if not ready or (peek and not ready[0][1] & select.POLLIN):
            return None
        size = _WATCHDOG_STREAM_READ_BYTES
    if peek:
        return b"ready"  # leave every byte for the normal reader
    try:
        return os.read(fd, size)
    except OSError as exc:
        if _is_benign_pipe_teardown_error(exc):
            return b""
        raise


class _ExitGrace:
    """Ends the wait for end of output a fixed grace after the child exited and its turn finished
    (#683). Exit alone is not enough: a launcher can hand off and exit early."""

    def __init__(self, proc, turn_finished: Callable[[], bool]) -> None:
        self._proc = proc
        self._turn_finished = turn_finished
        self._since: float | None = None

    def over(self) -> bool:
        """True once the grace has run out; later output belongs to a leftover process, not the model."""
        if self._since is None:
            if self._proc.poll() is None or not self._turn_finished():
                return False
            self._since = time.monotonic()
        return time.monotonic() - self._since >= OUTPUT_GRACE_AFTER_EXIT_SECONDS


def _iter_output_lines(proc, turn_finished: Callable[[], bool], startup=None) -> Iterator[str]:
    """Yield the child's output lines until end of output or until the exit grace runs out."""
    if not hasattr(proc.stdout, "fileno"):  # no pipe, or a stand-in stream that cannot be polled
        yield from proc.stdout or []
        return
    grace = _ExitGrace(proc, turn_finished)
    decoder = io.IncrementalNewlineDecoder(codecs.getincrementaldecoder("utf-8")("replace"), translate=True)
    pending = ""
    while True:
        chunk = b"" if grace.over() else _read_ready_pipe_chunk(proc.stdout)
        if chunk is None:
            time.sleep(_WATCHDOG_STREAM_POLL_SECONDS)
            continue
        if chunk and startup:
            startup.stop(output=True)
            startup = None
        pending += decoder.decode(chunk, final=chunk == b"")
        *lines, pending = pending.split("\n")
        for line in lines:
            yield f"{line}\n"
        if chunk == b"":
            if pending:
                yield pending
            return


def _workspace_root() -> Path:
    root = os.environ.get("AGENTTALK_ROOT")
    return Path(root).resolve() if root else Path.cwd().resolve()


def _is_relative_to(path: Path, root: Path) -> bool:
    try:
        path.relative_to(root)
        return True
    except ValueError:
        return False


def _looks_like_site_package_path(path: Path) -> bool:
    parts = {p.lower() for p in path.parts}
    return "site-packages" in parts or "dist-packages" in parts


def _is_windows_shim(path: Path) -> bool:
    return path.suffix.casefold() in _WINDOWS_SHIM_EXTENSIONS


def _resolve_path_candidate(value: str, *, workspace_root: Path) -> Path | None:
    raw = Path(value)
    if raw.is_absolute():
        candidate = raw
    elif any(sep in value for sep in ("\\", "/")):
        candidate = workspace_root / raw
    else:
        resolved = shutil.which(value)
        candidate = Path(resolved) if resolved else None
    if candidate is None:
        return None
    try:
        candidate = candidate.resolve()
    except OSError:
        candidate = candidate.absolute()
    return candidate


def _resolve_known_npm_codex_shim(shim: Path) -> Path | None:
    """Resolve only the known npm @openai/codex native Windows package layout."""
    starts: list[Path] = []
    parent = shim.parent
    if parent.name.casefold() == ".bin":
        starts.append(parent.parent / "@openai" / "codex")
    else:
        starts.append(parent / "node_modules" / "@openai" / "codex")
    matches: list[Path] = []
    for package_root in starts:
        vendor = package_root / "node_modules" / "@openai" / "codex-win32-x64" / "vendor"
        for triple in _NPM_CODEX_WIN32_X64_TRIPLES:
            candidate = vendor / triple / "bin" / "codex.exe"
            try:
                is_file = candidate.is_file()
                resolved = candidate.resolve()
            except OSError:
                continue
            if is_file:
                matches.append(resolved)
    unique = sorted({str(m): m for m in matches}.values(), key=str)
    return unique[0] if len(unique) == 1 else None


def _launch_blocked_summary(command: str, error: str, remediation: str) -> str:
    return (
        f"command={_compact_text(command)}; error={_compact_text(error)}; "
        f"remediation={remediation}"
    )


def _launch_cli_remediation(cli: str, *, is_windows: bool) -> str:
    """How to point the wrapper at the seat's own tool when it cannot start it.

    #508 item 1: a Claude seat must never be told to set AGENTTALK_CODEX, and a
    Codex seat must never be sent to Claude's install path.
    """
    if cli == "claude":
        if is_windows:
            # where.exe and a literal path work in both PowerShell and cmd; in
            # PowerShell `where` is Where-Object and %VAR% does not expand.
            return ("pass the full path of claude.exe after -- (usually "
                    "C:\\Users\\<you>\\.local\\bin\\claude.exe; 'where.exe claude' prints it)")
        return ("pass the full path of claude after -- (for example "
                "~/.local/bin/claude; 'command -v claude' prints it)")
    if cli == "codex":
        if is_windows:
            return ("pass the full path of the native codex.exe after --, "
                    "or set AGENTTALK_CODEX to it")
        return ("pass the full path of codex after --, or set AGENTTALK_CODEX to it "
                "('command -v codex' prints it)")
    return f"pass the full path of the {cli} executable after --"


def _startup_timeout_summary(command: str, timeout: float) -> str:
    """A start-up check ran out of time: say so, and name the usual cause, not a configuration fault (#714)."""
    return _launch_blocked_summary(
        command,
        f"TimeoutExpired: agenttalk took longer than {timeout:g} seconds to start, which is usually a cold start "
        "without saved compiled Python files (a fresh checkout or virtual environment, or PYTHONDONTWRITEBYTECODE=1)",
        f"start the seat again. If it keeps happening, run '{command}' once by hand without "
        "PYTHONDONTWRITEBYTECODE set, so Python saves its compiled files. If that hangs too, fix that Python first",
    )


def _run_startup_check(argv: list[str], cwd: str, env: dict[str, str], timeout: float) -> tuple[int | None, str]:
    """Run one start-up check: (exit code, stdout + stderr); TimeoutExpired once ``timeout`` has passed.

    The output goes to temporary files, not pipes. On Windows the wait for piped output lasts until every process
    holding the pipe has closed it, so a process the check started could hold the check far past its limit (#714).
    Such a process is not stopped. Where no temporary file can be made (for example, the temporary folder is not
    writable), the output is piped as before, and on Windows such a process can then keep the check waiting past
    its limit."""
    with contextlib.ExitStack() as files:
        try:
            out = files.enter_context(tempfile.TemporaryFile())
            err = files.enter_context(tempfile.TemporaryFile())
        except OSError:
            proc = subprocess.run(  # noqa: S603  # nosec B603
                argv, cwd=cwd, env=env, capture_output=True, text=True,
                encoding="utf-8", errors="replace", timeout=timeout,
            )
            return proc.returncode, (proc.stdout or "") + (proc.stderr or "")
        proc = subprocess.run(  # noqa: S603  # nosec B603
            argv, cwd=cwd, env=env, stdout=out, stderr=err, timeout=timeout,
        )
        return proc.returncode, _check_output_text(out) + _check_output_text(err)


def _check_output_text(file) -> str:
    """What a check wrote, read as text mode would have (UTF-8, undecodable bytes replaced, universal newlines)."""
    file.seek(0)
    return file.read().decode("utf-8", "replace").replace("\r\n", "\n").replace("\r", "\n")


def _self_probe_blocked_summary(argv: list[str], rc: int | None, output: str) -> str | None:
    if rc == 0:
        return None
    user_site = (
        "-I cannot see pip --user installs; install agenttalk in this Python environment; "
        if "-I" in argv and _AGENTTALK_MISSING_MODULE_RE.search(output or "") else ""
    )
    return _launch_blocked_summary(
        _format_argv(argv),
        output or f"exit={rc if rc is not None else 'unknown'}",
        user_site + "ensure AGENTTALK_PY names the Python executable that can run -m agenttalk; "
        "for Codex workspace-write, explicitly opt in to the Python install directory "
        "with codex --add-dir or an equivalent operator-managed writable_roots entry",
    )


def preflight_launch_runtime(
    base_argv: list[str],
    cli: str,
    workspace_root: str | os.PathLike[str] | None = None,
    child_env: dict[str, str] | None = None,
    *,
    runner: Callable[[list[str], str, dict[str, str], float], tuple[int | None, str]] | None = None,
    timeout: float = STARTUP_CHECK_TIMEOUT,
    is_windows: bool | None = None,
) -> LaunchPreflightResult:
    """Resolve the per-turn CLI and probe the pinned agenttalk interpreter before any turn."""
    if is_windows is None:
        is_windows = os.name == "nt"
    workspace =Path(workspace_root).resolve() if workspace_root else _workspace_root()
    env = dict(child_env) if child_env is not None else _child_env(workspace)
    if not base_argv:
        return LaunchPreflightResult([], _launch_blocked_summary(
            "",
            "missing base launch command",
            "pass the real CLI executable after --",
        ))

    raw0 = str(base_argv[0])
    override = env.get("AGENTTALK_CODEX") if cli == "codex" else None
    candidate = _resolve_path_candidate(str(override or raw0), workspace_root=workspace)
    if candidate is None:
        return LaunchPreflightResult(list(base_argv), _launch_blocked_summary(
            raw0,
            "executable not found on PATH",
            _launch_cli_remediation(cli, is_windows=is_windows),
        ))
    if candidate.is_dir():
        return LaunchPreflightResult(list(base_argv), _launch_blocked_summary(
            str(candidate),
            "resolved launch command is a directory",
            "pass the real CLI executable file after --",
        ))
    if not candidate.exists():
        return LaunchPreflightResult(list(base_argv), _launch_blocked_summary(
            str(candidate),
            "resolved executable does not exist",
            "pass an absolute real CLI executable after --",
        ))
    if _is_windows_shim(candidate):
        native = _resolve_known_npm_codex_shim(candidate) if cli == "codex" else None
        if native is None:
            return LaunchPreflightResult(list(base_argv), _launch_blocked_summary(
                str(candidate),
                "resolved launch command is a .cmd/.bat/.ps1 shim, which is not directly spawnable with shell=False",
                _launch_cli_remediation(cli, is_windows=is_windows),
            ))
        candidate = native

    if cli == "codex" and lane_occupancy.proof_required():
        why = lane_occupancy.codex_proof(candidate)
        if why is not None:
            return LaunchPreflightResult(list(base_argv), _launch_blocked_summary(
                str(candidate), lane_occupancy.codex_error(why), lane_occupancy.CODEX_REMEDIATION))
    resolved_argv = [str(candidate), *base_argv[1:]]
    py = env.get("AGENTTALK_PY") or _agenttalk_py()
    probe_argv = [py, *runtime_module_args(source=env.get("AGENTTALK_RUNTIME_MODE") == "source"), "--version"]

    def _default_runner(a: list[str], cwd: str, e: dict[str, str], t: float):
        try:
            return _run_startup_check(a, cwd, e, t)
        except OSError as exc:
            return None, f"{type(exc).__name__}: {exc}"
        except subprocess.TimeoutExpired:
            raise  # reported below in its own words
        except subprocess.SubprocessError as exc:
            return None, f"{type(exc).__name__}: {exc}"

    run_probe = runner or _default_runner
    try:
        rc, out = run_probe(probe_argv, str(workspace), env, timeout)
    except subprocess.TimeoutExpired:
        return LaunchPreflightResult(resolved_argv, _startup_timeout_summary(_format_argv(probe_argv), timeout))
    blocked = _self_probe_blocked_summary(probe_argv, rc, out)
    return LaunchPreflightResult(resolved_argv, blocked)


def agenttalk_runtime_config_blocked_summary(
    resolved_file: str | None,
    workspace_root: str | os.PathLike[str] | None = None,
) -> str | None:
    """Return a config-blocked summary when the pinned bus Python resolves badly."""
    workspace = Path(workspace_root).resolve() if workspace_root else _workspace_root()
    if not resolved_file:
        return (
            "command=$env:AGENTTALK_PY -c import agenttalk; error=agenttalk import resolved no "
            "module file; remediation=install agenttalk non-editable into the runtime "
            "Python used by AGENTTALK_PY, or run from the agenttalk workspace when "
            "intentionally developing agenttalk"
        )
    path = Path(resolved_file).resolve()
    if _looks_like_site_package_path(path):
        return None
    if _is_relative_to(path, workspace):
        return None
    return (
        f"command=$env:AGENTTALK_PY -c import agenttalk; resolved_path={_compact_text(path)}; "
        f"workspace={_compact_text(workspace)}; "
        "error=agenttalk runtime resolved to an out-of-workspace source checkout; "
        "remediation=install agenttalk non-editable into the runtime Python used by "
        "AGENTTALK_PY, or run the agent from the agenttalk workspace when "
        "intentionally developing agenttalk"
    )


def preflight_agenttalk_runtime(
    *,
    workspace_root: str | os.PathLike[str] | None = None,
    source: bool = False,
    source_path: Path | None = None,
    runner: Callable[[list[str], str, dict[str, str], float], tuple[int | None, str]] | None = None,
    timeout: float = STARTUP_CHECK_TIMEOUT,
) -> str | None:
    """Probe the pinned Python the child will use for bus commands."""
    workspace = Path(workspace_root).resolve() if workspace_root else _workspace_root()
    env = _child_env(workspace)
    if source and source_path is not None:
        env["PYTHONPATH"] = str(source_path) + os.pathsep + env.get("PYTHONPATH", "")
    flags = [] if source else ["-I"]
    argv = [env["AGENTTALK_PY"], *flags, "-c", _AGENTTALK_IMPORT_PROBE]

    def _default_runner(a: list[str], cwd: str, e: dict[str, str], t: float):
        try:
            return _run_startup_check(a, cwd, e, t)
        except OSError as exc:
            return None, f"{type(exc).__name__}: {exc}"
        except subprocess.TimeoutExpired:
            raise  # reported below in its own words
        except subprocess.SubprocessError as exc:
            return None, f"{type(exc).__name__}: {exc}"

    run_probe = runner or _default_runner
    try:
        rc, out = run_probe(argv, str(workspace), env, timeout)
    except subprocess.TimeoutExpired:  # a hang is refused, never let through (#714)
        return _startup_timeout_summary(_format_argv([argv[0], "-c", "import agenttalk"]), timeout)
    except OSError as exc:
        return f"the runtime check could not run: {_compact_text(str(exc))}"
    if rc != 0:
        if _AGENTTALK_MISSING_MODULE_RE.search(out or ""):
            return _runtime_config_blocked_summary(out)
        return f"the runtime check could not run: {_compact_text(out or f'exit code {rc}')}"
    resolved: str | None = None
    for line in reversed((out or "").splitlines()):
        try:
            data = json.loads(line)
        except (ValueError, TypeError):
            continue
        value = data.get("file") if isinstance(data, dict) else None
        resolved = str(value) if value else None
        break
    if resolved is None:
        return f"the runtime check could not run: {_compact_text(out or 'no module identity returned')}"
    return agenttalk_runtime_config_blocked_summary(resolved, workspace)


def _looks_like_exec_denied(text: str | None) -> bool:
    t = (text or "").lower()
    return any(m in t for m in _EXEC_DENIAL_MARKERS) or _EXEC_DENIAL_CODE_RE.search(t) is not None


def _is_exec_denied_exception(exc: OSError) -> bool:
    return (
        isinstance(exc, PermissionError)
        or getattr(exc, "errno", None) in (errno.EACCES, errno.EPERM)
        or getattr(exc, "winerror", None) == 5
        or _looks_like_exec_denied(str(exc))
    )


def _spawn_config_blocked_subtype(exc: OSError) -> str | None:
    if _is_exec_denied_exception(exc):
        return "exec_denied"
    if (
        isinstance(exc, (FileNotFoundError, NotADirectoryError))
        or getattr(exc, "errno", None) in (errno.ENOENT, errno.ENOEXEC)
        or getattr(exc, "winerror", None) in _SPAWN_CONFIG_WINERRORS
    ):
        return "launch_cli"
    return None


def _spawn_config_blocked_summary(argv: list[str], exc: OSError) -> str | None:
    subtype = _spawn_config_blocked_subtype(exc)
    if subtype is None:
        return None
    return (
        f"subtype={subtype}; "
        f"command={_compact_text(_format_argv(argv))}; "
        f"error={_compact_text(exc)}; "
        "remediation=use $env:AGENTTALK_PY -m agenttalk for in-sandbox bus calls and "
        "configure the real CLI executable after --"
    )


def _terminal_bus_command_candidates(line: str) -> list[str]:
    candidates = [line]
    low = line.casefold()
    for marker in (" while running ", " running "):
        idx = low.find(marker)
        if idx >= 0:
            candidates.append(line[idx + len(marker):])
    return candidates


def _terminal_config_blocked_summary(text: str | None) -> str | None:
    """Detect an OS exec denial tightly attached to a required bus write command."""
    lines = str(text or "").splitlines() or [str(text or "")]
    for idx, line in enumerate(lines):
        command = next(
            (candidate for candidate in _terminal_bus_command_candidates(line)
             if _bus_command_verb(candidate) in _CLASSIFIED_BUS_VERBS),
            None,
        )
        if command is None:
            continue
        window = "\n".join(lines[max(0, idx - 1):idx + 2])
        bus = classify_bus_execution(command, window, "failed")
        if bus["kind"] == BUS_KIND_CONFIG_BLOCKED:
            return bus["summary"]
        if _looks_like_exec_denied(window):
            return (
                f"command={_compact_text(command)}; "
                f"error={_compact_text(window)}; "
                "remediation=use $env:AGENTTALK_PY -m agenttalk for in-sandbox bus calls"
            )
    return None


def _runtime_config_blocked_summary(text: str | None) -> str | None:
    t = str(text or "")
    low = t.lower()
    if "agenttalk" not in low:
        return None
    source_blocked = any(m in low for m in _OUT_OF_WORKSPACE_SOURCE_MARKERS)
    import_denied = _looks_like_exec_denied(low) and _AGENTTALK_RUNTIME_RE.search(t)
    missing_module = _AGENTTALK_MISSING_MODULE_RE.search(t) is not None
    broken_import = _AGENTTALK_BROKEN_IMPORT_RE.search(t) is not None
    if not source_blocked and not import_denied and not missing_module and not broken_import:
        return None
    return (
        f"command=$env:AGENTTALK_PY -c import agenttalk; error={_compact_text(t)}; "
        "remediation=install agenttalk non-editable into the runtime Python used by "
        "AGENTTALK_PY, or run from the agenttalk workspace when intentionally "
        "developing agenttalk; -I cannot see pip --user installs, so install it in this Python environment"
    )


def _bus_command_verb(command: object) -> str | None:
    tokens = _command_tokens(command)
    if tokens is None:
        return None
    return _bus_command_verb_from_tokens(tokens)


def _raw_command_item(raw_event: object) -> dict:
    if not isinstance(raw_event, dict):
        return {}
    item = raw_event.get("item")
    return item if isinstance(item, dict) else {}


def _raw_int(value: object) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _raw_str(value: object) -> str | None:
    return value if isinstance(value, str) else None


def _bus_exit_code(exit_status: object, raw_event: object) -> int | None:
    code = _raw_int(exit_status)
    if code is not None:
        return code
    item = _raw_command_item(raw_event)
    for key in ("exit_code", "exitCode", "return_code", "returncode"):
        code = _raw_int(item.get(key))
        if code is not None:
            return code
    return None


def _bus_tool_status(exit_status: object, raw_event: object) -> str | None:
    status = _raw_str(exit_status)
    if status is not None:
        return status
    item = _raw_command_item(raw_event)
    for key in ("status", "state", "outcome"):
        status = _raw_str(item.get(key))
        if status is not None:
            return status
    return None


def _bus_execution_failed(exit_status: object, raw_event: object) -> bool:
    code = _bus_exit_code(exit_status, raw_event)
    if code is not None:
        return code != 0
    item = _raw_command_item(raw_event)
    for key in ("success", "ok"):
        value = item.get(key)
        if isinstance(value, bool):
            return not value
    status = _bus_tool_status(exit_status, raw_event)
    return bool(status and status.casefold() in _FAILED_TOOL_STATUSES)


def _semantic_bus_failure_subtype(verb: str, output: str, exit_code: int | None, alone: bool,
                                  cli_code: int | None) -> str | None:
    low = output.lower()
    if verb in _CHECK_BUS_VERBS and exit_code in (3, 4):
        return "check_safety_result"
    if verb in _CHECK_BUS_VERBS and any(m in low for m in _AGENTTALK_CHECK_SAFETY_MARKERS):
        return "check_safety_result"
    if alone and _AGENTTALK_ARGPARSE_RE.match(output.lstrip()):   # of two commands, the other one may have written
        return "argparse"
    if alone and cli_code in (2, 3) and _CLI_REFUSED_BEFORE_WRITE.match(output.lstrip()):
        return "agenttalk_validation"
    return None


def _bus_result(kind: str, subtype: str, summary: str) -> dict[str, str]:
    return {"kind": kind, "subtype": subtype, "summary": summary}


def _setup_result(subtype: str, summary: str) -> dict[str, str]:
    return {"kind": SETUP_KIND_FAILURE, "subtype": subtype, "summary": summary}


def classify_setup_execution(
    command: object,
    output: object,
    exit_status: object = None,
    raw_event: object = None,
) -> dict[str, str] | None:
    """Classify failed setup/tool commands into safe, bounded reason codes."""
    if not _bus_execution_failed(exit_status, raw_event):
        return None
    command_text = _command_text(command)
    text = str(output or "")
    low = f"{command_text}\n{text}".casefold()
    if (
        "already checked out" in low
        and ("worktree" in low or "git worktree" in low)
    ):
        return _setup_result(
            SETUP_WORKTREE_BRANCH_ALREADY_CHECKED_OUT,
            (
                "subtype=worktree_branch_already_checked_out; "
                "remediation=use the existing worktree for that branch, remove the "
                "stale worktree, or create a unique branch for the reassigned work"
            ),
        )
    return None


# #1257: the CLI's own refusals of a reply, send or escalate, each made before the command writes anything (cmd_reply,
# cmd_send and cmd_escalate check these before their first store write; main() writes nothing first). One counts only
# with the command's failed status (below) and at the very start of its real output, never in the summary built from
# them, whose fields the output can imitate. Any other failure, a full disk for example, may be the store's fault.
_CLI_REFUSALS = (
    ("wrong_acting_name", re.compile(
        r"agenttalk: --from names .+, but this turn is running as .+; use --from .+ instead")),
    ("unreadable_position", re.compile(
        r"agenttalk reply: your answer was not sent\. Cannot read this agent's position ")),
    ("unknown_request", re.compile(r"agenttalk reply: --to-request .+?: no validated message addressed to \S+ ")),
    ("unknown_sender", re.compile(r"agenttalk: (?:self|sender) agent '[^']*' is not in the project roster \[")),
    ("unknown_receiver", re.compile(r"agenttalk: (?:peer|recipient) agent '[^']*' is not in the project roster \[")),
    ("unknown_escalation_target", re.compile(
        r"agenttalk: escalation target agent '[^']*' is not in the project roster \[")),
    ("empty_body", re.compile(r"agenttalk (?:reply|send|escalate): empty body \(use -m TEXT")),
    ("malformed_meta", re.compile(r"agenttalk: --meta expects key=value, got ")),
    ("operator_question_unnamed", re.compile(
        r"agenttalk reply: --to-request .+?: \d+ (?:operator )?questions are open under this number, so name ")),
    ("several_waiting", re.compile(r"agenttalk reply: --to-request .+?: \d+ agents wait for your answer under ")),
    ("several_askers", re.compile(r"agenttalk reply: --to-request .+?: \d+ agents asked the operator under ")),
    ("relay_several_askers", re.compile(
        r"agenttalk relay operator-answer: \d+ agents asked the operator under request id ")),
    ("relay_operator_question_unnamed", re.compile(
        r"agenttalk relay operator-answer: --to-request .+?: \d+ operator questions are open under this number, "
        r"so name ")),
    ("no_typed_work", re.compile(r"agenttalk reply: --to-request .+?: no \S+ under that request_id was sent to ")),
)


# #1288: Codex on Windows records PowerShell with `-Command '<script>'`, and it passes on 1 for the CLI's 2.
_RECORDED_PS_PREFIX = re.compile(
    r'^"[A-Za-z]:[\\/][^"\u2018-\u201f]*[\\/](?:pwsh|powershell)\.exe" (?-i:-Command) ', re.I
)


def _powershell_script(command: object) -> str | None:
    if not isinstance(command, str):
        return None
    try:
        argv = shlex.split(str(command))
    except ValueError:
        return None
    if (len(argv) >= 3 and re.fullmatch(r"[\w .:/\\-]+", argv[0])
            and _program_basename(argv[0]) in _POWERSHELL_COMMAND_TOKENS
            and all(x.casefold() in ("-noprofile", "-noninteractive") for x in argv[1:-2])
            and argv[-2].casefold() in ("-command", "-c")):
        return argv[-1]
    return None


def _cli_refusal(verb: str, refused: bool, output: str) -> dict | None:
    kind = next((kind for kind, known in _CLI_REFUSALS if known.match(output.lstrip())), None)
    if kind and kind.startswith("relay_") and verb != "relay operator-answer":
        return None
    return {"command": verb, "kind": kind} if kind and refused else None


# #1193: the relay's own line when the question it names was already answered (on the page, for example) or withdrawn.
# It sent nothing and nothing is left to do, so the turn is finished, not failed. Stricter than the rule above: exit
# status 2 (1 through PowerShell), and the whole real output is exactly this line (nothing before or after it).
_RELAY_SETTLED = re.compile(
    r"agenttalk relay operator-answer: question \S+ was (?:already answered|withdrawn); nothing was sent\.\r?"
)


_ONE_PS_CALL = re.compile(  # program, then each argument: word, $variable, quoted text or single-quoted here-string
    r"""(?:agenttalk|(?:& (?:"\$env:AGENTTALK_PY"|\$env:AGENTTALK_PY|\$\{env:AGENTTALK_PY\}|"""
    r""""[A-Za-z]:[^"`$\r\n\u2018-\u201f]*[\\/]python\.exe"|"""
    r"""'[A-Za-z]:[^'\r\n\u2018-\u201f]*"""
    r"""[\\/]python\.exe')|(?:& )?[A-Za-z]:[\w.:\\/-]*[\\/]python\.exe) (?:-I )?-m agenttalk)(?:[ \t]+(?:"""
    r"""[\w.:=/\\-]+(?:\$\w+)?|\$(?:env:)?\w+|'(?:[^'\u2018-\u201b]|'')*'|"(?:(?!\$\()[^"`\u201c-\u201e])*"|"""
    r"""@'(?:\r\n|\r(?!\n)|\n)(?:(?!['\u2018-\u201b]@)[^\r\n]*(?:\r\n|\r(?!\n)|\n))*'@))+""")


_POSIX_OPERATORS = ";&|<>()\n\r"
# One trailing 2>&1 (also just before closing quotes) only joins the two outputs: no second command comes with it.
_OUTPUT_JOIN = re.compile(r"""\s*2>&1(?=['"]*$)""")


def _is_one_agenttalk_call(command: object, raw_event: object = None) -> bool | None:
    """Accept only command forms whose script proves a single call."""
    if isinstance(raw_event, dict) and raw_event.get("type") in ("user", "assistant", "stream_event"):
        return None
    if isinstance(command, str):
        command = _OUTPUT_JOIN.sub("", command)
    script = _powershell_script(command)
    if script is not None:
        return _ONE_PS_CALL.fullmatch(script.strip(" \t")) is not None
    try:
        argv = list(command) if isinstance(command, (list, tuple)) else shlex.split(str(command))
    except ValueError:
        return False
    if not all(isinstance(arg, str) for arg in argv):
        return False
    if (len(argv) == 3 and re.fullmatch(r"[\w./-]+", argv[0])
            and _program_basename(argv[0]) in _POSIX_SHELL_COMMAND_TOKENS and argv[1] in ("-c", "-lc", "-cl")):
        script = argv[2]
    elif isinstance(command, str):
        script = command
    else:  # a plain argument list: no shell reads it (#1257)
        module = argv[1:3] == ["-m", "agenttalk"] or argv[1:4] == ["-I", "-m", "agenttalk"]
        program = argv[0] if argv else ""
        python = _python_program_kind(program) == "python" and module
        return True if _is_agenttalk_program(program) or python else None
    try:  # split as bash and sh do: an operator or a line break outside quotes means a second command
        lexer = shlex.shlex(script, posix=True, punctuation_chars=_POSIX_OPERATORS)
        lexer.whitespace, lexer.whitespace_split, lexer.commenters = " \t", True, ""
        if any(token and set(token) <= set(_POSIX_OPERATORS) for token in lexer):
            return False
    except ValueError:
        return False
    script = re.sub(r'^(?:"\$AGENTTALK_PY"|(?:/[\w./-]+/)?python(?:3(?:\.\d+)?)?) (?:-I )?-m agenttalk(?=\s)',
                    "agenttalk", script)  # "$AGENTTALK_PY" is the form the skills give for Linux and macOS
    if not script.startswith("agenttalk"):
        return None
    active = re.sub(r"""\\.|"(?:[^"\\]|\\.)*"|'[^']*'""", lambda m: "" if m[0][0] == "'" else m[0], script)
    return "$" not in active and "`" not in active and _ONE_PS_CALL.fullmatch(script.strip(" \t")) is not None


def classify_bus_execution(
    command: object,
    output: object,
    exit_status: object = None,
    raw_event: object = None,
) -> dict[str, str]:
    """Classify a completed agenttalk bus command without inferring failure from text alone."""
    command_text = _command_text(command)
    verb = _bus_command_verb(command)
    if verb is None:
        return _bus_result(BUS_KIND_OK_OR_NO_SIGNAL, "out_of_scope", "")
    if verb not in _CLASSIFIED_BUS_VERBS:
        return _bus_result(BUS_KIND_OK_OR_NO_SIGNAL, "out_of_scope", "")
    text = str(output or "")
    exit_code = _bus_exit_code(exit_status, raw_event)
    failed = _bus_execution_failed(exit_status, raw_event)
    if not failed:
        return _bus_result(BUS_KIND_OK_OR_NO_SIGNAL, "no_failed_execution_signal", "")
    one = _is_one_agenttalk_call(command, raw_event)
    cli_code = exit_code
    bare = _OUTPUT_JOIN.sub("", command) if isinstance(command, str) else command
    # Codex on Windows passes on 1 for the CLI's 2 or 3; only its recorded form proves that.
    if exit_code == 1 and one is True and _powershell_script(bare) is not None and _RECORDED_PS_PREFIX.match(bare):
        cli_code = 2
    if (verb == "relay operator-answer" and one is True and cli_code == 2
            and _RELAY_SETTLED.fullmatch(text.removesuffix("\n"))):
        return _bus_result(BUS_KIND_OK_OR_NO_SIGNAL, "operator_question_settled", "")
    runtime_blocked = _runtime_config_blocked_summary(text)
    if runtime_blocked:
        return _bus_result(BUS_KIND_CONFIG_BLOCKED, "agenttalk_runtime", runtime_blocked)
    if _INTERPRETER_NOT_FOUND_RE.search(text):
        return _bus_result(
            BUS_KIND_CONFIG_BLOCKED,
            "interpreter_not_found",
            (
                f"command={_compact_text(command_text)}; error={_compact_text(output)}; "
                "remediation=install agenttalk non-editable into the runtime Python "
                "used by AGENTTALK_PY, or fix AGENTTALK_PY for agenttalk bus commands"
            ),
        )
    if _looks_like_exec_denied(text):
        return _bus_result(
            BUS_KIND_CONFIG_BLOCKED,
            "exec_denied",
            (
                f"command={_compact_text(command_text)}; error={_compact_text(output)}; "
                "remediation=use $env:AGENTTALK_PY -m agenttalk and fix sandbox/runtime "
                "permissions for the agenttalk bus command"
            ),
        )
    if verb in _BEST_EFFORT_BUS_VERBS:
        return _bus_result(BUS_KIND_OK_OR_NO_SIGNAL, "best_effort", "")
    semantic = _semantic_bus_failure_subtype(verb, text, exit_code, one is True, cli_code)
    if semantic is not None:
        return _bus_result(
            BUS_KIND_SEMANTIC_FAILURE,
            semantic,
            (
                f"bus_write_semantic_failure subtype={semantic}; "
                f"command={_compact_text(command_text)}; error={_compact_text(output)}; "
                "remediation=correct the agenttalk bus command/request metadata and retry"
            ),
        )
    if verb in _CHECK_BUS_VERBS:
        return _bus_result(BUS_KIND_OK_OR_NO_SIGNAL, "check_non_config", "")
    if verb not in _REQUIRED_BUS_WRITE_VERBS:
        return _bus_result(BUS_KIND_OK_OR_NO_SIGNAL, "out_of_scope", "")
    return {
        **_bus_result(
            BUS_KIND_UNKNOWN_FAILURE,
            "required_write_unknown",
            (
                f"bus_write_failed_unknown; command={_compact_text(command_text)}; "
                f"exit_status={exit_code if exit_code is not None else 'failed'}; "
                f"error={_compact_text(output)}; remediation=your answer may not have gone out; check first "
                "whether it is stored, and send it again only if it is not"
            ),
        ),
        "refusal": _cli_refusal(verb, one is True and cli_code == 2, text),
    }


def _note_bus_failure(failed: list, tool: object, bus: dict, exit_code: int | None, raw: object) -> dict | None:
    """#1282: keep this turn's failed bus command lines and return the latest one still unsettled, or None.

    The same sending line (send, reply, escalate), letter by letter, run again later in the turn with exit status 0
    settles its earlier failures, whatever it holds (a variable, a file). A failed check is a safety answer and is never
    settled; a setup hold (config_blocked) never comes here. Only a line that _is_one_agenttalk_call says is one single
    command settles: PowerShell reports only how the last command of a line ended, so a refused first command could
    hide behind a second one that worked, and a line it cannot judge (None) is treated the same way. A command given as
    a list of parts is kept part by part: joined, a file named "a --to other" would read like another command. The list
    lives only as long as the caller's turn: never saved or shown."""
    line = tuple(str(part) for part in tool) if isinstance(tool, (list, tuple)) else _command_text(tool)
    if bus["kind"] in (BUS_KIND_SEMANTIC_FAILURE, BUS_KIND_UNKNOWN_FAILURE):
        failed.append((line, bus))
    elif (
        exit_code == 0
        and _bus_command_verb(tool) in _REQUIRED_BUS_WRITE_VERBS
        and _is_one_agenttalk_call(tool, raw) is True
    ):
        failed[:] = [(seen, failure) for seen, failure in failed if seen != line]
    return failed[-1][1] if failed else None


# Codex's WHOLE final error when a seat is out of allowance: a text that quotes it or adds to it is another error.
# One branch per account type, as openai/codex 47deeeb15bb134bf1394be4a2964a23a5581622f builds them in
# codex-rs/protocol/src/error.rs ("codex/" is an older address). Its `exec --json` error has no code or type to use.
_CODEX_TIME = (r"(?:(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec) (?:[23]?1st|2?2nd|2?3rd|"
               r"(?:[4-9]|1\d|2[04-9]|30)th), 20\d{2} )?(?:[1-9]|1[0-2]):[0-5]\d [AP]M")
_CODEX_RETRY = r"ry again (?:later|at " + _CODEX_TIME + r")\."
_CODEX_USAGE_LIMIT = re.compile(
    r"You['\u2019]ve hit your usage limit\.(?: T" + _CODEX_RETRY + r"| (?:"
    r"Upgrade to Pro \(https://chatgpt\.com/explore/pro\), "
    r"visit https://chatgpt\.com/settings/usage to purchase more credits"
    r"|To get more access now, send a request to your admin"
    r"|Upgrade to Plus to continue using Codex \(https://chatgpt\.com/explore/plus\),"
    r"|Visit https://chatgpt\.com/(?:codex/)?settings/usage to purchase more credits"
    r") or t" + _CODEX_RETRY + ")?", re.ASCII)


def _codex_out_of_allowance(agent: str, said: str, logged: set[str]) -> bool:
    """True for a listed sentence. Any other wording is logged once, by a hash and its length: no word of it."""
    if _CODEX_USAGE_LIMIT.fullmatch(said):
        return True
    # Times, numbers, addresses and links stay out of the hash, so that one wording gives one hash.
    words = [word for word in re.sub(_CODEX_TIME, "", said).split() if not re.search(r"[\d@/\\]", word)]
    wording = hashlib.sha256(" ".join(words).encode("utf-8", "replace")).hexdigest()[:8]
    if wording not in logged:
        logged.add(wording)
        with contextlib.suppress(OSError, ValueError, AttributeError):
            sys.stderr.write(f"agenttalk wrap: {agent}: Codex error not in the usage-limit list "
                             f"(wording {wording}, {len(said)} characters)\n")
    return False


def _codex_refused_for_safety(thread_id: str | None, since: float) -> bool:
    """#857: True only when this seat's own Codex session file ends a turn begun at ``since`` with exactly the
    code cyber_policy. No file, no code or another code: False, and the seat behaves as before."""
    from agenttalk import capacity

    if not thread_id:
        return False
    # No scan limit: the shared Codex folder holds every session of the user, far more than a limited scan reaches.
    found, _complete = capacity._newest_codex_rollouts(
        capacity._codex_sessions_root(), max_files=1, max_scan_entries=sys.maxsize, name_suffix=f"-{thread_id}.jsonl")
    if not found:
        return False
    since = int(since * 1000) / 1000        # Codex records thousandths of a second
    started, ended, code = {}, None, None
    try:
        for _number, line in capacity.iter_lines(found[0]):
            if line is None or ('"task_started"' not in line and '"task_complete"' not in line):
                continue
            try:
                rec = json.loads(line)
            except ValueError:
                continue
            payload = rec.get("payload") if isinstance(rec, dict) else None
            if not isinstance(payload, dict):
                continue
            turn = str(payload.get("turn_id") or "")
            if payload.get("type") == "task_started":
                started[turn] = _usage_park.iso_epoch(rec.get("timestamp")) or 0.0
            elif payload.get("type") == "task_complete":
                error = payload.get("error")
                ended, code = turn, error.get("codex_error_info") if isinstance(error, dict) else None
    except OSError:
        return False
    # The last end mark counts only with its own start mark from this launch: an earlier turn may end just before it.
    return code == "cyber_policy" and bool(ended) and started.get(ended, 0.0) >= since


def _looks_like_infra(text: str | None) -> bool:
    """Low-confidence legacy text marker; never authoritative for known infra."""
    t = (text or "").lower()
    return any(m in t for m in _INFRA_ERROR_MARKERS)


def _looks_like_unstructured_rate_limit(*texts: str | None) -> bool:
    """#145: True if ANY of ``texts`` matches the narrow, high-confidence rate-limit
    vocabulary - see :data:`_UNSTRUCTURED_RATE_LIMIT_MARKERS` for why this one is
    trusted without a structured fact, unlike :func:`_looks_like_infra`."""
    for text in texts:
        t = (text or "").lower()
        if any(m in t for m in _UNSTRUCTURED_RATE_LIMIT_MARKERS):
            return True
    return False


def _int_status(value: object) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, str):
        stripped = value.strip()
        if stripped.isdigit():
            return int(stripped)
    return None


def _first_status(*values: object) -> int | None:
    for value in values:
        status = _int_status(value)
        if status is not None:
            return status
    return None


def _dict_or_empty(value: object) -> dict:
    return value if isinstance(value, dict) else {}


def _result_api_status(raw: dict) -> int | None:
    """The HTTP status a terminal Claude ``result`` carries, read from every place the wrapper
    accepts it (one reader, shared by the error fact and the cool-down stream fold)."""
    err = _dict_or_empty(raw.get("error"))
    api_error = _dict_or_empty(raw.get("api_error"))
    response = _dict_or_empty(raw.get("response"))
    return _first_status(
        raw.get("api_error_status"),
        raw.get("status"),
        raw.get("status_code"),
        err.get("api_error_status"),
        err.get("status"),
        err.get("status_code"),
        api_error.get("status"),
        api_error.get("status_code"),
        response.get("status"),
        response.get("status_code"),
    )


def _claude_error_fact(ev: Event) -> dict | None:
    """Extract structured Claude API facts that can classify known infra."""
    raw = ev.raw if isinstance(ev.raw, dict) else {}
    typ = raw.get("type")
    if typ == "rate_limit_event":
        info = _dict_or_empty(raw.get("rate_limit_info"))
        return {
            "source": "claude",
            "kind": "rate_limit_event",
            "retryable": bool(ev.retryable),
            "status": info.get("status"),
            "rateLimitType": info.get("rateLimitType") or info.get("rate_limit_type"),
            "utilization": info.get("utilization"),
            "retry_after": (
                info.get("retry_after")
                or info.get("retryAfter")
                or raw.get("retry_after")
                or raw.get("retryAfter")
            ),
        }
    if typ != "result" or not raw.get("is_error"):
        return None
    err = _dict_or_empty(raw.get("error"))
    api_error = _dict_or_empty(raw.get("api_error"))
    status = _result_api_status(raw)
    return {
        "source": "claude",
        "kind": "result",
        "api_error_status": status,
        "subtype": raw.get("subtype") or err.get("subtype") or api_error.get("subtype"),
        "retryable": bool(ev.retryable),
    }


def _structured_auth_outage(fact: dict) -> bool:
    status = fact.get("api_error_status")
    subtype = str(fact.get("subtype") or "").casefold()
    return status == 401 or status in _STRUCTURED_AUTH_STATUSES and any(    # #1329: 401 alone is a refused sign-in
        marker in subtype for marker in _STRUCTURED_AUTH_MARKERS
    )


def _structured_infra_summary(sig: dict) -> str | None:
    if sig.get("terminal") and sig.get("connection_error"):
        return "provider connection error"
    for fact in sig.get("structured_errors") or []:
        if not isinstance(fact, dict):
            continue
        if fact.get("kind") == "rate_limit_event" and fact.get("retryable") is True:
            parts = ["structured retryable rate_limit_event"]
            for key in ("status", "rateLimitType", "utilization", "retry_after"):
                value = fact.get(key)
                if value not in (None, ""):
                    parts.append(f"{key}={_compact_text(value, 80)}")
            return "; ".join(parts)
        if fact.get("kind") != "result":
            continue
        status = fact.get("api_error_status")
        raw_subtype = fact.get("subtype")
        if (
            status in _STRUCTURED_API_INFRA_STATUSES
            or (isinstance(status, int) and 500 <= status <= 599)
            or _structured_auth_outage(fact)
            # #305 F8: a terminal result naming the provider's own throttle/overload
            # subtype is known infra EVEN WITHOUT a numeric HTTP status - some
            # terminal shapes carry only the subtype. Reuses the exact constants
            # health.py's own throttled/overloaded classification already trusts
            # (`usage_park.SUBTYPE_THROTTLED`/`SUBTYPE_OVERLOADED`), never a second
            # vocabulary.
            or raw_subtype in (_usage_park.SUBTYPE_THROTTLED, _usage_park.SUBTYPE_OVERLOADED)
        ):
            subtype = _compact_text(raw_subtype, 80)
            suffix = f" subtype={subtype}" if subtype else ""
            return f"structured api error status={status}{suffix}"
    return None


# POSITIVE, message-CONTENT-attributable poison signatures (codex marker-conservatism
# ruling). A terminal failure is low-cap poison@3 ONLY with explicit evidence THIS MESSAGE's
# content is the deterministic cause (re-delivering it fails identically while OTHER messages
# succeed). Kept NARROW + unambiguous via TWO direct families + TWO qualified tokens; EVERY
# generic/global string (invalid request, malformed, 422, bare "too long", bare "violates")
# defaults to AMBIGUOUS, never poison - they also fire for GLOBAL config/outage/rate-limit
# problems that are NOT message-poison (recurring marker-breadth class, 3rd instance).
_POISON_SIZE_MARKERS = (             # DIRECT: THIS message is too large (others fit)
    "context length", "context window", "maximum context", "context_length",
    "input too large", "message too large", "request too large", "payload too large",
    # The descriptive 413 phrasings stay DIRECT (they are inherently request-size-qualified);
    # bare "413" is handled by the QUALIFIED clause below, never as a raw substring (codex).
    "request entity too large",
    # NOTE: bare "maximum number of tokens" was REMOVED (lead 4th-verify P1 #2): it also
    # matches TPM/daily RATE-LIMIT phrasings ("maximum number of tokens per minute") which
    # are outages, not poison; real context-overflow is covered by "context length"/"context
    # window"/"maximum context"/"prompt too long". Token-rate phrasings are now infra-first.
    "prompt is too long", "prompt too long",
)
# A bare "413" SUBSTRING is a collision risk (e.g. "8413 bytes" / "code 4130"), so 413 is
# poison ONLY when it is a STANDALONE numeric TOKEN (\b413\b - never inside 8413/4130; reviewer-1
# blocker) AND QUALIFIED by an HTTP/status/request-entity/payload context (codex 4th-verify).
_POISON_413_RE = re.compile(r"\b413\b")
_POISON_413_QUALIFIERS = ("http", "status", "request entity", "payload", "entity too large")
_POISON_POLICY_MARKERS = (           # DIRECT: THIS message's content is disallowed
    "content policy", "content filter", "content_filter", "safety policy",
    "blocked by safety", "blocked by content policy",
)
# QUALIFIED: "violates"/"flagged by" are poison ONLY with a content/policy/safety/filter
# qualifier - bare "violates the rate limit" / "flagged by the gateway" are NOT message-poison.
_POISON_CONTENT_QUALIFIERS = ("content", "policy", "safety", "filter")
# QUALIFIED: "exceeds the maximum" is poison ONLY with a content-SIZE object - bare
# "exceeds the maximum retries" is infra/ambiguous, never poison.
_POISON_SIZE_QUALIFIERS = ("token", "context", "input", "prompt", "message", "request",
                           "payload")


def _looks_like_content_poison(text: str | None) -> bool:
    """True iff a terminal error message is EXPLICIT, message-content-attributable poison:
    a DIRECT size/policy signature, or a QUALIFIED 'violates'/'flagged by'/'exceeds the
    maximum' (their bare forms are too broad and stay AMBIGUOUS). codex ruling."""
    t = (text or "").lower()
    if any(m in t for m in _POISON_SIZE_MARKERS):
        return True
    if any(m in t for m in _POISON_POLICY_MARKERS):
        return True
    if ("violates" in t or "flagged by" in t) and any(q in t for q in _POISON_CONTENT_QUALIFIERS):
        return True
    if "exceeds the maximum" in t and any(q in t for q in _POISON_SIZE_QUALIFIERS):
        return True
    if _POISON_413_RE.search(t) and any(q in t for q in _POISON_413_QUALIFIERS):
        return True
    return False


def parse_lines(lines: Iterable[str], mapper: Callable[[object], list[Event]]) -> Iterator[Event]:
    """Parse a raw line stream into normalized events. Blank lines and lines that
    are not valid JSON are skipped (a real stream interleaves non-JSON noise)."""
    for line in lines:
        s = line.strip()
        if not s:
            continue
        try:
            obj = json.loads(s)
        except (ValueError, TypeError):
            continue
        for ev in mapper(obj):
            yield ev


def _default_heartbeat(store, agent: str) -> Callable[[Event, float], None]:
    def stamp(_event: Event, _now: float) -> None:
        store.write_heartbeat(agent)
    return stamp


def _default_escalate(store, agent: str, sender: str) -> Callable[[object], None]:
    def escalate(signal) -> None:
        # Dedicated degraded restart path - NOT force-expiring the heartbeat, so
        # no-progress (stale) and bad-progress (degraded) stay distinct/diagnosable.
        store.write_restart_request(agent, {
            "agent": agent,
            "request_id": "rr-" + uuid.uuid4().hex[:12],
            "source": "degraded",
            "requested_by": sender,
            "at": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
            "at_epoch": time.time(),
            "force_protected": False,
            "reason": signal.reason,
        })
    return escalate


def _default_render(event: Event) -> None:
    t = event.type.value
    if event.tool:
        sys.stdout.write(f"[{t}] {event.tool}\n")
    elif event.text:
        sys.stdout.write(f"[{t}] {event.text}\n")
    else:
        sys.stdout.write(f"[{t}]\n")
    sys.stdout.flush()


def _default_info(signal) -> None:
    sys.stderr.write(f"[degraded:{signal.confidence}] {signal.reason}\n")
    sys.stderr.flush()


def run_wrapper(
    *,
    cli: str,
    agent: str,
    argv: list[str],
    store=None,
    sender: str | None = None,
    min_interval: float = 5.0,
    render: bool = True,
    degraded_config: DegradedConfig | None = None,
    line_source: Iterable[str] | None = None,
    heartbeat_fn: Callable[[Event, float], None] | None = None,
    restart_fn: Callable[[object], None] | None = None,
    render_fn: Callable[[Event], None] | None = None,
    info_fn: Callable[[object], None] | None = None,
    clock: Callable[[], float] = time.monotonic,
) -> int:
    """Wrap one CLI run. Returns the child exit code (0 when a line_source is
    injected AND it produced at least one parseable structured event, i.e.
    tests; 1 if a line_source produced none - see the zero-events refusal
    below)."""
    mapper = _ADAPTERS.get(cli)
    if mapper is None:
        raise ValueError(f"no wrapper adapter for cli {cli!r} (Phase 1 = codex)")
    cfg = degraded_config or DegradedConfig(
        telemetry_only=_TELEMETRY_ONLY.get(cli, False)
    )
    detector = DegradedDetector(cli, cfg)
    health_writer = (
        WrapperHealthWriter(store, agent, cli, mode="wrapper-one-shot",
                            min_interval=min_interval)
        if store is not None else None
    )

    if heartbeat_fn is None:
        heartbeat_fn = _default_heartbeat(store, agent)
    if restart_fn is None:
        restart_fn = _default_escalate(store, agent, sender or agent)
    if render_fn is None:
        render_fn = _default_render if render else None
    if info_fn is None:
        info_fn = _default_info

    def _restart(signal) -> None:
        if health_writer is not None:
            health_writer.degraded(signal)
        restart_fn(signal)

    def _info(signal) -> None:
        if health_writer is not None:
            health_writer.degraded(signal)
        info_fn(signal)

    engine = WrapperEngine(
        detector=detector,
        on_heartbeat=heartbeat_fn,
        on_render=render_fn,
        on_escalate=_restart,
        on_info=_info,
        min_interval=min_interval,
    )

    # #204 refuse-loudly (#166): count what the child actually produced. A plain
    # (non---loop) wrap whose child emits NO parseable structured events did
    # nothing - no heartbeat stamped, no output rendered, no degraded detection -
    # and used to exit 0 in total silence (success-shaped no-op).
    seen = {"events": 0, "finished": False}

    def _noting_invocation_end(raw: object) -> list[Event]:
        seen["finished"] = seen["finished"] or _ends_invocation(cli, raw)
        return mapper(raw)

    def _health_events(events: Iterable[Event]) -> Iterator[Event]:
        for ev in events:
            seen["events"] += 1
            if health_writer is not None:
                health_writer.event(ev)
            yield ev

    if line_source is not None:
        if health_writer is not None:
            health_writer.turn_start(None)
        engine.run(_health_events(parse_lines(line_source, mapper)), clock)
        if seen["events"] == 0:
            # cold-review FIX 4: apply the same zero-events refusal as the real
            # subprocess branch below (never silently return 0) - a caller feeding an
            # injected line source (tests / an alternate stream adapter) that produces
            # no parseable structured events drove no turn either.
            sys.stderr.write(
                "agenttalk wrap: no turn driven by the wrapper - no parseable "
                "stream events in the supplied line source. Plain `wrap` only "
                "adapts a complete structured-stream command (e.g. `codex ... "
                "exec --json \"...\"`); to drive inbox messages use --loop, or "
                "--loop --one-shot --to-request <id> for a single request.\n")
            sys.stderr.flush()
            if health_writer is not None:
                health_writer.crashed_or_exited(reason_code="wrapper_no_turn_driven")
            return 1
        if (health_writer is not None
                and health_writer.state != health_model.STATE_DEGRADED_OUTPUT):
            health_writer.idle(reason_code="wrapper_completed")
        return 0

    # argv is the operator-provided launch command; never shell=True.
    # encoding/errors are EXPLICIT: codex/claude emit UTF-8, but text=True alone
    # decodes child stdout via the platform default (cp1252 on Windows) and CRASHES
    # on the first non-ASCII byte (e.g. a smart quote). errors="replace" means a
    # genuinely malformed byte renders a replacement char instead of killing the
    # wrapper. In text mode this also governs the stdin prompt write.
    # Strip the lead-loop owner-bypass token from the child env here too (parity with
    # _ProcStream), so "the model child never sees the token" holds on EVERY spawn path,
    # not only the loop path (defense-in-depth + comment accuracy).
    child_env = _child_env(store.root if store is not None else None, agent=agent)
    lane_occupancy.guard_spawn(argv)
    proc = subprocess.Popen(  # noqa: S603  # nosec B603
        argv, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
        encoding="utf-8", errors="replace", bufsize=1, env=child_env,
        **_child_window_kwargs(child_env), **lane_occupancy.child_kwargs(),
    )
    try:
        if health_writer is not None:
            health_writer.turn_start(None)
        lines = _iter_suppressing_benign_pipe_teardown(_iter_output_lines(proc, lambda: seen["finished"]))
        engine.run(_health_events(parse_lines(lines, _noting_invocation_end)), clock)
    except BaseException:
        _close_pipe_suppressing_benign_pipe_teardown(proc.stdout)
        if proc.poll() is None:
            # terminate()/kill() can themselves raise (PermissionError on
            # Windows, ProcessLookupError if the child already exited) -
            # unguarded, that secondary error would REPLACE the owner
            # exception being handled here (a signal-driven KeyboardInterrupt
            # or SystemExit), skip the bounded wait/kill fallback below, and
            # under cmd_wrap could relabel an intended signal exit as a
            # routine mapped-error exit - corrupting the termination facts
            # this cleanup exists to preserve.
            with contextlib.suppress(OSError):
                proc.terminate()
            try:
                proc.wait(timeout=10.0)
            except subprocess.TimeoutExpired:
                with contextlib.suppress(OSError):
                    proc.kill()
                with contextlib.suppress(subprocess.TimeoutExpired):
                    proc.wait(timeout=5.0)
        raise
    else:
        _close_pipe_suppressing_benign_pipe_teardown(proc.stdout)
    rc = proc.wait()
    if seen["events"] == 0:
        # cold-review FIX 4: zero structured events means the WRAPPER drove no turn -
        # it must NOT claim the child "did nothing": the child process genuinely ran
        # and exited rc={rc}, and anything it did outside the structured stream (file
        # writes, side-effectful commands) is real and already happened. Say so ONCE
        # with the concrete remedy instead of the historical silent exit-0 no-op
        # (#204): plain wrap only adapts an already-complete structured-stream
        # command; it never reads the inbox.
        # rc semantics: PASS THROUGH a nonzero child rc unchanged (it is already an
        # honest failure signal); promote a clean rc=0 to 1, because "no turn driven"
        # dressed as a successful exit is exactly the misleading success-shaped no-op
        # this fix exists to end - a caller checking only the exit code must see a
        # failure, not a silent success.
        sys.stderr.write(
            "agenttalk wrap: no turn driven by the wrapper - no parseable stream "
            f"events; the child process ran and exited rc={rc} - any side effects "
            "it made are real. Plain `wrap` only adapts a complete structured-"
            "stream command (e.g. `codex ... exec --json \"...\"`); to drive "
            "inbox messages use --loop, or --loop --one-shot --to-request <id> "
            "for a single request.\n")
        sys.stderr.flush()
        if health_writer is not None:
            health_writer.crashed_or_exited(reason_code="wrapper_no_turn_driven")
        return rc if rc != 0 else 1
    if health_writer is not None:
        if rc == 0:
            if health_writer.state != health_model.STATE_DEGRADED_OUTPUT:
                health_writer.idle(reason_code="wrapper_completed")
        else:
            health_writer.crashed_or_exited(reason_code="wrapper_child_nonzero_exit")
    return rc


def _start_windows_launcher_exit_observer(
    proc: subprocess.Popen,
    launcher_start: str | None,
    *,
    turn_generation: int,
    publish: Callable[..., object],
) -> threading.Thread | None:
    """Publish exact Windows creation/exit FILETIMEs from the retained handle.

    ``ParentProcessId`` survives creator exit on Windows and may later name a
    recycled PID. The exact lifetime of this handle is therefore the only safe
    first-poll bridge for a native launcher that hands off and exits. Failure to
    obtain it is deliberately quiet: the supervisor then has no certificate
    and refuses teardown.
    """
    if os.name != "nt":
        return None
    try:
        import ctypes
        from ctypes import wintypes

        handle_value = int(proc._handle)  # type: ignore[attr-defined]  # noqa: SLF001
        if handle_value <= 0:
            return None
        pid = int(proc.pid)
    except (AttributeError, TypeError, ValueError):
        return None

    def observe() -> None:
        try:
            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
            kernel32.WaitForSingleObject.restype = wintypes.DWORD
            kernel32.WaitForSingleObject.argtypes = [
                wintypes.HANDLE,
                wintypes.DWORD,
            ]
            kernel32.GetProcessTimes.restype = wintypes.BOOL
            kernel32.GetProcessTimes.argtypes = [
                wintypes.HANDLE,
                ctypes.POINTER(wintypes.FILETIME),
                ctypes.POINTER(wintypes.FILETIME),
                ctypes.POINTER(wintypes.FILETIME),
                ctypes.POINTER(wintypes.FILETIME),
            ]
            handle = wintypes.HANDLE(handle_value)
            if kernel32.WaitForSingleObject(handle, 0xFFFFFFFF) != 0:
                return
            creation = wintypes.FILETIME()
            exit_time = wintypes.FILETIME()
            kernel_time = wintypes.FILETIME()
            user_time = wintypes.FILETIME()
            if not kernel32.GetProcessTimes(
                handle,
                ctypes.byref(creation),
                ctypes.byref(exit_time),
                ctypes.byref(kernel_time),
                ctypes.byref(user_time),
            ):
                return
            creation_ticks = (
                (int(creation.dwHighDateTime) << 32)
                | int(creation.dwLowDateTime)
            )
            exit_ticks = (
                (int(exit_time.dwHighDateTime) << 32)
                | int(exit_time.dwLowDateTime)
            )
            if creation_ticks <= 0 or exit_ticks <= creation_ticks:
                return
            publish(
                pid,
                launcher_start,
                str(creation_ticks),
                str(exit_ticks),
                turn_generation=turn_generation,
            )
        except Exception:  # noqa: BLE001 - missing proof must fail closed, not crash turn
            return

    thread = threading.Thread(
        target=observe,
        name=f"agenttalk-launcher-exit-{pid}",
        daemon=True,
    )
    thread.start()
    return thread


STARTUP_SECONDS, STARTUP_REFRESH = 120, 15


class _StartupWatch:
    """The sole health writer until the first byte. Join before processing that byte or leaving the turn."""

    def __init__(self, health, pipe):
        self.sent, self.done = threading.Event(), threading.Event()
        self.output = False
        self.start = time.monotonic()
        self.thread = threading.Thread(target=self.watch, args=(health, pipe), name="startup-watch", daemon=True)
        self.thread.start()

    def stop(self, output=False):
        self.output = self.output or output
        self.done.set()
        self.thread.join()

    def watch(self, health, pipe):
        due, reported = self.start + STARTUP_SECONDS, False
        try:
            while not self.done.is_set():
                sent = self.sent.is_set()
                # The usual readers cannot run while a large prompt is blocked in stdin.write.
                with contextlib.suppress(OSError, ValueError, AttributeError):
                    if not sent and _read_ready_pipe_chunk(pipe, peek=True):
                        self.output = True
                        break
                now = time.monotonic()
                if now >= due:
                    reported, due = True, now + STARTUP_REFRESH
                    health.startup("no_output" if sent else "prompt_unread")
                self.done.wait(max(0, due - now) if sent else .05)
        finally:
            elapsed = time.monotonic() - self.start
            if reported:
                health.startup(None)
            if self.output:
                with contextlib.suppress(OSError, ValueError):
                    print(f"[startup] {health.cli} first output after {elapsed:.2f}s", flush=True)


class _ProcStream:
    """Default make_drive spawner: spawn the CLI for one turn (prompt on STDIN, to
    dodge quoting), yield its stdout lines, and expose the child EXIT CODE as
    ``.returncode`` once the stream is exhausted - so the drive path can tell a
    clean completed turn from a partial stream that died with a bad exit. Tests
    inject their own spawner (a plain list = unknown exit, an object with
    ``.returncode`` = a controlled exit)."""

    def __init__(self, argv: list[str], stdin_text: str | None, *,
                 watchdog: "TurnWatchdogConfig | None" = None, startup_health=None,
                 watchdog_snapshot_fn=None, watchdog_kill_fn=None,
                 watchdog_clock=time.monotonic, watchdog_wall_clock=time.time,
                 work_heartbeat=None, work_heartbeat_stamp=None,
                 work_heartbeat_status=None,
                 child_env: dict[str, str] | None = None,
                 agent: str | None = None,
                 on_spawn: Callable[[int, str | None], object] | None = None,
                 on_exit: Callable[[int, str | None, int], None] | None = None,
                 on_launcher_exit: Callable[..., object] | None = None,
                 on_launch: Callable[[], None] | None = None,
                 lease_lost_exceptions: tuple = ()) -> None:
        # argv is the operator-provided launch command; never shell=True.
        # Explicit encoding/errors (see run_wrapper): UTF-8 child output must not be
        # decoded as cp1252 on Windows (crash on the first non-ASCII byte), and a
        # malformed byte must be replaced, not fatal. Governs the stdin prompt too.
        # STRIP the lead-loop owner-bypass token from the child env (WP2 condition 3 /
        # reviewer-1 Slice-1 residual): the wrapper consumes the bus IN-PROCESS, so the
        # model child never needs AGENTTALK_LEAD_LOOP_LEASE - and leaking it would let
        # an accidental model-side `agenttalk drain` bypass the single-consumer guard.
        # Always stripped (harmless for non-lead-loop children; defense-in-depth even
        # if a future parent sets it). The child otherwise inherits the parent env.
        # With no environment given, the stream builds one; ``agent`` (the seat served) makes it the child's identity.
        child_env = dict(child_env) if child_env is not None else _child_env(agent=agent)
        lane_occupancy.guard_spawn(argv)
        self._proc = subprocess.Popen(  # noqa: S603  # nosec B603
            argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT, text=True, encoding="utf-8", errors="replace",
            bufsize=1, env=child_env, **_child_window_kwargs(child_env), **lane_occupancy.child_kwargs(),
        )
        if on_launch is not None:
            # Observe-only: the child exists from this line on, whatever the
            # setup below does. Nothing the callback does may disturb the launch.
            with contextlib.suppress(Exception):
                on_launch()
        self.returncode: int | None = None
        self.pid = self._proc.pid
        self.pid_start: str | None = None
        self.watchdog_result: dict | None = None
        # Set by the consumer once the invocation's end event has arrived (#683's exit grace).
        self.turn_finished = False
        self._watchdog = None
        self._watchdog_stream_condition = threading.Condition()
        self._watchdog_stream_interrupted = False
        self._watchdog_stream_done = False
        self._watchdog_root_waiter: threading.Thread | None = None
        self._launcher_exit_observer = None
        self.work_heartbeat_result: dict | None = None
        self._work_hb = None
        self._on_exit = on_exit
        self._startup = None
        try:
            # Record the per-turn root start-time right after spawn (~ the OS-reported create
            # time, within spawn jitter) so the watchdog can start-time-guard the kill against
            # pid reuse. Wall clock, to match the snapshot adapter's create_epoch.
            self._root_start = watchdog_wall_clock()
            if on_spawn is not None:
                from agenttalk.wrapper_runtime import process_start_token

                self.pid_start = process_start_token(self.pid)
                active_record = on_spawn(self.pid, self.pid_start)
                turn_generation = (
                    active_record.get("turn_generation")
                    if isinstance(active_record, dict)
                    else None
                )
                if (
                    on_launcher_exit is not None
                    and isinstance(turn_generation, int)
                    and not isinstance(turn_generation, bool)
                    and turn_generation > 0
                ):
                    self._launcher_exit_observer = (
                        _start_windows_launcher_exit_observer(
                            self._proc,
                            self.pid_start,
                            turn_generation=turn_generation,
                            publish=on_launcher_exit,
                        )
                    )
            if startup_health is not None and getattr(self._proc, "stdout", None) is not None:
                with contextlib.suppress(RuntimeError):  # no spare thread must not abort a launch
                    self._startup = _StartupWatch(startup_health, self._proc.stdout)
            if self._proc.stdin is not None:
                if stdin_text is not None:
                    self._proc.stdin.write(stdin_text)
                self._proc.stdin.close()
            if self._startup:
                self._startup.sent.set()
            # Per-turn watchdog (off unless an ENABLED config is passed). A confirmed
            # root kill wakes the iterator explicitly; inherited writers may keep the
            # OS pipe open after the protected child is gone.
            if watchdog is not None and watchdog.enabled:
                from .turn_watchdog import TurnWatchdog
                self._watchdog = TurnWatchdog(
                    root_pid=self._proc.pid, root_start=self._root_start, cfg=watchdog,
                    snapshot_fn=watchdog_snapshot_fn, kill_fn=watchdog_kill_fn,
                    clock=watchdog_clock, wall_clock=watchdog_wall_clock,
                    on_fire=self._handle_watchdog_fire)
                self._watchdog.start()
            # Bounded in-turn work heartbeat (wrapped-Claude false-STUCK fix): stamps the
            # supervisor heartbeat while THIS child is alive, capped at max_turn_seconds.
            # Started LAST (after stdin close, before stdout iteration) so a constructor
            # failure never leaks a live ticker. A structured result lands on
            # .work_heartbeat_result once the stream is exhausted.
            if (work_heartbeat is not None and work_heartbeat_stamp is not None):
                from .work_heartbeat import WorkHeartbeatTicker, work_heartbeat_effectively_live
                if work_heartbeat_effectively_live(work_heartbeat):
                    self._work_hb = WorkHeartbeatTicker(
                        cfg=work_heartbeat, stamp=work_heartbeat_stamp,
                        child_alive=lambda: self._proc.poll() is None,
                        lease_lost_exceptions=lease_lost_exceptions,
                        on_status=work_heartbeat_status)
                    self._work_hb.start()
        except BaseException:
            if self._startup:
                self._startup.stop()
            self._cleanup_after_constructor_error()
            raise

    def __iter__(self) -> Iterator[str]:
        consumer_aborted = False
        stream_exhausted = False
        try:
            if self._watchdog is None:
                yield from _iter_suppressing_benign_pipe_teardown(
                    _iter_output_lines(self._proc, lambda: self.turn_finished, self._startup)
                )
            else:
                yield from self._iter_until_watchdog_or_eof()
            # Reached only on natural EOF - a GeneratorExit (an early consumer
            # break/close, INCLUDING one driven by a termination signal's
            # SystemExit unwinding through this generator) jumps straight to
            # finally below without ever setting this.
            stream_exhausted = True
        finally:
            startup = self._startup
            if startup:
                startup.stop()
            if self._watchdog is not None:
                consumer_aborted = self._cancel_watchdog_stream_after_consumer_exit()
            elif not stream_exhausted:
                # No watchdog configured (the default for a continuous loop
                # wrapper) is not license to skip the same abort handling: an
                # aborted iteration must still terminate a possibly-still-
                # running child before the wait below, or a termination
                # signal would leave the wrapper hanging on it instead of
                # exiting - the opposite of what the signal asked for.
                consumer_aborted = True
            # Stop the work-heartbeat ticker FIRST - before this stream reads as
            # exhausted to the caller - so drive()'s failed-turn clear_heartbeat
            # (which runs after stream exhaustion) can never be overwritten by a
            # late tick: stop() synchronizes with any in-flight stamp under the
            # ticker's lock (hard no-stamp-after-stop), so even a thread that
            # outlives the bounded join below cannot stamp again.
            if self._work_hb is not None:
                self._work_hb.stop()
                self._work_hb.join(timeout=10.0)
                self.work_heartbeat_result = dict(self._work_hb.result)
            if self._proc.stdout:
                _close_pipe_suppressing_benign_pipe_teardown(self._proc.stdout)
            # Owner cancellation is authoritative and must stop the watchdog before
            # it competes with abort cleanup. Natural stdout EOF is not root exit:
            # keep the watchdog armed through the root wait so an EOF-then-hung
            # process can still reach the two-factor kill boundary.
            if self._watchdog is not None and consumer_aborted:
                self._watchdog.stop()
                self._watchdog.join(timeout=10.0)
                self.watchdog_result = self._watchdog.result
            if consumer_aborted:
                try:
                    if self._proc.poll() is None:
                        self._proc.terminate()
                except Exception:  # noqa: BLE001, S110 - preserve the consumer's failure  # nosec B110
                    pass
            try:
                if consumer_aborted:
                    # I5: bounded, with a kill fallback, regardless of
                    # watchdog config - terminate() (above) is a REQUEST
                    # (SIGTERM on POSIX), not a guarantee. A child that
                    # ignores or SIG_IGNs it would otherwise wedge an
                    # unbounded wait() here forever: the exact class of
                    # wrapper-hang #117 exists to fix, just moved from "no
                    # terminate() call at all" to "terminate() with no
                    # bound on what follows it." This is the SAME fallback
                    # the watchdog-interrupted branch already had - it must
                    # not depend on a watchdog being configured at all.
                    try:
                        self.returncode = self._proc.wait(timeout=10.0)
                    except subprocess.TimeoutExpired:
                        try:
                            self._proc.kill()
                            self.returncode = self._proc.wait(timeout=5.0)
                        except Exception:  # noqa: BLE001 - cleanup must preserve owner failure
                            self.returncode = self._proc.poll()
                else:
                    # Natural completion (stream exhausted) or a watchdog
                    # wake: an exit confirmation, never merely a signal
                    # report - the watchdog's own kill pass has already run.
                    # Fail closed if that invariant is ever violated.
                    self.returncode = self._proc.wait()
            finally:
                if self._watchdog is not None and not consumer_aborted:
                    self._watchdog.stop()
                    # Root exit is not enough to publish this turn while the
                    # watchdog may still be finishing its start-guarded kill
                    # pass.  Production snapshot/kill operations are bounded,
                    # so wait for that pass to finish before exposing its
                    # result or allowing the next turn to start.
                    self._watchdog.join()
                    self.watchdog_result = self._watchdog.result
            # After returncode is finalized (when the double-exception fallback
            # above did not leave it None) and any watchdog kill pass has
            # finished either way - a diagnostic sink must never race the
            # authoritative watchdog/abort handling above it, and must never
            # change the child result or strand its cleanup. A None returncode
            # means the exit was never actually confirmed - reporting it as one
            # would assert a fact we do not have, so skip the callback instead
            # of inventing a synthetic exit code. This fact fires unconditionally
            # here - independent of #120's launcher-exit observer below, so an
            # absent or Windows-only-missing observer can never suppress it.
            if self._on_exit is not None and self.returncode is not None:
                try:
                    self._on_exit(self.pid, self.pid_start, self.returncode)
                except Exception as exc:
                    _ = exc
            if self._launcher_exit_observer is not None:
                # #112 owns the wait/watchdog ordering above. #120's retained
                # handle observer is joined only after that flow has confirmed
                # root exit, so neither feature weakens the other's boundary.
                self._launcher_exit_observer.join(timeout=5.0)

    def _interrupt_watchdog_stream(self) -> None:
        with self._watchdog_stream_condition:
            self._watchdog_stream_interrupted = True
            self._watchdog_stream_condition.notify_all()

    def _cancel_watchdog_stream_after_consumer_exit(self) -> bool:
        """Cancel direct pipe reads when the owner stopped before EOF or watchdog wake."""
        with self._watchdog_stream_condition:
            if self._watchdog_stream_interrupted:
                return False
            if self._watchdog_stream_done:
                return False
            self._watchdog_stream_interrupted = True
            self._watchdog_stream_condition.notify_all()
            return True

    def _handle_watchdog_fire(self, result: dict) -> None:
        """Wake a live pipe reader once the protected root has exited."""
        with self._watchdog_stream_condition:
            # Natural EOF already handed root-exit confirmation to the owner wait.
            # Starting a second Popen waiter here is unnecessary and can race the
            # owner's reap on POSIX.
            if self._watchdog_stream_interrupted or self._watchdog_stream_done:
                return
        # kill_targets reports that a start-guarded signal was requested, not that
        # process termination has completed. Never publish an idle turn while this
        # Popen handle can still be alive.
        if self._proc.poll() is not None:
            self._interrupt_watchdog_stream()
            return
        with self._watchdog_stream_condition:
            if self._watchdog_root_waiter is not None:
                return
            self._watchdog_root_waiter = threading.Thread(
                target=self._wake_after_watchdog_root_exit,
                name="turn-watchdog-root-waiter",
                daemon=True,
            )
            waiter = self._watchdog_root_waiter
        waiter.start()

    def _wake_after_watchdog_root_exit(self) -> None:
        try:
            self._proc.wait()
        except Exception:  # noqa: BLE001 - an unconfirmed root exit must stay fail-closed
            return
        self._interrupt_watchdog_stream()

    def _iter_until_watchdog_or_eof(self) -> Iterator[str]:
        stdout = self._proc.stdout
        if stdout is None:
            with self._watchdog_stream_condition:
                self._watchdog_stream_done = True
            return
        decoder = io.IncrementalNewlineDecoder(
            codecs.getincrementaldecoder("utf-8")("replace"),
            translate=True,
        )
        pending = ""
        grace = _ExitGrace(self._proc, lambda: self.turn_finished)
        while True:
            with self._watchdog_stream_condition:
                if self._watchdog_stream_interrupted:
                    return
            chunk = b"" if grace.over() else _read_ready_pipe_chunk(stdout)
            if chunk is None:
                with self._watchdog_stream_condition:
                    if self._watchdog_stream_interrupted:
                        return
                    self._watchdog_stream_condition.wait(
                        timeout=_WATCHDOG_STREAM_POLL_SECONDS
                    )
                continue
            if chunk == b"":
                pending += decoder.decode(b"", final=True)
                # I5 remnant (cold review, round 3): deliver the final
                # fragment BEFORE declaring the stream done - marking done
                # and waking anyone checking it while that fragment is
                # still only sitting in a local variable, not yet handed to
                # the consumer, asserts a completeness that hasn't actually
                # happened yet.
                if pending:
                    yield pending
                with self._watchdog_stream_condition:
                    self._watchdog_stream_done = True
                    self._watchdog_stream_condition.notify_all()
                return
            if getattr(self, "_startup", None):
                self._startup.stop(output=True)
                self._startup = None
            pending += decoder.decode(chunk)
            while "\n" in pending:
                line, pending = pending.split("\n", 1)
                with self._watchdog_stream_condition:
                    if self._watchdog_stream_interrupted:
                        return
                yield f"{line}\n"

    def _cleanup_after_constructor_error(self) -> None:
        # Best-effort only: preserve the original constructor failure so make_drive
        # keeps its existing spawn/exec classification.
        stoppable_workers = (self._work_hb, self._watchdog)
        # Stop every stoppable worker before joining any one of them. The
        # Windows launcher-exit observer is intentionally not stoppable: its
        # retained process handle unblocks only after the child exits.
        for worker in stoppable_workers:
            if worker is None:
                continue
            try:
                if hasattr(worker, "stop"):
                    worker.stop()
            except Exception as exc:
                _ = exc
        for worker in stoppable_workers:
            if worker is None:
                continue
            try:
                worker.join(timeout=10.0)
            except Exception as exc:
                _ = exc
        for pipe in (self._proc.stdin, self._proc.stdout):
            try:
                _close_pipe_suppressing_benign_pipe_teardown(pipe)
            except OSError as exc:
                _ = exc
        child_reaped = False
        try:
            if self._proc.poll() is None:
                self._proc.terminate()
            self.returncode = self._proc.wait(timeout=10.0)
            child_reaped = True
        except subprocess.TimeoutExpired:
            try:
                self._proc.kill()
                self.returncode = self._proc.wait(timeout=5.0)
                child_reaped = True
            except Exception as exc:
                _ = exc
        except Exception as exc:
            _ = exc
        # New area (cold review): this cleanup path terminates and reaps the
        # child but - unlike __iter__'s own finally block - never told
        # on_exit about it, so a child that WAS confirmed dead here left no
        # child_exited record at all. Skip, not fabricate, if the double-
        # exception fallback above never confirmed the reap - the same
        # invariant _ProcStream.__iter__ already holds elsewhere. Fires
        # independent of #120's launcher-exit observer below either way.
        if child_reaped and self._on_exit is not None:
            try:
                self._on_exit(self.pid, self.pid_start, self.returncode)
            except Exception as exc:
                _ = exc
        if child_reaped and self._launcher_exit_observer is not None:
            try:
                self._launcher_exit_observer.join(timeout=10.0)
            except Exception as exc:
                _ = exc


def _ovh_qwen_failure_text(sig: dict) -> str:
    # ``config_blocked_text`` may contain the rendered stdout of a parsed
    # TOOL_FINISHED event. It remains authoritative for the later deterministic
    # config-blocked branch, but is not raw gateway diagnostic input.
    values = [sig.get("error"), sig.get("terminal_text")]
    tail = sig.get("discarded_output_tail")
    if isinstance(tail, dict):
        for row in tail.get("lines") or []:
            if isinstance(row, dict):
                values.append(row.get("text"))
    return " ".join(str(value) for value in values if value).casefold()


def _classify_drive_failure(
    sig: dict,
    *,
    backend_profile: str | None = None,
) -> tuple[str, str]:
    """Map failed-turn signals to the wrapper dead-letter/resume taxonomy."""
    from .loop import (
        CLASS_AMBIGUOUS,
        CLASS_CONFIG_BLOCKED,
        CLASS_GATEWAY_HELD,
        CLASS_INFRA,
        CLASS_POISON,
        NEVER_STARTED_SUMMARY_PREFIX,
        SAFETY_REFUSAL,
    )

    # A TRANSIENT, operator-resolvable gateway HOLD surfaced at mint time (#62): classify
    # CLASS_GATEWAY_HELD (parked, re-driving, NEVER dead-lettered) so the worker self-heals
    # when the hold clears. Deterministic explicit signal - checked before any text heuristics.
    if sig.get("gateway_transient_hold"):
        return CLASS_GATEWAY_HELD, "OVH gateway is temporarily held; retrying until it clears"
    if sig.get("safety_refusal"):   # first: a command that failed earlier in the turn must not hide it
        return CLASS_POISON, SAFETY_REFUSAL

    if backend_profile == "ovh-qwen":
        text = _ovh_qwen_failure_text(sig)
        if "atgw_child_turn_cap_exceeded" in text:
            return CLASS_CONFIG_BLOCKED, "OVH child turn budget exhausted"
        # A ledger/policy block surfaced as terminal TEXT (a 503 seen by an ALREADY-MINTED child
        # turn mid-stream) stays config_blocked, unchanged from master. CLASS_GATEWAY_HELD is
        # scoped to the MINT-TIME hold only (the gateway_transient_hold signal above), where no
        # turn was minted so re-driving genuinely self-heals. A mid-turn hold cannot: the minted
        # turn's 300s wall-clock keeps burning during the hold, so after the operator clears it a
        # re-mint hits ChildTurnCapExceeded -> config_blocked anyway. Making the mid-turn text
        # self-heal needs a turn-reaper for held-expired rows (the #63 residual / #62 follow-up),
        # NOT a classification change here (Fable review of b173f36, MAJOR-1).
        if "atgw_policy_blocked" in text or "atgw_ledger_blocked" in text:
            return CLASS_CONFIG_BLOCKED, "OVH trial policy or accounting hold"
        if "atgw_config_error" in text or "status code: 422" in text or "http 422" in text:
            return CLASS_CONFIG_BLOCKED, "OVH gateway route or configuration error"
        infra_markers = (
            "atgw_infra_unavailable",
            "atgw_infra_busy",
            "connection refused",
            "actively refused",
            "connect timeout",
            "connection timeout",
            "status code: 429",
            "http 429",
            "status code: 500",
            "status code: 502",
            "status code: 503",
            "status code: 504",
            "http 500",
            "http 502",
            "http 503",
            "http 504",
        )
        if any(marker in text for marker in infra_markers):
            return CLASS_INFRA, "OVH gateway transport is unavailable"

    wd = sig.get("watchdog")
    if wd:
        summary = wd.get("summary") if isinstance(wd, dict) else None
        return CLASS_AMBIGUOUS, summary or "turn watchdog killed hung tool descendant"
    if sig.get("config_blocked"):
        summary = sig.get("config_blocked_text")
        return CLASS_CONFIG_BLOCKED, summary or "deterministic exec permission denied"
    bus_failure = sig.get("bus_failure")
    if isinstance(bus_failure, dict):
        return CLASS_AMBIGUOUS, bus_failure.get("summary") or "bus write failed"
    setup_failure = sig.get("setup_failure")
    if isinstance(setup_failure, dict):
        return CLASS_CONFIG_BLOCKED, setup_failure.get("summary") or "deterministic setup failure"
    structured = _structured_infra_summary(sig)
    # #145: the discarded (non-JSON) child output tail - the ONLY place a spawn-time
    # or launch-time rate-limit message can ever surface, since the child never got
    # far enough to emit a parseable event. Computed once, reused by every branch
    # below that has no structured fact to lean on.
    discarded_text = _child_output_tail_text(sig.get("discarded_output_tail"))
    if sig.get("error"):
        if structured:
            return CLASS_INFRA, structured
        # #145 (raw spawn-time OSError path, symmetric with the mid-stream
        # ADAPTER_ERROR path below): no JSON ever parsed here, so no structured
        # fact can exist even for a genuine rate-limit spawn failure - fall back to
        # the narrow, high-confidence text vocabulary instead of defaulting straight
        # to ambiguous. Config-blocked causes (missing CLI, bad args, exec denied)
        # are unaffected - they are classified earlier via sig["config_blocked"].
        if _looks_like_unstructured_rate_limit(sig.get("error"), discarded_text):
            return CLASS_INFRA, f"unstructured rate-limit text at spawn: {sig['error']}"
        return CLASS_AMBIGUOUS, f"turn error without structured infra status: {sig['error']}"
    if sig.get("terminal"):
        text = sig.get("terminal_text") or ""
        blocked = _terminal_config_blocked_summary(text)
        if blocked is None:
            blocked = _runtime_config_blocked_summary(text)
        if blocked:
            return CLASS_CONFIG_BLOCKED, blocked
        if structured:
            return CLASS_INFRA, structured
        if _looks_like_content_poison(text):
            return CLASS_POISON, f"terminal content-poison: {text[:160]}"
        if sig.get("codex_limit"):
            return CLASS_INFRA, "Codex says its usage limit is reached"
        # #145 note (deliberately NOT extended here): a mid-session rate-limit
        # message that parsed as valid JSON but carries no recognized structured
        # status stays CLASS_AMBIGUOUS, unchanged - a real adapter DID run for this
        # event (unlike the pre-JSON cases above/below, where no adapter could ever
        # run), so trusting bare text here would also loosen codex's own turn.failed
        # text (e.g. "rate limit exceeded") which is deliberately kept ambiguous
        # (test_make_drive_classifies_failures_for_dead_letter) since codex never
        # populates a structured fact at all. A genuine Claude usage-limit hit is
        # expected to surface via the structured branch just above (see the #145
        # test proving this for both the rate_limit_event and result/status shapes);
        # widen THIS branch only with real evidence of a Claude payload that carries
        # no structured status at all.
        if not sig.get("structured_errors") and _looks_like_infra(text):
            return CLASS_AMBIGUOUS, f"terminal ambiguous infra-like text: {text[:160]}"
        return CLASS_AMBIGUOUS, (f"terminal failure, unrecognized cause: {text[:160]}"
                                 if text else "terminal failure, no error text")
    if sig.get("retryable"):
        if structured:
            return CLASS_INFRA, structured
        return CLASS_AMBIGUOUS, (
            "retryable transport error without structured infra status"
            + (" after handshake" if sig.get("started") else ", no start")
        )
    if sig.get("started"):
        if not sig.get("completed"):
            return CLASS_AMBIGUOUS, ("partial stream: started, never completed "
                                     "(poison or an unrecognized drop after the handshake)")
        rc = sig.get("rc")
        if isinstance(rc, int) and rc < 0:  # only a negative code proves a signal; 141 may be a plain exit
            from signal import Signals

            with contextlib.suppress(ValueError):  # an unknown number keeps the numeric wording below
                return CLASS_AMBIGUOUS, f"child ended by signal {Signals(-rc).name} (rc={rc}) after start"
        return CLASS_AMBIGUOUS, f"nonzero child exit (rc={rc}) after start"
    # #145: the child exited before emitting even a TURN_STARTED event - the exact
    # shape of the wrap-loop-survival incidents this fixes (0.29s/2.81s child
    # lifetimes). No adapter ever ran, so this is the LAST chance to recognize a
    # rate-limit spawn failure from raw prose before it falls to the generic
    # "never started" ambiguous class below - which the loop's own #205 rule
    # promotes to a STICKY CLASS_CONFIG_BLOCKED on the second consecutive
    # occurrence. A sustained rate-limit window reproduces this shape on every
    # retry, so without this check the second attempt already locks the message
    # out of the (already-correct) CLASS_INFRA bounded-backoff path entirely.
    if _looks_like_unstructured_rate_limit(discarded_text):
        return CLASS_INFRA, f"unstructured rate-limit text before start: {discarded_text[:160]}"
    # The loop promotes the SECOND consecutive result carrying this prefix to
    # CLASS_CONFIG_BLOCKED (#205) - keep the summary bound to the shared constant.
    # #145: reaching here means no rate-limit text was found either - the #205
    # guard is UNCHANGED for this genuinely-unrecognized case (never loosened).
    return CLASS_AMBIGUOUS, (
        f"{NEVER_STARTED_SUMMARY_PREFIX} (rc={sig.get('rc')}, no clear signal)")


def _soft_limit_fact(sig: dict, failure_class: str) -> dict | None:
    """The cool-down fact (``throttled`` or ``overloaded``) for a failed Claude turn, or None.

    Structured facts only, each under the success veto of ``usage_park.soft_fact_from_stream``
    (the order of the stream decides), and under the SAME gate as the usage-limit fact: the
    classifier already attributes the failure to the provider and no local cause is present.
    No message text is read, and a usage limit proven by the merged rule is decided before this
    is asked (:func:`_limit_fields`). ``detail`` is a closed word health already records for the
    cause, or None when the closed vocabulary has no fitting one.
    The one exception is Codex's own limit sentence: enough for the timed wait, never for a reset time."""
    from .loop import CLASS_INFRA

    if failure_class != CLASS_INFRA or _usage_park.local_cause_present(sig):
        return None
    word = (_usage_park.FACT_THROTTLED if sig.get("codex_limit")
            else _usage_park.soft_fact_from_stream(sig.get("soft_stream")))
    if word is None:
        return None
    return {"word": word, "detail": provider_wait_detail(sig, word)}


def _stopping_fact(sig: dict, failure_class: str) -> dict | None:
    """#1329: the wait for a failure that concerns every question and would otherwise end a checked agent's
    program: a sign-in the provider refuses, or a rate-limit text before the model program starts."""
    from .loop import CLASS_INFRA

    if failure_class != CLASS_INFRA or _usage_park.local_cause_present(sig):
        return None
    if any(f.get("kind") == "result" and _structured_auth_outage(f) for f in sig.get("structured_errors") or ()):
        return {"word": _usage_park.FACT_SIGN_IN, "detail": None}
    early = (sig.get("error"), _child_output_tail_text(sig.get("discarded_output_tail")))
    if sig.get("started") or not _looks_like_unstructured_rate_limit(*early):
        return None
    return {"word": _usage_park.FACT_THROTTLED, "detail": None}


def _usage_limit_fact(sig: dict, failure_class: str) -> dict | None:
    """The usage-limit fact for a failed Claude turn, or None.

    It exists only when this invocation's own stream proves the provider ended the turn
    on a usage limit (a rejected event with a known window, then a result whose
    ``is_error`` is exactly true) AND the classifier already attributes the failure to the
    provider (``known_global_infra``). A local cause - a watchdog kill, a configuration
    refusal, a bus-write fault, a held gateway - keeps its own class and never gets the
    fact; so a rejected event followed by anything other than a provider error parks
    nothing. The fact only refines a provider-side failure; it never replaces a local one."""
    from .loop import CLASS_INFRA

    fact = _usage_park.fact_from_stream(sig.get("usage_stream"))
    if fact is None or failure_class != CLASS_INFRA:
        return None
    if _usage_park.local_cause_present(sig):
        return None
    return fact


# Event types that prove the resumed turn actually RAN (produced real activity):
# model output/deltas OR any tool call. A missing-resume-session failure produces NONE
# of these (the turn never ran). This corroborates the authoritative num_turns gate and
# - critically - covers TOOL-ONLY turns (a model that emits only tool_use, no assistant
# text) so the guard is not a per-event-type enumeration (codex-agenttalk-reviewer-1, PR
# #51). TURN_STARTED/TURN_FINISHED are deliberately excluded: a bare handshake is not
# proof the model ran.
_TURN_ACTIVITY_EVENT_TYPES = frozenset({
    EventType.MODEL_OUTPUT,
    EventType.MODEL_OUTPUT_DELTA,
    EventType.TOOL_STARTED,
    EventType.TOOL_OUTPUT,
    EventType.TOOL_OUTPUT_DELTA,
    EventType.TOOL_FINISHED,
})


def _compaction_seen(state, persist, health_writer) -> Callable[[], None]:
    """What to do the moment a dispatch's stream shows a compaction: end the old size reading in
    memory and on disk now, not when the dispatch ends (a reader or a restart would see it).

    If the save fails twice, the health snapshot says so (a closed warning word, best effort) and
    every view shows the saved reading as not current, with its time. The memory stays cleared,
    so no later save in this turn writes the old size back, and the next good save ends the warning.
    A restart keeps a recorded warning (see WrapperHealthWriter). Residual, by decision: if storage
    also refuses the health write, nothing can say so; other processes (and a restart) then see the
    old reading with its read time until the next good save."""
    from . import session as _session

    def saved() -> bool:
        try:
            persist(state)
            return True
        except Exception:  # noqa: BLE001 - never ends the turn
            return False

    def clear() -> None:
        _session.clear_reading(state)
        if persist is not None and not (saved() or saved()) and health_writer is not None:  # one retry
            health_writer.size_unsaved()
    return clear


def _persist_ending_unsaved(persist, health_writer):
    """A save that works ends the "size reading unsaved" warning when the disk now holds a reading other than
    the one the warning names (or none). A save that rewrites that same reading keeps it (see size_saved)."""
    if persist is None or health_writer is None:
        return persist

    def save(state) -> None:
        persist(state)
        health_writer.size_saved(getattr(state, "conversation_context_tokens", None),
                                 getattr(state, "conversation_context_at", None))
    return save


def _result_num_turns(raw: object) -> int | None:
    """The CLI's AUTHORITATIVE turn count from a terminal RESULT event, or None.

    claude's stream-json ``result`` carries ``num_turns`` (0 == the resumed turn never
    ran - the missing-session shape; >0 == it ran). Returns None when the field is
    absent/unparseable (or a bool, which is not a real count) so the caller treats it as
    UNKNOWN and falls back to the activity flag rather than assuming num_turns == 0."""
    if not isinstance(raw, dict) or raw.get("type") != "result":
        return None
    n = raw.get("num_turns")
    if isinstance(n, bool) or not isinstance(n, int):
        return None
    return n


def _result_usage(raw: object) -> dict | None:
    """Token counts from a claude ``result`` event, or None when it carries none.

    Tokens only; a count that is missing or not a plain non-negative number is
    None (unknown), never 0. Cache reads and writes are kept apart from plain input."""
    if not isinstance(raw, dict) or raw.get("type") != "result":
        return None
    usage = raw.get("usage")
    if not isinstance(usage, dict):
        return None

    def count(key: str) -> int | None:
        value = usage.get(key)
        return value if type(value) is int and value >= 0 else None

    return {
        "input_tokens": count("input_tokens"),
        "output_tokens": count("output_tokens"),
        "cache_read_tokens": count("cache_read_input_tokens"),
        "cache_write_tokens": count("cache_creation_input_tokens"),
    }


def _codex_total(usage: object) -> dict | None:
    """Codex sends conversation totals, with all zeros when no reading arrived."""
    from agenttalk.turn_events import _is_int

    if not isinstance(usage, dict):
        return None
    total = {key: usage.get(key) for key in ("input_tokens", "output_tokens")}
    total["cache_read_tokens"] = usage.get("cached_input_tokens")
    total["reasoning"] = usage.get("reasoning_output_tokens")
    if "cache_write_input_tokens" in usage:
        total["cache_write_tokens"] = usage["cache_write_input_tokens"]
    if not all(map(_is_int, total.values())) or not any(total.values()):
        return None
    if total["cache_read_tokens"] > total["input_tokens"] or total["reasoning"] > total["output_tokens"]:
        return None
    total.setdefault("cache_write_tokens", None)
    return total


def _codex_usage(total: dict | None, previous: dict | None) -> dict | None:
    """Only a fresh launch can start from zero (an empty previous total)."""
    if total is None or previous is None:
        return None
    delta = {}
    for key, value in total.items():
        before = previous.get(key, 0)
        if value is not None and before is not None and value < before:
            return None
        delta[key] = None if value is None or before is None else value - before
    if not delta["input_tokens"] and not delta["output_tokens"]:
        return None
    delta["input_tokens"] -= delta["cache_read_tokens"]
    reasoning = delta.pop("reasoning")
    if delta["input_tokens"] < 0 or reasoning > delta["output_tokens"]:
        return None
    return delta


class _DispatchTrace:
    """What one dispatch did, for the optional turn journal. Observe-only."""

    __slots__ = ("launched", "spawn_error", "usage", "thread_id", "codex_total")

    def __init__(self) -> None:
        self.launched = False
        self.spawn_error = False
        self.usage: dict | None = None
        self.thread_id: str | None = None
        self.codex_total: dict | None = None

    def mark_launched(self) -> None:
        self.launched = True


def _dispatch_end_fields(
    trace: _DispatchTrace,
    sig: dict | None,
    *,
    backend_profile: str | None,
    duration_ms: int,
) -> dict:
    """The ``dispatch_ended`` fields for one dispatch; never raises.

    ``sig`` is None when an exception is propagating out of the dispatch."""
    from agenttalk import turn_events as _te

    exited = "exception" if sig is None else ("spawn_error" if trace.spawn_error else "normal")
    ok = bool(sig is not None and sig.get("ok"))
    fields: dict = {
        "launched": trace.launched,
        "outcome": ("success" if ok else "failed") if trace.launched else "not_launched",
        "exit": exited,
        "duration_ms": max(0, duration_ms),
        "usage": trace.usage if trace.launched else None,
    }
    if not ok:
        failure_class = "other"
        if sig is not None:
            try:
                failure_class = _classify_drive_failure(sig, backend_profile=backend_profile)[0]
            except Exception:  # noqa: BLE001 - the journal's class is best effort
                failure_class = "other"
        fields["failure_class"] = failure_class if failure_class in _te.FAILURE_CLASSES else "other"
    return fields


def _child_output_tail_text(tail: object) -> str:
    """Flatten lines rejected as non-JSON at ingestion time.

    Parse disposition is recorded before the forensic tail is byte-bounded, so
    a valid but left-truncated assistant/tool event can never be reinterpreted
    later as a raw CLI diagnostic.
    """
    if not isinstance(tail, dict):
        return ""
    lines = tail.get("lines")
    if not isinstance(lines, list):
        return ""
    parts: list[str] = []
    for line in lines:
        if not (isinstance(line, dict) and isinstance(line.get("text"), str)):
            continue
        if line["text"].strip():
            parts.append(line["text"])
    return "\n".join(parts)


def _child_output_capture(sig: dict) -> tuple[Callable[..., None], Callable[[], None]]:
    """Build ONE turn's child-output-tail capture pair: ``(capture, finalize)``.

    Shared by ``make_drive``'s and ``make_cadence_drive``'s ``_run_one`` (#169) -
    before this both closures were hand-duplicated, and the cadence copy was
    missing entirely, so a rate-limit banner on a CADENCE turn's non-JSON stdout
    was dropped before ``_classify_drive_failure`` ever saw it (the #145 fix,
    PR #167, only reached the wrapped-seat path). ``capture`` records every raw
    stdout line into the bounded/redacted tail, and additionally into a SEPARATE
    "discarded" tail when the line failed JSON parsing - the discarded tail is
    the ONLY place a spawn-time or launch-time rate-limit message can ever
    surface, since the child never got far enough to emit a parseable event
    (``_classify_drive_failure``'s ``discarded_output_tail`` read, #145).
    ``finalize`` writes both bounded tails into ``sig`` - call it on every return
    path, exactly once each, before the caller reads ``sig`` for classification.
    """
    child_output_lines: list[dict[str, str]] = []
    child_output_truncated = False
    discarded_output_lines: list[dict[str, str]] = []
    discarded_output_truncated = False

    def _capture_child_output(
        stream_name: str,
        text: object,
        *,
        discarded: bool = False,
    ) -> None:
        nonlocal child_output_truncated, discarded_output_truncated
        tail = normalize_child_output_tail({
            "truncated": child_output_truncated,
            "lines": [*child_output_lines, {"stream": stream_name, "text": text}],
        })
        if tail is None:
            return
        child_output_lines[:] = tail["lines"]
        child_output_truncated = tail.get("truncated") is True
        if not discarded:
            return
        diagnostic_tail = normalize_child_output_tail({
            "truncated": discarded_output_truncated,
            "lines": [
                *discarded_output_lines,
                {"stream": stream_name, "text": text},
            ],
        })
        if diagnostic_tail is None:
            return
        discarded_output_lines[:] = diagnostic_tail["lines"]
        discarded_output_truncated = (
            diagnostic_tail.get("truncated") is True
        )

    def _finalize_child_output() -> None:
        tail = normalize_child_output_tail({
            "truncated": child_output_truncated,
            "lines": child_output_lines,
        })
        if tail is not None:
            sig["child_output_tail"] = tail
        diagnostic_tail = normalize_child_output_tail({
            "truncated": discarded_output_truncated,
            "lines": discarded_output_lines,
        })
        if diagnostic_tail is not None:
            sig["discarded_output_tail"] = diagnostic_tail

    return _capture_child_output, _finalize_child_output


def close_ovh_child_turn_on_dead_letter(
    agent: str,
    record: dict,
    *,
    backend_profile: str | None,
    profile_env: dict | None,
) -> None:
    """Item 10: a dead-lettered message will NOT be retried through the normal
    (non-operator) path - the cursor has already advanced past it - so its ledger
    child turn (opened by ``open_child_turn`` above, keyed by this SAME agent +
    message id) should not linger 'open' for up to CHILD_TURN_MAX_SECONDS (86400s,
    24h) with nothing left to do. Deliberately called ONLY at dead-letter, never on
    an ordinary attempt failure the caller intends to retry: retries of the SAME
    durable message reuse and accumulate against the SAME open child turn by design
    (``child_turns`` is keyed on (agent, message_id) with no way to reopen a fresh
    row for an existing key), so closing on every failed attempt would turn the
    very next legitimate retry into a permanent ChildTurnCapExceeded/config_blocked
    dead end instead of the transient failure it actually is.

    Best-effort: disposal has already succeeded and the cursor has already moved by
    the time this runs, so a ledger hiccup here (a held/misconfigured/uninitialized
    gateway) must never surface as an error - it just means the stale row waits out
    its own wall-time ceiling as before this fix existed."""
    if backend_profile != "ovh-qwen":
        return
    message_id = record.get("id")
    if not isinstance(message_id, str) or not message_id:
        return
    from agenttalk.ovh_gateway import GatewayError, SpendLedger

    try:
        SpendLedger().close_child_turn(
            agent=agent,
            message_id=message_id,
            reason="dead_letter",
            issuer_token=str((profile_env or {}).get("ANTHROPIC_AUTH_TOKEN") or ""),
        )
    except GatewayError:
        pass


def _apply_fresh_request(store, agent: str, session_state, persist, owner_check=None,
                         lifecycle_log=None) -> None:
    """Apply a pending start-fresh request (#475); a failure here never fails a turn.

    ``owner_check`` (idle path): False means this wrapper is no longer the active one, so
    it must leave the marker for the wrapper that replaced it.
    """
    from . import session as _session

    try:
        if owner_check is not None and not owner_check():
            return
        _session.apply_fresh_request(store, agent, session_state, persist)
        if lifecycle_log is not None:
            lifecycle_log.fresh_request_settled()
    except Exception as exc:  # noqa: BLE001 - the request stays pending and is retried
        if lifecycle_log is not None:
            lifecycle_log.fresh_request_pending(exc)
        return


def fresh_before(store, agent: str, session_state, persist, record: dict, told: set) -> bool | None:
    """A task sent with `task --fresh` starts on a new conversation (#475). False: hold the task, do not run it.
    None: it was cancelled, so let it go without a reset and without a turn."""
    from agenttalk import printed_commands as pc, threads

    from . import missing_answer, session as _session

    meta, sender, rid = record.get("meta") or {}, record.get("from"), f"msg-{record.get('id')}"
    if record.get("kind") != "task" or meta.get("fresh_start") != "1":
        return True
    # The one rule: cancelled for certain, it goes; started fresh, it runs; anything else, it waits.
    try:
        gone = (threads.cancelled_request(store.valid_messages(), "task", sender, agent, meta.get("request_id"))
                or missing_answer.withdrawn(store, agent, record))
        if gone:
            return None
        if gone is None:
            raise ValueError("a damaged message file may be its cancellation")
        saved = _session._saved_record(store, agent) or {}  # on disk: already started for this message
        if saved.get("fresh_request_id") != rid and sender not in (store.sole_lead(), store.operator_facing()):
            raise ValueError(f"{sender} is no longer the lead or the liaison")
        _session.apply_fresh_request(store, agent, session_state, persist,
                                     {"request_id": rid, "requested_by": sender, "reason": "task --fresh"})
        return True
    except Exception as exc:  # noqa: BLE001 - whatever failed, the old conversation must not get this task
        try:  # "told" decides about the notice only, never about whether the task runs
            if not (rid in told or any(m.sender == agent and m.meta.get("fresh_held_for") == record["id"]
                                       for m in store.valid_messages())):  # read once per task, also after a restart
                store.send(sender=agent, recipient=sender, kind="note", subject="task waiting: fresh start failed",
                           meta={"fresh_held_for": record["id"]}, body=(
                               f"{agent} has not run your task {record['id']}: the new conversation you asked for with "
                               f"--fresh could not start ({pc.line(str(exc))}). The task is waiting and is tried again "
                               "by itself, so do not send it again. If it keeps waiting, fix that cause. To give the "
                               "task up, cancel it: "
                               + pc.cmd("agenttalk rescind --to-request {r} -m TEXT", r=meta.get("request_id"))))
            told.add(rid)
        except Exception as notice_exc:  # noqa: BLE001 - told on a later try
            sys.stderr.write(f"agenttalk wrap: could not report the waiting task: {pc.line(str(notice_exc))}\n")
        return False


def _owner_path(store, agent: str):
    return store.state_dir / f"{agent}.wrapper-owner"


def claim_wrapper_ownership(store, agent: str, wrapper_generation: str) -> None:
    """Record this wrapper generation as the agent's owner, ONCE, when the wrapper starts.

    A wrapper that starts later takes over by writing its own generation. Nothing else
    writes this file (not the runtime or health writers, which a superseded wrapper keeps
    calling until it exits), so a late write by a superseded wrapper cannot take ownership back.
    """
    from agenttalk import _atomic

    _atomic.write_text(_owner_path(store, agent), wrapper_generation)


def _fresh_owner_check(store, agent: str, wrapper_generation: str | None):
    """The ownership check for a turn-start application, or None when the drive was built
    without a generation (tests and one-off callers)."""
    if not wrapper_generation:
        return None
    return lambda: is_active_wrapper(store, agent, wrapper_generation)


def is_active_wrapper(store, agent: str, wrapper_generation: str) -> bool:
    """True while this wrapper generation is the one that claimed the agent last.

    A wrapper that a replacement has superseded sees the replacement's generation (or no
    claim yet) and must not consume the agent's start-fresh request.
    """
    try:
        claimed = _owner_path(store, agent).read_text(encoding="utf-8").strip()
    except OSError:
        return False
    return bool(claimed) and claimed == wrapper_generation


def make_drive(store, agent: str, cli: str, session_state, base_argv: list[str], *,
               sender: str | None = None, min_interval: float = 5.0,
               render: bool = True, rules: str | None = None,
               reply_shell: str = "powershell",
               draft_reply_shell: str | None = None,
               reply_invocation: str | None = None,
               source: bool = False,
               clock: Callable[[], float] = time.monotonic,
               spawn: Callable[[list[str], str | None], Iterable[str]] | None = None,
               agenttalk_preflight: Callable[[], str | None] | None = None,
               heartbeat: Callable[[], None] | None = None,
               persist: Callable[[object], None] | None = None,
               turn_watchdog: "TurnWatchdogConfig | None" = None,
               watchdog_snapshot_fn=None, watchdog_kill_fn=None,
               health_writer: WrapperHealthWriter | None = None,
               runtime_writer=None,
               work_heartbeat=None,
               wrapper_generation: str | None = None,
               backend_profile: str | None = None,
               profile_env: dict[str, str] | None = None,
               lifecycle_log=None,
               lease_lost_exceptions: tuple = (),
               rejoin_for: Callable[[dict], str | None] | None = None,
               turn_events=None,
               usage_limit_park: bool | None = None,
               ) -> Callable[[dict], object]:
    """Build the per-turn ``drive(record)`` callback for loop.run_loop. Each call
    drives ONE real CLI turn and returns a :class:`loop.DriveOutcome` (ok + a failure
    CLASS on failure, for dead-letter). A turn fails if it produced no progress event or
    hit a TERMINAL (non-retryable) adapter_error (turn.failed, a nonzero-no-JSON child, a
    resume no-session). On a failed CODEX RESUME turn it marks resume unavailable,
    persists, and retries FRESH (exec --json) for the SAME record before returning;
    run_loop only commits the inbound message when the outcome is ok, so a failed turn is
    never lost (at-least-once).

    FAILURE CLASSIFICATION (dead-letter taxonomy) - see :func:`_classify`:
      * ``poison_eligible`` (low cap): a terminal turn-failure (turn.failed / is_error) whose
        error text POSITIVELY matches a message-CONTENT signature (the size family or the
        content-policy family) - explicit evidence THIS message's content is the cause. A
        terminal that is merely "not infra" is NOT poison; it is ambiguous (see below).
      * ``known_global_infra`` (never auto-DL): a structured retryable Claude
        rate-limit event or structured API status (429/529/5xx/auth outage). Legacy
        text markers are low-confidence only and stay ambiguous.
      * ``ambiguous_or_unknown`` (high ceiling): an UNRECOGNIZED terminal cause (neither
        content nor infra), a partial stream / nonzero exit after the turn STARTED (could be
        poison OR an infra drop after the handshake), crash-mid-turn, or no start with no
        clear signal - the misclassified-poison escape hatch.

    The detector + engine are created ONCE and reused across turns, so the degraded
    confirmation window (which counts degraded turns across CLI invocations) and the
    heartbeat throttle persist. ``spawn`` is injectable for tests (no real
    subprocess); ``persist`` is called after each turn to save session state.

    ``turn_events`` (optional, default off): a :class:`agenttalk.turn_events.TurnEventSink`.
    When given, each dispatch (one ``_run_one`` call) is journaled: ``dispatch_started``
    first, ``dispatch_ended`` last. It only observes; it never changes a result or an
    exception, and with it off the code path is the one that ran before."""
    from . import prompt as _prompt
    from . import session as _session
    from agenttalk import lesson_context as _lesson_context
    from .loop import (
        CLASS_AMBIGUOUS,
        CLASS_CONFIG_BLOCKED,
        DriveOutcome,
    )

    mapper = _ADAPTERS.get(cli)
    if mapper is None:
        raise ValueError(f"no wrapper adapter for cli {cli!r}")
    # AGENTTALK_STOP_RETRIES_AT_LIMIT, read once here: with it off no usage-limit fact is
    # ever attached, and the drive is exactly what it was before the park existed.
    park_on = _usage_park.enabled() if usage_limit_park is None else bool(usage_limit_park)
    logged_codex_errors: set[str] = set()
    cfg = DegradedConfig(telemetry_only=_TELEMETRY_ONLY.get(cli, False))
    detector = DegradedDetector(cli, cfg)
    if health_writer is None:
        health_writer = WrapperHealthWriter(
            store, agent, cli, mode="wrapper-loop", min_interval=min_interval)
    restart = _default_escalate(store, agent, sender or agent)
    strict_save = _persist_ending_unsaved(persist, health_writer)
    persist = partial(write_observation, "wrapper-session.json", strict_save) if strict_save else None

    def _notify_resume_continuity_loss(record: dict | None) -> None:
        if not _session.should_notify_continuity_loss(session_state):
            return
        try:
            target = store.operator_facing() or store.sole_lead()
            if not target or target == agent:
                return
            rid = fresh_request_id("esc-")
            msg_id = (record or {}).get("id")
            session_key = session_state.resume_failure_key or session_state.resume_attempt_key
            body = (
                f"[wrapper-resume-unavailable] agent {agent} gave up resuming session "
                f"{session_key} after repeated session-attributable failures. The next "
                "attempt will start a fresh session; the bus message is still pending and "
                "was not marked poison."
            )
            store.send(
                sender=agent,
                recipient=target,
                kind="question",
                subject="wrapper resume continuity loss",
                body=body,
                _single_wait=True,
                meta={
                    "needs_operator": "true",
                    "resume_unavailable": "true",
                    "continuity_lost": "true",
                    "msg_id": str(msg_id or ""),
                    "request_id": rid,
                },
            )
            _session.mark_continuity_loss_notified(session_state)
        except Exception:
            return

    def _health_escalate(signal) -> None:
        health_writer.degraded(signal)
        restart(signal)

    def _health_info(signal) -> None:
        health_writer.degraded(signal)
        _default_info(signal)

    engine = WrapperEngine(
        detector=detector,
        # Stamp heartbeat on streaming progress so a long SUCCESSFUL turn stays live
        # before it completes (in-turn liveness). A FAILED turn may also stamp here
        # mid-stream, so drive() CLEARS the heartbeat when the turn ends failed -
        # net: live during a successful turn, no fresh heartbeat after a failed one
        # (reviewer-1 gate: both, via stamp-during + clear-on-failure). The managed
        # lead-loop injects a combined stamp (write_heartbeat + renew lease) so the
        # lease stays fresh on streaming progress too, not only on the idle stamp
        # (WP2 condition 4); the failure-path heartbeat-clear below does not touch the
        # lease (the controller is alive while streaming, even on a turn that fails).
        on_heartbeat=((lambda _ev, _ts: heartbeat()) if heartbeat is not None
                      else _default_heartbeat(store, agent)),
        on_progress=(
            (
                lambda ev, _ts: (
                    None
                    if ev.type == EventType.TURN_STARTED
                    else runtime_writer.progress()
                )
            )
            if runtime_writer is not None
            else None
        ),
        on_render=(_default_render if render else None),
        on_escalate=_health_escalate,
        on_info=_health_info,
        min_interval=min_interval,
    )
    active_parent_request_id: str | None = None
    active_message_id: str | None = None
    active_message_at: str | None = None
    active_checked = False
    active_request = False
    if spawn is not None:
        spawner = spawn                     # tests inject their own (argv, stdin) spawner
    else:
        from . import turn_watchdog as twd
        watchdog_snapshot_fn = watchdog_snapshot_fn or partial(twd.snapshot_processes, store=store)
        check_start = partial(twd.proc_start, store=store)
        watchdog_kill_fn = watchdog_kill_fn or partial(twd.kill_targets, start_fn=check_start)
        # The work-heartbeat ticker stamps the SAME callable as the progress/success
        # paths (the lead-loop's injected renew-then-stamp included, so the lease is
        # never outlived by a bus heartbeat) and persists a best-effort diagnostics
        # record - NOT a supervisor input in v1.
        _whb_stamp = (heartbeat if heartbeat is not None
                      else (lambda: store.write_heartbeat(agent)))

        def _whb_status(status: dict) -> None:
            store.write_work_heartbeat_status(agent, status)

        def spawner(argv, stdin_text, on_launch=None):
            # Bind the per-turn watchdog onto the real spawner. When turn_watchdog is None
            # or disabled, _ProcStream starts no thread (zero overhead, behavior unchanged).
            # Same for a disabled/invalid work_heartbeat config.
            gateway_capability = None
            if backend_profile == "ovh-qwen":
                from agenttalk.ovh_gateway import GatewayError, LedgerHold, SpendLedger

                if not active_message_id:
                    raise _GatewayChildCapUnavailable(
                        "immutable inbound message id is unavailable"
                    )
                try:
                    gateway_capability = SpendLedger().open_child_turn(
                        agent=agent,
                        message_id=active_message_id,
                        request_id=active_parent_request_id or "",
                        issuer_token=str(
                            (profile_env or {}).get("ANTHROPIC_AUTH_TOKEN") or ""
                        ),
                    ).token
                except LedgerHold as exc:
                    # A held/unresolved/clock-rollback gateway: TRANSIENT + operator-resolvable.
                    # Mark it so the turn classifies CLASS_GATEWAY_HELD (parked, re-driving, never
                    # dead-lettered) and the worker self-heals when the hold clears, instead of
                    # sticky-parking as config_blocked forever (#62). ChildTurnCapExceeded is
                    # deliberately a LedgerBlocked (NOT a LedgerHold), so a permanently-capped
                    # message never takes this path and stays config_blocked. Ordered before the
                    # GatewayError catch below because LedgerHold IS a GatewayError subclass.
                    raise _GatewayChildCapUnavailable(
                        "durable child turn capability unavailable: "
                        f"{type(exc).__name__}",
                        transient=True,
                    ) from exc
                except (GatewayError, OSError, ValueError) as exc:
                    raise _GatewayChildCapUnavailable(
                        "durable child turn capability unavailable: "
                        f"{type(exc).__name__}"
                    ) from exc
            child_env = _child_env(
                store.root,
                wrapper_generation=wrapper_generation,
                inbound_request_id=active_parent_request_id,
                backend_profile=backend_profile,
                profile_env=profile_env,
                gateway_capability=gateway_capability,
                agent=agent,
            )
            return _ProcStream(argv, stdin_text, watchdog=turn_watchdog, startup_health=health_writer,
                               watchdog_snapshot_fn=watchdog_snapshot_fn,
                               watchdog_kill_fn=watchdog_kill_fn,
                               work_heartbeat=work_heartbeat,
                               work_heartbeat_stamp=_whb_stamp,
                               work_heartbeat_status=_whb_status,
                               child_env=child_env,
                               on_spawn=(
                                   runtime_writer.active
                                   if runtime_writer is not None
                                   else None
                               ),
                               on_exit=(
                                   lifecycle_log.child_exited
                                   if lifecycle_log is not None
                                   else None
                               ),
                               on_launcher_exit=(
                                   runtime_writer.launcher_exited
                                   if runtime_writer is not None
                                   else None
                               ),
                               on_launch=on_launch,
                               lease_lost_exceptions=lease_lost_exceptions)
    preflight = agenttalk_preflight
    if preflight is None and cli == "codex" and spawn is None:
        preflight = partial(preflight_agenttalk_runtime, workspace_root=store.root, source=source)
    preflight_ok = False
    warned_no_events = False

    def _run_one_body(
        spec,
        *,
        turn_id: str,
        after_spawn: Callable[[], None] | None = None,
        trace: "_DispatchTrace | None" = None,
    ) -> dict:
        """Spawn ONE CLI invocation for ``spec`` and process its JSONL via the engine.
        Returns the raw turn SIGNALS for classification: ``{ok, started, completed,
        terminal, retryable, rc, error}``. ok is True only if it reached a COMPLETED
        boundary (TURN_FINISHED), hit no terminal (non-retryable) adapter_error, AND the
        child exited cleanly. A spawn/exec failure (missing binary, OS error) is captured
        as ``error`` (infra), never raised, so the turn fails GRACEFULLY (no wrapper crash)."""
        argv = list(base_argv) + spec.args
        sig = {"ok": False, "started": False, "completed": False, "terminal": False,
               "retryable": False, "rc": None, "error": None, "terminal_text": "",
               "config_blocked": False, "config_blocked_text": "", "bus_failure": None,
               "setup_failure": None,
               "bus_action_attempted": False, "bus_action_infra": False,
               "bus_action_rejected": False,
               "structured_errors": [], "usage_stream": {}, "soft_stream": {},
               "child_output_tail": None, "discarded_output_tail": None,
               "produced_model_output": False, "result_num_turns": None,
               "lesson_exposure_error": None,
               "conversation_fold": _DispatchFold(_compaction_seen(session_state, strict_save, health_writer))}
        failed_lines: list = []  # #1282: this turn's failed bus command lines, held only here
        runtime_started = False

        def _finish_runtime() -> None:
            if runtime_writer is not None and runtime_started:
                runtime_writer.terminal(
                    "success" if sig["ok"] else "failed"
                )

        _capture_child_output, _finalize_child_output = _child_output_capture(sig)

        nonlocal preflight_ok, warned_no_events
        if preflight is not None and not preflight_ok:
            blocked = preflight()
            if blocked:
                sig["config_blocked"] = True
                sig["config_blocked_text"] = blocked
                sig["error"] = blocked
                return sig
            preflight_ok = True
        events_seen = 0
        began = time.time()
        try:
            if runtime_writer is not None:
                runtime_writer.starting(
                    message_id=active_message_id,
                    turn_id=turn_id,
                )
                runtime_started = True
            if trace is None:
                stream = spawner(argv, spec.stdin)
            elif spawn is None:
                # The real spawner marks the launch the moment the process exists.
                stream = spawner(argv, spec.stdin, trace.mark_launched)
            else:
                stream = spawner(argv, spec.stdin)
                trace.mark_launched()       # an injected spawner that returned has launched
            if after_spawn is not None:
                try:
                    after_spawn()
                except Exception as e:  # noqa: BLE001 - lesson telemetry must not kill turns
                    sig["lesson_exposure_error"] = (
                        f"{type(e).__name__}: {_compact_text(e, 160)}")
            for line in _iter_suppressing_benign_pipe_teardown(stream):
                s = line.strip()
                if not s:
                    _capture_child_output("stdout", line)
                    continue
                try:
                    raw = json.loads(s)
                except (ValueError, TypeError):
                    _capture_child_output("stdout", line, discarded=True)
                    continue
                _capture_child_output("stdout", line)
                _session.observe_event(session_state, raw)   # capture codex thread_id
                sig["conversation_fold"].note(raw)           # W1: this conversation's size
                if isinstance(raw, dict) and cli == "claude" and raw.get("type") == "result":
                    sig["connection_error"] = ((active_checked or active_request) and raw.get("is_error") is True and
                                               raw.get("api_error") == "connection_failed")
                if trace is not None and cli == "claude":
                    usage = _result_usage(raw)
                    if usage is not None:
                        trace.usage = usage
                elif trace is not None and cli == "codex" and isinstance(raw, dict):
                    if raw.get("type") == "thread.started":
                        tid = raw.get("thread_id")
                        trace.thread_id = tid if isinstance(tid, str) and tid else None
                        trace.codex_total = None
                    elif raw.get("type") == "turn.completed":
                        trace.codex_total = _codex_total(raw.get("usage"))
                if cli == "claude":
                    # Folded regardless of `park_on` - the park FEATURE can be off while two
                    # OTHER consumers still need this same fold to validate against the
                    # complete stream: #317's resume-continuity usage-limit proof, and #305
                    # F7's health retained-evidence veto (classify_failure's
                    # usage_limit_evidence check). `_limit_fields`'s own `if park_on` gate
                    # (below) is what actually decides whether the PARK fact is ever
                    # surfaced; this fold itself is cheap, pure bookkeeping with no visible
                    # effect unless something reads it.
                    _usage_park.note_stream_event(sig["usage_stream"], raw)
                    # The cool-down kinds' own fold, beside the merged one (never replacing it):
                    # a Claude stream only (a Codex seat's own words are read at its final error, below).
                    soft_status = (_result_api_status(raw)
                                   if isinstance(raw, dict) and raw.get("type") == "result" else None)
                    _usage_park.note_soft_event(sig["soft_stream"], raw, status=soft_status)
                num_turns = _result_num_turns(raw)
                if num_turns is not None:
                    # Authoritative "did the turn run" signal from the terminal result
                    # (claude: num_turns==0 on a missing-resume-session). Captured here,
                    # from the FULL live stream line before the child-output tail is
                    # byte/line-bounded, so a truncated tail can never suppress it.
                    sig["result_num_turns"] = num_turns
                if isinstance(stream, _ProcStream) and _ends_invocation(cli, raw):
                    stream.turn_finished = True
                for ev in mapper(raw):
                    events_seen += 1
                    if ev.type in _TURN_ACTIVITY_EVENT_TYPES:
                        # The turn produced real activity (model output/delta OR a tool
                        # call). Corroborates the authoritative num_turns gate and covers
                        # TOOL-ONLY turns even if a CLI omits num_turns, so the guard is
                        # not a per-event-type enumeration (codex-reviewer-1, PR #51).
                        sig["produced_model_output"] = True
                    if ev.type == EventType.TURN_STARTED:
                        sig["started"] = True
                    elif ev.type == EventType.TURN_FINISHED:
                        sig["completed"] = True
                    elif ev.type == EventType.ADAPTER_ERROR:
                        if cli == "claude" and isinstance(raw, dict) and raw.get("type") != "result":
                            sig["soft_stream"]["provider_outage"] = 0
                        fact = _claude_error_fact(ev) if cli == "claude" else None
                        if fact is not None:
                            sig["structured_errors"].append(fact)
                        if ev.retryable:
                            sig["retryable"] = True
                        else:
                            sig["terminal"] = True
                            # capture the error TEXT: a terminal turn.failed / is_error can
                            # carry an INFRA message (529/rate-limit/5xx/auth), which must NOT
                            # be classed poison (lead verify P1).
                            sig["terminal_text"] = ev.text or sig["terminal_text"]
                            sig["codex_limit"] = (park_on and cli == "codex" and _codex_out_of_allowance(
                                agent, str(ev.text).strip(), logged_codex_errors))
                    elif ev.type == EventType.TOOL_FINISHED:
                        verb = _bus_command_verb(ev.tool)
                        ignored_relay = active_checked and verb in {"relay operator-answer", "relay operator-command"}
                        relay_bus = (classify_bus_execution(ev.tool, ev.text, ev.exit_code, ev.raw)
                                     if ignored_relay else None)
                        if (relay_bus and (relay_bus.get("refusal") or {}).get("kind")
                                in {"relay_several_askers", "relay_operator_question_unnamed"}):
                            ignored_relay = False
                        if verb in _REQUIRED_BUS_WRITE_VERBS and not ignored_relay:
                            sig["bus_action_attempted"] = True
                        bus = (_bus_result(BUS_KIND_OK_OR_NO_SIGNAL, "checked_relay", "") if ignored_relay
                               else relay_bus or classify_bus_execution(ev.tool, ev.text, ev.exit_code, ev.raw))
                        if bus["kind"] == BUS_KIND_CONFIG_BLOCKED:
                            sig["config_blocked"] = True
                            sig["config_blocked_text"] = bus["summary"]
                        else:
                            sig["bus_failure"] = _note_bus_failure(
                                failed_lines, ev.tool, bus, _bus_exit_code(ev.exit_code, ev.raw), ev.raw)
                            sig["bus_refusal"] = (sig["bus_failure"] or {}).get("refusal")
                            kinds = {failure["kind"] for _, failure in failed_lines}
                            sig["bus_action_rejected"] = BUS_KIND_SEMANTIC_FAILURE in kinds
                            sig["bus_action_infra"] = BUS_KIND_UNKNOWN_FAILURE in kinds
                        setup_failure = classify_setup_execution(
                            ev.tool, ev.text, ev.exit_code, ev.raw)
                        if setup_failure is not None:
                            sig["setup_failure"] = setup_failure
                    health_writer.event(ev)
                    engine.process(ev, clock())
        except _GatewayChildCapUnavailable as e:
            _capture_child_output(
                "stderr",
                f"{type(e).__name__}: {e}",
                discarded=True,
            )
            _finalize_child_output()
            if e.transient:
                # Transient, operator-resolvable gateway hold: NO child spawned, NO spend.
                # Mark it so _classify_drive_failure returns CLASS_GATEWAY_HELD -> the loop parks
                # WITHOUT persisting an attempt and re-drives next poll, self-healing when the hold
                # clears (#62). NOT config_blocked (which would sticky-park forever) and NOT INFRA
                # (which dead-letters at the infra-exhaustion backstop and withholds the heartbeat).
                sig["gateway_transient_hold"] = True
                sig["error"] = str(e)
            else:
                sig["config_blocked"] = True
                sig["config_blocked_text"] = str(e)
                sig["error"] = str(e)
            _finish_runtime()
            return sig
        except OSError as e:
            if trace is not None:
                trace.spawn_error = True
            _capture_child_output(
                "stderr",
                f"{type(e).__name__}: {e}",
                discarded=True,
            )
            _finalize_child_output()
            # spawn/exec/transport OS error (missing binary, broken pipe, ...): a
            # GLOBAL/infra failure unless it is a deterministic local permission/config
            # denial. Never crash the wrapper.
            blocked = _spawn_config_blocked_summary(argv, e)
            if blocked:
                sig["config_blocked"] = True
                sig["config_blocked_text"] = blocked
                sig["error"] = blocked
            else:
                sig["error"] = f"spawn/exec error running {_compact_text(_format_argv(argv))}: {e}"
            _finish_runtime()
            return sig
        if events_seen == 0 and not warned_no_events:
            warned_no_events = True
            try:
                sys.stderr.write(
                    f"agenttalk wrap: the turn ended and no events were recognised from {cli}; "
                    "this seat's log and status cannot show its progress "
                    f"(check that this {cli} version is supported)\n"
                )
                sys.stderr.flush()
            except (OSError, ValueError, AttributeError):
                pass
        # rc is None for an injected list spawn (unknown -> trust the boundary); a real
        # _ProcStream reports the child exit code (nonzero = failed turn).
        sig["rc"] = getattr(stream, "returncode", None)
        # A fired per-turn watchdog (hung tool descendant killed) is the AUTHORITATIVE
        # cause of this turn's death. Its explicit wake ended the stream, so
        # rc/partial-stream signals are downstream noise. Carry it for _classify first.
        sig["watchdog"] = getattr(stream, "watchdog_result", None)
        sig["safety_refusal"] = (cli == "codex" and sig["terminal"]
                                 and _codex_refused_for_safety(session_state.codex_thread_id, began))
        _finalize_child_output()
        sig["ended_normally"] = (
            sig["completed"]
            and not sig.get("watchdog")
            and not sig["terminal"]
            and not sig["config_blocked"]
            and sig["rc"] in (0, None)
        )
        sig["ok"] = sig["ended_normally"] and sig["bus_failure"] is None
        _finish_runtime()
        return sig

    def _journal(kind: str, **fields) -> None:
        # Observe only: whatever happens here never reaches the turn.
        try:
            turn_events.emit(kind, **fields)
        except Exception:  # noqa: BLE001, S110 - the journal must never disturb a turn  # nosec B110
            pass

    def _run_one(
        spec,
        *,
        turn_id: str,
        after_spawn: Callable[[], None] | None = None,
    ) -> dict:
        """One dispatch: ``_run_one_body``, journaled when a turn journal is on.

        ``dispatch_started`` comes first and ``dispatch_ended`` last on every exit,
        including preflight refusal, a held or capped gateway, an OS error and any
        other exception, which is re-raised untouched."""
        if turn_events is None or not active_message_id or cli not in ("claude", "codex"):
            if cli == "codex" and hasattr(session_state, "_codex_totals"):
                session_state._codex_totals.clear()
            return _run_one_body(spec, turn_id=turn_id, after_spawn=after_spawn)
        trace = _DispatchTrace()
        began = time.monotonic()
        resumed = ("resume" in spec.args) if cli == "codex" else ("--resume" in spec.args)
        _journal(
            "dispatch_started",
            message_id=active_message_id,
            turn_id=turn_id,
            cli=cli,
            cli_session="resume" if resumed else "fresh",
            message_at=active_message_at,
        )
        message_id = active_message_id
        sig: dict | None = None
        try:
            sig = _run_one_body(spec, turn_id=turn_id, after_spawn=after_spawn, trace=trace)
            return sig
        finally:
            # `sig` is None only when an exception is propagating; nothing in
            # this block may replace it or the returned result.
            try:
                if cli == "codex" and trace.launched:
                    # Shared with timer turns, outside the dataclass fields saved to disk.
                    before = getattr(session_state, "_codex_totals", {}).get(trace.thread_id)
                    session_state._codex_totals = {trace.thread_id: trace.codex_total}
                    if trace.thread_id:
                        trace.usage = _codex_usage(trace.codex_total, before if resumed else {})
                fields = _dispatch_end_fields(
                    trace, sig, backend_profile=backend_profile,
                    duration_ms=int((time.monotonic() - began) * 1000),
                )
                _journal("dispatch_ended", message_id=message_id, turn_id=turn_id, **fields)
            except Exception:  # noqa: BLE001, S110  # nosec B110
                pass

    def _classify(sig: dict) -> tuple[str, str]:
        return _classify_drive_failure(sig, backend_profile=backend_profile)

    def _limit_fields(sig: dict, failure_class: str, *, checked: bool) -> dict:
        """The usage-limit fact beside the (unchanged) class, or nothing."""
        from .loop import CLASS_INFRA

        fact = _usage_limit_fact(sig, failure_class) if park_on else None
        if fact is None:
            if (park_on and (checked or sig.get("connection_error")) and failure_class == CLASS_INFRA
                    and not sig.get("error") and not _usage_park.local_cause_present(sig) and
                    (sig.get("connection_error") or
                     checked and cli == "claude" and sig.get("soft_stream", {}).get("provider_outage"))):
                return {"limit_fact": _usage_park.FACT_OUTAGE, "limit_provider": cli,
                        "limit_detail": "connection" if sig.get("connection_error") else None}
            soft = _soft_limit_fact(sig, failure_class) if park_on else None
            if soft is None and park_on and checked:
                soft = _stopping_fact(sig, failure_class)
            if soft is None:
                return {}
            # No window and no stated reset: a cool-down is a schedule, not a reset time.
            return {"limit_fact": soft["word"], "limit_provider": cli,
                    "limit_detail": soft["detail"]}
        # This proof is read from Claude's own stream, so it names Claude (never an agent name).
        return {"limit_fact": _usage_park.FACT_USAGE_LIMIT, "limit_window": fact["window"],
                "limit_reset_epoch": fact["reset_epoch"], "limit_provider": _usage_park.PROVIDER_CLAUDE}

    def _turn_facts(sig: dict, summary: str) -> dict:
        """#1285: what EVERY failed turn saw of the bus."""
        broke = not sig.get("ended_normally")
        # #1257: a refusal counts only when it is what failed the turn, and nothing else broke it (a reply may follow)
        ours = not broke and summary == (sig.get("bus_failure") or {}).get("summary")
        return {
            "bus_action_attempted": bool(sig.get("bus_action_attempted")),
            "bus_action_infra": bool(sig.get("bus_action_infra")),
            "bus_action_rejected": bool(sig.get("bus_action_rejected")),
            "bus_refusal": sig.get("bus_refusal") if ours else None,
        }

    def _finish_watchdog_recovery(sig: dict) -> None:
        if not sig.get("watchdog"):
            return
        if heartbeat is not None:
            heartbeat()
        else:
            store.write_heartbeat(agent)
        if runtime_writer is not None:
            # _run_one already published terminal/failed. Release the killed
            # turn's identity through the existing idle transition so the live
            # wrapper can own another turn while preserving last_outcome=failed.
            runtime_writer.idle()

    def drive(record: dict) -> DriveOutcome:
        nonlocal active_message_id, active_parent_request_id, active_message_at, active_checked, active_request
        active_checked = isinstance(record.get("owed_action"), dict)
        active_request = record.get("kind") in ("task", "review-request")
        meta = record.get("meta") if isinstance(record.get("meta"), dict) else {}
        parent = meta.get("request_id")
        active_parent_request_id = parent if isinstance(parent, str) and parent else None
        message_id = record.get("id")
        active_message_id = message_id if isinstance(message_id, str) and message_id else None
        sent_at = record.get("ts")
        active_message_at = sent_at if isinstance(sent_at, str) and sent_at else None
        lesson_selection = _lesson_context.select_for_record(store, record)
        lesson_prompt = _lesson_context.render_prompt_section(lesson_selection)
        lesson_turn_id = f"turn-{uuid.uuid4().hex[:12]}"

        def _record_lesson_exposure() -> None:
            if not lesson_selection.rows:
                return
            _lesson_context.record_exposure(
                store=store,
                agent=agent,
                record=record,
                selection=lesson_selection,
                turn_id=lesson_turn_id,
            )

        # #202 D4: the rejoin context is built by the CALLER's rejoin_for (cli
        # wiring, keyed per head id from the attempt ledger / the one-shot record
        # decoration) - advisory context that must never kill a turn.
        rejoin = None
        if rejoin_for is not None:
            try:
                rejoin = rejoin_for(record)
            except Exception:  # noqa: BLE001, S110 - advisory rejoin only  # nosec B110
                rejoin = None
        # #163: resolved fresh from the LIVE roster every turn (never cached
        # across turns) - a mid-session lead handoff followed by a new
        # `task` must render the new lead as true and the old one as false
        # on the very next dispatch. Advisory-safe: any lookup failure
        # (corrupt config, etc.) degrades to None (line omitted), never
        # fails the turn.
        sender_is_lead = None
        try:
            sender = record.get("from")
            if isinstance(sender, str) and sender:
                sender_is_lead = sender in (store.sole_lead(), store.operator_facing())
        except Exception:  # noqa: BLE001 - advisory fact, never fails a turn
            sender_is_lead = None
        # lead loop (slice 1): the owed-relay block rides on EVERY turn of a lead while a hand-off is owed, global and
        # scoped alike; derived from the bus, advisory, never fails a turn.
        relay_notice = None
        try:
            from agenttalk import lead_relay as _lead_relay
            relay_notice = _lead_relay.notice_for(store, agent) or None
        except Exception:  # noqa: BLE001, S110 - advisory only  # nosec B110
            relay_notice = None
        answer_id = review_answer_id = None
        if active_parent_request_id and record.get("kind") not in ("task", "proposal"):
            # Unless the sender's question is found, answer this message itself: that needs no history (a read can fail,
            # or skip a file without an error) and reaches its sender, while --to-request could reach another sender
            # who asks under the same request id meanwhile (#1122). A task or a proposal itself needs no history:
            # its command always names it. A failed or incomplete read is tried once more.
            answer_id = record.get("id")
            for wait in (0.05, 0):
                with contextlib.suppress(Exception):  # never fails a turn
                    history = store.valid_messages()
                    if not _threads.unread_message_ids(history):
                        answer_id, review_answer_id = _threads.question_turn_answer(
                            history, agent, active_parent_request_id, record.get("from"), answer_id)
                        break
                time.sleep(wait)
        prompt_record = record
        shown_reminder = False
        reminder = record.get("unsent_task_draft")
        if isinstance(reminder, dict):
            from . import unsent_drafts
            from agenttalk import reply_transport
            path = Path(str(reminder.get("path", "")))
            prompt_record = dict(record)
            prompt_record.pop("unsent_task_draft", None)
            if (unsent_drafts.eligible_task(store, agent, path) is not None
                    and reply_transport._draft_hash(path) == reminder.get("sha256")):
                prompt_record["unsent_task_draft"] = dict(reminder, dialect=draft_reply_shell)
                shown_reminder = True
        prompt = _prompt.assemble_turn_prompt(
            prompt_record, rules=rules, rejoin=rejoin, lessons=lesson_prompt,
            sender_is_lead=sender_is_lead, reply_shell=reply_shell, reply_invocation=reply_invocation, seat=agent,
            relay_notice=relay_notice, source=source, answer_id=answer_id, review_answer_id=review_answer_id,
            operator_question=_prompt.operator_question_state(store, agent, record),
            withdrawn_by=_prompt.withdrawn_by(store, agent, record),
            reply_by_id=_prompt.reply_needs_message_id(store, agent, record))
        _apply_fresh_request(store, agent, session_state, strict_save,
                             _fresh_owner_check(store, agent, wrapper_generation), lifecycle_log)  # #475
        spec = _session.build_turn(session_state, prompt)
        cli = session_state.cli
        # A failed RESUME turn self-heals to a fresh session before we classify (codex:
        # exec resume -> fresh exec, run.py history; claude: --resume -> fresh --session-id,
        # codex ruling #2). This is why "prompt too long" on a resume turn is NOT poison: a
        # FULL session is global session-pressure, not message-content - only a fresh-session
        # failure is attributable to the record.
        attempted_resume = ((cli == "codex" and "resume" in spec.args)
                            or (cli == "claude" and "--resume" in spec.args))
        health_writer.turn_start(record)
        if attempted_resume:
            _session.resume_attempt_start(
                session_state, agent=agent, msg_id=record.get("id"))
            if persist is not None:
                persist(session_state)
        sig = _run_one(
            spec,
            turn_id=lesson_turn_id,
            after_spawn=_record_lesson_exposure,
        )
        if not sig["ok"]:  # a compaction in a failed dispatch still ends the old reading
            _session.record_dispatch(session_state, sig["conversation_fold"], finished=False)
        if not sig["ok"] and attempted_resume:
            try:
                resume_failure_class, resume_summary = _classify(sig)
            except Exception:  # noqa: BLE001 - publish unknown before preserving failure
                health_writer.unknown()
                raise
            attributable = not sig.get("safety_refusal") and _session.resume_failure_is_session_attributable(
                resume_failure_class, resume_summary,
                raw_tail=_child_output_tail_text(sig.get("discarded_output_tail")),
                produced_model_output=bool(sig.get("produced_model_output")),
                result_num_turns=sig.get("result_num_turns"),
                usage_limit_proven=bool(_usage_park.fact_from_stream(sig.get("usage_stream"))),
            )
            if resume_failure_class == CLASS_CONFIG_BLOCKED:
                _session.clear_resume_attempt(session_state)
                store.clear_heartbeat(agent)
                engine.reset_heartbeat_throttle()
                if persist is not None:
                    persist(session_state)
                health_writer.failure(sig, resume_failure_class)
                _finish_watchdog_recovery(sig)
                return DriveOutcome(
                    ok=False,
                    failure_class=resume_failure_class,
                    summary=resume_summary,
                    child_output_tail=sig.get("child_output_tail"),
                    interrupted=bool(sig.get("watchdog")),
                    interruption_kind="turn_watchdog" if sig.get("watchdog") else None,
                    **_turn_facts(sig, resume_summary),
                )
            count = _session.record_resume_attempt_result(
                session_state,
                failure_class=resume_failure_class,
                summary=resume_summary,
                attributable=attributable,
            )
            if persist is not None:
                persist(session_state)
            store.clear_heartbeat(agent)
            engine.reset_heartbeat_throttle()
            if attributable and count >= 2:
                if cli == "claude":
                    _session.reset_claude_session(
                        session_state, "resume_unavailable after 2 session failures")
                else:
                    _session.mark_resume_unavailable(
                        session_state, "resume_unavailable after 2 session failures")
                session_state.resume_failure_count = 0
                _notify_resume_continuity_loss(record)
                _session.clear_resume_attempt(session_state)
                if persist is not None:
                    persist(session_state)
                health_writer.failure(sig, CLASS_AMBIGUOUS)
                _finish_watchdog_recovery(sig)
                return DriveOutcome(
                    ok=False,
                    failure_class=CLASS_AMBIGUOUS,
                    summary="resume_unavailable; next attempt will start a fresh session",
                    child_output_tail=sig.get("child_output_tail"),
                    # #202 D1: the resume branches REWRITE the summary, so the
                    # interruption fact must ride structurally, never be sniffed.
                    interrupted=bool(sig.get("watchdog")),
                    interruption_kind="turn_watchdog" if sig.get("watchdog") else None,
                    **_turn_facts(sig, "resume_unavailable; next attempt will start a fresh session"),
                )
            shown_class = CLASS_AMBIGUOUS if attributable else resume_failure_class
            health_writer.failure(sig, shown_class)
            _finish_watchdog_recovery(sig)
            return DriveOutcome(
                ok=False,
                failure_class=shown_class,
                summary=("resume attempt failed; retrying resume once before fresh session"
                         if attributable else resume_summary),
                child_output_tail=sig.get("child_output_tail"),
                interrupted=bool(sig.get("watchdog")),
                interruption_kind="turn_watchdog" if sig.get("watchdog") else None,
                **_turn_facts(sig, "" if attributable else resume_summary),
                **_limit_fields(sig, shown_class, checked=bool(record.get("owed_action"))),
            )
        if sig["ok"]:
            _session.clear_resume_attempt(session_state)
            session_state.resume_failure_count = 0
            session_state.turns += 1
            _session.record_dispatch(session_state, sig["conversation_fold"], finished=True)
            if cli == "claude" and not session_state.resume_available:
                # a FRESH claude session just succeeded -> it is now resumable next turn
                # (codex re-arms via the observed thread.started; claude is minted, so set here).
                # Preserve continuity-loss audit fields before clearing the operator-facing
                # unavailable reason.
                if session_state.resume_unavailable_reason:
                    session_state.continuity_lost_reason = (
                        session_state.resume_unavailable_reason)
                    session_state.fresh_session_success_reason = "fresh_session_success"
                session_state.resume_available = True
                session_state.resume_unavailable_reason = ""
                session_state.resume_failure_key = ""
            # Unconditional: a clean completed turn ALWAYS ends with a fresh
            # heartbeat, even if the engine's min_interval throttled the in-turn
            # stamps (e.g. a quick retry right after a failure). Route through the
            # INJECTED hook when present (the lead-loop's renew+heartbeat), so the
            # final stamp also re-verifies lease ownership: a lost lease RAISES here
            # instead of stamping a fresh heartbeat with no live lease (codex WP2
            # consume-boundary blocker).
            if heartbeat is not None:
                heartbeat()
            else:
                store.write_heartbeat(agent)
            if persist is not None:
                persist(session_state)
            if health_writer.state != health_model.STATE_DEGRADED_OUTPUT:
                health_writer.idle(reason_code="turn_completed")
            return DriveOutcome(
                ok=True,
                context_delivered=shown_reminder and bool(sig.get("started")),
                bus_action_attempted=bool(sig.get("bus_action_attempted")),
                bus_action_infra=bool(sig.get("bus_action_infra")),
                bus_action_rejected=bool(sig.get("bus_action_rejected")),
            )
        # the turn FAILED (no completed boundary / nonzero exit / spawn error, after
        # any resume->fresh retry): undo any heartbeat its streaming progress stamped,
        # so a failed attempt leaves NO fresh heartbeat - AND reset the engine throttle
        # (reused across turns) so a successful retry within min_interval is not
        # throttled into leaving no fresh heartbeat.
        store.clear_heartbeat(agent)
        engine.reset_heartbeat_throttle()
        if persist is not None:
            persist(session_state)
        try:
            failure_class, summary = _classify(sig)
        except Exception:  # noqa: BLE001 - publish unknown before preserving failure
            health_writer.unknown()
            raise
        health_writer.failure(sig, failure_class)
        # A FAILED fresh (--session-id, not --resume) claude turn: the CLI already
        # created that session's transcript file the moment it spawned, whether or
        # not the turn completed - re-spawning with the SAME id next time gets
        # refused ("session already exists"), which is a spawn/pipe failure with no
        # useful diagnostic, not the original failure. Mint a fresh id now so the
        # next spawn (a retry of the same durable record, or the next turn) gets a
        # clean session, mirroring the existing resume->fresh self-heal above.
        # CLASS_CONFIG_BLOCKED means the child never spawned (a preflight refusal,
        # same special-casing the resume branch above already gives it) - no
        # session file exists, so there is nothing to reset.
        if cli == "claude" and not attempted_resume and failure_class != CLASS_CONFIG_BLOCKED:
            _session.reset_claude_session(session_state, "fresh_session_turn_failed")
            if persist is not None:
                persist(session_state)
        # WATCHDOG-RECOVERY ONLY (narrow path): the hung tool tree was killed and the
        # wrapper is alive + ready for the next turn, so re-stamp a fresh heartbeat (undoing
        # the clear above) - otherwise the supervisor would ALSO relaunch a healthy wrapper.
        # Ordinary failures keep the cleared heartbeat. A lost-lease raise from the injected
        # hook is NOT masked (reviewer-1 ask) - it propagates exactly like the success path.
        _finish_watchdog_recovery(sig)
        return DriveOutcome(ok=False, failure_class=failure_class, summary=summary,
                            child_output_tail=sig.get("child_output_tail"),
                            interrupted=bool(sig.get("watchdog")),
                            interruption_kind=("turn_watchdog"
                                               if sig.get("watchdog") else None),
                            **_turn_facts(sig, summary),
                            **_limit_fields(sig, failure_class, checked=bool(record.get("owed_action"))))

    return drive


def make_cadence_drive(store, agent: str, cli: str, session_state, base_argv: list[str], *,
                       sender: str | None = None, min_interval: float = 5.0,
                       render: bool = True, rules: str | None = None,
                       reply_shell: str = "powershell",
                       reply_invocation: str | None = None,
                       source: bool = False,
                       clock: Callable[[], float] = time.monotonic,
                       spawn: Callable[[list[str], str | None], Iterable[str]] | None = None,
                       agenttalk_preflight: Callable[[], str | None] | None = None,
                       heartbeat: Callable[[], None] | None = None,
                       persist: Callable[[object], None] | None = None,
                       runtime_writer=None,
                       work_heartbeat=None,
                       lifecycle_log=None,
                       lease_lost_exceptions: tuple = (),
                       wrapper_generation: str | None = None,
                       health_writer: WrapperHealthWriter | None = None,
                       on_refused: Callable[[str], None] | None = None,
                       ) -> Callable[[dict, list], bool]:
    """Build the SYNTHETIC cadence-turn drive for the managed lead-loop controller (WP3).

    ``cadence_drive(snapshot, items) -> bool`` drives ONE CLI turn whose prompt is the
    bounded read-only SNAPSHOT + the actionable items (NOT a bus record), returning True
    iff the turn reached a clean COMPLETED boundary. The cadence path still has NO
    :class:`~.loop.DriveOutcome` and NO dead-letter path - a cadence failure is just
    ``False`` (the controller treats it as controller-HEALTH trouble: back off + escalate,
    never poison). Resume failures are classified only to decide whether the session
    resume give-up ledger may count them.

    It builds its OWN engine/detector (a separate degraded window from the message drive is
    fine - cadence turns are rare) but SHARES ``session_state`` by reference, so codex
    ``thread_id`` / claude session-id continuity holds across BOTH message and cadence
    turns. ``make_drive`` is intentionally left untouched (the reviewed message hot path).
    ``heartbeat`` is the lead-loop combined renew+stamp - it RAISES on a lost lease, which
    propagates out so a lost-lease controller stops sweeping at once. A config-blocked turn (a start-up check that
    hangs or fails, a refused spawn) is reported as the message drive reports it - health and the wrapper's stderr -
    and its reason goes to ``on_refused``, since the caller sees only False (#714)."""
    from . import prompt as _prompt
    from . import session as _session
    from .loop import CLASS_CONFIG_BLOCKED

    mapper = _ADAPTERS.get(cli)
    if mapper is None:
        raise ValueError(f"no wrapper adapter for cli {cli!r}")
    strict_save = _persist_ending_unsaved(persist, health_writer)
    persist = partial(write_observation, "wrapper-session.json", strict_save) if strict_save else None
    cfg = DegradedConfig(telemetry_only=_TELEMETRY_ONLY.get(cli, False))
    detector = DegradedDetector(cli, cfg)
    engine = WrapperEngine(
        detector=detector,
        on_heartbeat=((lambda _ev, _ts: heartbeat()) if heartbeat is not None
                      else _default_heartbeat(store, agent)),
        on_progress=(
            (
                lambda ev, _ts: (
                    None
                    if ev.type == EventType.TURN_STARTED
                    else runtime_writer.progress()
                )
            )
            if runtime_writer is not None
            else None
        ),
        on_render=(_default_render if render else None),
        on_escalate=_default_escalate(store, agent, sender or agent),
        on_info=_default_info,
        min_interval=min_interval,
    )
    if spawn is not None:
        spawner = spawn
    else:
        # Cadence turns are the lead-loop controller's OWN quiet turns: the same
        # bounded work-heartbeat applies (same stamp, same diagnostics record).
        _whb_stamp = (heartbeat if heartbeat is not None
                      else (lambda: store.write_heartbeat(agent)))

        def _whb_status(status: dict) -> None:
            store.write_work_heartbeat_status(agent, status)

        def spawner(argv, stdin_text):
            return _ProcStream(argv, stdin_text, startup_health=health_writer,
                               child_env=_child_env(store.root, agent=agent),
                               work_heartbeat=work_heartbeat,
                               work_heartbeat_stamp=_whb_stamp,
                               work_heartbeat_status=_whb_status,
                               on_spawn=(
                                   runtime_writer.active
                                   if runtime_writer is not None
                                   else None
                               ),
                               on_exit=(
                                   lifecycle_log.child_exited
                                   if lifecycle_log is not None
                                   else None
                               ),
                               on_launcher_exit=(
                                   runtime_writer.launcher_exited
                                   if runtime_writer is not None
                                   else None
                               ),
                               lease_lost_exceptions=lease_lost_exceptions)
    preflight = agenttalk_preflight
    if preflight is None and cli == "codex" and spawn is None:
        preflight = partial(preflight_agenttalk_runtime, workspace_root=store.root, source=source)
    preflight_ok = False

    def _run_one(spec) -> dict:
        """Spawn ONE CLI invocation for ``spec`` and stream its JSONL through the engine.
        ok only if it reached a COMPLETED boundary, hit no terminal (non-retryable)
        adapter_error, produced no config-blocked bus tool output, and the child exited
        cleanly. A spawn/exec OSError is captured for the same classification path as
        message turns, so resume cadence never counts infra/config/kill failures toward
        the broken-session K gate."""
        argv = list(base_argv) + spec.args
        sig = {"ok": False, "started": False, "completed": False, "terminal": False,
               "retryable": False, "rc": None, "error": None, "terminal_text": "",
               "config_blocked": False, "config_blocked_text": "", "bus_failure": None,
               "setup_failure": None, "usage_stream": {},
               "child_output_tail": None, "discarded_output_tail": None,
               "conversation_fold": _DispatchFold(_compaction_seen(session_state, strict_save, health_writer))}
        _capture_child_output, _finalize_child_output = _child_output_capture(sig)
        failed_lines: list = []  # #1282: the same rule as a message turn
        nonlocal preflight_ok
        if preflight is not None and not preflight_ok:
            blocked = preflight()
            if blocked:
                sig["config_blocked"] = True
                sig["config_blocked_text"] = blocked
                sig["error"] = blocked
                return sig
            preflight_ok = True
        try:
            if runtime_writer is not None:
                runtime_writer.starting(
                    message_id=None,
                    turn_id=f"cadence-{uuid.uuid4().hex[:12]}",
                )
            # Even a failed timer turn can spend tokens without advancing the turn counter.
            if cli == "codex" and hasattr(session_state, "_codex_totals"):
                session_state._codex_totals.clear()
            stream = spawner(argv, spec.stdin)
            for line in stream:
                s = line.strip()
                if not s:
                    _capture_child_output("stdout", line)
                    continue
                try:
                    raw = json.loads(s)
                except (ValueError, TypeError):
                    # #169: the SAME capture the wrapped-seat path uses (#145/#167) -
                    # a near-instant exit with a rate-limit banner never parses as
                    # JSON, so this discarded tail is the only place
                    # _classify_drive_failure can ever see it for a cadence turn.
                    _capture_child_output("stdout", line, discarded=True)
                    continue
                _capture_child_output("stdout", line)
                _session.observe_event(session_state, raw)
                sig["conversation_fold"].note(raw)
                if cli == "claude":
                    # #317: tracked regardless of the switch, same as the message-turn
                    # path - resume-continuity's own usage-limit proof must be available
                    # on a cadence turn too, since a resume refusal under an active
                    # usage limit can read exactly like a broken session by text alone.
                    _usage_park.note_stream_event(sig["usage_stream"], raw)
                if isinstance(stream, _ProcStream) and _ends_invocation(cli, raw):
                    stream.turn_finished = True
                for ev in mapper(raw):
                    if ev.type == EventType.TURN_STARTED:
                        sig["started"] = True
                    elif ev.type == EventType.TURN_FINISHED:
                        sig["completed"] = True
                    elif ev.type == EventType.ADAPTER_ERROR:
                        if ev.retryable:
                            sig["retryable"] = True
                        else:
                            sig["terminal"] = True
                            sig["terminal_text"] = ev.text or sig["terminal_text"]
                    elif ev.type == EventType.TOOL_FINISHED:
                        bus = classify_bus_execution(ev.tool, ev.text, ev.exit_code, ev.raw)
                        if bus["kind"] == BUS_KIND_CONFIG_BLOCKED:
                            sig["config_blocked"] = True
                            sig["config_blocked_text"] = bus["summary"]
                        else:
                            sig["bus_failure"] = _note_bus_failure(
                                failed_lines, ev.tool, bus, _bus_exit_code(ev.exit_code, ev.raw), ev.raw)
                        setup_failure = classify_setup_execution(
                            ev.tool, ev.text, ev.exit_code, ev.raw)
                        if setup_failure is not None:
                            sig["setup_failure"] = setup_failure
                    engine.process(ev, clock())
        except OSError as exc:
            _capture_child_output(
                "stderr",
                f"{type(exc).__name__}: {exc}",
                discarded=True,
            )
            _finalize_child_output()
            blocked = _spawn_config_blocked_summary(argv, exc)
            if blocked:
                sig["config_blocked"] = True
                sig["config_blocked_text"] = blocked
                sig["error"] = blocked
            else:
                sig["error"] = f"spawn/exec error running {_compact_text(_format_argv(argv))}: {exc}"
            if runtime_writer is not None:
                runtime_writer.terminal("failed")
            return sig
        rc = getattr(stream, "returncode", None)
        sig["rc"] = rc
        _finalize_child_output()
        sig["ok"] = (
            sig["completed"]
            and not sig["terminal"]
            and not sig["config_blocked"]
            and sig["bus_failure"] is None
            and rc in (0, None)
        )
        if runtime_writer is not None:
            runtime_writer.terminal("success" if sig["ok"] else "failed")
        return sig

    def cadence_drive(snapshot: dict, items: list) -> bool:
        prompt = _prompt.assemble_cadence_prompt(
            snapshot, items, rules=rules, reply_shell=reply_shell, reply_invocation=reply_invocation, source=source)
        _apply_fresh_request(store, agent, session_state, strict_save,
                             _fresh_owner_check(store, agent, wrapper_generation), lifecycle_log)  # #475
        spec = _session.build_turn(session_state, prompt)
        cli_name = session_state.cli
        attempted_resume = ((cli_name == "codex" and "resume" in spec.args)
                            or (cli_name == "claude" and "--resume" in spec.args))
        if attempted_resume:
            _session.resume_attempt_start(session_state, agent=agent, msg_id="cadence")
            if persist is not None:
                persist(session_state)
        sig = _run_one(spec)
        ok = bool(sig["ok"])
        if not ok:
            _session.record_dispatch(session_state, sig["conversation_fold"], finished=False)
        if not ok and sig["config_blocked"]:
            summary = sig["config_blocked_text"] or str(sig["error"] or "config blocked")
            if health_writer is not None:
                health_writer.failure(sig, CLASS_CONFIG_BLOCKED)
            sys.stderr.write(f"agenttalk wrap: cadence turn config-blocked: {summary}\n")
            if on_refused is not None:
                on_refused(summary)
        if not ok and attempted_resume:
            resume_failure_class, resume_summary = _classify_drive_failure(sig)
            attributable = _session.resume_failure_is_session_attributable(
                resume_failure_class, resume_summary,
                usage_limit_proven=bool(_usage_park.fact_from_stream(sig.get("usage_stream"))))
            if resume_failure_class == CLASS_CONFIG_BLOCKED:
                _session.clear_resume_attempt(session_state)
                if persist is not None:
                    persist(session_state)
                count = 0
            else:
                count = _session.record_resume_attempt_result(
                    session_state,
                    failure_class=resume_failure_class,
                    summary=resume_summary,
                    attributable=attributable,
                )
            if attributable and count >= 2:
                if cli_name == "claude":
                    _session.reset_claude_session(
                        session_state, "resume_unavailable after 2 session failures")
                else:
                    _session.mark_resume_unavailable(
                        session_state, "resume_unavailable after 2 session failures")
                session_state.resume_failure_count = 0
                with contextlib.suppress(Exception):
                    target = store.operator_facing() or store.sole_lead()
                    if target and target != agent and _session.should_notify_continuity_loss(session_state):
                        rid = fresh_request_id("esc-")
                        store.send(
                            sender=agent,
                            recipient=target,
                            kind="question",
                            subject="wrapper resume continuity loss",
                            _single_wait=True,
                            body=(
                                f"[wrapper-resume-unavailable] agent {agent} gave up resuming "
                                "its cadence session after repeated session-attributable failures. "
                                "The next attempt will start a fresh session."
                            ),
                            meta={
                                "needs_operator": "true",
                                "resume_unavailable": "true",
                                "continuity_lost": "true",
                                "msg_id": "cadence",
                                "request_id": rid,
                            },
                        )
                        _session.mark_continuity_loss_notified(session_state)
                _session.clear_resume_attempt(session_state)
            if persist is not None:
                persist(session_state)
        if ok:
            _session.clear_resume_attempt(session_state)
            session_state.resume_failure_count = 0
            session_state.turns += 1
            _session.record_dispatch(session_state, sig["conversation_fold"], finished=True)
            if cli_name == "claude" and not session_state.resume_available:
                if session_state.resume_unavailable_reason:
                    session_state.continuity_lost_reason = (
                        session_state.resume_unavailable_reason)
                    session_state.fresh_session_success_reason = "fresh_session_success"
                session_state.resume_available = True
                session_state.resume_unavailable_reason = ""
                session_state.resume_failure_key = ""
            # a clean cadence turn ends with a fresh heartbeat; route through the injected
            # lead-loop hook (renew+stamp), which RAISES on a lost lease.
            if heartbeat is not None:
                heartbeat()
            else:
                store.write_heartbeat(agent)
        else:
            # a FAILED cadence turn leaves NO fresh heartbeat (controller-health staleness)
            # and resets the reused engine throttle - mirrors make_drive's failure path.
            store.clear_heartbeat(agent)
            engine.reset_heartbeat_throttle()
        if persist is not None:
            persist(session_state)
        return ok

    return cadence_drive
