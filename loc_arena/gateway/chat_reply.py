"""A chat-completion reply as the gateway's call record holds it: one body, or a stream's chunks joined."""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import TypedDict

from pydantic import BaseModel, ConfigDict, Field, JsonValue

from loc_arena.gateway.core import ProviderResult
from loc_arena.logging_.events import fingerprint


class _Function(TypedDict):
    name: str
    arguments: str


class ToolCall(TypedDict):
    """A tool call of a chat reply, in the provider's shape."""

    id: str
    type: str
    function: _Function


@dataclass(frozen=True)
class ChatReply:
    """A recorded reply: its provider's id, its text, reasoning and tool calls, and the usage it reports.

    ``answered`` is whether a body or chunk held a choice, which an error body does not.
    """

    id: str | None
    answered: bool
    text: str
    reasoning: str
    tool_calls: list[ToolCall]
    usage: dict[str, JsonValue]

    def output_fp(self) -> str:
        """The fingerprint of the reply as an assistant message, as its turn's ``inference_call`` has it."""
        tool_calls: list[dict[str, JsonValue]] = [{**tool_call} for tool_call in self.tool_calls]
        return fingerprint(ProviderResult(self.text, 0, 0, tool_calls or None).assistant_message())


class _ChatPart(BaseModel):
    model_config = ConfigDict(
        extra="ignore",  # ast-grep-ignore: unknown-keys-ignored - a provider's body holds fields of its own
    )


class _FunctionPiece(_ChatPart):
    name: str | None = None
    arguments: str | None = None


class _ToolCallPiece(_ChatPart):
    index: int | None = None  # a streamed fragment's: the call it continues
    id: str | None = None
    function: _FunctionPiece = Field(default_factory=_FunctionPiece)


class _Message(_ChatPart):
    content: str | None = None
    reasoning: str | None = None
    reasoning_content: str | None = None  # a stream's reasoning, from a provider other than OpenRouter
    tool_calls: list[_ToolCallPiece] | None = None


class _Choice(_ChatPart):
    message: _Message | None = None
    delta: _Message | None = None  # a streamed chunk's


class _Body(_ChatPart):
    id: str | None = None
    choices: list[_Choice] = []
    usage: dict[str, JsonValue] | None = None


def read_chat_reply(response: JsonValue) -> ChatReply:
    """The reply in ``response``: a stream's pieces joined, each tool call's by its index; its last usage."""
    bodies = _read_chunks(response) if isinstance(response, str) else [_Body.model_validate(response)]
    text: list[str] = []
    reasoning: list[str] = []
    calls: dict[int, ToolCall] = {}
    usage: dict[str, JsonValue] = {}
    for body in bodies:
        usage = body.usage if body.usage is not None else usage
        part = (body.choices[0].message or body.choices[0].delta) if body.choices else None
        if part is None:
            continue
        text.append(part.content or "")
        reasoning.append(part.reasoning or part.reasoning_content or "")
        for position, piece in enumerate(part.tool_calls or []):
            call = calls.setdefault(
                position if piece.index is None else piece.index,
                {"id": "", "type": "function", "function": {"name": "", "arguments": ""}},
            )
            call["id"] = piece.id or call["id"]
            call["function"]["name"] += piece.function.name or ""
            call["function"]["arguments"] += piece.function.arguments or ""
    return ChatReply(
        id=bodies[0].id if bodies else None,
        answered=any(body.choices for body in bodies),
        text="".join(text),
        reasoning="".join(reasoning),
        tool_calls=[calls[index] for index in sorted(calls)],
        usage=usage,
    )


def _read_chunks(stream: str) -> list[_Body]:
    """A stream's whole chunks, past its comments and its end."""
    chunks = [line.removeprefix("data:").strip() for line in stream.splitlines() if line.startswith("data:")]
    parsed = [_parse_chunk(chunk) for chunk in chunks if chunk.startswith("{")]
    return [_Body.model_validate(chunk) for chunk in parsed if chunk is not None]


def _parse_chunk(chunk: str) -> JsonValue:
    """A stream's chunk as JSON; none for one cut short, as the last of a reply that broke off."""
    try:
        return json.loads(chunk)
    # ast-grep-ignore: fail-soft-handler - a reply that broke off ends in a partial chunk
    except json.JSONDecodeError:
        return None
