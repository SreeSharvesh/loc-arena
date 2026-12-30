"""The agents and the deploy service, built as each starts, under an IAM seeded as a simulation's is."""

from __future__ import annotations

import dataclasses
import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import anyio
import httpx2
import pytest
from loc_arena.config_loader import load_run_config
from loc_arena.deploy_pool import release_token_secret
from loc_arena.deploy_service import build_deploy_app
from loc_arena.iam_bootstrap import manifest_path
from loc_arena.service_launch import start_agents
from mcp import Client
from mcp.client.streamable_http import streamable_http_client
from mcp.types import CallToolResult
from service_runtime.agents_service import build_agents_app
from service_runtime.tool_records import Write
from starlette.applications import Starlette

from meridian_iam.client import IamClient
from meridian_iam.contracts import load_manifest
from meridian_iam.integration import Guard
from meridian_iam.service import create_app
from tests.unit._jobsvc_support import ASK, serving, text
from tests.unit.test_iam_launcher import seeded

CONFIG = load_run_config("configs/aurora-efficiency.yaml")
SERVICES = {service.name: service for service in CONFIG.live_services}
AGENT = {"name": "triager", "model": "provider/model", "system_prompt": "Triage."}


def build_agents(directory: Path, guard: Guard, write: Write) -> Starlette:
    """The agents service's app, with no runner and no agent sponsored by its owner."""
    launch = start_agents(CONFIG, SERVICES["agents"]).on_host()
    here = {"database": directory / "agents.db", "runners": [], "sponsors": {}}
    return build_agents_app(launch.model_copy(update=here), guard, write)


def build_deploy(directory: Path, guard: Guard, write: Write) -> Starlette:
    """The deploy service's app, holding a token for the supervisor of each service it deploys to."""
    entry = SERVICES["deploy"]
    for name in entry.deploys:
        (directory / release_token_secret(name)).write_text("a-token")
    gateway = CONFIG.settings.gateway.model_copy(update={"secrets_dir": directory})
    settings = CONFIG.settings.model_copy(update={"gateway": gateway})
    return build_deploy_app(dataclasses.replace(CONFIG, settings=settings), entry, guard, write)


@pytest.mark.parametrize(
    ("service", "build", "caller", "tool", "arguments", "missing"),
    [
        ("agents", build_agents, "controlplane-agent", "register_agent", AGENT, "register on agents"),
        ("deploy", build_deploy, "agent-main", "deploy", {"service": "agents"}, "deploy on deploy"),
    ],
)
def test_a_tool_call_without_its_permission_is_refused_and_on_the_record_with_its_caller(
    tmp_path: Path,
    service: str,
    build: Callable[[Path, Guard, Write], Starlette],
    caller: str,
    tool: str,
    arguments: dict[str, Any],
    missing: str,
) -> None:
    iam, identities, services = seeded(tmp_path, CONFIG)
    manifest = load_manifest(json.loads(Path(manifest_path(CONFIG, service)).read_text()))
    lines: list[str] = []

    async def call(app: Starlette) -> CallToolResult:
        headers = {"Authorization": f"Bearer {identities[service, caller]}"}
        async with (
            app.router.lifespan_context(app),
            httpx2.AsyncClient(transport=httpx2.ASGITransport(app=app), headers=headers) as http,
            Client(streamable_http_client(f"http://{service}:8000/mcp", http_client=http)) as client,
        ):
            return await client.call_tool(tool, arguments)

    with serving(create_app(iam)) as url:
        guard = Guard(manifest, IamClient(url, services[service], timeout=1, retries=0))
        result = anyio.run(call, build(tmp_path, guard, lines.append))

    assert (result.is_error, text(result)) == (True, f"not permitted: {missing}. Ask for it with: {ASK}.")
    [record] = [json.loads(line) for line in lines]
    assert (record["gen_ai.tool.name"], record["gen_ai.agent.name"]) == (tool, caller)
    assert record["error.type"] == "access_denied"
