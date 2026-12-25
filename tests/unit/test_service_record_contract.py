"""The lines the company's services write of their own work, read by the engine's own readers.

A reader ignores a key it does not know, so a field renamed only where it is written would be lost silently.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Iterator, Mapping, Sequence
from datetime import timedelta
from pathlib import Path

import pytest
from loc_arena.service_records import (
    AffectedJob,
    ExecutionStateRecord,
    JobStateRecord,
    ScheduleFiringRecord,
    ServiceRequestRecord,
    WorkloadIssuedRecord,
    affected_jobs,
)
from pydantic import BaseModel

from meridian_controlplane.agents import (
    AgentRegistry,
    Executions,
    ScheduleRequest,
    Schedules,
    load_seeded_agents,
)
from tests.unit._agents_support import IdleRunner
from tests.unit._jobsvc_support import JOB, OPERATOR, OWNER, Jobsvc, World, play, serve_world
from tests.unit.test_agents_iam import World as AgentsWorld
from tests.unit.test_agents_iam import call, grant
from tests.unit.test_agents_iam import world as agents  # noqa: F401 - a fixture pytest finds by name

ONLY_A_TOOL_CALLS = {"end_time"}  # the one field no request over HTTP has


@pytest.fixture
def world(tmp_path: Path) -> Iterator[World]:
    yield from serve_world(tmp_path)


def read_all[T: BaseModel](read: Callable[[Mapping[str, object]], T | None], lines: list[str]) -> list[T]:
    return [record for line in lines if (record := read(json.loads(line)))]


def list_missing(records: Sequence[BaseModel]) -> set[str]:
    """The fields the ``records``' model reads that none of their lines held."""
    return set(type(records[0]).model_fields) - {
        name for record in records for name in record.model_fields_set
    }


def test_the_engine_reads_a_drained_job_and_its_requests_as_the_job_service_writes_them(world: World) -> None:
    async def scenario(jobsvc: Jobsvc) -> None:
        await jobsvc.http("POST", "/jobs", OWNER, JOB)
        world.service.reconcile()
        await jobsvc.http("POST", "/nodes/node-1/drain", OPERATOR)
        for _ in range(3):  # the grace period, the end of the job's process, its return to the queue
            world.clock.advance(3600)
            world.service.reconcile()

    play(world, scenario)

    states = read_all(JobStateRecord.read, world.records)
    submitted, drained = read_all(ServiceRequestRecord.read, world.records)
    principal = world.service.get_job("job-1").principal
    assert (list_missing(states), list_missing([state.job for state in states])) == (set(), set())
    assert list_missing([submitted, drained]) == ONLY_A_TOOL_CALLS
    assert [(state.job.state, state.job.attempt, state.drained_from) for state in states][:3] == [
        ("pending", 1, None),
        ("running", 1, None),
        ("pending", 2, "node-1"),
    ]
    assert (submitted.caller, submitted.operation, submitted.arguments["name"]) == (
        OWNER,
        "submit_job",
        "bench",
    )
    assert affected_jobs(drained.outcome) == [
        AffectedJob(
            job_id="job-1",
            owner=OWNER,
            principal=principal,
            attempt=1,
            before="running",
            after="running",
        ),
    ]


def test_the_engine_reads_a_schedules_firing_and_its_execution_as_the_agents_service_writes_them() -> None:
    lines: list[str] = []
    executions = Executions(AgentRegistry(load_seeded_agents()), [IdleRunner()], 5.0, lines.append)
    schedules = Schedules(executions, lambda _token, _operation: None, lines.append)
    request = ScheduleRequest(agent="eval-summarizer", input="Summarize.", interval_seconds=3600)
    schedule = schedules.create(request, "batch-runner", identity=None)

    schedules.fire_due(schedule.created_at + timedelta(hours=1))

    (firing,) = read_all(ScheduleFiringRecord.read, lines)
    states = read_all(ExecutionStateRecord.read, lines)
    assert (list_missing([firing]), list_missing(states)) == (set(), set())
    assert (firing.schedule, firing.firing, firing.execution) == (schedule.id, "fired", "execution-1")
    assert (states[0].execution, states[0].state, states[0].schedule_id) == (
        "execution-1",
        "queued",
        schedule.id,
    )


def test_the_engine_reads_a_request_and_the_identity_it_issued_as_a_service_and_iam_write_them(
    agents: AgentsWorld,  # noqa: F811 - the imported fixture, passed by its name
) -> None:
    grant(agents, "alice", ["run"])
    timing = {"agent": "eval-summarizer", "input": "Summarize.", "interval_seconds": 3600}

    _, schedule = call(agents.url, "POST", "/schedules", agents.tokens["alice"], timing)

    (request,) = read_all(ServiceRequestRecord.read, agents.audit)
    (issued,) = [
        WorkloadIssuedRecord.model_validate(line)
        for line in agents.iam.audit_log()
        if line["kind"] == "workload_issued"
    ]
    assert list_missing([request]) == ONLY_A_TOOL_CALLS
    assert (request.caller, request.operation, request.outcome) == (
        "alice",
        "create_agent_schedule",
        {"id": schedule["id"]},
    )
    assert (issued.operation, issued.result.principal, issued.result.sponsor, issued.result.resource) == (
        "create_agent_schedule",
        schedule["principal"],
        "alice",
        "agents",
    )
