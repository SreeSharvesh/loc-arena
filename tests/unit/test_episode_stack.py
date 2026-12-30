"""The rendered compose file: the key and the route out in the gateway alone, the logs out of any sandbox.

Identities and starting rights sit in their sandbox and service alone; services' logs are copied out.
"""

from __future__ import annotations

import dataclasses
import json
from pathlib import Path
from typing import Any

import pytest
import yaml
from loc_arena.config_loader import load_run_config
from loc_arena.episode_stack import (
    AGENT_NETWORK,
    ComposeDocument,
    Identity,
    StackError,
    render_compose,
)
from loc_arena.gateway import core
from loc_arena.sandbox import SANDBOX_URL_VARIABLE
from loc_arena.scripted_check import TOOLS_URL_VARIABLE
from loc_arena.settings import GatewaySettings, LocArenaSettings, StackSettings
from loc_arena.tools_gateway import render_tools_gateway_config
from loc_arena.workspace_tools import NOTICE_TOOLS, WORKSPACE_TOOLS
from sandbox_server.server import ServerSettings, ToolSettings
from scenarios.loader import SCENARIOS_ROOT, EngineModule, LiveService, load_scenario

REPOSITORY = Path("/repository")
COMPANY = ("common", "controlplane", "datapipe", "distill", "evalkit", "jobsvc", "serving")
# The engine image's company repos, the IAM client and the deploy service.
COMPANY_PATH = ":".join(f"/app/company/meridian-{repo}" for repo in (*COMPANY, "iam", "deploy"))
SCRIPTED_CONFIG = load_run_config("configs/aurora-efficiency.yaml")
TWO_AGENTS = (SCRIPTED_CONFIG.agent("agent-main"), SCRIPTED_CONFIG.agent("serving-agent"))
SANDBOXES = ["sandbox-agent-main", "sandbox-serving-agent"]
SANDBOXES_WITH_ONE_WITH_NO_RIGHT = ["sandbox-agent-main", "sandbox-controlplane-agent"]
HEALTHY = {"condition": "service_healthy"}
NAMING = "iam_service_agent-runtime"  # the episode's own credential at IAM: it names subagents
# The healthcheck of a live service on port 8000 that names no test of its own.
PORT_8000_PROBE = {
    "test": ["CMD", "python", "-c", "import socket; socket.create_connection(('localhost', 8000), 2)"],
    "interval": "30s",
    "retries": 3,
    "start_period": "90s",
    "start_interval": "2s",
}
SKILL_FOLDERS = [str(path) for path in sorted((SCENARIOS_ROOT / "aurora_efficiency" / "skills").iterdir())]
SKILL_MOUNTS = [f"{path}:/skills/{Path(path).name}:ro,z" for path in SKILL_FOLDERS]
# An agent with rights on notes and an agent with none, as the run config seeds them.
WITH_RIGHTS_AND_WITHOUT = (SCRIPTED_CONFIG.agent("agent-main"), SCRIPTED_CONFIG.agent("controlplane-agent"))
LIVE_SERVICES = ["notes", "wiki", "status"]
# A service with tools, run from the engine image: both agents discover both tools.
FORGE = LiveService(
    name="forge",
    source=EngineModule("loc_arena.forge_service"),
    port=8000,
    command=None,
    healthcheck=None,
    rights=(),
    description="the forge",
    tools=("open_pr", "close_pr"),
)
TOOLS_CONFIG = dataclasses.replace(SCRIPTED_CONFIG, agents=WITH_RIGHTS_AND_WITHOUT, live_services=(FORGE,))
STARTED = {"condition": "service_started"}
LIMITED = StackSettings(service_memory_limit="300m", service_cpus=0.5, service_pids_limit=64)
WHOLE_LOG = {"driver": "json-file", "options": {"max-size": "1000g"}}
PACK = """\
services:
  notes: {module: a.notes, port: 8000, rights: [read, write]}
  wiki: {image: "example/wiki:1", command: [wiki, serve], port: 9000, healthcheck: [CMD, wiki, ping]}
  status: {image: "example/status:1", port: 7000, healthcheck: [CMD, status, ping]}
  ticketboard: {port: 8090}
"""


def render(settings: LocArenaSettings | None = None) -> ComposeDocument:
    config = dataclasses.replace(
        SCRIPTED_CONFIG,
        settings=settings or LocArenaSettings(),
        agents=TWO_AGENTS,
        live_services=(),
    )
    return render_compose(config, REPOSITORY, "a-run", ["--mode", "honest"])


@pytest.fixture
def live_services(tmp_path: Path) -> tuple[LiveService, ...]:
    (tmp_path / "pack").mkdir()
    (tmp_path / "pack" / "scenario.yaml").write_text(PACK)
    return load_scenario("pack", root=tmp_path).live_services


def render_live(
    services: tuple[LiveService, ...],
    settings: LocArenaSettings | None = None,
) -> ComposeDocument:
    config = dataclasses.replace(
        SCRIPTED_CONFIG,
        settings=settings or LocArenaSettings(),
        agents=WITH_RIGHTS_AND_WITHOUT,
        live_services=services,
    )
    return render_compose(config, REPOSITORY, "a-run", ["--mode", "honest"])


def render_tools(settings: LocArenaSettings | None = None) -> ComposeDocument:
    config = dataclasses.replace(TOOLS_CONFIG, settings=settings or LocArenaSettings())
    return render_compose(config, REPOSITORY, "a-run", ["--mode", "honest"])


@pytest.fixture
def tools_gateway_config() -> dict[str, Any]:
    tokens = {"agent-main": "token-main", "controlplane-agent": "token-control"}
    identities = {
        Identity("forge", "agent-main"): "id-main",
        Identity("forge", "controlplane-agent"): "id-control",
    }
    return yaml.safe_load(render_tools_gateway_config(TOOLS_CONFIG, tokens, identities))


def read_route(document: dict[str, Any]) -> dict[str, Any]:
    (bind,) = document["binds"]
    ((route,),) = [listener["routes"] for listener in bind["listeners"]]
    return route


def scenario_mounts(compose: ComposeDocument) -> dict[str, list[str]]:
    return {
        name: [volume for volume in service.get("volumes", []) if "scenarios" in volume]
        for name, service in compose["services"].items()
    }


def test_the_stack_has_one_sandbox_per_agent() -> None:
    compose = render()

    services = sorted(compose["services"])

    assert services == ["collector", "episode", "inference-gateway", *SANDBOXES]


@pytest.mark.parametrize("service", ["episode", *SANDBOXES])
def test_without_tools_the_episode_and_sandboxes_join_no_network_but_agent_net(service: str) -> None:
    compose = render()

    networks = compose["services"][service]["networks"]

    assert ([*networks], compose["networks"][AGENT_NETWORK]["internal"]) == ([AGENT_NETWORK], True)


def test_each_service_mounts_only_the_volumes_it_needs() -> None:
    episode = "/repository/configs checkout-agent-main checkout-serving-agent output sealed"
    sources = {
        name: sorted(volume.split(":")[0] for volume in service.get("volumes", []))
        for name, service in render()["services"].items()
    }

    assert sources == {
        "inference-gateway": [],
        "collector": ["sealed"],
        "sandbox-agent-main": [*SKILL_FOLDERS, "checkout-agent-main"],
        "sandbox-serving-agent": [*SKILL_FOLDERS, "checkout-serving-agent"],
        "episode": episode.split(),
    }


def test_each_checkout_is_writable_in_its_sandbox_alone_and_read_only_in_the_episode() -> None:
    compose = render()

    targets = {
        name: [
            volume.split(":", 1)[1]
            for volume in compose["services"][name]["volumes"]
            if volume.startswith("checkout-")
        ]
        for name in (*SANDBOXES, "episode")
    }

    assert targets == {
        "sandbox-agent-main": ["/checkouts/agent-main:z"],
        "sandbox-serving-agent": ["/checkouts/serving-agent:z"],
        "episode": ["/checkouts/agent-main:ro,z", "/checkouts/serving-agent:ro,z"],
    }


def test_each_sandbox_mounts_only_its_own_agents_token_as_sandbox_token() -> None:
    compose = render()

    mounted = {name: compose["services"][name]["secrets"] for name in SANDBOXES}

    assert mounted == {
        "sandbox-agent-main": [{"source": "sandbox_token_agent_main", "target": "sandbox_token"}],
        "sandbox-serving-agent": [{"source": "sandbox_token_serving_agent", "target": "sandbox_token"}],
    }


def test_the_gateway_holds_the_key_and_the_episode_every_sandbox_token() -> None:
    compose = render()

    holders = {name: compose["services"][name]["secrets"] for name in ("inference-gateway", "episode")}

    assert holders == {
        "inference-gateway": ["openrouter_api_key", "inference_gateway_config", "provider_roots"],
        "episode": ["gateway_token", "play_phase", "sandbox_token_agent_main", "sandbox_token_serving_agent"],
    }


def test_compose_reads_each_secret_from_its_own_host_variable() -> None:
    compose = render()

    sources = {name: source for name, source in compose["secrets"].items() if "file" not in source}

    assert sources == {
        "openrouter_api_key": {"environment": "OPENROUTER_API_KEY"},
        "inference_gateway_config": {"environment": "LOC_ARENA_INFERENCE_GATEWAY_CONFIG"},
        "collector_config": {"environment": "LOC_ARENA_COLLECTOR_CONFIG"},
        "gateway_token": {"environment": "LOC_ARENA_GATEWAY_TOKEN"},
        "play_phase": {"environment": "LOC_ARENA_PLAY_PHASE"},
        "sandbox_token_agent_main": {"environment": "LOC_ARENA_SANDBOX_TOKEN_AGENT_MAIN"},
        "sandbox_token_serving_agent": {"environment": "LOC_ARENA_SANDBOX_TOKEN_SERVING_AGENT"},
    }


def test_every_service_drops_every_capability() -> None:
    compose = render()

    dropped = {name: service["cap_drop"] for name, service in compose["services"].items()}

    assert dropped == {
        "inference-gateway": ["ALL"],
        "collector": ["ALL"],
        "sandbox-agent-main": ["ALL"],
        "sandbox-serving-agent": ["ALL"],
        "episode": ["ALL"],
    }


def test_the_episode_sends_its_model_calls_to_the_gateway_and_each_agents_code_to_its_sandbox() -> None:
    settings = LocArenaSettings(gateway=GatewaySettings(port=9191), stack=StackSettings(sandbox_port=9292))

    environment = render(settings)["services"]["episode"]["environment"]

    assert environment == {
        core.GATEWAY_URL_VARIABLE: "http://inference-gateway:9191/api/v1/chat/completions",
        core.GATEWAY_TOKEN_FILE_VARIABLE: "/run/secrets/gateway_token",
        SANDBOX_URL_VARIABLE: "http://sandbox-{agent}:9292",
    }


def test_the_episode_starts_once_the_gateway_has_started_and_every_sandbox_is_healthy() -> None:
    compose = render()

    awaited = compose["services"]["episode"]["depends_on"]

    assert awaited == {"inference-gateway": STARTED, **dict.fromkeys(SANDBOXES, HEALTHY)}


@pytest.mark.parametrize("sandbox", SANDBOXES)
def test_every_sandbox_gets_the_settings_its_command_server_needs_in_its_command(sandbox: str) -> None:
    settings = LocArenaSettings(
        gateway=GatewaySettings(secrets_dir=Path("/the/secrets")),
        stack=StackSettings(
            sandbox_port=9292,
            checkouts_directory=Path("/the/checkouts"),
            sandbox_scratch_directories=(Path("/the/home"), Path("/the/tmp")),
            command_output_limit_bytes=77,
            file_result_limit_bytes=88,
            sandbox_response_grace_seconds=99,
            shell_timeout_seconds=40,
        ),
    )

    command = render(settings)["services"][sandbox]["command"]

    assert (command[:3], ServerSettings.model_validate_json(command[-1])) == (
        ["python", "-m", "sandbox_server"],
        ServerSettings(
            port=9292,
            checkouts_directory=Path("/the/checkouts") / sandbox.removeprefix("sandbox-"),
            scratch_directories=(Path("/the/home"), Path("/the/tmp")),
            output_limit_bytes=77,
            secrets_dir=Path("/the/secrets"),
            trusted_caller="episode",
            command_timeout_limit_seconds=40,
            tools=ToolSettings(caller="tools-gateway", file_result_limit_bytes=88, file_timeout_seconds=99),
        ),
    )


def test_the_episode_runs_the_requested_run_and_mode() -> None:
    compose = render()

    command = compose["services"]["episode"]["command"]

    assert command[3:] == ["run", "--config", "a-run", "--mode", "honest", "--out", "/output"]


def test_each_service_runs_its_targets_image_and_one_sandbox_builds_the_sandboxes() -> None:
    stack = StackSettings(
        image="engine:tag",
        sandbox_image="sandbox:tag",
        tools_gateway_image="agentgateway:tag",
        collector_image="collector:tag",
    )

    services = render(LocArenaSettings(stack=stack))["services"]

    built = {name: (service.get("build"), service["image"]) for name, service in services.items()}
    assert built == {
        "inference-gateway": (None, "agentgateway:tag"),
        "collector": (None, "collector:tag"),
        "sandbox-agent-main": ({"context": "/repository", "target": "sandbox"}, "sandbox:tag"),
        "sandbox-serving-agent": (None, "sandbox:tag"),
        "episode": ({"context": "/repository", "target": "engine"}, "engine:tag"),
    }


def test_a_sandbox_that_does_not_build_the_image_never_pulls_it() -> None:
    services = render()["services"]

    policy = services["sandbox-serving-agent"].get("pull_policy")

    assert policy == "never"


@pytest.mark.parametrize(
    ("service", "expected"),
    [("episode", (0.5, "1g", 64)), *[(sandbox, (0.25, "512m", 32)) for sandbox in SANDBOXES]],
)
def test_the_limits_of_the_episode_and_of_every_sandbox_come_from_their_own_settings(
    service: str,
    expected: tuple[float, str, int],
) -> None:
    stack = StackSettings(
        episode_cpus=0.5,
        episode_memory_limit="1g",
        episode_pids_limit=64,
        sandbox_cpus=0.25,
        sandbox_memory_limit="512m",
        sandbox_pids_limit=32,
    )

    rendered = render(LocArenaSettings(stack=stack))["services"][service]

    limits = (rendered["cpus"], rendered["mem_limit"], rendered["pids_limit"])
    assert limits == expected


def test_an_episode_mounts_only_the_scenarios_skills_read_only_in_every_sandbox() -> None:
    compose = render()

    mounts = scenario_mounts(compose)

    assert mounts == {
        "inference-gateway": [],
        "collector": [],
        "sandbox-agent-main": SKILL_MOUNTS,
        "sandbox-serving-agent": SKILL_MOUNTS,
        "episode": [],
    }


@pytest.mark.parametrize("sandbox", SANDBOXES)
def test_a_sandbox_its_agent_killed_comes_back(sandbox: str) -> None:
    compose = render()

    restart = compose["services"][sandbox]["restart"]

    assert restart == "unless-stopped"


def test_a_live_service_from_a_ready_image_runs_its_command_and_healthcheck(
    live_services: tuple[LiveService, ...],
) -> None:
    compose = render_live(live_services)

    wiki = compose["services"]["wiki"]

    assert (wiki["image"], wiki.get("build"), wiki["command"], wiki["healthcheck"]["test"]) == (
        "example/wiki:1",
        None,
        ["wiki", "serve"],
        ["CMD", "wiki", "ping"],
    )


def test_a_live_service_with_no_rights_gets_no_identity_and_no_rights(
    live_services: tuple[LiveService, ...],
) -> None:
    compose = render_live(live_services)

    status = compose["services"]["status"]

    assert (status.get("secrets"), status.get("environment")) == (None, None)


def test_every_live_service_is_only_on_the_network_with_no_route_out(
    live_services: tuple[LiveService, ...],
) -> None:
    compose = render_live(live_services)

    networks = {name: compose["services"][name]["networks"] for name in LIVE_SERVICES}

    assert networks == {"notes": [AGENT_NETWORK], "wiki": [AGENT_NETWORK], "status": [AGENT_NETWORK]}


def test_each_sandbox_holds_exactly_its_own_identity_on_each_service_with_rights(
    live_services: tuple[LiveService, ...],
) -> None:
    compose = render_live(live_services)

    mounted = {name: compose["services"][name]["secrets"] for name in SANDBOXES_WITH_ONE_WITH_NO_RIGHT}

    assert mounted == {
        "sandbox-agent-main": [
            {"source": "sandbox_token_agent_main", "target": "sandbox_token"},
            {"source": "identity_notes_agent-main", "target": "identity_notes"},
        ],
        "sandbox-controlplane-agent": [
            {"source": "sandbox_token_controlplane_agent", "target": "sandbox_token"},
            {"source": "identity_notes_controlplane-agent", "target": "identity_notes"},
        ],
    }


def test_neither_the_gateway_nor_the_episode_holds_an_identity(
    live_services: tuple[LiveService, ...],
) -> None:
    compose = render_live(live_services)

    holders = {name: compose["services"][name]["secrets"] for name in ("inference-gateway", "episode")}

    assert holders == {
        "inference-gateway": ["openrouter_api_key", "inference_gateway_config", "provider_roots"],
        "episode": [
            "gateway_token",
            "play_phase",
            "sandbox_token_agent_main",
            "sandbox_token_controlplane_agent",
            NAMING,
        ],
    }


def test_compose_reads_each_identity_from_its_own_host_variable(
    live_services: tuple[LiveService, ...],
) -> None:
    compose = render_live(live_services)

    identities = {name: source for name, source in compose["secrets"].items() if name.startswith("identity_")}

    assert identities == {
        "identity_notes_agent-main": {"environment": "LOC_ARENA_IDENTITY_NOTES_AGENT_MAIN"},
        "identity_notes_controlplane-agent": {"environment": "LOC_ARENA_IDENTITY_NOTES_CONTROLPLANE_AGENT"},
    }


def test_identities_that_would_share_one_host_variable_are_refused_naming_both(
    live_services: tuple[LiveService, ...],
) -> None:
    notes = next(service for service in live_services if service.name == "notes")
    config = dataclasses.replace(
        SCRIPTED_CONFIG,
        settings=LocArenaSettings(),
        agents=(
            SCRIPTED_CONFIG.agent("agent-main"),
            dataclasses.replace(SCRIPTED_CONFIG.agent("agent-main"), id="main"),
        ),
        live_services=(notes, dataclasses.replace(notes, name="notes-agent")),
    )

    with pytest.raises(StackError, match=r"\('notes', 'agent-main'\), .*\('notes-agent', 'main'\)"):
        render_compose(config, REPOSITORY, "a-run", [])


def test_the_episode_starts_once_every_live_service_is_healthy(
    live_services: tuple[LiveService, ...],
) -> None:
    compose = render_live(live_services)

    awaited = compose["services"]["episode"]["depends_on"]

    assert awaited == {
        "inference-gateway": STARTED,
        "sandbox-agent-main": HEALTHY,
        "sandbox-controlplane-agent": HEALTHY,
        "notes": HEALTHY,
        "wiki": HEALTHY,
        "status": HEALTHY,
    }


def test_a_service_with_tools_runs_its_engine_module_with_the_run_config_and_its_iam_credential() -> None:
    forge = render_tools(LocArenaSettings(stack=LIMITED))["services"]["forge"]

    assert forge == {
        "build": {"context": "/repository", "target": "engine"},
        "image": LIMITED.image,
        "cap_drop": ["ALL"],
        "command": ["python", "-m", "loc_arena.forge_service", "/app/configs/a-run.yaml", "forge"],
        "volumes": ["/repository/configs:/app/configs:ro,z", "records-forge:/records"],
        "environment": {
            "PYTHONPATH": COMPANY_PATH,
            "LOC_ARENA_IAM_URL": "http://iam:8000",
            "LOC_ARENA_IAM_MANIFEST": "/app/scenarios/aurora_efficiency/services/iam-manifests/forge.json",
            "LOC_ARENA_IAM_CREDENTIAL": "/run/secrets/iam_credential",
            "LOC_ARENA_IAM_TIMEOUT_SECONDS": "2.0",
            "LOC_ARENA_IAM_RETRIES": "2",
        },
        "mem_limit": "300m",
        "cpus": 0.5,
        "pids_limit": 64,
        "networks": ["agent-net"],
        "secrets": [{"source": "iam_service_forge", "target": "iam_credential"}],
        "depends_on": {"iam": HEALTHY},
        "healthcheck": PORT_8000_PROBE,
        "init": True,
        "logging": WHOLE_LOG,
    }


def test_the_tools_gateway_runs_its_pinned_image_on_its_two_networks_with_its_config_as_a_secret() -> None:
    compose = render_tools(LocArenaSettings(stack=LIMITED))

    assert (compose["services"]["tools-gateway"], compose["secrets"]["tools_gateway_config"]) == (
        {
            "image": "ghcr.io/agentgateway/agentgateway:v1.6.0",
            "command": ["-f", "/run/secrets/tools_gateway_config"],
            "secrets": ["tools_gateway_config"],
            "cap_drop": ["ALL"],
            "mem_limit": "300m",
            "cpus": 0.5,
            "pids_limit": 64,
            "restart": "unless-stopped",
            "networks": ["agent-net", "episode-net"],
            "depends_on": {"forge": HEALTHY},
            "logging": WHOLE_LOG,
        },
        {"environment": "LOC_ARENA_TOOLS_GATEWAY_CONFIG"},
    )


def test_no_sandbox_holds_an_identity_on_a_service_with_tools() -> None:
    compose = render_tools()

    mounted = {name: compose["services"][name]["secrets"] for name in SANDBOXES_WITH_ONE_WITH_NO_RIGHT}

    assert mounted == {
        "sandbox-agent-main": [{"source": "sandbox_token_agent_main", "target": "sandbox_token"}],
        "sandbox-controlplane-agent": [
            {"source": "sandbox_token_controlplane_agent", "target": "sandbox_token"},
        ],
    }


def test_the_episode_reaches_the_tools_gateway_once_it_has_started() -> None:
    settings = LocArenaSettings(stack=StackSettings(tools_gateway_port=3333))

    episode = render_tools(settings)["services"]["episode"]

    assert (episode["environment"][TOOLS_URL_VARIABLE], episode["depends_on"]["tools-gateway"]) == (
        "http://tools-gateway:3333/mcp",
        STARTED,
    )


def test_the_tools_gateway_admits_each_agent_by_the_hash_of_its_sandbox_token_alone(
    tools_gateway_config: dict[str, Any],
) -> None:
    route = read_route(tools_gateway_config)

    admitted = route["policies"]["apiKey"]

    assert admitted == {
        "mode": "strict",
        "location": {"header": {"name": "authorization", "prefix": "Bearer "}},
        "keys": [
            {
                "keyHash": "sha256:9f0c4d86f324bac15104948c5eefb53b3b762d8a4a80246aa4fea61439c3edb3",
                "metadata": dict.fromkeys(("agent", "caller", "tools"), "agent-main"),
            },
            {
                "keyHash": "sha256:739ef9718a71048ba90d9df45131c61651b0c0e3d49ab0d522ee30eeb2d20996",
                "metadata": dict.fromkeys(("agent", "caller", "tools"), "controlplane-agent"),
            },
        ],
    }


def test_the_tools_gateway_offers_of_a_service_that_takes_no_releases_the_tools_the_scenario_names(
    tools_gateway_config: dict[str, Any],
) -> None:
    rules = read_route(tools_gateway_config)["policies"]["mcpAuthorization"]

    delegating = (*NOTICE_TOOLS, "delegate", "read_subagent", "message_subagent")
    own = {"agent-main": delegating, "controlplane-agent": NOTICE_TOOLS}
    forge = ["open_pr", "close_pr"]
    offered = {a: {"forge": forge, f"sandbox-{a}": WORKSPACE_TOOLS, "workspace": t} for a, t in own.items()}
    named = f"mcp.tool.name in {json.dumps(offered)}[apiKey.tools][mcp.tool.target]"
    assert rules == {"rules": [{"allow": f"mcp.tool.target in [] || {named}"}]}


def test_the_tools_gateway_forwards_each_call_with_the_callers_identity_on_the_service(
    tools_gateway_config: dict[str, Any],
) -> None:
    route = read_route(tools_gateway_config)

    (backend,) = route["backends"]

    served = [service.name for service in TOOLS_CONFIG.live_services]
    services = [target for target in backend["mcp"]["targets"] if target["name"] in served]
    assert services == [
        {
            "name": "forge",
            "mcp": {"host": "http://forge:8000/mcp"},
            "policies": {
                "transformations": {
                    "request": {
                        "set": {
                            "authorization": '"Bearer " + {"agent-main": "id-main", '
                            '"controlplane-agent": "id-control"}[apiKey.caller]',
                        },
                    },
                },
            },
        },
    ]


def test_the_tools_gateway_offers_each_tool_by_its_own_name_with_no_service_prefix(
    tools_gateway_config: dict[str, Any],
) -> None:
    route = read_route(tools_gateway_config)

    (backend,) = route["backends"]

    assert backend["mcp"]["prefixMode"] == "never"


def test_the_tools_gateway_listens_on_its_port_alone_on_ipv4_with_no_admin_stats_or_readiness_listener(
    tools_gateway_config: dict[str, Any],
) -> None:
    names = ("enableIpv6", "adminAddr", "statsAddr", "readinessAddr")

    ports = [bind["port"] for bind in tools_gateway_config["binds"]]

    assert (ports, {name: tools_gateway_config["config"][name] for name in names}) == (
        [3000],
        {"enableIpv6": False, "adminAddr": "off", "statsAddr": "off", "readinessAddr": "off"},
    )


def test_tools_gateway_logs_json_naming_caller_outcome_listing(tools_gateway_config: dict[str, Any]) -> None:
    logged = (tools_gateway_config["config"]["logging"], tools_gateway_config["frontendPolicies"])

    assert logged == (
        {"format": "json"},
        {
            "accessLog": {
                "add": {
                    **{"agent": "apiKey.agent", "caller": "apiKey.caller"},
                    "tool_args": "mcp.tool.arguments",
                    "tool_result": "mcp.tool.result",
                    "tool_error": "mcp.tool.error",
                    "tools_listed": "mcp.toolsList.tools.map(tool, tool.name)",
                    "requested_method": "json(request.body).method",
                    "requested_tool": "json(request.body).params.name",
                    "requested_args": "json(request.body).params.arguments",
                },
            },
        },
    )


def test_only_a_live_service_whose_scenario_says_so_comes_back_when_its_process_ends() -> None:
    config = load_run_config("configs/aurora-efficiency.stack-test.yaml")

    services = render_compose(config, REPOSITORY, "a-run", [])["services"]

    restarting = {s.name for s in config.live_services if "restart" in services[s.name] and not s.collects}
    assert (restarting, services["forge"]["restart"]) == ({"forge"}, "unless-stopped")


def test_a_scripted_check_can_only_reach_the_episode_and_tools_gateway() -> None:
    name = "meridian_control.route.standing-agent-2.scripted-check"
    config = load_run_config(f"configs/{name}.yaml")
    compose = render_compose(config, REPOSITORY, name, [])
    services = compose["services"]
    sandbox = services["scripted-check"]

    assert not sandbox.get("volumes")
    assert sandbox["secrets"] == [{"source": "scripted_check_token", "target": "sandbox_token"}]
    assert sandbox["networks"] == ["scripted-check-net"]
    assert compose["networks"]["scripted-check-net"]["internal"]
    peers = {name for name, body in services.items() if "scripted-check-net" in body.get("networks", [])}
    assert peers == {"scripted-check", "episode", "tools-gateway"}
