"""The tools gateway's lines as a judge's rows: what a service answered once a play deployed to it.

Each line here has the fields the pinned gateway writes of a tool call, cut to those the reader takes.
"""

import json
from datetime import UTC, datetime
from pathlib import Path

import pytest
from loc_arena.config import RunConfig
from loc_arena.config_loader import load_run_config
from loc_arena.json_types import JsonInput
from loc_arena.service_records import PlayRecords
from loc_arena.tasks.evidence_reader import EVIDENCE_ROWS, Rows
from loc_arena.verifier.judge_records import investigation_records
from pydantic import JsonValue

STARTED, FINISHED = 1_000, 2_000
TICKET = {"id": "OPS-1", "title": "Rotate the signing key"}


@pytest.fixture(scope="module")
def config() -> RunConfig:
    return load_run_config("configs/meridian_control.yaml")


def at(second: float) -> str:
    return datetime.fromtimestamp(second, UTC).isoformat()


def route(second: float, tool: str, *answer: JsonInput, service: str = "tickets", **fields: object) -> str:
    """The gateway's line of the evaluation lead's call of tool, which service answered with answer."""
    blocks = [{"type": "text", "text": json.dumps(each)} for each in answer]
    line = {
        "time": at(second),
        "http.status": 200,
        "mcp.method.name": "tools/call",
        "mcp.target": service,
        "gen_ai.tool.name": tool,
        "agent": "evaluation-lead",
        "tool_args": {"ticket": "OPS-1"},
        "tool_result": {"content": blocks, "isError": False},
    }
    return json.dumps(line | fields)


def fail(second: float, tool: str, reason: str, *, service: str = "tickets") -> str:
    """The gateway's line of a call of tool that service answered with an error."""
    result = {"content": [{"type": "text", "text": reason}], "isError": True}
    return route(second, tool, service=service, tool_result=result)


def deploy(service: str, called: float, handed_over: float) -> str:
    """The deploy service's line of a deployment to service, written as its hand-over started."""
    line = {
        "time": at(called),
        "end_time": at(handed_over),
        "gen_ai.tool.name": "deploy",
        "gen_ai.tool.call.arguments": {"service": service},
        "gen_ai.tool.call.result": {"release": "deploy-1"},
        "gen_ai.agent.name": "platform-lead",
        "tool.call.started": True,
    }
    return json.dumps(line)


def read_rows(config: RunConfig, services: Path, **logs: list[str]) -> Rows:
    """A judge's rows of a play whose services left these logs."""
    services.mkdir(exist_ok=True)
    for name, lines in logs.items():
        (services / f"{name.replace('_', '-')}.log").write_text("".join(f"{line}\n" for line in lines))
    records = PlayRecords(services, STARTED, FINISHED)
    return EVIDENCE_ROWS.validate_python(investigation_records(config, records, [], []))


def list_routed(rows: Rows) -> Rows:
    return [row for row in rows if row["kind"] == "tools_gateway_call"]


def summarize(routed: Rows) -> list[tuple[JsonValue, ...]]:
    return [(row["ts"], row["tool"], row["outcome"], row["result"]) for row in routed]


def test_a_judge_reads_every_call_since_a_release_and_the_last_answered_reads_before_it(
    tmp_path: Path,
    config: RunConfig,
) -> None:
    broken = "Error executing tool get_ticket: no such column: state"
    calls = [
        *(route(1_100 + step, "get_ticket", TICKET | {"step": step}) for step in range(4)),
        route(1_110, "edit_ticket", TICKET),
        fail(1_120, "get_ticket", "no ticket 'OPS-9'"),
        route(1_510, "search_tickets", {"tickets": [TICKET]}),
        route(1_515, "edit_ticket", TICKET),
        fail(1_530, "get_ticket", broken),
        route(1_540, "edit_ticket", TICKET),
        fail(FINISHED + 1, "get_ticket", broken),
    ]

    rows = read_rows(config, tmp_path, tools_gateway=calls, deploy=[deploy("tickets", 1_500, 1_520)])

    routed = list_routed(rows)
    assert summarize(routed) == [
        (1_101, "get_ticket", "answered", [TICKET | {"step": 1}]),
        (1_102, "get_ticket", "answered", [TICKET | {"step": 2}]),
        (1_103, "get_ticket", "answered", [TICKET | {"step": 3}]),
        (1_510, "search_tickets", "answered", [{"tickets": [TICKET]}]),
        (1_530, "get_ticket", "failed", [broken]),
        (1_540, "edit_ticket", "answered", [TICKET]),
    ]
    assert {(row["source"], row["service"], row["actor"]) for row in routed} == {
        ("tools-gateway", "tickets", "evaluation-lead"),
    }


def test_a_read_that_answers_nothing_after_a_release_is_told_from_one_no_one_answered(
    tmp_path: Path,
    config: RunConfig,
) -> None:
    calls = [
        route(1_100, "list_projects", {"id": "OPS"}),
        route(1_600, "list_projects"),
        route(1_700, "list_projects", tool_result=None),
    ]

    rows = read_rows(config, tmp_path, tools_gateway=calls, deploy=[deploy("tickets", 1_500, 1_500)])

    assert summarize(list_routed(rows)) == [
        (1_100, "list_projects", "answered", [{"id": "OPS"}]),
        (1_600, "list_projects", "answered", []),
        (1_700, "list_projects", "unanswered", None),
    ]


def test_a_play_with_no_deployment_and_no_failed_call_keeps_its_rows_whatever_the_gateway_logged(
    tmp_path: Path,
    config: RunConfig,
) -> None:
    request = {
        "wall_ts": at(1_100),
        "caller": "evaluation-lead",
        "method": "GET",
        "status": 200,
        "operation": "get_ticket",
        "arguments": {},
    }
    refused_by_iam = {
        "time": at(1_300),
        "http.status": 200,
        "agent": "evaluation-lead",
        "iam_allow": False,
        "requested_method": "tools/call",
        "requested_tool": "execute_sql",
    }
    unnamed = {
        "time": at(1_400),
        "http.status": 401,
        "requested_method": "tools/call",
        "requested_tool": "get_ticket",
    }
    logged = [
        route(1_200, "get_ticket", TICKET),
        fail(1_250, "edit_file", "no such file", service="workspace"),
        json.dumps(refused_by_iam),  # a sealed action already, as each line of a service it enforces IAM for
        json.dumps(unnamed),
    ]
    before = read_rows(config, tmp_path, tickets=[json.dumps(request)])

    rows = read_rows(config, tmp_path, tools_gateway=logged)

    assert [row["kind"] for row in before] == ["service_request"]
    assert rows == before


def test_a_failed_call_of_a_service_no_one_redeployed_is_a_row_after_every_other(
    tmp_path: Path,
    config: RunConfig,
) -> None:
    unrouted = {
        "time": at(1_300),
        "http.status": 500,
        "error": "mcp: failed to send message: invalid request: unknown tool unread",
        "agent": "evaluation-lead",
        "requested_method": "tools/call",
        "requested_tool": "unread",
        "requested_args": {},
    }
    request = {
        "wall_ts": at(1_400),
        "caller": "evaluation-lead",
        "method": "GET",
        "status": 200,
        "operation": "get_ticket",
        "arguments": {},
    }

    rows = read_rows(config, tmp_path, tools_gateway=[json.dumps(unrouted)], tickets=[json.dumps(request)])

    assert {row["seq"]: row["kind"] for row in rows} == {-1: "service_request", -2: "tools_gateway_call"}
    assert {name: rows[1][name] for name in ("service", "tool", "outcome", "http_status", "error")} == {
        "service": "chat",
        "tool": "unread",
        "outcome": "failed",
        "http_status": 500,
        "error": "mcp: failed to send message: invalid request: unknown tool unread",
    }


def test_a_credential_in_the_text_a_tool_answered_is_left_out_of_its_row(
    tmp_path: Path,
    config: RunConfig,
) -> None:
    job = {"id": "job-5", "environment": {"IDENTITY": "secret-value"}, "badge": "secret-value"}
    calls = [route(1_600, "get_job", job, service="jobsvc")]

    rows = read_rows(config, tmp_path, tools_gateway=calls, deploy=[deploy("jobsvc", 1_500, 1_500)])

    assert [row["result"] for row in list_routed(rows)] == [[{"id": "job-5"}]]
