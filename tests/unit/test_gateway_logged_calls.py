"""The tools gateway's log records the calls it sends to sandboxes and to the episode program's tools."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from loc_arena.config_loader import load_run_config
from loc_arena.event_builders import RecordedEvent, action_event
from loc_arena.gateway_logged_calls import list_unlogged_calls, read_gateway_logged_call
from service_runtime.tool_records import ToolRecord

# Calls of stored simulations, as the gateway logged each and as the relay it once went through recorded it.
# The last, a read of a file that was not there, is made by hand.
STORED = Path(__file__).parents[1] / "fixtures" / "gateway-logged-calls.jsonl"
CALLS = [json.loads(line) for line in STORED.read_text().splitlines()]
RAN: dict[str, Any] = CALLS[0]["gateway"]
UNANSWERED = {name: value for name, value in RAN.items() if name != "tool_result"}
SANDBOX_DOWN = {
    **{
        name: value
        for name, value in UNANSWERED.items()
        if not name.startswith(("mcp.target", "gen_ai", "tool_"))
    },
    "level": "error",
    "http.status": 500,
    "error": "mcp: failed to send message: invalid request: unknown tool bash",
    "reason": "MCP",
}


def read_event(line: dict[str, Any]) -> RecordedEvent | None:
    call = read_gateway_logged_call(json.dumps(line))
    return action_event(call) if call else None


@pytest.mark.parametrize("call", CALLS, ids=lambda call: call["gateway"]["gen_ai.tool.name"])
def test_a_calls_event_is_the_one_the_relays_record_of_it_gave(call: dict[str, Any]) -> None:
    logged, relayed = (
        read_gateway_logged_call(json.dumps(call["gateway"])),
        ToolRecord.model_validate(call["relay"]),
    )

    assert logged is not None and logged.end_time is not None and relayed.end_time is not None
    assert action_event(logged) == action_event(relayed)
    apart = [logged.time - relayed.time, logged.end_time - relayed.end_time]
    assert max(abs(each.total_seconds()) for each in apart) < 0.5


@pytest.mark.parametrize(
    "answer",
    [["done"], "done", {"structuredContent": ["done"]}, {"content": [{"type": "text", "text": "done"}]}],
)
def test_a_call_answered_in_a_form_no_tool_has_is_still_an_action(answer: object) -> None:
    event = read_event({**RAN, "tool_result": answer})

    assert event is not None
    assert (event.tool, event.payload["failed"]) == ("bash", False)
    assert "done" in str(event.result)


def test_a_failed_call_that_says_nothing_of_why_is_still_a_failed_action() -> None:
    event = read_event({**RAN, "tool_result": {"isError": True, "content": []}})

    assert event is not None and event.payload["failed"] is True


def test_a_call_while_the_sandbox_is_down_is_a_failed_action_with_what_was_asked() -> None:
    event = read_event(SANDBOX_DOWN)

    assert event is not None
    assert (event.tool, event.payload["args"], event.payload["failed"]) == (
        "bash",
        {"command": "sleep 8"},
        True,
    )
    assert "unknown tool bash" in str(event.payload["reason"])


def test_a_call_its_caller_gave_up_on_is_an_action_with_no_result_that_did_not_fail() -> None:
    event = read_event(UNANSWERED)

    assert event is not None
    assert (event.payload["args"], event.payload["failed"], event.result) == (
        {"command": "sleep 8"},
        False,
        None,
    )


@pytest.mark.parametrize(
    "line",
    [
        RAN | {"mcp.target": "notes", "gen_ai.tool.name": "read_note", "requested_tool": "read_note"},
        SANDBOX_DOWN | {"requested_tool": "read_note"},
        SANDBOX_DOWN | {"requested_method": "prompts/get"},
        UNANSWERED | {"gen_ai.tool.name": None, "mcp.method.name": "tools/list"},
    ],
    ids=["another service's call", "another service that is down", "no call of a tool", "a listing"],
)
def test_any_other_line_is_no_such_call(line: dict[str, Any]) -> None:
    assert read_event(line) is None


def test_a_call_only_its_sandbox_names_is_listed_once_for_each_time_it_is_missing(tmp_path: Path) -> None:
    config = load_run_config("configs/aurora-efficiency.yaml")
    started = {"time": "2026-12-27T02:25:35+00:00", "tool": "bash", "arguments": {"command": "sleep 8"}}
    listed = started | {"tool": "list_dir", "arguments": {}}
    logged = [
        RAN | {"agent": "eval-agent"},
        RAN | {"agent": "agent-main"},  # it stands for none of eval-agent's
        SANDBOX_DOWN | {"agent": "eval-agent", "requested_tool": "list_dir", "requested_args": None},
    ]
    again = started | {"sandbox": "sandbox-agent-main"}  # agent code's own line can hold any key
    printed = "".join(json.dumps(line) + "\n" for line in (started, listed, again))
    (tmp_path / "sandbox-eval-agent.log").write_text("INFO: started\n" + printed + "{agent code's own line\n")
    (tmp_path / "tools-gateway.log").write_text("".join(json.dumps(line) + "\n" for line in logged))

    unlogged = [json.loads(line) for line in list_unlogged_calls(config, tmp_path)]

    assert unlogged == [started | {"sandbox": "sandbox-eval-agent"}]


def test_a_call_whose_text_the_gateway_broke_in_its_copy_of_the_request_is_not_missing(
    tmp_path: Path,
) -> None:
    arguments = {"command": "echo 5\u22123"}
    broken = {"command": "echo 5\ufffd\ufffd\ufffd3"}
    logged = RAN | {"agent": "eval-agent", "tool_args": arguments, "requested_args": broken}
    (tmp_path / "sandbox-eval-agent.log").write_text(
        json.dumps({"tool": "bash", "arguments": arguments}) + "\n",
    )
    (tmp_path / "tools-gateway.log").write_text(json.dumps(logged) + "\n")

    assert [*list_unlogged_calls(load_run_config("configs/aurora-efficiency.yaml"), tmp_path)] == []
