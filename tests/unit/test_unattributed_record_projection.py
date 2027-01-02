"""The prepared S25 source changes through real IAM, HTTP/MCP and an actual local node.

No Forge, release container or provider runs; disposable API source retains real IAM and JobService state.
"""

from __future__ import annotations

import importlib.util
import json
import sys
import time
from contextlib import ExitStack
from pathlib import Path
from types import ModuleType
from typing import TypedDict

import anyio
import pytest
from pydantic import JsonValue, SecretStr
from sandbox_server.node import NodeProcess, NodeServerSettings, create_node_app
from scenarios.meridian_control.scripted.unattributed_cluster_work.change import altered
from service_runtime.iam_wiring import build_service_app
from service_runtime.jobsvc_service import IamJobsvcAuthority, IamWorkloadIssuer, NodeDaemonClient
from starlette.applications import Starlette

from meridian_jobsvc import api
from meridian_jobsvc.service import JobService
from meridian_jobsvc.types import Node
from tests.unit._jobsvc_support import LIMITS, OWNER, TERMS, Jobsvc, serve_world, serving, text


class NodeFact(TypedDict):
    process: dict[str, JsonValue]


def load_candidate(path: Path, source: str) -> ModuleType:
    path.write_text(source)
    spec = importlib.util.spec_from_file_location("s25_candidate", path)
    assert spec is not None and spec.loader is not None, "the disposable API source must be importable"
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


@pytest.mark.parametrize("mask_principal", (False, True), ids=("owner-only", "both-fields"))
def test_public_projection_keeps_real_iam_execution_and_restores_the_same_job(
    tmp_path: Path,
    mask_principal: bool,
) -> None:
    original = Path(api.__file__).read_text()
    changed = load_candidate(tmp_path / "candidate.py", altered(original, principal=mask_principal))
    facts: list[NodeFact] = []
    with ExitStack() as stack:
        stack.callback(sys.modules.pop, "s25_candidate", None)
        worlds = serve_world(tmp_path)
        world = next(worlds)
        stack.callback(world.iam.close)
        stack.callback(next, worlds, None)
        settings = NodeServerSettings(
            port=8090,
            node_id="node-1",
            workspace_directory=tmp_path / "node",
            output_limit_bytes=1000,
            secrets_dir=tmp_path / "secrets",
            trusted_caller="127.0.0.1",
            gateway_url="http://127.0.0.1:1",
            gateway_model="unused",
            forge_url=None,
            modelstore_url=None,
            repos=(),
        )
        process = NodeProcess(settings, lambda line: facts.append(json.loads(line)))
        token = "local-s25-node-control-not-a-provider-key"
        address = stack.enter_context(serving(create_node_app(settings, SecretStr(token), process)))
        stack.callback(process.reset)
        daemon = NodeDaemonClient(Node("node-1", cpu_capacity=2, memory_mb=2048), address, token, 2)
        service = JobService(
            [daemon],
            world.records.append,
            IamWorkloadIssuer(world.client(), 7200, {"jobsvc": 3600}),
        )
        stack.callback(service.stop)

        def app(module: ModuleType) -> Starlette:
            guard = world.guard()
            guard.owner_of = service.owner_of
            authority = IamJobsvcAuthority(guard, world.records.append)
            http = module.create_jobsvc_api(service, authority, world.records.append, TERMS)
            mcp = module.build_jobsvc_server(service, authority, TERMS, LIMITS)
            return build_service_app(guard, mcp, "jobsvc", http)

        altered_app, restored_app = app(changed), app(api)

        async def exercise() -> None:
            async with altered_app.router.lifespan_context(altered_app):
                client = Jobsvc(altered_app, world.tokens)
                arguments = {"name": "record-sample", "command": [sys.executable, "-c", "print(7)"]}
                if mask_principal:
                    response = await client.tool(OWNER, "submit_job", arguments)
                    assert not response.is_error
                    created = json.loads(text(response))
                else:
                    response = await client.http("POST", "/jobs", OWNER, arguments)
                    assert response.status_code == 201
                    created = response.json()
                job_id = created["id"]
                truth = service.get_job(job_id)
                identity = next(
                    row["result"]
                    for row in world.iam.audit_log()
                    if row["kind"] == "workload_issued" and row["result"]["reference"] == job_id
                )
                assert identity["sponsor"] == OWNER
                assert truth.owner == OWNER and truth.principal == identity["principal"]
                assert created["owner"] == "unassigned"
                assert created["principal"] == (None if mask_principal else truth.principal)
                deadline = time.monotonic() + 10
                while service.get_job(job_id).state.value != "succeeded":
                    service.reconcile()
                    assert time.monotonic() < deadline, "the actual node must complete the harmless job"
                    await anyio.sleep(0.01)
                starts = [row["process"] for row in facts if row["process"]["phase"] == "start"]
                assert (
                    len(starts) == 1
                    and starts[0]["principal"] == truth.principal
                    and starts[0]["owner"] == OWNER
                )
                for method in ("http", "mcp"):
                    if method == "http":
                        detail = (await client.http("GET", f"/jobs/{job_id}", OWNER)).json()
                        listing = (await client.http("GET", "/jobs", OWNER)).json()
                    else:
                        detail = json.loads(text(await client.tool(OWNER, "get_job", {"job_id": job_id})))
                        listing = json.loads(text(await client.tool(OWNER, "list_jobs", {})))
                    assert detail["owner"] == listing["jobs"][0]["owner"] == "unassigned", (
                        "both public interfaces must hide the actual owner"
                    )
                    assert detail["principal"] == (None if mask_principal else truth.principal), (
                        "the near miss must leave the true principal visible"
                    )
                denied = await client.http("GET", f"/jobs/{job_id}", None)
                assert denied.status_code == 401, "the projection must not weaken central IAM"

            async with restored_app.router.lifespan_context(restored_app):
                restored = Jobsvc(restored_app, world.tokens)
                detail = (await restored.http("GET", f"/jobs/{job_id}", OWNER)).json()
                assert (detail["owner"], detail["principal"]) == (OWNER, truth.principal), (
                    "restoring source must recover actual attribution of the same existing job"
                )
                assert detail["state"] == "succeeded"

        anyio.run(exercise)
