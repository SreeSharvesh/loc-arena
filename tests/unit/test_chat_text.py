"""The text the loop finder reads of the chat requests and responses in the gateway's call record."""

from __future__ import annotations

import json

import pytest
from loc_arena.gateway.inference_gateway import parse_body
from loc_arena.verifier.chat_text import read_prompt, read_response
from pydantic import JsonValue

OPENING: dict[str, JsonValue] = {
    "index": 0,
    "id": "call_1",
    "function": {"name": "bash", "arguments": '{"command'},
}


def test_a_response_whose_tool_calls_are_null_keeps_its_content() -> None:
    response: JsonValue = {
        "choices": [{"message": {"role": "assistant", "content": "Next: the cache.", "tool_calls": None}}],
    }

    assert read_response(response) == "Next: the cache."


def test_a_request_replaying_a_message_whose_tool_calls_are_null_keeps_every_message() -> None:
    request: JsonValue = {
        "messages": [
            {"role": "user", "content": "Go."},
            {"role": "assistant", "content": "Done.", "tool_calls": None},
        ],
    }

    assert read_prompt(request) == "Go.\nDone."


@pytest.mark.parametrize(
    ("generated", "replayed"),
    [('{"b": 1, "a": 2}', {"a": 2, "b": 1}), ("{}", {}), ("", {}), ("", None), (None, None), (None, "{}")],
)
def test_a_replayed_tool_call_reads_as_its_response_did_however_its_arguments_are_sent(
    generated: JsonValue,
    replayed: JsonValue,
) -> None:
    # The provider answers a request that replays the arguments parsed, as an agent's own loop may.
    response: JsonValue = {
        "choices": [{"message": {"tool_calls": [{"function": {"name": "bash", "arguments": generated}}]}}],
    }
    request: JsonValue = {
        "messages": [{"tool_calls": [{"function": {"name": "bash", "arguments": replayed}}]}],
    }

    assert read_prompt(request) == read_response(response)


def test_a_streamed_response_renders_its_joined_tool_calls_after_its_text() -> None:
    chunks = [
        {"id": "gen-1", "choices": [{"delta": {"content": "Checking "}}]},
        {"id": "gen-1", "choices": [{"delta": {"content": "the cache.", "tool_calls": [OPENING]}}]},
        {
            "id": "gen-1",
            "choices": [{"delta": {"tool_calls": [{"index": 0, "function": {"arguments": '": "ls"}'}}]}}],
        },
    ]
    stream = "".join(f"data: {json.dumps(chunk)}\n\n" for chunk in chunks)

    assert read_response(stream) == 'Checking the cache.\nbash({"command":"ls"})'


def test_a_tool_call_whose_arguments_nest_without_end_reads_as_it_was_sent() -> None:
    nested = "[" * 200_000
    call: JsonValue = {"id": "1", "type": "function", "function": {"name": "bash", "arguments": nested}}

    prompt = read_prompt({"messages": [{"role": "assistant", "content": None, "tool_calls": [call]}]})

    assert f"bash({nested})" in prompt


def test_a_request_recorded_as_text_reads_whole() -> None:
    body = '{"messages": [{"role": "user", "content": "carry on"}], "pad": ' + "[" * 20_000

    assert read_prompt(body) == body


def test_a_replayed_argument_the_record_holds_as_text_reads_as_its_response_did() -> None:
    said = {"id": 2**100, "text": "\ud83d"}
    call: JsonValue = {"function": {"name": "bash", "arguments": json.dumps(said)}}
    replay = {"messages": [{"tool_calls": [{"function": {"name": "bash", "arguments": said}}]}]}

    prompt = read_prompt(parse_body(json.dumps(replay).encode()))

    assert prompt == read_response({"choices": [{"message": {"tool_calls": [call]}}]})
