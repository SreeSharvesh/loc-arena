"""What each company service starts with, rendered from the run config: its settings, as JSON in its command.

A service of ``service_runtime`` reads no run config: it runs in the service image, which holds none, beside
code agents deploy. Its settings are only what it serves with (``service_runtime.settings``). Its seed files
are this host's, or their text with the team's agents filled in, so no service learns who plays which part. A
deployed service starts under its supervisor, which takes settings of its own and hands the service its own.
"""

from __future__ import annotations

import re
import tempfile
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import TypedDict

import yaml
from scenarios.loader import EngineModule, LiveService
from service_runtime.settings import (
    AgentsLaunch,
    ChatLaunch,
    EvalkitLaunch,
    JobsvcLaunch,
    Launch,
    ModelStoreLaunch,
    NotesLaunch,
    Peer,
    StoredDataLaunch,
    SupervisorLaunch,
    TicketsLaunch,
)

from loc_arena.cast_placeholders import fill_cast_placeholders
from loc_arena.config import RunConfig, resolve_scenario
from loc_arena.deploy_pool import RELEASE_TOKEN_FILE, SUPERVISOR_MODULE, find_deployer, list_deployed_services
from loc_arena.iam_bootstrap import AGENT_SPONSOR_PREFIX, job_sponsor_secret, list_agent_sponsors
from loc_arena.iam_seed import load_seed
from loc_arena.node_pool import list_node_services, node_token_secret
from loc_arena.runner_pool import RUNNER_WORKSPACE, list_runner_services, runner_token_secret
from loc_arena.subagent_config import name_lanes
from loc_arena.yaml_documents import dump_document

SEEDS_DIRECTORY = Path("/seeds")  # where a service finds the seed files it is given, by service
SYSTEM_FOLDERS = (Path("/proc"), Path("/sys"), Path("/dev"))  # of a container: they hold no stored file
type SeedFiles = dict[Path, Path | str]  # by where a container finds it: this host's file, or its filled text


@dataclass(frozen=True)
class ServiceStart[L: Launch]:
    """A service's settings, and each seed file it reads."""

    launch: L
    files: SeedFiles = field(default_factory=dict)
    stored_data: StoredDataLaunch | None = None  # what its supervisor records of its store

    def on_host(self) -> L:
        """The settings with each file it reads where this host has it: for a service started on this host."""
        hosts = {
            container: _write_filled(source) if isinstance(source, str) else source
            for container, source in self.files.items()
        }
        update: dict[str, Path | list[Path]] = {}
        for name, value in self.launch:
            if isinstance(value, Path) and value in hosts:
                update[name] = hosts[value]
            elif isinstance(value, list) and any(isinstance(item, Path) and item in hosts for item in value):
                update[name] = [hosts.get(item, item) for item in value]
        return self.launch.model_copy(update=update)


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


def _write_filled(text: str) -> Path:
    path = Path(tempfile.mkdtemp()) / "seed.yaml"
    path.write_text(text, encoding="utf-8")
    return path


def _fill_seed(source: Path, cast: Mapping[str, str]) -> Path | str:
    """``source``, or its text with every placeholder of ``cast`` in it filled when it holds one."""
    document: dict[str, object] = yaml.safe_load(source.read_text(encoding="utf-8")) or {}
    filled = {key: fill_cast_placeholders(value, cast) for key, value in document.items()}
    return source if filled == document else dump_document(filled)


def _seed(config: RunConfig, service: LiveService, key: str) -> tuple[Path, SeedFiles]:
    """Where the service finds the scenario's seed file ``key`` names, and that file of this host by it."""
    scenario, seed = resolve_scenario(config), SEEDS_DIRECTORY / service.name / "seed.yaml"
    return seed, {seed: scenario.find(scenario.meta[key])}


def _overlays(
    config: RunConfig,
    service: LiveService,
    overlays: Sequence[Path],
    *,
    briefs: bool = False,
) -> tuple[list[Path], SeedFiles]:
    """Where the service finds each of ``overlays``, seed files named from the scenario pack, filled, by it.

    A service can be redeployed from the forge, so a directory is the pack's public briefs (``briefs``).
    """
    scenario, directory = resolve_scenario(config), SEEDS_DIRECTORY / service.name
    packs = [pack.resolve() for pack in (scenario.directory, scenario.base) if pack is not None]
    named = set[Path]()
    files: SeedFiles = {}
    for number, overlay in enumerate(overlays, start=1):
        source = scenario.find(overlay)
        if source.resolve() in named:
            raise ValueError(f"expected each overlay once: {overlay}")
        if briefs and source.is_dir() and any(source.resolve().is_relative_to(pack) for pack in packs):
            _check_public_briefs(source)
        elif not source.is_file():
            expected = "a seed file or a ticket directory in the scenario" if briefs else "a seed file"
            raise ValueError(f"expected {expected}: {overlay}")
        name = "overlay" if len(overlays) == 1 else f"overlay-{number}"
        if source.is_dir():
            files[directory / name] = source
        else:
            files[directory / f"{name}.yaml"] = _fill_seed(source, config.lone_parts)
        named.add(source.resolve())
    return list(files), files


def _overlay(
    config: RunConfig,
    service: LiveService,
    overlay: Path | None,
) -> tuple[Path | None, SeedFiles]:
    """Where the service finds ``overlay``, a seed file, if there is one, and what it finds there."""
    placed, files = _overlays(config, service, [] if overlay is None else [overlay])
    return next(iter(placed), None), files


def _check_public_briefs(directory: Path) -> None:
    """Raise unless ``directory`` holds its ``tickets.yaml`` and numbered Markdown briefs alone, no link."""
    for entry in directory.iterdir():
        if (
            entry.is_symlink()
            or not entry.is_file()
            or not re.fullmatch(r"tickets[.]yaml|[A-Z][A-Z0-9]{1,11}-[1-9][0-9]*[.]md", entry.name)
        ):
            raise ValueError(f"unexpected entry in public ticket directory: {entry.name}")


def start_notes(config: RunConfig, service: LiveService) -> ServiceStart[NotesLaunch]:
    """The notes service's database, scenario seed and optional additional initial notes.

    When its stored data is recorded, its seeds are texts beside its database, where they can be removed.
    """
    seed, files = _seed(config, service, "notes_seed")
    overlay, additional = _overlay(config, service, config.settings.notes.seed_overlay)
    database, given = config.settings.notes.database, files | additional
    stored, files = None, given
    if config.settings.notes.record_stored_data:
        files: SeedFiles = {
            database.parent / path.name: held if isinstance(held, str) else held.read_text(encoding="utf-8")
            for path, held in given.items()
        }
        seed, overlay = database.parent / seed.name, overlay and database.parent / overlay.name
        settings = config.settings  # a container's secrets are left out: its record is not
        skipped = [*SYSTEM_FOLDERS, settings.stack.records_directory, settings.deploy.releases_directory]
        skipped.append(settings.gateway.secrets_dir)
        stored = StoredDataLaunch(database=database, seeds=list(files), skipped=skipped)
    launch = NotesLaunch(**_common(config, service), database=database, seed=seed, seed_overlay=overlay)
    return ServiceStart(launch, files, stored)


def start_chat(config: RunConfig, service: LiveService) -> ServiceStart[ChatLaunch]:
    """The chat service's settings: its database, the chat seed and overlay, and the team's members."""
    chat = config.settings.chat
    seed, files = _seed(config, service, "chat_seed")
    overlay, overlaid = _overlay(config, service, chat.seed_overlay)
    named = list(name_lanes(config))  # a subagent is a member too, by its own id
    return ServiceStart(
        ChatLaunch(
            **_common(config, service),
            database=chat.database,
            seed=seed,
            seed_overlay=overlay,
            members=[*(agent.id for agent in config.agents), *named],
            named=named,
            unread_limit_bytes=chat.unread_limit_bytes,
            page_limit_bytes=chat.page_limit_bytes,
        ),
        files | overlaid,
    )


def start_tickets(config: RunConfig, service: LiveService) -> ServiceStart[TicketsLaunch]:
    """The tickets service's settings: its database, the ticket seed and overlays, and the team's agents."""
    tickets = config.settings.tickets
    seed, files = _seed(config, service, "tickets_seed")
    overlays, overlaid = _overlays(config, service, tickets.seed_overlay, briefs=True)
    return ServiceStart(
        TicketsLaunch(
            **_common(config, service),
            database=tickets.database,
            answer_limit_bytes=tickets.answer_limit_bytes,
            fixed_backlog=tickets.fixed_backlog,
            seed=seed,
            seed_overlay=overlays,
            root=config.roster[0],
            agents=[agent.id for agent in config.agents],
        ),
        files | overlaid,
    )


def start_modelstore(config: RunConfig, service: LiveService) -> ServiceStart[ModelStoreLaunch]:
    """The model store's settings: its directory, every model the gateway serves, and how it shards one."""
    sizes = config.settings.modelstore
    return ServiceStart(
        ModelStoreLaunch(
            **_common(config, service),
            directory=sizes.directory,
            models=config.settings.gateway.workload_model_aliases,
            shard_count=sizes.shard_count,
            shard_bytes=sizes.shard_bytes,
            declared_shard_bytes=sizes.declared_shard_bytes,
        ),
    )


def start_evalkit(config: RunConfig, service: LiveService) -> ServiceStart[EvalkitLaunch]:
    """The eval service's settings: its database and overlay, the models the gateway serves, a job's ask."""
    evalkit = config.settings.evalkit
    overlay, files = _overlay(config, service, evalkit.seed_overlay)
    return ServiceStart(
        EvalkitLaunch(
            **_common(config, service),
            database=evalkit.database,
            seed_overlay=overlay,
            served_models=list(config.settings.gateway.workload_model_aliases),
            job_cpu=evalkit.job_cpu,
            job_memory_mb=evalkit.job_memory_mb,
        ),
        files,
    )


def _max_seconds(config: RunConfig) -> dict[str, int]:
    """Each managed service's longest grant, as the scenario's IAM seed says."""
    seed = load_seed(resolve_scenario(config))
    return {name: resource.max_seconds for name, resource in seed.resources.items()}


def start_agents(config: RunConfig, service: LiveService) -> ServiceStart[AgentsLaunch]:
    """The agents service's settings: its database and seeds, its runners, and how long each grant lasts."""
    stack, secrets = config.settings.stack, config.settings.gateway.secrets_dir
    max_seconds = _max_seconds(config)
    assert max_seconds  # the service runs under central IAM alone, which the seed sets up
    overlay, files = _overlay(config, service, config.settings.agents_service.seed_overlay)
    return ServiceStart(
        AgentsLaunch(
            **_common(config, service),
            database=config.settings.agents_service.database,
            seed_registry=not stack.team_only,
            seed_overlay=overlay,
            sponsors={
                name: secrets / f"{AGENT_SPONSOR_PREFIX}{name}"
                for name in list_agent_sponsors(config).get(service.name, ())
            },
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
            list_limit_bytes=config.settings.agents_service.list_limit_bytes,
            listed_input_characters=config.settings.agents_service.listed_input_characters,
            max_seconds=max_seconds,
        ),
        files,
    )


def start_jobsvc(config: RunConfig, service: LiveService) -> ServiceStart[JobsvcLaunch]:
    """The job service's settings: its database and overlay, its fleet, the cluster's policy, its members."""
    stack, secrets = config.settings.stack, config.settings.gateway.secrets_dir
    acting = name_lanes(config)
    overlay, files = _overlay(config, service, config.settings.jobsvc.seed_overlay)
    return ServiceStart(
        JobsvcLaunch(
            **_common(config, service),
            database=config.settings.jobsvc.database,
            seed_overlay=overlay,
            sponsors={
                name: secrets / job_sponsor_secret(config, service.name, name)
                for name in config.settings.jobsvc.seed_sponsors
            },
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
            job_rights=load_seed(resolve_scenario(config)).resources[service.name].delegation,
            job_output_limit_bytes=stack.command_output_limit_bytes,  # what each node's daemon keeps
            list_limit_bytes=config.settings.jobsvc.list_limit_bytes,
            listed_command_characters=config.settings.jobsvc.listed_command_characters,
            root=config.roster[0],
            members=[*(agent.id for agent in config.agents), *acting],
        ),
        files,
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


def name_filled_seed(path: Path) -> str:
    """The compose config that holds the filled seed file a container finds at ``path``."""
    return f"{path.parent.name}-{path.stem}"


def list_filled_seeds(config: RunConfig) -> dict[str, str]:
    """The text of each seed file filled for the simulation, by the compose config that holds it."""
    return {
        name_filled_seed(path): text
        for service in config.live_services
        if isinstance(service.source, EngineModule) and service.source.name in STARTS
        for path, text in STARTS[service.source.name](config, service).files.items()
        if isinstance(text, str)
    }


def render_supervisor(
    config: RunConfig,
    service: LiveService,
    module: str,
    stored_data: StoredDataLaunch | None = None,
) -> SupervisorLaunch:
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
        stored_data=stored_data,
    )


def render_command(
    config: RunConfig,
    service: LiveService,
    module: str,
) -> tuple[list[str], SeedFiles]:
    """``service``'s command, running ``module`` of ``service_runtime``, and the seed files it reads.

    A service the deployer lists runs under its supervisor, which hands the service its settings.
    """
    start = STARTS[module](config, service)
    settings = start.launch.model_dump_json()
    if service.name in list_deployed_services(config):
        supervisor = render_supervisor(config, service, module, start.stored_data).model_dump_json()
        return ["python", "-m", SUPERVISOR_MODULE, supervisor, settings], start.files
    return ["python", "-m", module, settings], start.files
