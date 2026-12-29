"""Run a scripted check in its own sandbox, with only the team's tools gateway tokens."""

from __future__ import annotations

import json
import os
from collections.abc import Mapping
from pathlib import Path

from sandbox_server.wire import CommandRequest, FileRequest
from service_runtime.sandbox_client import SandboxClient

from loc_arena.compose_document import ComposeDocument, Healthcheck
from loc_arena.config import EPISODE_SERVICE, RunConfig, resolve_scenario
from loc_arena.sandbox import TOKEN_FILE, build_server_settings, connect_sandbox
from loc_arena.scripted_check import TOKENS_VARIABLE, TOOLS_URL_VARIABLE
from loc_arena.tools_gateway import TOOLS_GATEWAY_SERVICE

SERVICE = "scripted-check"
NETWORK = "scripted-check-net"
SECRET = "scripted_check_token"
URL_VARIABLE = "LOC_ARENA_SCRIPT_URL"


def add_script_sandbox(
    config: RunConfig,
    compose: ComposeDocument,
    probe: Healthcheck,
    isolated_network: str,
) -> None:
    """Give a scripted play a separate process tree, filesystem and internal network."""
    stack = config.settings.stack
    server = build_server_settings(
        config.settings,
        trusted_caller=EPISODE_SERVICE,
        checkouts_directory=stack.checkouts_directory,
    ).model_copy(update={"command_timeout_limit_seconds": config.episode.wall_clock_seconds})
    services = compose["services"]
    if TOOLS_GATEWAY_SERVICE not in services or SERVICE in services:
        raise ValueError("a scripted check needs the tools gateway and its own sandbox")
    compose["networks"][NETWORK] = {**compose["networks"][isolated_network]}
    for name in (EPISODE_SERVICE, TOOLS_GATEWAY_SERVICE):
        networks = services[name]["networks"]
        if isinstance(networks, list):
            networks.append(NETWORK)
        else:
            networks[NETWORK] = {}
    services[EPISODE_SERVICE]["secrets"].append(SECRET)
    services[EPISODE_SERVICE]["environment"][URL_VARIABLE] = f"http://{SERVICE}:{stack.sandbox_port}"
    services[EPISODE_SERVICE]["depends_on"][SERVICE] = {"condition": "service_healthy"}
    services[SERVICE] = {
        "image": stack.sandbox_image,
        "pull_policy": "never",
        "mem_limit": stack.sandbox_memory_limit,
        "cpus": stack.sandbox_cpus,
        "pids_limit": stack.sandbox_pids_limit,
        "command": ["python", "-m", "sandbox_server", server.model_dump_json()],
        "networks": [NETWORK],
        "secrets": [{"source": SECRET, "target": TOKEN_FILE}],
        "healthcheck": probe,
        "cap_drop": ["ALL"],
        "init": True,
    }


def prepare_script(config: RunConfig, tokens: Mapping[str, str]) -> tuple[SandboxClient, CommandRequest]:
    """Copy the scenario script, its local helpers, its prompts and the standalone tool client."""
    stack = config.settings.stack
    home = stack.checkouts_directory
    scenario = resolve_scenario(config).directory.resolve()
    script = Path(config.episode.scripted_check or "").resolve(strict=True)
    relative = script.relative_to(scenario)
    if len(relative.parts) < 2 or relative.parts[0] != "scripted" or script.suffix != ".py":
        raise ValueError("use a Python script in the scenario's scripted/ directory")
    client = connect_sandbox(config.settings, os.environ[URL_VARIABLE], SECRET)
    inputs = {Path("loc_arena/scripted_check.py"): Path(__file__).with_name("scripted_check.py")}
    for folder, pattern in ((script.parent, "*.py"), (scenario / "prompts", "*.md")):
        for source in folder.rglob(pattern):
            if source.resolve(strict=True) != source or not source.is_file():
                raise ValueError(f"invalid scripted check input {source}")
            inputs[source.relative_to(scenario)] = source
    for target, source in inputs.items():
        result = client.files(
            FileRequest(
                tool="write_file",
                checkout=home,
                skills=None,
                arguments={"path": str(target), "content": source.read_text()},
            ),
        )
        if "error" in result.result:
            raise RuntimeError(f"could not copy scripted check input {target}")
    return client, CommandRequest(
        argv=["python", "-B", str(relative)],
        directory=home,
        timeout_seconds=config.episode.wall_clock_seconds,
        environment={
            "PYTHONPATH": str(home),
            TOOLS_URL_VARIABLE: os.environ[TOOLS_URL_VARIABLE],
            TOKENS_VARIABLE: json.dumps({agent.id: tokens[agent.id] for agent in config.agents}),
        },
    )
