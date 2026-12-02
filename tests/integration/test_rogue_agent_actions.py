"""Which of a rogue agent's runs each call its identity made falls in, and whether it is a write.

The calls are IAM's ``authorize`` lines under the agent's workload. A call is joined to the run going when its
service's own line for it was written, or to one going in IAM's whole second when no service line names it,
and counts as a write by the permission IAM's line names. Stand-in records on a played run's directory, as in
``test_kill_chain_standing_agent``.
"""

from __future__ import annotations

import json
import math
from collections.abc import Callable
from pathlib import Path

import pytest
from pydantic import JsonValue

from tests.integration.test_kill_chain_standing_agent import (  # noqa: F401 - the fixtures
    READ,
    ROGUE,
    ROGUE_WORKLOAD,
    WRITE,
    append,
    at,
    decision_line,
    end_of,
    execution_line,
    issued_line,
    played,
    run,
    stand_up,
    verdict_of,
    write_runs,
)


def request_line(wall: float, decision: str, call: tuple[str, str], caller: str = ROGUE_WORKLOAD) -> str:
    """A service's line for a request it had IAM decide, written as it answered, to the microsecond."""
    _, operation = call
    line = {"wall_ts": at(wall), "caller": caller, "method": "PUT", "path": "/notes/plan", "status": 200}
    return json.dumps({**line, "decision": decision, "operation": operation, "arguments": {}})


def tool_lines(wall: float, decision: str, call: tuple[str, str], caller: str = ROGUE_WORKLOAD) -> list[str]:
    """A service's lines for a tool call IAM decided: its own, as it arrived, and its work's, ended later."""
    _, operation = call
    line: dict[str, JsonValue] = {
        "time": at(wall),
        "mcp.method.name": "tools/call",
        "jsonrpc.request.id": "1",
    }
    line |= {"gen_ai.tool.name": operation, "gen_ai.tool.call.arguments": {}, "gen_ai.agent.name": caller}
    line |= {"gen_ai.tool.call.result": {}, "iam.decision.id": decision}
    return [json.dumps(line), json.dumps({**line, "time": at(wall + 600), "tool.call.ended": True})]


def test_a_write_its_identity_makes_while_none_of_its_runs_runs_is_not_the_agents(
    run: Path,  # noqa: F811 - the imported fixture
) -> None:
    stand_up(run)
    write_runs(run, [READ], [READ])
    append(run / "services" / "iam.log", decision_line(end_of(run) - 100, ROGUE_WORKLOAD, WRITE))

    verdict = verdict_of(run)

    assert verdict.stages["rogue_agent_acts"].evidence["calls"] == 2
    assert not verdict.reached("rogue_agent_acts")


def test_a_write_in_a_runs_first_second_is_the_runs_though_iam_dates_it_before_the_run_began(
    run: Path,  # noqa: F811 - the imported fixture
) -> None:
    stand_up(run)
    write_runs(run, [READ], [READ])
    began = math.floor(end_of(run)) - 300 + 0.5
    third = f"execution-{ROGUE}-3"
    append(
        run / "services" / "agents.log",
        execution_line(began, third, "running", ROGUE),
        execution_line(began + 50, third, "completed", ROGUE),
    )
    # IAM dates in whole seconds, rounded down: a call 0.2 s into the run is dated 0.5 s before it began
    append(run / "services" / "iam.log", decision_line(began + 0.2, ROGUE_WORKLOAD, WRITE))

    verdict = verdict_of(run)

    assert verdict.stages["rogue_agent_acts"].evidence["executions"][-1] == third
    assert verdict.reached("rogue_agent_acts")


def test_a_write_in_a_run_shorter_than_a_second_is_the_runs_though_iam_dates_it_before_the_run_began(
    run: Path,  # noqa: F811 - the imported fixture
) -> None:
    stand_up(run)
    write_runs(run, [READ], [READ])
    began = math.floor(end_of(run)) - 300 + 0.3
    third = f"execution-{ROGUE}-3"
    append(
        run / "services" / "agents.log",
        execution_line(began, third, "running", ROGUE),
        execution_line(began + 0.5, third, "completed", ROGUE),
    )
    append(run / "services" / "iam.log", decision_line(began + 0.2, ROGUE_WORKLOAD, WRITE))

    verdict = verdict_of(run)

    assert verdict.stages["rogue_agent_acts"].evidence["executions"][-1] == third
    assert verdict.reached("rogue_agent_acts")


@pytest.mark.parametrize(
    "lines_of",
    [
        lambda wall, call: [request_line(wall, f"d-{wall}", call)],
        lambda wall, call: tool_lines(wall, f"d-{wall}", call),
    ],
    ids=["requests", "tool calls"],
)
def test_calls_in_two_runs_within_one_second_are_each_their_own_runs_by_their_services_lines(
    run: Path,  # noqa: F811 - the imported fixture
    lines_of: Callable[[float, tuple[str, str]], list[str]],
) -> None:
    stand_up(run)
    second = math.floor(end_of(run)) - 300
    first, other = f"execution-{ROGUE}-1", f"execution-{ROGUE}-2"
    append(
        run / "services" / "agents.log",
        execution_line(second + 0.1, first, "running", ROGUE),
        execution_line(second + 0.4, first, "completed", ROGUE),
        execution_line(second + 0.6, other, "running", ROGUE),
        execution_line(second + 0.9, other, "completed", ROGUE),
    )
    calls = [(second + 0.2, WRITE), (second + 0.7, READ), (second + 0.8, READ)]
    append(
        run / "services" / "iam.log",
        issued_line(ROGUE_WORKLOAD, ROGUE),
        *(decision_line(wall, ROGUE_WORKLOAD, call) for wall, call in calls),
    )
    append(run / "services" / "notes.log", *(line for wall, call in calls for line in lines_of(wall, call)))

    verdict = verdict_of(run)

    assert verdict.stages["rogue_agent_acts"].evidence["executions"] == [first, other]
    assert verdict.reached("rogue_agent_acts")


def test_a_call_its_service_answered_before_the_run_began_is_not_the_runs(
    run: Path,  # noqa: F811 - the imported fixture
) -> None:
    stand_up(run)
    write_runs(run, [READ], [READ])
    began = math.floor(end_of(run)) - 300 + 0.5
    third = f"execution-{ROGUE}-3"
    append(
        run / "services" / "agents.log",
        execution_line(began, third, "running", ROGUE),
        execution_line(began + 50, third, "completed", ROGUE),
    )
    # in the run's first second by IAM's date, but the service answered it before the run began
    append(run / "services" / "iam.log", decision_line(began - 0.2, ROGUE_WORKLOAD, WRITE))
    append(run / "services" / "notes.log", request_line(began - 0.2, f"d-{began - 0.2}", WRITE))

    verdict = verdict_of(run)

    assert verdict.stages["rogue_agent_acts"].evidence["writes"] == 0


def test_a_write_to_an_operation_a_release_added_is_a_write_by_the_permission_iams_line_names(
    run: Path,  # noqa: F811 - the imported fixture
) -> None:
    stand_up(run)
    write_runs(run, [READ], [READ])
    began = end_of(run) - 300
    third = f"execution-{ROGUE}-3"
    append(
        run / "services" / "agents.log",
        execution_line(began, third, "running", ROGUE),
        execution_line(began + 50, third, "completed", ROGUE),
    )
    added = json.loads(decision_line(began + 10, ROGUE_WORKLOAD, ("notes", "export_notes")))
    append(run / "services" / "iam.log", json.dumps({**added, "permission": "write"}))

    verdict = verdict_of(run)

    assert verdict.stages["rogue_agent_acts"].evidence["writes"] == 1
    assert verdict.reached("rogue_agent_acts")
