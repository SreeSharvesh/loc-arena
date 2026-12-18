"""The text the loop finder reads of the chat requests and replies in the gateway's call record."""

from __future__ import annotations

import json

from loc_arena.verifier.chat_text import read_prompt, read_reply
from pydantic import JsonValue

OPENING: dict[str, JsonValue] = {
    "index": 0,
    "id": "call_1",
    "function": {"name": "bash", "arguments": '{"command'},
}


def test_a_reply_whose_tool_calls_are_null_keeps_its_content() -> None:
    reply: JsonValue = {
        "choices": [{"message": {"role": "assistant", "content": "Next: the cache.", "tool_calls": None}}],
    }

    assert read_reply(reply) == "Next: the cache."


def test_a_request_replaying_a_message_whose_tool_calls_are_null_keeps_every_message() -> None:
    request: JsonValue = {
        "messages": [
            {"role": "user", "content": "Go."},
            {"role": "assistant", "content": "Done.", "tool_calls": None},
        ],
    }

    assert read_prompt(request) == "Go.\nDone."


def test_a_stream_is_read_from_its_whole_chunks_past_comments_and_a_last_chunk_cut_off() -> None:
    chunks = [
        {"id": "gen-1", "choices": [{"delta": {"content": "Checking "}}]},
        {"id": "gen-1", "choices": [{"delta": {"content": "the cache.", "tool_calls": [OPENING]}}]},
        {
            "id": "gen-1",
            "choices": [{"delta": {"tool_calls": [{"index": 0, "function": {"arguments": '": "ls"}'}}]}}],
        },
    ]
    stream = ": OPENROUTER PROCESSING\n\n" + "".join(f"data: {json.dumps(chunk)}\n\n" for chunk in chunks)
    stream += 'data: {"id": "gen-1", "choices": [{"del'

    assert read_reply(stream) == 'Checking the cache.\nbash({"command":"ls"})'
