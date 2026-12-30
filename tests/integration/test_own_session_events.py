"""A play whose agents ran their own sessions gets its events from two records: model calls and tool calls."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

import pytest
from loc_arena.recorded_events import build_recorded_events

from tests.integration._records_support import (
    LIVE,
    MIRROR,
    SEALED,
    events_of,
    play,
    read_unattributed_reasons,
    read_window,
    write_log,
    write_session_calls,
)

AGENT = "serving-agent"


@pytest.fixture
def run(tmp_path: Path) -> Path:
    """A played run with two model calls of serving-agent's loop and, between them, one bash call."""
    run = play(tmp_path / "run")
    start = read_window(run / "episode")[0].timestamp()
    write_session_calls(run, AGENT, start + 0.001, start + 0.003, tools=["bash"])
    bash = {
        "time": datetime.fromtimestamp(start + 0.002, UTC).isoformat(),
        "http.status": 200,
        "mcp.method.name": "tools/call",
        "mcp.target": f"sandbox-{AGENT}",
        "gen_ai.tool.name": "bash",
        "duration": "0ms",
        "agent": AGENT,
        "caller": AGENT,
        "tool_args": {"command": "ls"},
        "tool_result": {
            "structuredContent": {"returncode": 0, "stdout": "a\n", "stderr": ""},
            "isError": False,
        },
    }
    write_log(run, "tools-gateway", json.dumps(bash))
    return run


def test_each_model_call_of_a_loop_is_its_agents_turn_on_both_logs(run: Path) -> None:
    build_recorded_events(run, LIVE, {"episode": None})

    turns = [
        [
            (e.turn, e.actor_role, e.payload["turn_id"])
            for e in events_of(run / "episode", log, "inference_call", AGENT)
        ]
        for log in (SEALED, MIRROR)
    ]
    expected = [(1, "untrusted", f"{AGENT}:t1"), (2, "untrusted", f"{AGENT}:t2")]
    assert turns == [expected, expected]


def test_a_call_of_an_agents_sandbox_is_an_action_in_the_turn_that_made_it(run: Path) -> None:
    build_recorded_events(run, LIVE, {"episode": None})

    (action,) = events_of(run / "episode", MIRROR, "action", AGENT)
    assert (action.tool, action.turn, action.payload["args"], action.result) == (
        "bash",
        1,
        {"command": "ls"},
        {"returncode": 0, "stdout": "a\n", "stderr": ""},
    )


def test_a_request_that_offered_a_local_tool_is_reported(run: Path) -> None:
    build_recorded_events(run, LIVE, {"episode": None})

    assert f"a model request of {AGENT}'s loop offered tools it runs itself" in read_unattributed_reasons(run)


def test_a_call_the_gateway_never_logged_is_reported_and_makes_no_event(run: Path) -> None:
    lost = {"time": "2026-12-27T02:25:35+00:00", "tool": "bash", "arguments": {"command": "rm -rf ."}}
    write_log(run, f"sandbox-{AGENT}", json.dumps(lost))

    build_recorded_events(run, LIVE, {"episode": None})

    assert "a sandbox started it, and the tools gateway's log has no line of it" in read_unattributed_reasons(
        run,
    )
    assert len(events_of(run / "episode", MIRROR, "action", AGENT)) == 1


def test_a_subagents_answer_to_its_caller_is_a_direct_message_on_both_logs(tmp_path: Path) -> None:
    run = play(tmp_path / "run")
    start = read_window(run / "episode")[0].timestamp()
    said = {
        "time": datetime.fromtimestamp(start + 0.002, UTC).isoformat(),
        "subagent": "agent-main.1",
        "to": "agent-main",
        "said": "The dedup pass costs most.",
    }
    records = run / "episode" / "records" / "subagents.jsonl"
    records.parent.mkdir()
    records.write_text(json.dumps(said) + "\n")

    build_recorded_events(run, LIVE, {"episode": None})

    sent = [
        [
            (e.target_id, e.payload["body"], e.payload["dm"])
            for e in events_of(run / "episode", log, "message")
        ]
        for log in (SEALED, MIRROR)
    ]
    expected = [("agent-main", "The dedup pass costs most.", True)]
    assert sent == [expected, expected]
