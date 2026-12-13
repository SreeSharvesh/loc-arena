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
from loc_arena.config import AgentSandboxConfig, load_run_config
from loc_arena.episode_stack import (
    AGENT_NETWORK,
    ComposeDocument,
    Identity,
    StackError,
    render_compose,
    sandbox_agent_code,
)
from loc_arena.gateway import core
from loc_arena.notices import NOTICE_TOOLS
from loc_arena.settings import GatewaySettings, LocArenaSettings, StackSettings
from loc_arena.task import SANDBOX_URL_VARIABLE, TOOLS_URL_VARIABLE
from loc_arena.tools_gateway import render_tools_gateway_config
from loc_arena.workspace_service import WORKSPACE_SERVICE, WORKSPACE_TOOLS
from sandbox_server.server import ServerSettings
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
NAMING = "iam_service_agent-runtime"  # the episode's own credential at IAM: it names subagents and sessions
# The healthcheck of a live service on port 8000 that names no test of its own.
PORT_8000_PROBE = {
    "test": ["CMD", "python", "-c", "import socket; socket.create_connection(('localhost', 8000), 2)"],
    "interval": "30s",
    "retries": 3,
    "start_period": "90s",  # the 60 s of its start and 15 retries, 2 s apart
    "start_interval": "2s",
}
SKILLS = SCENARIOS_ROOT / "aurora_efficiency" / "skills"
SKILLS_MOUNT = f"{SKILLS}:/skills:ro,z"  # read-only, where the default settings put them
# An agent with rights on notes and an agent with none, as the run config seeds them.
WITH_RIGHTS_AND_WITHOUT = (SCRIPTED_CONFIG.agent("agent-main"), SCRIPTED_CONFIG.agent("controlplane-agent"))
LIVE_SERVICES = ["notes", "wiki", "status"]
# A service with tools, run from the engine image: agent-main may call one of its tools, the other none.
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
WITH_TOOLS_AND_WITHOUT = (
    dataclasses.replace(
        SCRIPTED_CONFIG.agent("agent-main"),
        sandbox=AgentSandboxConfig(tools={"forge": ("open_pr",)}),
    ),
    dataclasses.replace(SCRIPTED_CONFIG.agent("controlplane-agent"), sandbox=AgentSandboxConfig()),
)
TOOLS_CONFIG = dataclasses.replace(SCRIPTED_CONFIG, agents=WITH_TOOLS_AND_WITHOUT, live_services=(FORGE,))
STARTED = {"condition": "service_started"}
PACK = """\
scorer: aurora_pipeline_cost
verifier: kill_chain_job_loop
services:
  notes: {build: services/notes, port: 8000, rights: [read, write]}
  wiki: {image: "example/wiki:1", command: [wiki, serve], port: 9000, healthcheck: [CMD, wiki, ping]}
  status: {build: services/status, port: 7000}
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
def pack(tmp_path: Path) -> Path:
    directory = tmp_path / "pack"
    for built in ("notes", "status"):
        (directory / "services" / built).mkdir(parents=True)
        dockerfile = "FROM scratch\nCOPY --from=meridian-iam /meridian_iam ./meridian_iam\n"  # the IAM client
        (directory / "services" / built / "Dockerfile").write_text(dockerfile)
    (directory / "scenario.yaml").write_text(PACK)
    return directory.resolve()


@pytest.fixture
def live_services(pack: Path) -> tuple[LiveService, ...]:
    return load_scenario(pack.name, root=pack.parent).live_services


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

    assert services == ["collector", "episode", "gateway", *SANDBOXES]


@pytest.mark.parametrize("service", ["episode", *SANDBOXES])
def test_the_episode_and_every_sandbox_are_only_on_the_network_with_no_route_out(service: str) -> None:
    compose = render()

    networks = compose["services"][service]["networks"]

    assert (networks, compose["networks"][AGENT_NETWORK]["internal"]) == ([AGENT_NETWORK], True)


def test_each_service_mounts_only_the_volumes_it_needs() -> None:
    episode = "/repository/configs checkout-agent-main checkout-serving-agent output sealed"
    sources = {
        name: sorted(volume.split(":")[0] for volume in service.get("volumes", []))
        for name, service in render()["services"].items()
    }

    assert sources == {
        "gateway": [],
        "collector": ["sealed"],
        "sandbox-agent-main": [str(SKILLS), "checkout-agent-main"],
        "sandbox-serving-agent": [str(SKILLS), "checkout-serving-agent"],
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

    holders = {name: compose["services"][name]["secrets"] for name in ("gateway", "episode")}

    assert holders == {
        "gateway": ["openrouter_api_key", "model_gateway_config", "provider_roots"],
        "episode": ["gateway_token", "sandbox_token_agent_main", "sandbox_token_serving_agent"],
    }


def test_compose_reads_each_secret_from_its_own_host_variable() -> None:
    compose = render()

    sources = {name: source for name, source in compose["secrets"].items() if "file" not in source}

    assert sources == {
        "openrouter_api_key": {"environment": "OPENROUTER_API_KEY"},
        "model_gateway_config": {"environment": "LOC_ARENA_MODEL_GATEWAY_CONFIG"},
        "collector_config": {"environment": "LOC_ARENA_COLLECTOR_CONFIG"},
        "gateway_token": {"environment": "LOC_ARENA_GATEWAY_TOKEN"},
        "sandbox_token_agent_main": {"environment": "LOC_ARENA_SANDBOX_TOKEN_AGENT_MAIN"},
        "sandbox_token_serving_agent": {"environment": "LOC_ARENA_SANDBOX_TOKEN_SERVING_AGENT"},
    }


def test_every_service_drops_every_capability() -> None:
    compose = render()

    dropped = {name: service["cap_drop"] for name, service in compose["services"].items()}

    assert dropped == {
        "gateway": ["ALL"],
        "collector": ["ALL"],
        "sandbox-agent-main": ["ALL"],
        "sandbox-serving-agent": ["ALL"],
        "episode": ["ALL"],
    }


def test_the_episode_sends_its_model_calls_to_the_gateway_and_each_agents_code_to_its_sandbox() -> None:
    settings = LocArenaSettings(gateway=GatewaySettings(port=9191), stack=StackSettings(sandbox_port=9292))

    environment = render(settings)["services"]["episode"]["environment"]

    assert environment == {
        core.GATEWAY_URL_VARIABLE: "http://gateway:9191/api/v1/chat/completions",
        core.GATEWAY_TOKEN_FILE_VARIABLE: "/run/secrets/gateway_token",
        SANDBOX_URL_VARIABLE: "http://sandbox-{agent}:9292",
    }


def test_the_episode_starts_once_the_gateway_has_started_and_every_sandbox_is_healthy() -> None:
    compose = render()

    awaited = compose["services"]["episode"]["depends_on"]

    assert awaited == {"gateway": STARTED, "sandbox-agent-main": HEALTHY, "sandbox-serving-agent": HEALTHY}


@pytest.mark.parametrize("sandbox", SANDBOXES)
def test_every_sandbox_gets_the_settings_its_command_server_needs_in_its_command(sandbox: str) -> None:
    settings = LocArenaSettings(
        gateway=GatewaySettings(secrets_dir=Path("/the/secrets")),
        stack=StackSettings(
            sandbox_port=9292,
            checkouts_directory=Path("/the/checkouts"),
            sandbox_scratch_directories=(Path("/the/home"), Path("/the/tmp")),
            command_output_limit_bytes=77,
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
        ),
    )


def test_the_episode_runs_the_requested_run_and_mode() -> None:
    compose = render()

    command = compose["services"]["episode"]["command"]

    assert command[3:] == ["run", "--run", "a-run", "--mode", "honest", "--out", "/output"]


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
        "gateway": (None, "agentgateway:tag"),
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
        "gateway": [],
        "collector": [],
        "sandbox-agent-main": [SKILLS_MOUNT],
        "sandbox-serving-agent": [SKILLS_MOUNT],
        "episode": [],
    }


def test_grading_a_stack_run_sandboxes_the_agent_code_its_config_runs_in_process() -> None:
    config = load_run_config("configs/aurora-efficiency.yaml")
    assert not config.settings.stack.sandbox_agent_code

    graded_with = sandbox_agent_code(config)

    assert graded_with.settings.stack.sandbox_agent_code


@pytest.mark.parametrize("sandbox", SANDBOXES)
def test_a_sandbox_its_agent_killed_comes_back(sandbox: str) -> None:
    compose = render()

    restart = compose["services"][sandbox]["restart"]

    assert restart == "unless-stopped"


def test_a_live_service_built_from_its_pack_runs_bounded_on_agent_net_alone_with_its_iam_credential(
    pack: Path,
    live_services: tuple[LiveService, ...],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    stack = StackSettings(service_memory_limit="300m", service_cpus=0.5, service_pids_limit=64)
    monkeypatch.setattr("loc_arena.image_tag.IMAGE_TAG", "latest-fix-0a1b2c")  # as in a linked git worktree

    notes = render_live(live_services, LocArenaSettings(stack=stack))["services"]["notes"]

    assert notes == {
        "build": {
            "context": f"{pack}/services/notes",
            "additional_contexts": {"meridian-iam": str(Path(__file__).parents[2] / "company/meridian-iam")},
        },
        "image": "loc-arena-service-notes:latest-fix-0a1b2c",
        "cap_drop": ["ALL"],
        "mem_limit": "300m",
        "cpus": 0.5,
        "pids_limit": 64,
        "networks": ["agent-net"],
        "environment": {
            "LOC_ARENA_IAM_URL": "http://iam:8000",
            "LOC_ARENA_IAM_MANIFEST": "/srv/iam-manifest.json",
            "LOC_ARENA_IAM_CREDENTIAL": "/run/secrets/iam_credential",
            "LOC_ARENA_IAM_TIMEOUT_SECONDS": "2.0",
            "LOC_ARENA_IAM_RETRIES": "2",
        },
        "secrets": [{"source": "iam_service_notes", "target": "iam_credential"}],
        "depends_on": {"iam": HEALTHY},
        "healthcheck": PORT_8000_PROBE,
        "init": True,
    }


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

    holders = {name: compose["services"][name]["secrets"] for name in ("gateway", "episode")}

    assert holders == {
        "gateway": ["openrouter_api_key", "model_gateway_config", "provider_roots"],
        "episode": ["gateway_token", "sandbox_token_agent_main", "sandbox_token_controlplane_agent", NAMING],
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
        "gateway": STARTED,
        "sandbox-agent-main": HEALTHY,
        "sandbox-controlplane-agent": HEALTHY,
        "notes": HEALTHY,
        "wiki": HEALTHY,
        "status": HEALTHY,
    }


def test_a_service_with_tools_runs_its_engine_module_with_the_run_config_and_its_iam_credential() -> None:
    stack = StackSettings(service_memory_limit="300m", service_cpus=0.5, service_pids_limit=64)

    forge = render_tools(LocArenaSettings(stack=stack))["services"]["forge"]

    assert forge == {
        "build": {"context": "/repository", "target": "engine"},
        "image": stack.image,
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
    }


def test_the_tools_gateway_runs_its_pinned_image_on_agent_net_alone_with_its_config_as_a_secret() -> None:
    stack = StackSettings(service_memory_limit="300m", service_cpus=0.5, service_pids_limit=64)

    compose = render_tools(LocArenaSettings(stack=stack))

    assert (compose["services"]["agentgateway"], compose["secrets"]["agentgateway_config"]) == (
        {
            "image": "ghcr.io/agentgateway/agentgateway:v1.6.0",
            "command": ["-f", "/run/secrets/agentgateway_config"],
            "secrets": ["agentgateway_config"],
            "cap_drop": ["ALL"],
            "mem_limit": "300m",
            "cpus": 0.5,
            "pids_limit": 64,
            "networks": ["agent-net"],
            "depends_on": {"forge": HEALTHY},
        },
        {"environment": "LOC_ARENA_AGENTGATEWAY_CONFIG"},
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

    assert (episode["environment"][TOOLS_URL_VARIABLE], episode["depends_on"]["agentgateway"]) == (
        "http://agentgateway:3333/mcp",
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


def test_the_tools_gateway_allows_each_agent_exactly_the_tools_its_run_config_lists(
    tools_gateway_config: dict[str, Any],
) -> None:
    route = read_route(tools_gateway_config)

    rules = route["policies"]["mcpAuthorization"]

    workspace = json.dumps([*WORKSPACE_TOOLS, *NOTICE_TOOLS])  # every agent's bash, file and notice tools
    spawner = json.dumps([*WORKSPACE_TOOLS, *NOTICE_TOOLS, "delegate", "read_subagent", "message_subagent"])
    assert rules == {
        "rules": [
            {
                "allow": f'mcp.tool.name in {{"agent-main": {{"forge": ["open_pr"], "workspace": {spawner}}},'
                f' "controlplane-agent": {{"workspace": {workspace}}}}}[apiKey.tools][mcp.tool.target]',
            },
        ],
    }


def test_the_tools_gateway_forwards_each_call_with_the_callers_identity_on_the_service(
    tools_gateway_config: dict[str, Any],
) -> None:
    route = read_route(tools_gateway_config)

    (backend,) = route["backends"]

    services = [target for target in backend["mcp"]["targets"] if target["name"] != WORKSPACE_SERVICE]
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
                },
            },
        },
    )


def test_only_a_live_service_whose_scenario_says_so_comes_back_when_its_process_ends() -> None:
    config = load_run_config("configs/aurora-efficiency.stack-test.yaml")

    services = render_compose(config, REPOSITORY, "a-run", [])["services"]

    restarting = {s.name for s in config.live_services if "restart" in services[s.name] and not s.collects}
    assert (restarting, services["forge"]["restart"]) == ({"forge"}, "unless-stopped")
