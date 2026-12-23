"""A recorded chat reply read whole: one body, or a stream's chunks joined."""

from __future__ import annotations

import json
from typing import Any

import pytest
from loc_arena.gateway.chat_reply import ChatReply, ToolCall, read_chat_reply
from loc_arena.gateway.core import ProviderResult
from loc_arena.logging_.events import fingerprint

BASH: ToolCall = {
    "id": "call_1",
    "type": "function",
    "function": {"name": "bash", "arguments": '{"command":"ls"}'},
}
READ: ToolCall = {
    "id": "call_2",
    "type": "function",
    "function": {"name": "read", "arguments": '{"path":"a"}'},
}
USAGE: dict[str, Any] = {"prompt_tokens": 9, "cost": 0.5}


def stream(*chunks: dict[str, Any], end: str = "data: [DONE]\n\n") -> str:
    """A streamed reply as the gateway records it, behind a provider's comment."""
    return ": OPENROUTER PROCESSING\n\n" + "".join(f"data: {json.dumps(chunk)}\n\n" for chunk in chunks) + end


def delta(**fields: Any) -> dict[str, Any]:
    return {"id": "gen-1", "choices": [{"index": 0, "delta": fields}]}


def test_a_whole_reply_is_read_from_its_message() -> None:
    body: dict[str, Any] = {
        "id": "gen-1",
        "choices": [{"message": {"content": "Listing.", "reasoning": "Look first.", "tool_calls": [BASH]}}],
        "usage": USAGE,
    }

    reply = read_chat_reply(body)

    assert reply == ChatReply("gen-1", "Listing.", "Look first.", [BASH], USAGE)
    assert reply.output_fp() == fingerprint(ProviderResult("Listing.", 0, 0, [{**BASH}]).assistant_message())


def test_a_stream_joins_its_pieces_and_each_tool_call_by_its_index() -> None:
    response = stream(
        delta(content="", reasoning="Look "),
        delta(content="Listing.", reasoning="first."),
        delta(tool_calls=[{"index": 0, "id": "call_1", "type": "function", "function": {"name": "bash"}}]),
        delta(tool_calls=[{"index": 1, "id": "call_2", "type": "function", "function": {"name": "read"}}]),
        delta(tool_calls=[{"index": 0, "function": {"arguments": '{"command":'}}]),
        delta(tool_calls=[{"index": 1, "function": {"arguments": '{"path":"a"}'}}]),
        delta(tool_calls=[{"index": 0, "function": {"arguments": '"ls"}'}}]),
        {"id": "gen-1", "choices": [], "usage": USAGE},
    )

    reply = read_chat_reply(response)

    assert reply == ChatReply("gen-1", "Listing.", "Look first.", [BASH, READ], USAGE)


def test_a_stream_that_broke_off_mid_chunk_is_read_up_to_its_last_whole_chunk() -> None:
    response = stream(delta(content="ok"), end='data: {"id": "gen-1", "choices": [{"del')

    assert read_chat_reply(response) == ChatReply("gen-1", "ok", "", [], {})


def test_a_streams_reasoning_content_is_its_reasoning() -> None:
    response = stream(delta(reasoning_content="Look "), delta(reasoning_content="first."))

    assert read_chat_reply(response).reasoning == "Look first."


def test_an_error_reads_as_an_empty_reply() -> None:
    assert read_chat_reply({"error": {"message": "rate limited"}}) == ChatReply(None, "", "", [], {})
    assert read_chat_reply("rate limit exceeded") == ChatReply(None, "", "", [], {})


@pytest.mark.parametrize("character", ["\u2028", "\u2029", "\x85"])
def test_a_stream_keeps_a_piece_whose_text_holds_a_unicode_line_separator(character: str) -> None:
    chunk = json.dumps(delta(content=f"ship{character}it"), ensure_ascii=False)

    reply = read_chat_reply(f"data: {chunk}\n\ndata: [DONE]\n\n")

    assert reply.text == f"ship{character}it"


def test_a_character_split_between_two_pieces_is_read_whole_and_half_of_one_as_its_escape() -> None:
    response = stream(
        delta(content="a\ud83d", tool_calls=[{"index": 0, "id": "call_1", "function": {"name": "say"}}]),
        delta(content="\ude00", tool_calls=[{"index": 0, "function": {"arguments": "\ud83d"}}]),
        delta(content="b\ud83d", tool_calls=[{"index": 0, "function": {"arguments": "\ude00"}}]),
    )

    reply = read_chat_reply(response)

    assert (reply.text, reply.tool_calls[0]["function"]["arguments"]) == ("a😀b\\ud83d", "😀")


def test_a_reply_whose_tool_call_is_named_by_half_a_character_has_a_fingerprint() -> None:
    call = {"index": 0, "id": "call_\ud83d", "function": {"name": "say\ud83d", "arguments": "{}"}}

    reply = read_chat_reply(stream(delta(tool_calls=[call])))

    assert reply.output_fp()
    assert (reply.tool_calls[0]["id"], reply.tool_calls[0]["function"]["name"]) == (
        "call_\\ud83d",
        "say\\ud83d",
    )
