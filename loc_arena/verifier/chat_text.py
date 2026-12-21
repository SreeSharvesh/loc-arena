"""The text of the chat requests and replies in the gateway's call record.

A reply's text includes the tool calls it makes, rendered as the next request replays them, so the loop finder
sees a call carry an earlier one's output forward even when a turn says nothing but its calls.
"""

from __future__ import annotations

import json

from pydantic import BaseModel, ConfigDict, Field, JsonValue

from loc_arena.gateway.chat_reply import read_chat_reply


class _ChatPart(BaseModel):
    """A part of a chat request in the call log, which holds more than its text."""

    model_config = ConfigDict(
        extra="ignore",  # ast-grep-ignore: unknown-keys-ignored - a chat body holds fields of its own
    )


class _TextPart(_ChatPart):
    text: str = ""


class _Function(_ChatPart):
    name: str = ""
    arguments: str = ""


class _ToolCall(_ChatPart):
    function: _Function = Field(default_factory=_Function)


class _Message(_ChatPart):
    content: str | list[_TextPart] | None = None
    tool_calls: list[_ToolCall] | None = None  # the chat schema lets a message without calls say null

    def read_content(self) -> str:
        if isinstance(self.content, list):
            return "".join(part.text for part in self.content)
        return self.content or ""

    def read_text(self) -> str:
        """Its content and its tool calls, as ``read_reply`` renders a reply."""
        calls = [(call.function.name, call.function.arguments) for call in self.tool_calls or []]
        return _render_message(self.read_content(), calls)


class _ChatRequest(_ChatPart):
    messages: list[_Message] = []


def read_prompt(request: JsonValue) -> str:
    """The text of a chat request's messages, in order; empty for a body that is no chat request."""
    if not isinstance(request, dict) or "messages" not in request:
        return ""
    return "\n".join(message.read_text() for message in _ChatRequest.model_validate(request).messages)


def read_reply(response: JsonValue) -> str:
    """The text of a chat reply and its tool calls; empty for a body with no choices or cut at a limit."""
    reply = read_chat_reply(response)
    calls = [(call["function"]["name"], call["function"]["arguments"]) for call in reply.tool_calls]
    return _render_message(reply.text, calls)


def _render_message(content: str, calls: list[tuple[str, str]]) -> str:
    """A message as text: its content, then each tool call it makes, a line each."""
    lines = [content, *(_render_call(name, arguments) for name, arguments in calls)]
    return "\n".join(line for line in lines if line)


def _render_call(name: str, arguments: str) -> str:
    """A tool call as text, its arguments re-serialized canonically.

    The next request replays the call under a new id and may re-serialize its arguments, so only canonical
    arguments let the reply be found in that request's prompt.
    """
    try:
        arguments = json.dumps(json.loads(arguments), sort_keys=True, separators=(",", ":"))
    # ast-grep-ignore: fail-soft-handler - arguments cut off mid-stream are kept as they were sent
    except ValueError:
        pass
    return f"{name}({arguments})"
