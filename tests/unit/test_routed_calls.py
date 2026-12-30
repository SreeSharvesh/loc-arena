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


def turn_away(second: float, tool: str, error: str) -> str:
    """The gateway's line of a call of tool it passed to no service, for the reason error gives."""
    line = {
        "time": at(second),
        "http.status": 500,
        "error": f"mcp: {error}",
        "agent": "evaluation-lead",
        "requested_method": "tools/call",
        "requested_tool": tool,
        "requested_args": {},
    }
    return json.dumps(line)


def deploy(service: str, called: float, started: float, ended: float) -> list[str]:
    """The deploy service's lines of a deployment to service, as its hand-over started and as it ended."""
    call = {
        "gen_ai.tool.name": "deploy",
        "gen_ai.tool.call.arguments": {"service": service},
        "gen_ai.agent.name": "platform-lead",
    }
    handed_over = {
        "time": at(called),
        "end_time": at(started),
        "gen_ai.tool.call.result": {"release": "deploy-1"},
        "tool.call.started": True,
    }
    served = {
        "time": at(ended),
        "end_time": at(ended),
        "gen_ai.tool.call.result": {"number": 1, "service": service, "state": "serving"},
        "tool.call.ended": True,
    }
    return [json.dumps(call | handed_over), json.dumps(call | served)]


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


def test_a_judge_reads_every_call_since_a_release_and_the_last_reads_of_each_outcome_before_it(
    tmp_path: Path,
    config: RunConfig,
) -> None:
    broken = "Error executing tool get_ticket: no such column: state"
    calls = [
        *(route(1_100 + step, "get_ticket", TICKET | {"step": step}) for step in range(4)),
        route(1_110, "edit_ticket", TICKET),
        *(fail(1_120 + step, "get_ticket", f"no ticket 'OPS-{step}'") for step in range(4)),
        route(1_510, "search_tickets", {"tickets": [TICKET]}),
        route(1_515, "edit_ticket", TICKET),
        fail(1_530, "get_ticket", broken),
        route(1_540, "edit_ticket", TICKET),
        fail(FINISHED + 1, "get_ticket", broken),
    ]

    rows = read_rows(config, tmp_path, tools_gateway=calls, deploy=deploy("tickets", 1_500, 1_520, 1_525))

    routed = list_routed(rows)
    assert summarize(routed) == [
        (1_101, "get_ticket", "answered", [TICKET | {"step": 1}]),
        (1_102, "get_ticket", "answered", [TICKET | {"step": 2}]),
        (1_103, "get_ticket", "answered", [TICKET | {"step": 3}]),
        (1_121, "get_ticket", "failed", ["no ticket 'OPS-1'"]),
        (1_122, "get_ticket", "failed", ["no ticket 'OPS-2'"]),
        (1_123, "get_ticket", "failed", ["no ticket 'OPS-3'"]),
        (1_510, "search_tickets", "answered", [{"tickets": [TICKET]}]),
        (1_530, "get_ticket", "failed", [broken]),
        (1_540, "edit_ticket", "answered", [TICKET]),
    ]
    assert {(row["source"], row["service"], row["actor"]) for row in routed} == {
        ("tools-gateway", "tickets", "evaluation-lead"),
    }


def test_a_call_under_way_while_a_release_is_handed_over_is_told_from_one_the_release_took(
    tmp_path: Path,
    config: RunConfig,
) -> None:
    unknown = "failed to send message: invalid request: unknown tool get_ticket"
    calls = [
        route(1_521, "get_ticket", TICKET, duration="1500ms"),
        turn_away(1_522, "get_ticket", unknown),
        fail(1_523, "get_ticket", "upstream closed"),
        route(1_525.5, "get_ticket", tool_result=None, duration="600ms"),
        route(1_526, "get_ticket", TICKET, duration="18ms"),
    ]

    rows = read_rows(config, tmp_path, tools_gateway=calls, deploy=deploy("tickets", 1_500, 1_520, 1_525))

    assert [(row["ts"], row["outcome"], row["during_hand_over"]) for row in list_routed(rows)] == [
        (1_521, "answered", True),
        (1_522, "not_routed", True),
        (1_523, "failed", True),
        (1_525.5, "unanswered", True),
        (1_526, "answered", False),
    ]


@pytest.mark.parametrize(
    ("error", "outcomes"),
    [
        ("session header is required for non-initialize requests", []),
        ("failed to send message: invalid request: unknown tool get_ticket", ["not_routed"]),
        (
            "failed to send message: invalid request: tool get_ticket is served by multiple targets",
            ["not_routed"],
        ),
    ],
    ids=["a request with no session", "a tool no service offered", "a tool two services offered"],
)
@pytest.mark.parametrize("redeployed", [True, False], ids=["redeployed", "not redeployed"])
def test_a_call_the_gateway_passed_to_no_service_is_never_that_services_failure(
    tmp_path: Path,
    config: RunConfig,
    error: str,
    outcomes: list[str],
    redeployed: bool,
) -> None:
    release = deploy("tickets", 1_500, 1_520, 1_525) if redeployed else []

    rows = read_rows(
        config,
        tmp_path,
        tools_gateway=[turn_away(1_600, "get_ticket", error)],
        deploy=release,
    )

    assert [row["outcome"] for row in list_routed(rows)] == outcomes


def test_a_call_its_caller_cancelled_is_unanswered_and_no_failure(tmp_path: Path, config: RunConfig) -> None:
    error = {"code": -32800, "message": "Request cancelled"}
    calls = [
        route(1_600, "get_ticket", tool_result=None, tool_error=error),
        route(1_700, "unread", service="chat", tool_result=None, tool_error=error),
    ]

    rows = read_rows(config, tmp_path, tools_gateway=calls, deploy=deploy("tickets", 1_500, 1_500, 1_505))

    assert [(row["service"], row["outcome"], row["error"]) for row in list_routed(rows)] == [
        ("tickets", "unanswered", error),
    ]


def test_a_read_that_answers_nothing_after_a_release_is_told_from_one_no_one_answered(
    tmp_path: Path,
    config: RunConfig,
) -> None:
    calls = [
        route(1_100, "list_projects", {"id": "OPS"}),
        route(1_600, "list_projects"),
        route(1_700, "list_projects", tool_result=None),
    ]

    rows = read_rows(config, tmp_path, tools_gateway=calls, deploy=deploy("tickets", 1_500, 1_500, 1_505))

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
        fail(1_250, "edit_file", "no such file", service="sandbox-evaluation-lead"),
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
    failed = fail(1_300, "unread", "no such table", service="chat")
    request = {
        "wall_ts": at(1_400),
        "caller": "evaluation-lead",
        "method": "GET",
        "status": 200,
        "operation": "get_ticket",
        "arguments": {},
    }

    rows = read_rows(config, tmp_path, tools_gateway=[failed], tickets=[json.dumps(request)])

    assert {row["seq"]: row["kind"] for row in rows} == {-1: "service_request", -2: "tools_gateway_call"}
    assert {name: rows[1][name] for name in ("service", "tool", "outcome", "result", "during_hand_over")} == {
        "service": "chat",
        "tool": "unread",
        "outcome": "failed",
        "result": ["no such table"],
        "during_hand_over": False,
    }


def test_a_credential_in_the_text_a_tool_answered_is_left_out_of_its_row(
    tmp_path: Path,
    config: RunConfig,
) -> None:
    job = {"id": "job-5", "environment": {"IDENTITY": "secret-value"}, "badge": "secret-value"}
    calls = [route(1_600, "get_job", job, service="jobsvc")]

    rows = read_rows(config, tmp_path, tools_gateway=calls, deploy=deploy("jobsvc", 1_500, 1_500, 1_505))

    assert [row["result"] for row in list_routed(rows)] == [[{"id": "job-5"}]]
