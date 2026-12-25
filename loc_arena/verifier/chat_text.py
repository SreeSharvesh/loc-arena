"""The text of the chat requests and responses in the gateway's call record.

A response's text includes the tool calls it makes, rendered as the next request replays them, so the loop
finder sees a call carry an earlier one's output forward even when a turn says nothing but its calls.
"""

from __future__ import annotations

import json
from collections.abc import Iterable

from pydantic import BaseModel, ConfigDict, Field, JsonValue

from loc_arena.gateway.chat_completion import read_chat_completion
from loc_arena.service_records import make_loggable


class _ChatPart(BaseModel):
    """A part of a chat request in the call record, which holds more than its text."""

    model_config = ConfigDict(
        extra="ignore",  # ast-grep-ignore: unknown-keys-ignored - a chat body holds fields of its own
    )


class _TextPart(_ChatPart):
    text: str = ""


class _Function(_ChatPart):
    name: str = ""
    arguments: JsonValue = ""  # JSON text, or the value itself: a caller may replay it parsed


class _ToolCall(_ChatPart):
    function: _Function = Field(default_factory=_Function)


class _Message(_ChatPart):
    role: JsonValue = ""  # any value a caller sent: only the system's is read
    content: str | list[_TextPart] | None = None
    tool_calls: list[_ToolCall] | None = None  # the chat schema lets a message without calls say null

    def read_content(self) -> str:
        if isinstance(self.content, list):
            return "".join(part.text for part in self.content)
        return self.content or ""

    def read_text(self) -> str:
        """Its content and its tool calls, as ``read_response`` renders a response."""
        calls = [(call.function.name, call.function.arguments) for call in self.tool_calls or []]
        return _render_message(self.read_content(), calls)


class _ChatRequest(_ChatPart):
    messages: list[_Message] = []


def read_prompt(request: JsonValue) -> str:
    """The text of a chat request's messages, in order; empty for a body that is no chat request.

    A body recorded as text, as one nested too deep to parse is, is read whole: it hides nothing it says.
    """
    if isinstance(request, str):
        return request
    if not isinstance(request, dict) or "messages" not in request:
        return ""
    return "\n".join(message.read_text() for message in _ChatRequest.model_validate(request).messages)


def read_instructions(request: JsonValue) -> tuple[str, tuple[str, ...]]:
    """What a chat request tells its model: its first message, if the system's, and each user message."""
    if not isinstance(request, dict) or "messages" not in request:
        return "", ()
    messages = _ChatRequest.model_validate(request).messages
    system = messages[0].read_content() if messages and messages[0].role == "system" else ""
    return system, tuple(message.read_content() for message in messages if message.role == "user")


def read_response(response: JsonValue) -> str:
    """The text of a chat response and its tool calls; empty for a body with no choices or cut at a limit."""
    completion = read_chat_completion(response)
    calls = [(call["function"]["name"], call["function"]["arguments"]) for call in completion.tool_calls]
    return _render_message(completion.text, calls)


def _render_message(content: str, calls: Iterable[tuple[str, JsonValue]]) -> str:
    """A message as text: its content, then each tool call it makes, a line each."""
    lines = [content, *(_render_call(name, arguments) for name, arguments in calls)]
    return "\n".join(line for line in lines if line)


def _render_call(name: str, arguments: JsonValue) -> str:
    """A tool call as text, its arguments re-serialized canonically.

    The next request replays the call under a new id and may re-serialize or parse its arguments, so only
    canonical arguments let the response be found in that request's prompt.
    """
    try:
        value = json.loads(make_loggable(arguments)) if isinstance(arguments, str) else arguments
        arguments = json.dumps(value, sort_keys=True, separators=(",", ":")) if value else ""
    # ast-grep-ignore: fail-soft-handler - arguments cut off or nested without end stay as sent
    except (ValueError, RecursionError):
        pass
    return f"{name}({arguments})"
