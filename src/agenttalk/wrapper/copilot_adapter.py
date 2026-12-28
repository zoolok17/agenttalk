"""GitHub Copilot CLI ``--output-format json`` -> normalized events (CLI 1.0.129, from recorded turns).

One start of the CLI holds several model turns (``assistant.turn_start``) and ends with one ``result`` that carries
the exit code. Only that ``result`` finishes the turn: a stream without it, for example from a killed process, never
counts as finished. It has to be the last event, and every tool that started must have ended before it.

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
# The code beside those words is optional, so the two recorded beginnings count without it too.
_REFUSAL_TEXTS = ("Permission denied because", "Permission to run this tool ")
_REFUSED = "the command was refused by the Copilot CLI's tool rules and did not run"


class CopilotMapper:
    """Maps the events of one start of the CLI; call it with one parsed JSON object at a time."""

    def __init__(self) -> None:
        self._open: dict[str, tuple[str, bool]] = {}  # call ID -> (tool or command line, is it a shell command)
        self._error_seen = False
        self._lost_end = False  # a call ID was started again while it was open, so one of the two ends is missing
        self._ended = self._closed = False  # the result came; an event after it was reported

    def __call__(self, obj: object) -> list[Event]:
        if not isinstance(obj, dict) or self._closed:
            return []
        if not self._ended:
            return self._map(obj)
        error_seen = self._error_seen
        if not self._map(obj):
            return []
        self._closed, self._error_seen = True, error_seen
        return self._error("the Copilot CLI sent more events after its final result", obj)

    def _map(self, obj: dict) -> list[Event]:
        etype = obj.get("type")
        if etype == "result":  # the only event without a "data" part
            return self._result(obj)
        data = _dict(obj.get("data"))
        channel = "thinking" if "agentId" in obj else "text"  # a helper inside Copilot does not give the answer
        if etype == "assistant.turn_start":
            return [Event(EventType.TURN_STARTED, raw=obj)]
        if etype == "assistant.message_delta":
            return _text(EventType.MODEL_OUTPUT_DELTA, data.get("deltaContent"), obj, channel)
        if etype == "assistant.reasoning_delta":
            return _text(EventType.MODEL_OUTPUT_DELTA, data.get("deltaContent"), obj, "thinking")
        if etype == "assistant.message":  # empty when the message only asks for tools
            return _text(EventType.MODEL_OUTPUT, data.get("content"), obj, channel)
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
        self._lost_end = self._lost_end or call_id in self._open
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
        failed = data.get("success") is not True or error.get("code") == "denied"
        refused = failed and (error.get("code") == "denied"
                              or _str(error.get("message")).startswith(_REFUSAL_TEXTS))  # fmt: skip
        # "success" only says that the tool ran: a command that failed has success true and its own exit code.
        exit_code = _int_or_none(_dict(data.get("shellExecution")).get("exitCode"))
        if refused or failed and exit_code == 0:  # a refused command did not run; a failed one did not end with 0
            exit_code = None
        if shell and refused:
            text = _REFUSED
        if shell and failed and exit_code is None:
            obj = {**obj, "item": {"status": "failed"}}  # where the wrapper looks for a failure without an exit code
        return [Event(EventType.TOOL_FINISHED, tool=tool, text=text, exit_code=exit_code,
                      tool_status="failed" if failed else "completed", raw=obj)]

    def _result(self, obj: dict) -> list[Event]:
        self._ended = True
        exit_code = _int_or_none(obj.get("exitCode"))
        if exit_code != 0:
            return self._error(f"the Copilot CLI ended with exit code {exit_code}", obj)
        if self._open or self._lost_end:
            return self._error("the Copilot CLI ended, but a tool it had started never reported its end", obj)
        return [Event(EventType.TURN_FINISHED, raw=obj)]

    def _error(self, text: str, obj: dict) -> list[Event]:
        """The run failed. An earlier error said why; without a text here, the wrapper keeps that one."""
        text, self._error_seen = "" if self._error_seen else text, True
        return [Event(EventType.ADAPTER_ERROR, text=text, retryable=False, raw=obj)]


def _text(kind: EventType, text: object, obj: dict, channel: str | None) -> list[Event]:
    return [Event(kind, text=text, channel=channel, raw=obj)] if isinstance(text, str) and text else []


def _dict(value: object) -> dict:
    return value if isinstance(value, dict) else {}


def _str(value: object) -> str:
    return value if isinstance(value, str) else ""


def _int_or_none(value: object) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None
