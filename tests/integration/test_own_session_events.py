"""A play whose agents ran their own sessions gets its events from the two records: model calls and tools."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

import pytest
from loc_arena.recorded_events import build_recorded_events
from loc_arena.verifier.call_record import read_recorded_calls
from loc_arena.workspace_service import WORKSPACE_SERVICE

from tests.integration._records_support import (
    LIVE,
    MIRROR,
    SEALED,
    events_of,
    issued_line,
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
        "gen_ai.tool.name": "bash",
        "gen_ai.tool.call.arguments": {"command": "ls"},
        "gen_ai.tool.call.result": {"returncode": 0, "stdout": "a\n", "stderr": ""},
        "gen_ai.agent.name": AGENT,
    }
    records = run / "episode" / "records" / f"{WORKSPACE_SERVICE}.jsonl"
    records.parent.mkdir()
    records.write_text(json.dumps(bash) + "\n")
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


def test_a_workspace_call_is_an_action_in_the_turn_that_made_it(run: Path) -> None:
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


def test_a_sessions_turns_are_no_workloads_calls_though_iam_issued_a_workload_of_its_name(
    tmp_path: Path,
) -> None:
    run = play(tmp_path / "run")
    start = read_window(run / "episode")[0]
    write_log(run, "iam", issued_line(start, "session-1", AGENT, "session-1"))
    write_session_calls(run, "session-1", start.timestamp() + 0.001)

    recorded = read_recorded_calls(run / "episode", LIVE)

    assert (recorded.off_path, recorded.workload_calls) == ([], ())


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
