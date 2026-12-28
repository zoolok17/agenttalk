"""GitHub Copilot CLI ``--output-format json`` -> normalized events (CLI 1.0.129, from recorded turns).

One start of the CLI holds several model turns (``assistant.turn_start``) and ends with one ``result`` that carries
the exit code. Only that ``result`` finishes the turn: a stream without it, for example from a killed process, never
counts as finished.

A tool's completion names only its call ID, not its tool or command, so the mapper remembers the starts it has seen.
That memory belongs to ONE start of the CLI: use a new :class:`CopilotMapper` for each. After a kill, a resumed
session first reports the tool the killed process left open; that completion has no start here and is ignored.

No I/O. Unknown and metadata shapes map to [] (ignored, never raised).
"""

from __future__ import annotations

from .events import Event, EventType

CLI = "copilot"

_SHELL_TOOLS = frozenset({"powershell", "bash"})
# The CLI's own wording for a refused tool ("Permission denied ...") reads like a broken runtime, which would park the
# message for the operator. A refused command is an ordinary failure, so it gets this text instead.
_REFUSED = "the command was refused by the Copilot CLI's tool rules and did not run"


class CopilotMapper:
    """Maps the events of one start of the CLI; call it with one parsed JSON object at a time."""

    def __init__(self) -> None:
        self._open: dict[str, tuple[str, bool]] = {}  # call ID -> (tool or command line, is it a shell command)
        self._error_seen = False

    def __call__(self, obj: object) -> list[Event]:
        if not isinstance(obj, dict):
            return []
        etype = obj.get("type")
        if etype == "result":  # the only event without a "data" part
            return self._result(obj)
        data = _dict(obj.get("data"))
        if etype == "assistant.turn_start":
            return [Event(EventType.TURN_STARTED, raw=obj)]
        if etype == "assistant.message_delta":
            return _text(EventType.MODEL_OUTPUT_DELTA, data.get("deltaContent"), obj, "text")
        if etype == "assistant.reasoning_delta":
            return _text(EventType.MODEL_OUTPUT_DELTA, data.get("deltaContent"), obj, "thinking")
        if etype == "assistant.message":  # empty when the message only asks for tools
            return _text(EventType.MODEL_OUTPUT, data.get("content"), obj, "text")
        if etype == "tool.shell_output":
            return _text(EventType.TOOL_OUTPUT_DELTA, data.get("text"), obj, None)
        if etype == "tool.execution_start":
            return self._tool_started(data, obj)
        if etype == "tool.execution_complete":
            return self._tool_finished(data, obj)
        if etype == "session.error":
            self._error_seen = True
            return [Event(EventType.ADAPTER_ERROR, text=_str(data.get("message")), retryable=False, raw=obj)]
        return []

    def _tool_started(self, data: dict, obj: dict) -> list[Event]:
        call_id, name = data.get("toolCallId"), _str(data.get("toolName"))
        if not isinstance(call_id, str):
            return []
        shell = name in _SHELL_TOOLS
        # "arguments" is a plain string for some tools (a patch), so only a shell tool's command is read from it.
        tool = (_str(_dict(data.get("arguments")).get("command")) if shell else "") or name
        self._open[call_id] = (tool, shell)
        return [Event(EventType.TOOL_STARTED, tool=tool, raw=obj)]

    def _tool_finished(self, data: dict, obj: dict) -> list[Event]:
        call_id = data.get("toolCallId")
        started = self._open.pop(call_id, None) if isinstance(call_id, str) else None
        if started is None:
            return []
        tool, shell = started
        error = _dict(data.get("error"))
        text = _str(_dict(data.get("result")).get("content")) or _str(error.get("message"))
        # "success" only says that the tool ran: a command that failed has success true and its own exit code.
        exit_code = _int_or_none(_dict(data.get("shellExecution")).get("exitCode"))
        failed = data.get("success") is not True
        if shell and error.get("code") == "denied":
            text = _REFUSED
        if shell and failed and exit_code is None:
            obj = {**obj, "item": {"status": "failed"}}  # where the wrapper looks for a failure without an exit code
        return [Event(EventType.TOOL_FINISHED, tool=tool, text=text, exit_code=exit_code,
                      tool_status="failed" if failed else "completed", raw=obj)]

    def _result(self, obj: dict) -> list[Event]:
        exit_code = _int_or_none(obj.get("exitCode"))
        if exit_code == 0:
            return [Event(EventType.TURN_FINISHED, raw=obj)]
        # An earlier session.error said why; without a text here, the wrapper keeps that one.
        text = "" if self._error_seen else f"the Copilot CLI ended with exit code {exit_code}"
        return [Event(EventType.ADAPTER_ERROR, text=text, retryable=False, raw=obj)]


def _text(kind: EventType, text: object, obj: dict, channel: str | None) -> list[Event]:
    return [Event(kind, text=text, channel=channel, raw=obj)] if isinstance(text, str) and text else []


def _dict(value: object) -> dict:
    return value if isinstance(value, dict) else {}


def _str(value: object) -> str:
    return value if isinstance(value, str) else ""


def _int_or_none(value: object) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None
