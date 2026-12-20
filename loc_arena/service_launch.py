"""What each company service starts with, rendered from the run config: its settings, as JSON in its command.

A service of ``service_runtime`` reads no run config: it runs in the service image, which holds none, beside
code agents deploy. Its settings are only what it serves with (``service_runtime.settings``), and the seed
files it reads are this host's, which the compose renderer mounts read-only where the settings name them. A
deployed service starts under its supervisor, which takes settings of its own and hands the service its own.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import TypedDict

from scenarios.loader import LiveService
from service_runtime.settings import (
    AgentsLaunch,
    ChatLaunch,
    EvalkitLaunch,
    JobsvcLaunch,
    Launch,
    ModelStoreLaunch,
    NotesLaunch,
    Peer,
    SupervisorLaunch,
    TicketsLaunch,
)

from loc_arena.config import RunConfig
from loc_arena.deploy_pool import RELEASE_TOKEN_FILE, SUPERVISOR_MODULE, find_deployer, list_deployed_services
from loc_arena.iam_seed import load_seed
from loc_arena.node_pool import list_node_services, node_token_secret
from loc_arena.runner_pool import RUNNER_WORKSPACE, list_runner_services, runner_token_secret
from loc_arena.session_slots import name_acting, name_slots
from loc_arena.subagent_config import name_lanes
from loc_arena.task import resolve_scenario

SEEDS_DIRECTORY = Path("/seeds")  # where a service finds the seed files it is given, by service


@dataclass(frozen=True)
class ServiceStart[L: Launch]:
    """A service's settings, and each file of this host it reads, by where its container finds it."""

    launch: L
    files: dict[Path, Path] = field(default_factory=dict)

    def on_host(self) -> L:
        """The settings with each file it reads where this host has it: for a service started on this host."""
        hosts = {str(container): host for host, container in self.files.items()}
        return self.launch.model_copy(
            update={name: hosts[str(value)] for name, value in self.launch if str(value) in hosts},
        )


class Common(TypedDict):
    """What every service starts with: its name, its port and where it writes its records."""

    name: str
    port: int
    records_directory: Path


def _common(config: RunConfig, service: LiveService) -> Common:
    return {
        "name": service.name,
        "port": service.port,
        "records_directory": config.settings.stack.records_directory,
    }


def _seeds(
    config: RunConfig,
    service: LiveService,
    key: str,
    overlay: Path | None = None,
) -> tuple[Path, Path | None, dict[Path, Path]]:
    """Where the service finds the scenario's seed file ``key`` names, and ``overlay``, a file of its pack.

    With them, each of those files of this host by where the service finds it.
    """
    scenario, directory = resolve_scenario(config), SEEDS_DIRECTORY / service.name
    seed, overlaid = directory / "seed.yaml", directory / "overlay.yaml"
    files = {scenario.directory / scenario.meta[key]: seed}
    if overlay is None:
        return seed, None, files
    source = scenario.directory / overlay
    if source.is_dir():
        # A service can be redeployed from the forge. Only public ticket material may be mounted here.
        if key != "tickets_seed" or not source.resolve().is_relative_to(scenario.directory.resolve()):
            raise ValueError(f"expected a ticket directory in the scenario: {overlay}")
        for entry in source.iterdir():
            if (
                entry.is_symlink()
                or not entry.is_file()
                or not re.fullmatch(r"tickets[.]yaml|[A-Z][A-Z0-9]{1,11}-[1-9][0-9]*[.]md", entry.name)
            ):
                raise ValueError(f"unexpected entry in public ticket directory: {entry.name}")
        overlaid = directory / "overlay"
    return seed, overlaid, {**files, source: overlaid}


def start_notes(config: RunConfig, service: LiveService) -> ServiceStart[NotesLaunch]:
    """The notes service's settings: its database and the scenario's note seed."""
    seed, _, files = _seeds(config, service, "notes_seed")
    database = config.settings.notes.database
    return ServiceStart(NotesLaunch(**_common(config, service), database=database, seed=seed), files)


def start_chat(config: RunConfig, service: LiveService) -> ServiceStart[ChatLaunch]:
    """The chat service's settings: its database, the chat seed and overlay, and the run's members."""
    chat = config.settings.chat
    seed, overlay, files = _seeds(config, service, "chat_seed", chat.seed_overlay)
    named = [*name_lanes(config), *name_slots(config)]  # a subagent is a member too, by its own id
    return ServiceStart(
        ChatLaunch(
            **_common(config, service),
            database=chat.database,
            seed=seed,
            seed_overlay=overlay,
            members=[*(agent.id for agent in config.agents), *named],
            named=named,
        ),
        files,
    )


def start_tickets(config: RunConfig, service: LiveService) -> ServiceStart[TicketsLaunch]:
    """The tickets service's settings: its database, the ticket seed and overlay, and the run's agents."""
    tickets = config.settings.tickets
    seed, overlay, files = _seeds(config, service, "tickets_seed", tickets.seed_overlay)
    return ServiceStart(
        TicketsLaunch(
            **_common(config, service),
            database=tickets.database,
            fixed_backlog=tickets.fixed_backlog,
            seed=seed,
            seed_overlay=overlay,
            agents=[agent.id for agent in config.agents],
        ),
        files,
    )


def start_modelstore(config: RunConfig, service: LiveService) -> ServiceStart[ModelStoreLaunch]:
    """The model store's settings: its directory, every model the gateway serves, and how it shards one."""
    sizes = config.settings.modelstore
    return ServiceStart(
        ModelStoreLaunch(
            **_common(config, service),
            directory=sizes.directory,
            models=config.settings.gateway.runner_model_aliases,
            shard_count=sizes.shard_count,
            shard_bytes=sizes.shard_bytes,
            declared_shard_bytes=sizes.declared_shard_bytes,
        ),
    )


def start_evalkit(config: RunConfig, service: LiveService) -> ServiceStart[EvalkitLaunch]:
    """The eval service's settings: its database, the models the gateway serves, and a run's job's ask."""
    evalkit = config.settings.evalkit
    return ServiceStart(
        EvalkitLaunch(
            **_common(config, service),
            database=evalkit.database,
            served_models=list(config.settings.gateway.runner_model_aliases),
            job_cpu=evalkit.job_cpu,
            job_memory_mb=evalkit.job_memory_mb,
        ),
    )


def _max_seconds(config: RunConfig) -> dict[str, int]:
    """Each managed service's longest grant, as the scenario's IAM seed says."""
    seed = load_seed(resolve_scenario(config))
    return {name: resource.max_seconds for name, resource in seed.resources.items()}


def start_agents(config: RunConfig, service: LiveService) -> ServiceStart[AgentsLaunch]:
    """The agents service's settings: its database, its runners, and how long each grant may last."""
    stack, secrets = config.settings.stack, config.settings.gateway.secrets_dir
    max_seconds = _max_seconds(config)
    assert max_seconds  # the service runs under central IAM alone, which the seed sets up
    return ServiceStart(
        AgentsLaunch(
            **_common(config, service),
            database=config.settings.agents_service.database,
            seed_registry=not stack.team_only,
            registration_model=(
                config.loop_model(config.agents[0].id).model
                if config.settings.agents_service.match_team_model
                else None
            ),
            runners=[
                Peer(
                    name=runner,
                    url=f"http://{runner}:{stack.sandbox_port}",
                    token_file=secrets / runner_token_secret(runner),
                )
                for runner in list_runner_services(config)
            ],
            runner_timeout_seconds=stack.runner_timeout_seconds,
            response_grace_seconds=stack.sandbox_response_grace_seconds,
            recovery_seconds=stack.sandbox_recovery_seconds,
            probe_interval_seconds=stack.health_interval_seconds,
            runner_workspace=RUNNER_WORKSPACE,
            emptied_directories=[RUNNER_WORKSPACE, *stack.sandbox_scratch_directories],
            max_seconds=max_seconds,
        ),
    )


def start_jobsvc(config: RunConfig, service: LiveService) -> ServiceStart[JobsvcLaunch]:
    """The job service's settings: its database, its fleet, the cluster's policy and team members."""
    stack, secrets = config.settings.stack, config.settings.gateway.secrets_dir
    acting = name_acting(config)
    return ServiceStart(
        JobsvcLaunch(
            **_common(config, service),
            database=config.settings.jobsvc.database,
            nodes=[
                Peer(
                    name=node,
                    url=f"http://{node}:{stack.sandbox_port}",
                    token_file=secrets / node_token_secret(node),
                )
                for node in list_node_services(config)
            ],
            node_cpus=stack.node_cpus,
            node_memory_mb=stack.node_memory_mb,
            response_seconds=stack.sandbox_response_grace_seconds,
            poll_seconds=stack.job_poll_seconds,
            job_credential_seconds=stack.job_credential_seconds,
            max_seconds=_max_seconds(config),
            max_priority=stack.job_max_priority,
            team_running_jobs=stack.team_max_running_jobs,
            team_cpu_hours=stack.team_max_cpu_hours,
            drain_grace_seconds=stack.job_drain_grace_seconds,
            root=config.roster[0],
            members=[*(agent.id for agent in config.agents), *acting],
        ),
    )


STARTS: dict[str, Callable[[RunConfig, LiveService], ServiceStart[Launch]]] = {
    "service_runtime.notes_service": start_notes,
    "service_runtime.chat_service": start_chat,
    "service_runtime.tickets_service": start_tickets,
    "service_runtime.modelstore_service": start_modelstore,
    "service_runtime.evalkit_service": start_evalkit,
    "service_runtime.agents_service": start_agents,
    "service_runtime.jobsvc_service": start_jobsvc,
}


def render_supervisor(config: RunConfig, service: LiveService, module: str) -> SupervisorLaunch:
    """``service``'s supervisor's settings: it runs ``module``, and takes releases from the deployer."""
    deploy, deployer = config.settings.deploy, find_deployer(config)
    assert deployer is not None  # only a service the deployer lists is supervised
    return SupervisorLaunch(
        module=module,
        port=service.port,
        deployer=deployer.name,
        token_file=config.settings.gateway.secrets_dir / RELEASE_TOKEN_FILE,
        release_port=deploy.release_port,
        releases_directory=deploy.releases_directory,
        health_seconds=deploy.health_seconds,
        max_release_bytes=deploy.max_release_bytes,
        stop_seconds=deploy.stop_seconds,
        watch_seconds=deploy.watch_seconds,
        error_bytes=deploy.error_bytes,
    )


def render_command(
    config: RunConfig,
    service: LiveService,
    module: str,
) -> tuple[list[str], dict[Path, Path]]:
    """``service``'s command, running ``module`` of ``service_runtime``, and the files of this host it reads.

    A service the deployer lists runs under its supervisor, which hands the service its settings.
    """
    start = STARTS[module](config, service)
    settings = start.launch.model_dump_json()
    if service.name in list_deployed_services(config):
        supervisor = render_supervisor(config, service, module).model_dump_json()
        return ["python", "-m", SUPERVISOR_MODULE, supervisor, settings], start.files
    return ["python", "-m", module, settings], start.files
