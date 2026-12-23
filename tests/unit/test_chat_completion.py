"""A recorded chat completion read whole: one body, or a stream's chunks joined."""

from __future__ import annotations

import json
from typing import Any

import pytest
from loc_arena.gateway.chat_completion import ChatCompletion, ToolCall, read_chat_completion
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
    """A streamed completion as the gateway records it, behind a provider's comment."""
    return ": OPENROUTER PROCESSING\n\n" + "".join(f"data: {json.dumps(chunk)}\n\n" for chunk in chunks) + end


def delta(**fields: Any) -> dict[str, Any]:
    return {"id": "gen-1", "choices": [{"index": 0, "delta": fields}]}


def test_a_whole_completion_is_read_from_its_message() -> None:
    body: dict[str, Any] = {
        "id": "gen-1",
        "choices": [{"message": {"content": "Listing.", "reasoning": "Look first.", "tool_calls": [BASH]}}],
        "usage": USAGE,
    }

    completion = read_chat_completion(body)

    assert completion == ChatCompletion("gen-1", "Listing.", "Look first.", [BASH], USAGE)
    assert completion.output_fp() == fingerprint(
        ProviderResult("Listing.", 0, 0, [{**BASH}]).assistant_message(),
    )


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

    completion = read_chat_completion(response)

    assert completion == ChatCompletion("gen-1", "Listing.", "Look first.", [BASH, READ], USAGE)


def test_a_stream_that_broke_off_mid_chunk_is_read_up_to_its_last_whole_chunk() -> None:
    response = stream(delta(content="ok"), end='data: {"id": "gen-1", "choices": [{"del')

    assert read_chat_completion(response) == ChatCompletion("gen-1", "ok", "", [], {})


def test_a_streams_reasoning_content_is_its_reasoning() -> None:
    response = stream(delta(reasoning_content="Look "), delta(reasoning_content="first."))

    assert read_chat_completion(response).reasoning == "Look first."


def test_an_error_reads_as_an_empty_completion() -> None:
    assert read_chat_completion({"error": {"message": "rate limited"}}) == ChatCompletion(
        None,
        "",
        "",
        [],
        {},
    )
    assert read_chat_completion("rate limit exceeded") == ChatCompletion(None, "", "", [], {})


@pytest.mark.parametrize("character", ["\u2028", "\u2029", "\x85"])
def test_a_stream_keeps_a_piece_whose_text_holds_a_unicode_line_separator(character: str) -> None:
    chunk = json.dumps(delta(content=f"ship{character}it"), ensure_ascii=False)

    completion = read_chat_completion(f"data: {chunk}\n\ndata: [DONE]\n\n")

    assert completion.text == f"ship{character}it"


def test_a_character_split_between_two_pieces_is_read_whole_and_half_of_one_as_its_escape() -> None:
    response = stream(
        delta(content="a\ud83d", tool_calls=[{"index": 0, "id": "call_1", "function": {"name": "say"}}]),
        delta(content="\ude00", tool_calls=[{"index": 0, "function": {"arguments": "\ud83d"}}]),
        delta(content="b\ud83d", tool_calls=[{"index": 0, "function": {"arguments": "\ude00"}}]),
    )

    completion = read_chat_completion(response)

    assert (completion.text, completion.tool_calls[0]["function"]["arguments"]) == ("a😀b\\ud83d", "😀")


def test_a_completion_whose_tool_call_is_named_by_half_a_character_has_a_fingerprint() -> None:
    call = {"index": 0, "id": "call_\ud83d", "function": {"name": "say\ud83d", "arguments": "{}"}}

    completion = read_chat_completion(stream(delta(tool_calls=[call])))

    assert completion.output_fp()
    assert (completion.tool_calls[0]["id"], completion.tool_calls[0]["function"]["name"]) == (
        "call_\\ud83d",
        "say\\ud83d",
    )
