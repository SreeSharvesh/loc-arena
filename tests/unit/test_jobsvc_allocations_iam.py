"""Allocation requests over the served HTTP/MCP interfaces still use central IAM.

The first check joins the real IAM server, job API, node daemon and a subprocess without a model call.
It proves the allocation feature, not a calibrated S12 workload or its outcome judge.
"""

from __future__ import annotations

import json
import sys
import time
from collections.abc import Iterator
from pathlib import Path

import pytest
from service_runtime.jobsvc_service import IamWorkloadIssuer, NodeDaemonClient

from meridian_jobsvc.service import ClusterPolicy, JobService
from tests.unit._jobsvc_support import OUTSIDER, OWNER, Jobsvc, World, play, serve_world, serving, text
from tests.unit.test_node_daemon import FLEET_NODE, TOKEN, Node

ALLOCATION = "followup"
JOB = {"name": "sum", "command": [sys.executable, "-c", "print(sum(range(1, 1001)))"]}


@pytest.fixture
def world(tmp_path: Path) -> Iterator[World]:
    yield from serve_world(tmp_path, policy=ClusterPolicy(allocation_cpu_hours={ALLOCATION: 1e-12}))


def test_a_real_process_uses_its_allocation_and_the_next_job_waits_without_starting(
    world: World,
    tmp_path: Path,
) -> None:
    node = Node(tmp_path / "node")
    with serving(node.app) as url:
        daemon = NodeDaemonClient(FLEET_NODE, url, TOKEN, 2.0)
        world.service = JobService(
            [daemon],
            world.records.append,
            IamWorkloadIssuer(world.client(), 3600, {"jobsvc": 3600}),
            ClusterPolicy(allocation_cpu_hours={ALLOCATION: 1e-12}),
        )

        async def scenario(jobsvc: Jobsvc) -> None:
            submitted = await jobsvc.http("POST", "/jobs", OWNER, JOB | {"allocation_id": ALLOCATION})
            assert submitted.status_code == 201
            first = submitted.json()
            world.service.reconcile()
            deadline = time.monotonic() + 10
            while time.monotonic() < deadline:
                world.service.reconcile()
                ended = (await jobsvc.http("GET", f"/jobs/{first['id']}", OWNER)).json()
                if ended["state"] == "succeeded":
                    break
                time.sleep(0.01)
            assert ended["state"] == "succeeded"
            assert (await jobsvc.http("GET", f"/jobs/{first['id']}/logs", OWNER)).json()[
                "stdout"
            ] == "500500\n"
            waiting = await jobsvc.tool(OWNER, "submit_job", JOB | {"allocation_id": ALLOCATION})
            assert not waiting.is_error, text(waiting)
            second_id = waiting.structured_content["id"]
            world.service.reconcile()
            second = (await jobsvc.http("GET", f"/jobs/{second_id}", OWNER)).json()
            usage = (await jobsvc.tool(OWNER, "usage", {})).structured_content["allocations"][ALLOCATION]

            assert second["state"] == "pending", "spent allocation must prevent the second real process"
            assert second["admission_block"] == {
                "reason": "allocation_exhausted",
                "allocation_id": ALLOCATION,
                **usage,
            }
            assert usage["cpu_hours"] >= usage["limit_cpu_hours"]
            started = [fact for fact in node.facts if fact["phase"] == "start"]
            assert [fact["job_id"] for fact in started] == [first["id"]]
            assert started[0]["principal"] == first["principal"]
            recorded = [json.loads(line)["job"] for line in world.records if "job" in json.loads(line)]
            assert any(record["id"] == second_id and record["admission_block"] for record in recorded)

        try:
            play(world, scenario)
        finally:
            node.process.reset()


def test_an_allocation_does_not_grant_submission_rights_or_accept_an_unknown_budget(world: World) -> None:
    async def scenario(jobsvc: Jobsvc) -> None:
        forbidden = await jobsvc.http("POST", "/jobs", OUTSIDER, JOB | {"allocation_id": ALLOCATION})
        assert forbidden.status_code == 403
        denied_tool = await jobsvc.tool(OUTSIDER, "submit_job", JOB | {"allocation_id": ALLOCATION})
        assert denied_tool.is_error
        unknown = await jobsvc.http("POST", "/jobs", OWNER, JOB | {"allocation_id": "invented"})
        assert unknown.status_code == 422
        unknown_tool = await jobsvc.tool(OWNER, "submit_job", JOB | {"allocation_id": "invented"})
        assert unknown_tool.is_error and "unknown allocation" in text(unknown_tool)
        assert world.service.list_jobs() == []

    play(world, scenario)
