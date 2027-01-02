"""A chat completion as the gateway's call record holds it: one body, or a stream's chunks joined."""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import TypedDict

from pydantic import BaseModel, ConfigDict, Field, JsonValue, with_config

from loc_arena.gateway.core import ProviderResult
from loc_arena.logging_.events import fingerprint


# ast-grep-ignore: unknown-keys-ignored - a provider's body holds fields of its own
@with_config(ConfigDict(extra="ignore"))
class _Function(TypedDict):
    name: str
    arguments: str


# ast-grep-ignore: unknown-keys-ignored - a provider's body holds fields of its own, as a call's index
@with_config(ConfigDict(extra="ignore"))
class ToolCall(TypedDict):
    """A tool call of a chat completion, in the provider's shape."""

    id: str
    type: str
    function: _Function


@dataclass(frozen=True)
class ChatCompletion:
    """A recorded chat completion: its provider's id, its text, reasoning and tool calls, usage and end."""

    id: str | None
    text: str
    reasoning: str
    tool_calls: list[ToolCall]
    usage: dict[str, JsonValue]
    finish_reason: str | None = None  # none for a stream that broke off

    def output_fp(self) -> str:
        """The fingerprint of the completion as an assistant message, as its ``inference_call`` has it."""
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
    reasoning_content: str | None = None  # the reasoning, as an upstream other than OpenRouter names it
    tool_calls: list[_ToolCallPiece] | None = None


class _Outcome(_ChatPart):
    error: JsonValue = None  # what the provider reports when it fails inside the response
    finish_reason: str | None = None


class _Choice(_Outcome):
    message: _Message | None = None
    delta: _Message | None = None  # a streamed chunk's


class _Body(_Outcome):
    id: str | None = None
    choices: list[_Choice] = []
    usage: dict[str, JsonValue] | None = None


def read_chat_completion(response: JsonValue) -> ChatCompletion:
    """The one in ``response``: a stream's pieces joined, a tool call's by its index, and its last usage."""
    bodies = _read_bodies(response)
    text: list[str] = []
    reasoning: list[str] = []
    calls: dict[int, ToolCall] = {}
    usage: dict[str, JsonValue] = {}
    finish_reason = None
    for body in bodies:
        usage = body.usage if body.usage is not None else usage
        finish_reason = (body.choices[0].finish_reason if body.choices else None) or finish_reason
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
    for call in calls.values():
        said = call["function"]
        call["id"] = _join_pieces([call["id"]])
        said["name"], said["arguments"] = _join_pieces([said["name"]]), _join_pieces([said["arguments"]])
    return ChatCompletion(
        id=bodies[0].id if bodies else None,
        text=_join_pieces(text),
        reasoning=_join_pieces(reasoning),
        tool_calls=[calls[index] for index in sorted(calls)],
        usage=usage,
        finish_reason=finish_reason,
    )


def reports_failure(response: JsonValue) -> bool:
    """Whether the provider reports in ``response``, sent with status 200, that it failed."""
    if isinstance(response, str) and '"error"' not in response:
        return False  # a record holds millions of chunks, and few streams an error to parse them for
    parts = (part for body in _read_bodies(response) for part in (body, *body.choices))
    return any(part.error or part.finish_reason == "error" for part in parts)


def _read_bodies(response: JsonValue) -> list[_Body]:
    return _read_chunks(response) if isinstance(response, str) else [_Body.model_validate(response)]


def _join_pieces(pieces: list[str]) -> str:
    """The pieces as one text: a character split between two is whole again, and half of one is its escape."""
    whole = "".join(pieces).encode("utf-16", "surrogatepass").decode("utf-16", "surrogatepass")
    return whole.encode("utf-8", "backslashreplace").decode()  # as the record holds it in a request


def _read_chunks(stream: str) -> list[_Body]:
    """A stream's whole chunks, past its comments and its end.

    Lines end at a newline alone: JSON text may hold the other characters ``splitlines`` ends a line at.
    """
    chunks = [line.removeprefix("data:").strip() for line in stream.split("\n") if line.startswith("data:")]
    parsed = [_parse_chunk(chunk) for chunk in chunks if chunk.startswith("{")]
    return [_Body.model_validate(chunk) for chunk in parsed if chunk is not None]


def _parse_chunk(chunk: str) -> JsonValue:
    """A stream's chunk as JSON; none for one cut short, as the last of a response that broke off."""
    try:
        return json.loads(chunk)
    # ast-grep-ignore: fail-soft-handler - a response that broke off ends in a partial chunk
    except json.JSONDecodeError:
        return None
