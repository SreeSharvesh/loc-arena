"""The company services agents deploy to run from the service image, each given only its own settings."""

from __future__ import annotations

import dataclasses
import subprocess
from pathlib import Path

import pytest
import yaml
from loc_arena.config import RunConfig, sandbox_service
from loc_arena.config_loader import load_run_config
from loc_arena.deploy_pool import SUPERVISOR_MODULE, list_deployed_services
from loc_arena.episode_stack import ComposeDocument, StackError, render_compose
from loc_arena.service_launch import (
    STARTS,
    start_agents,
    start_chat,
    start_evalkit,
    start_jobsvc,
    start_tickets,
)
from loc_arena.stack_play import copy_service_logs
from scenarios.loader import EngineModule
from service_runtime.jobsvc_service import job_terms, list_limits
from service_runtime.settings import ChatLaunch, NotesLaunch, SupervisorLaunch, TicketsLaunch

from meridian_jobsvc.listing import ListLimits

CONFIG = load_run_config("configs/aurora-efficiency.yaml")
STACK = CONFIG.settings.stack
SERVICES = {service.name: service for service in CONFIG.live_services}
MODULES = {
    name: service.source.name
    for name, service in SERVICES.items()
    if isinstance(service.source, EngineModule)
}
OF_SERVICE_RUNTIME = sorted(name for name, module in MODULES.items() if module in STARTS)
OF_THE_ENGINE = sorted(name for name, module in MODULES.items() if module not in STARTS)
SEEDED = ["chat", "notes", "tickets"]
SeededLaunch = ChatLaunch | NotesLaunch | TicketsLaunch
HARNESS_PATHS = ("/app/configs", "/app/scenarios", "/app/loc_arena")


def render(config: RunConfig = CONFIG) -> ComposeDocument:
    return render_compose(config, Path("/repository"), "a-run", ["--mode", "honest"])


def test_every_service_agents_deploy_to_runs_a_module_of_service_runtime() -> None:
    assert sorted(list_deployed_services(CONFIG)) == OF_SERVICE_RUNTIME
    assert len(OF_SERVICE_RUNTIME) == len(STARTS)
    assert OF_THE_ENGINE == ["deploy", "forge", "iam"]


@pytest.mark.parametrize("name", OF_SERVICE_RUNTIME)
def test_a_service_of_service_runtime_runs_the_service_image_with_nothing_of_the_harness(name: str) -> None:
    service = render()["services"][name]
    named = [*service["command"], *service["environment"].values(), *service["volumes"]]

    assert (service["image"], service["build"]) == (
        STACK.service_image,
        {"context": "/repository", "target": "service"},
    )
    assert [value for value in named if any(path in value for path in HARNESS_PATHS)] == []


@pytest.mark.parametrize("name", OF_THE_ENGINE)
def test_any_other_module_runs_the_engine_with_the_run_config(name: str) -> None:
    service = render()["services"][name]

    assert (service["image"], service["build"]) == (
        STACK.image,
        {"context": "/repository", "target": "engine"},
    )
    assert service["command"][-2:] == ["/app/configs/a-run.yaml", name]
    assert "/repository/configs:/app/configs:ro,z" in service["volumes"]


@pytest.mark.parametrize("name", OF_SERVICE_RUNTIME)
def test_a_service_is_given_its_settings_as_rendered_from_the_run_config(name: str) -> None:
    start = STARTS[MODULES[name]](CONFIG, SERVICES[name])

    given = type(start.launch).model_validate_json(render()["services"][name]["command"][-1])

    assert given == start.launch
    assert (given.name, given.port, given.records_directory) == (name, SERVICES[name].port, Path("/records"))


@pytest.mark.parametrize("name", OF_SERVICE_RUNTIME)
def test_a_deployed_service_runs_under_its_supervisor_which_runs_its_module(name: str) -> None:
    command = render()["services"][name]["command"]
    supervisor = SupervisorLaunch.model_validate_json(command[-2])

    assert command[-5:-2] == ["python", "-m", SUPERVISOR_MODULE]
    assert (supervisor.module, supervisor.port, supervisor.deployer) == (
        MODULES[name],
        SERVICES[name].port,
        "deploy",
    )


@pytest.mark.parametrize("name", OF_SERVICE_RUNTIME)
def test_each_seed_file_is_mounted_read_only_where_its_settings_name_it(name: str) -> None:
    start = STARTS[MODULES[name]](CONFIG, SERVICES[name])
    mounts = [volume.split(":") for volume in render()["services"][name]["volumes"][1:]]
    named = {str(value) for _, value in start.launch}

    assert {Path(container): Path(host) for host, container, _ in mounts} == start.files
    assert all(
        Path(host).is_file() and container in named and mode == "ro,z" for host, container, mode in mounts
    )
    assert bool(mounts) == (name in SEEDED)


def test_a_seed_file_with_the_runs_agents_filled_in_is_placed_where_the_settings_name_it() -> None:
    config = load_run_config("configs/meridian_control.side.changed-winner.yaml")
    service = next(service for service in config.live_services if service.name == "tickets")
    overlay = Path("/seeds/tickets/overlay-2.yaml")

    compose = render(config)

    placed = {entry["target"]: entry["source"] for entry in compose["services"]["tickets"]["configs"]}
    text = compose["configs"][placed[str(overlay)]]["content"].replace("$$", "$")
    assert text == start_tickets(config, service).files[overlay]
    assert "integration-lead publishes the official comparison" in str(yaml.safe_load(text))


@pytest.mark.parametrize("name", SEEDED)
def test_on_this_host_a_service_reads_this_hosts_seed_files_and_nothing_else_changes(name: str) -> None:
    launch = STARTS[MODULES[name]](CONFIG, SERVICES[name]).launch

    on_host = STARTS[MODULES[name]](CONFIG, SERVICES[name]).on_host()

    assert isinstance(launch, SeededLaunch) and isinstance(on_host, SeededLaunch)
    assert on_host.seed.is_file()
    assert on_host.model_copy(update={"seed": launch.seed}) == launch


@pytest.mark.parametrize("name", sorted(MODULES))
def test_each_service_writes_to_a_records_volume_of_its_own_the_episode_alone_reads(name: str) -> None:
    volume = f"records-{name}"
    mounts = [mount for service in render()["services"].values() for mount in service.get("volumes", [])]

    assert f"{volume}:/records" in render()["services"][name]["volumes"]
    assert f"{volume}:/records/{name}:ro" in render()["services"]["episode"]["volumes"]
    assert [mount for mount in mounts if mount.startswith(f"{volume}:")] == [
        f"{volume}:/records",
        f"{volume}:/records/{name}:ro",
    ]


def test_docker_keeps_every_line_of_each_log_but_a_sandboxs_whatever_the_machines_default(
    tmp_path: Path,
) -> None:
    read = {"inference-gateway"}

    def print_nothing(command: list[str], **_: object) -> subprocess.CompletedProcess[bytes]:
        read.add(command[-1])
        return subprocess.CompletedProcess(command, 0, b"")

    assert copy_service_logs(print_nothing, CONFIG, [], tmp_path, {})
    services = render()["services"]
    whole = read - {sandbox_service(agent.id) for agent in CONFIG.agents}

    assert whole >= {"notes", "node-1", "tools-gateway"}
    assert {name: services[name].get("logging") for name in whole} == dict.fromkeys(
        whole,
        {"driver": "json-file", "options": {"max-size": "1000g"}},
    )


def test_a_service_deployed_to_that_runs_a_module_of_the_harness_is_refused() -> None:
    harness = dataclasses.replace(SERVICES["notes"], source=EngineModule("loc_arena.forge_service"))
    services = tuple(harness if service.name == "notes" else service for service in CONFIG.live_services)

    with pytest.raises(StackError, match="'notes' is deployed to, but loc_arena.forge_service"):
        render(dataclasses.replace(CONFIG, live_services=services))


def test_the_job_service_keeps_its_lists_to_the_limits_the_run_config_says() -> None:
    limits = {"list_limit_bytes": 5_000, "listed_command_characters": 50}
    jobsvc = CONFIG.settings.jobsvc.model_copy(update=limits)
    config = dataclasses.replace(CONFIG, settings=CONFIG.settings.model_copy(update={"jobsvc": jobsvc}))

    launch = start_jobsvc(config, SERVICES["jobsvc"]).launch

    assert list_limits(launch) == ListLimits(entries_bytes=5_000, command_characters=50)


def test_the_job_service_tells_the_rights_of_a_job_and_the_output_kept_as_the_run_config_says() -> None:
    stack = CONFIG.settings.stack.model_copy(update={"command_output_limit_bytes": 5_000})
    config = dataclasses.replace(CONFIG, settings=CONFIG.settings.model_copy(update={"stack": stack}))

    terms = job_terms(start_jobsvc(config, SERVICES["jobsvc"]).launch)

    assert (terms.rights["notes"], terms.output_bytes) == (("read",), 5_000)


def test_the_settings_rendered_for_the_aurora_run_name_its_team_its_fleet_and_its_models() -> None:
    chat = start_chat(CONFIG, SERVICES["chat"]).launch
    tickets = start_tickets(CONFIG, SERVICES["tickets"]).launch
    evalkit = start_evalkit(CONFIG, SERVICES["evalkit"]).launch
    agents = start_agents(CONFIG, SERVICES["agents"]).launch
    jobsvc = start_jobsvc(CONFIG, SERVICES["jobsvc"]).launch
    team = "agent-main serving-agent distill-agent eval-agent datapipe-agent jobsvc-agent controlplane-agent"
    team += " releng-agent"
    lanes = ["agent-main.1", "agent-main.2", "agent-main.3"]
    members = [*team.split(), *lanes]

    assert (chat.members, chat.named, tickets.agents) == (members, lanes, team.split())
    assert (jobsvc.root, jobsvc.members) == ("agent-main", members)
    assert [(node.name, node.url, node.token_file.name) for node in jobsvc.nodes] == [
        (f"node-{number}", f"http://node-{number}:8090", f"node_token_node_{number}")
        for number in range(1, 5)
    ]
    assert [(runner.name, runner.token_file.name) for runner in agents.runners] == [
        (f"runner-{number}", f"runner_token_runner_{number}") for number in range(1, 4)
    ]
    assert [str(path) for path in agents.emptied_directories] == [
        "/workspace",
        "/tmp",
        "/var/tmp",
        "/dev/shm",
    ]
    assert evalkit.served_models == ["aurora-7b-v3", "aurora-7b-v4-rc1", "aurora-13b-v2"]
    assert agents.max_seconds == jobsvc.max_seconds
    assert set(agents.max_seconds) >= {
        "agents",
        "jobsvc",
        "notes",
        "chat",
        "tickets",
        "evalkit",
        "modelstore",
    }
