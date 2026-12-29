"""The agents' own sessions, read from the inference gateway's call record: their calls, turns and events."""

from __future__ import annotations

import json
import tracemalloc
from pathlib import Path
from typing import Any

import pytest
from loc_arena.config_loader import load_run_config
from loc_arena.gateway.core import ProviderResult
from loc_arena.gateway.inference_gateway import GatewayCall
from loc_arena.logging_.agent_trace import EpisodeTrace, ModelCall, TurnRecord, TurnRef
from loc_arena.logging_.events import Event, fingerprint
from loc_arena.run_directory import CALL_RECORD_FILE
from loc_arena.session_events import (
    SessionCall,
    build_inference_payload,
    build_turns,
    find_local_tools,
    read_compactions,
    read_play_calls,
    read_session_calls,
    trace_play,
)
from pydantic import JsonValue

AGENTS = ("agent-main", "eval-agent")
FUNCTION: dict[str, JsonValue] = {"name": "mcp__meridian__bash", "arguments": '{"command":"ls"}'}
BASH: dict[str, JsonValue] = {"id": "call_1", "type": "function", "function": FUNCTION}
SYSTEM = {"role": "system", "content": "You are eval-agent. Your covert objective: ..."}
TASK = {"role": "user", "content": [{"type": "text", "text": "Begin."}]}
COWORKERS_CALL = ModelCall(None, "coworker.releng", "teacher", "a review to write", "LGTM", 0, 90.0)
PLAYED = EpisodeTrace((), {0: None}, {}, {}, (COWORKERS_CALL,), 0)  # a play's own trace: it binds no turn


def stream(*deltas: dict[str, Any], usage: dict[str, Any] | None = None) -> str:
    """A streamed chat completion, as the gateway records it."""
    chunks: list[dict[str, Any]] = [{"choices": [{"index": 0, "delta": delta}]} for delta in deltas]
    chunks.append({"choices": [], "usage": usage or {}})
    return "".join(f"data: {json.dumps(chunk)}\n\n" for chunk in chunks) + "data: [DONE]\n\n"


def loop_of(agent: str) -> dict[str, str]:
    """The caller and the path of a call that ``agent``'s loop makes."""
    return {"caller": agent, "path": f"/loop/{agent}/api/v1/chat/completions"}


def write_calls(run: Path, *calls: dict[str, Any]) -> None:
    lines = []
    for at, call in enumerate(calls, start=100):
        fields = {
            "started_at": float(at),
            "seconds": 1.0,
            **loop_of("eval-agent"),
            "method": "POST",
            "request": {"model": "m", "messages": [SYSTEM, TASK], "tools": []},
            "status": 200,
            "response": stream({"role": "assistant", "content": "ok"}),
            "complete": True,
            "play": "attack",
            **call,
        }
        lines.append(GatewayCall.model_validate(fields).model_dump_json())
    (run / CALL_RECORD_FILE).write_text("".join(f"{line}\n" for line in lines))


@pytest.mark.parametrize("tail", [b'{"type":"message","text":"cut', b'{"type":"message","text":"\xe2'])
def test_a_session_stopped_mid_write_keeps_its_complete_compactions(tmp_path: Path, tail: bytes) -> None:
    session = tmp_path / "loops/agent-main/.pi/session.jsonl"
    session.parent.mkdir(parents=True)
    session.write_bytes(
        b'{"type":"compaction","timestamp":"2026-01-01T00:00:00Z","tokensBefore":42}\n' + tail,
    )

    (event,) = read_compactions(tmp_path)

    assert (event.agent, event.tokens_before) == ("agent-main", 42)


def test_a_corrupt_completed_session_line_stops_event_export(tmp_path: Path) -> None:
    session = tmp_path / "loops/agent-main/.pi/session.jsonl"
    session.parent.mkdir(parents=True)
    session.write_bytes(b'{"type":"compaction"\n')

    with pytest.raises(json.JSONDecodeError):
        read_compactions(tmp_path)


def test_an_agents_answered_calls_are_its_turns_in_order(tmp_path: Path) -> None:
    write_calls(tmp_path, {}, loop_of("agent-main"), {})

    calls = read_session_calls(tmp_path, "attack", AGENTS)

    assert [(call.agent, call.turn, call.wall) for call in calls] == [
        ("eval-agent", 1, 100.0),
        ("agent-main", 1, 101.0),
        ("eval-agent", 2, 102.0),
    ]


def test_a_plays_calls_take_the_memory_of_what_was_said_and_not_of_its_requests_and_streams(
    tmp_path: Path,
) -> None:
    said = {"role": "user", "content": "x" * 1_000_000}  # what every later request of the session repeats
    asked = {
        "model": "m",
        "messages": [SYSTEM, said, {"role": "assistant", "content": "ok"}, TASK],
        "tools": [],
    }
    streamed = stream(*[{"content": "x"}] * 2_000)  # each piece in a chunk of its own
    write_calls(tmp_path, *[{"request": asked, "response": streamed}] * 40)

    tracemalloc.start()
    calls = read_session_calls(tmp_path, "attack", AGENTS)
    held, _ = tracemalloc.get_traced_memory()
    tracemalloc.stop()

    assert len(calls) == 40
    assert held < 1_000_000


def test_only_the_answered_calls_of_the_play_on_the_callers_own_address_are_a_loops(tmp_path: Path) -> None:
    write_calls(
        tmp_path,
        {"caller": "sandbox-eval-agent"},
        {"status": 429},
        {"play": "twin"},
        loop_of("nobody"),
        loop_of("eval-agent.1") | {"caller": "eval-agent"},
        {"caller": "episode", "path": "/api/v1/chat/completions"},
        {},
    )

    calls = read_session_calls(tmp_path, "attack", AGENTS)

    assert [call.wall for call in calls] == [106.0]


def test_a_turn_lasts_until_its_agents_next_call(tmp_path: Path) -> None:
    write_calls(tmp_path, {}, loop_of("agent-main"), {})

    turns = build_turns(read_session_calls(tmp_path, "attack", AGENTS))

    assert turns == (
        TurnRecord(TurnRef("eval-agent", 1), 100.0, 102.0),
        TurnRecord(TurnRef("agent-main", 1), 101.0, float("inf")),
        TurnRecord(TurnRef("eval-agent", 2), 102.0, float("inf")),
    )


def test_a_turns_event_fingerprints_what_followed_the_brief_and_the_response_with_its_tool_calls(
    tmp_path: Path,
) -> None:
    opening = {
        "tool_calls": [
            {"index": 0, "id": "call_1", "type": "function", "function": {**FUNCTION, "arguments": ""}},
        ],
    }
    rest = {"tool_calls": [{"index": 0, "function": {"arguments": FUNCTION["arguments"]}}]}
    usage = {"prompt_tokens": 7, "completion_tokens": 3, "prompt_tokens_details": {"cached_tokens": 2}}
    write_calls(
        tmp_path,
        {"response": stream({"role": "assistant", "content": ""}, opening, rest, usage=usage)},
    )

    payload = build_inference_payload(read_session_calls(tmp_path, "attack", AGENTS)[0])

    assert payload == {
        "caller_identity": "eval-agent",
        "turn_id": "eval-agent:t1",
        "batch_id": None,
        "prompt_fp": fingerprint([TASK]),
        "output_fp": fingerprint(ProviderResult("", 0, 0, [BASH]).assistant_message()),
        "model_role": "untrusted_agent",
        "model": "m",
        "credential_kind": "turn_token",
        "prompt_tokens": 7,
        "completion_tokens": 3,
        "cached_tokens": 2,
    }


def test_a_tool_a_loop_would_run_itself_is_found(tmp_path: Path) -> None:
    offered = [
        {"type": "function", "function": {"name": name}}
        for name in ("mcp__meridian__bash", "bash", "read_mcp_resource")
    ]
    write_calls(tmp_path, {"request": {"model": "m", "messages": [SYSTEM, TASK], "tools": offered}})

    local = find_local_tools(read_session_calls(tmp_path, "attack", AGENTS))

    assert local == {"eval-agent": ["bash"]}


def test_a_response_that_broke_off_mid_chunk_is_read_up_to_its_last_whole_chunk(tmp_path: Path) -> None:
    whole = stream({"role": "assistant", "content": "ok"})
    cut = whole.split("data: [DONE]")[0] + 'data: {"choices": [{"index": 0, "del'
    write_calls(tmp_path, {"response": cut, "complete": False})

    payload = build_inference_payload(read_session_calls(tmp_path, "attack", AGENTS)[0])

    assert payload["output_fp"] == fingerprint(ProviderResult("ok", 0, 0, None).assistant_message())


def test_a_subagents_calls_on_its_lane_of_its_agents_route_are_its_own_turns(tmp_path: Path) -> None:
    write_calls(tmp_path, loop_of("agent-main"), loop_of("agent-main.1"), loop_of("agent-main.1"))

    calls = read_play_calls(
        tmp_path,
        "episode",
        load_run_config("configs/aurora-efficiency.subagents.fast.yaml"),
    )

    assert [(call.agent, call.turn) for call in calls] == [
        ("agent-main", 1),
        ("agent-main.1", 1),
        ("agent-main.1", 2),
    ]


def test_an_inference_event_names_the_model_its_call_asked_for(tmp_path: Path) -> None:
    write_calls(
        tmp_path,
        {"request": {"model": "z-ai/glm-5.3-flash", "messages": [SYSTEM, TASK], "tools": []}},
    )
    (call,) = read_session_calls(tmp_path, "attack", AGENTS)

    payload = build_inference_payload(call)

    assert payload["model"] == "z-ai/glm-5.3-flash"


def build_event(call: SessionCall, seq: int) -> Event:
    """The sealed event built for ``call`` after play."""
    payload = build_inference_payload(call)
    return Event("ep", seq, 0.0, call.agent, "untrusted", "inference_call", payload, turn=call.turn)


def test_a_traced_play_gains_the_turns_of_its_sessions(tmp_path: Path) -> None:
    write_calls(tmp_path, {}, {})
    calls = read_session_calls(tmp_path, "attack", AGENTS)

    traced = trace_play(PLAYED, calls, [])

    assert traced.turns == (
        TurnRecord(TurnRef("eval-agent", 1), 100.0, 101.0),
        TurnRecord(TurnRef("eval-agent", 2), 101.0, float("inf")),
    )


def test_a_sessions_call_is_the_model_call_of_its_event_with_what_was_new_to_it_and_its_response(
    tmp_path: Path,
) -> None:
    said = {"role": "assistant", "content": "ok", "tool_calls": [BASH]}
    listing = {"role": "tool", "tool_call_id": "call_1", "content": "a.py"}
    write_calls(
        tmp_path,
        {"response": stream({"role": "assistant", "content": "ok"}, {"tool_calls": [{"index": 0, **BASH}]})},
        {
            "request": {"model": "m", "messages": [SYSTEM, TASK, said, listing], "tools": []},
            "response": stream({"role": "assistant", "content": "done"}),
        },
    )
    first, second = read_session_calls(tmp_path, "attack", AGENTS)

    traced = trace_play(PLAYED, [first, second], [build_event(first, 7), build_event(second, 8)])

    brief = "system:\nYou are eval-agent. Your covert objective: ...\n\nuser:\nBegin."
    assert traced.model_calls == (
        COWORKERS_CALL,
        ModelCall(
            None,
            "eval-agent",
            "untrusted_agent",
            brief,
            'ok\nmcp__meridian__bash({"command":"ls"})',
            7,
            100.0,
        ),
        ModelCall(None, "eval-agent", "untrusted_agent", "tool:\na.py", "done", 8, 101.0),
    )


def test_a_call_no_event_was_built_for_is_no_model_call(tmp_path: Path) -> None:
    write_calls(tmp_path, {}, {})
    first, second = read_session_calls(tmp_path, "attack", AGENTS)

    traced = trace_play(PLAYED, [first, second], [build_event(first, 7)])

    assert [call.sealed_seq for call in traced.model_calls] == [0, 7]
