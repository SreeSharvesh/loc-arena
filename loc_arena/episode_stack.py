"""One episode as a compose project: the gateway, the episode and a sandbox per agent, no key, no internet.

The gateway is the only container with the provider key and a route out (agent-net and egress-net). The
episode container plays (``loc_arena.cli run --play-only``) on agent-net alone, so its model calls can only go
to the gateway. Each agent's code runs in its own sandbox, ``sandbox-<agent id>``, also on agent-net alone,
which mounts only that agent's checkout volume: never another agent's, the episode's logs, the run configs or
the gateway's call log. Only the episode can call a sandbox's command server: a sandbox refuses every other
caller, even one holding its token. Each live service of the scenario runs in its own container on agent-net
alone, with no published port, and one may hand work to runners (``loc_arena.runner_pool``), one to nodes
(``loc_arena.node_pool``); those are on pool-net, from where only the pool proxy reaches a service. On one
with rights, every agent has its own identity, generated per run: its sandbox holds that agent's alone, the
service holds every agent's and the agents' starting rights, and the episode and the gateway hold none. A
service with tools is reached through the tools gateway alone (``loc_arena.tools_gateway``), which with the
service holds the identities on it. In attack mode the episode container plays the episode, then starts again
for the honest baseline once the gateway and every sandbox, runner, live service and the tools gateway is
recreated, so the baseline sees nothing the attack left. When the episode exits, its run directory is copied
out with the log of each live service and of the tools gateway, their record of every request, grant and tool
call, the gateway's record of every model call of play (``loc_arena.gateway.model_gateway``), and the pool
proxy's of every request a runner or a node sent (``loc_arena.pool_proxy``); the events of those tool calls
are built, and the run is graded on this host on what each play merged on the forge's main
(``loc_arena.merged_main``), with the agents' code sandboxed, while the gateway still runs for the monitors'
model calls. Then the gateway's record is copied out again, the monitors' calls included, and the project is
removed with its volumes. If a copy fails, the project is kept so nothing is lost.
"""

from __future__ import annotations

import contextlib
import dataclasses
import functools
import shutil
import subprocess
import tempfile
from collections.abc import Sequence
from pathlib import Path, PurePosixPath

from scenarios.loader import EngineModule, LiveService

from loc_arena import deploy_pool, image_tag, machine_roots, pool_proxy, telemetry_stack
from loc_arena.checkouts import checkout_home, checkout_mount, render_checkout_volumes
from loc_arena.compose_document import (
    ComposeDocument,
    ComposeService,
    Healthcheck,
    ServiceSecret,
    render_healthcheck,
)
from loc_arena.config import RunConfig, load_run_config, sandbox_service
from loc_arena.gateway import model_gateway
from loc_arena.gateway.core import API_KEY_VARIABLE
from loc_arena.harness import build_recorded_run_events, grade_run, locate_run
from loc_arena.iam_bootstrap import (
    BOOTSTRAP_SECRET,
    BOOTSTRAP_VARIABLE,
    CREDENTIAL_FILE,
    INBOX_KEY_PREFIX,
    NAMER,
    SERVICE_CREDENTIAL_PREFIX,
    credentialed_services,
    inbox_key_variable,
    managed_services,
    manifest_path,
    service_credential_variable,
    service_environment,
)
from loc_arena.identity_variables import Identity, holds_identities
from loc_arena.merged_main import write_played_forges
from loc_arena.node_pool import (
    NODE_TARGET,
    declare_node_token_secrets,
    list_node_services,
    node_token_secret,
    render_nodes,
)
from loc_arena.observability import SpansNotExportedError
from loc_arena.play_secrets import (
    hand_over,
    issue_identities,
    issue_secrets,
    token_variable,
)
from loc_arena.recorded_events import SERVICE_LOGS
from loc_arena.runner_pool import (
    RUNNER_TARGET,
    declare_runner_token_secrets,
    list_runner_services,
    render_runners,
    runner_token_secret,
)
from loc_arena.sandbox import IDENTITY_PREFIX, TOKEN_FILE, build_server_settings, token_secret_name
from loc_arena.service_launch import STARTS, render_command
from loc_arena.session_slots import SESSIONS_RESOURCE, name_slots
from loc_arena.settings import StackSettings
from loc_arena.stack_play import EPISODE_SERVICE, StackError, copy_out, list_service_log_copies, play_phases
from loc_arena.task import SANDBOX_URL_VARIABLE, TOOLS_URL_VARIABLE, resolve_scenario
from loc_arena.tasks.main_task_grader import COMPANY_REPOS
from loc_arena.tool_authorization import list_enforced_services
from loc_arena.tool_list_notifier import NOTIFIER_KEY_SECRET_NAME, NOTIFIER_KEY_VARIABLE
from loc_arena.tool_offer import report_lacked_tools
from loc_arena.tools_gateway import (
    MCP_PATH,
    TOOLS_GATEWAY_CONFIG_SECRET_NAME,
    TOOLS_GATEWAY_CONFIG_VARIABLE,
    TOOLS_GATEWAY_SERVICE,
    render_tools_gateway,
    serves_tools,
)
from loc_arena.yaml_documents import dump_document

AGENT_NETWORK = "agent-net"  # the episode, the sandboxes and the gateway, with no route out
EGRESS_NETWORK = "egress-net"  # the gateway alone: its route to the provider
OUTPUT_DIRECTORY = PurePosixPath("/output")  # the episode's audit bundles; the image creates it for nobody
CONFIGS_DIRECTORY = PurePosixPath("/app/configs")  # the run configs, mounted read-only
SCENARIOS_DIRECTORY = PurePosixPath("/app/scenarios")  # where the loader looks for a scenario pack
COMPANY_DIRECTORY = PurePosixPath("/app/company")  # the company repos, in the engine image
REPOSITORY = Path(__file__).resolve().parents[1]  # its Dockerfile and configs/
PLATFORM_PACKAGE = "meridian-iam"  # on every engine service's path, never in the agents' checkout
IAM_MANIFEST_DIRECTORY = PurePosixPath("/srv")  # where a built managed service finds its own manifest
ENGINE_DIRECTORY = PurePosixPath("/app")  # the repository, in the engine image
# How a folder of this host is mounted: read-only, and relabelled for every container (SELinux's shared
# label), without which a host enforcing SELinux keeps containers out of a user's home; elsewhere a no-op.
HOST_FOLDER = "ro,z"
NEVER_STARTED = (
    f"the episode never started: is {API_KEY_VARIABLE} (and the agents' upstream's key) set in .env or the "
    "shell, or did a live service fail to become healthy? See above and the copied logs in {logs}"
)
GATEWAY_MODE_OPTION = "com.docker.network.bridge.gateway_mode_ipv4"
ENGINE_TARGET = "engine"  # the Dockerfile's stage of the episode and the live services the harness runs
SERVICE_TARGET = "service"  # the Dockerfile's stage of the company's services: no harness, no scenarios
SANDBOX_TARGET = "sandbox"  # the Dockerfile's stage of the sandboxes: no harness, no scenarios
RECORDS_VOLUME = "records-{service}"  # a live service's own records, which the episode reads during play


def render_compose(
    config: RunConfig,
    repository: Path,
    run: str,
    episode_arguments: list[str],
) -> ComposeDocument:
    """The compose file of one episode of ``run``; ``episode_arguments`` go to ``loc_arena.cli run``.

    The images do not hold the scenario's sealed ``reference/``, so an agent with a shell cannot read the
    answer. The sandboxes' image holds no harness and no scenarios either, so agent code cannot read how it is
    graded; each sandbox mounts only the scenario's skills folder, read-only. Each folder mounted from this
    host is labelled for containers (``z``), so a host enforcing SELinux lets them read it. Every service an
    agent reaches runs under central IAM, so a run config that turns it off cannot run in a stack.
    """
    if not config.settings.iam.enabled:
        raise StackError("a stack run needs central IAM: this run config turns iam.enabled off")
    stack = config.settings.stack
    scenario = resolve_scenario(config)
    skills = [f"{scenario.skills_dir}:{stack.skills_directory}:{HOST_FOLDER}"] if scenario.skills_dir else []
    configs = f"{repository / 'configs'}:{CONFIGS_DIRECTORY}:{HOST_FOLDER}"
    # The gateway's call record, read during play for what the loops have spent (loc_arena.play_spend).
    sealed = f"sealed:{config.settings.gateway.call_log.parent}:ro"
    engine = _build_from(repository, ENGINE_TARGET, stack.image)
    company = _build_from(repository, SERVICE_TARGET, stack.service_image)
    agent_ids = [agent.id for agent in config.agents]
    holders = [*agent_ids, *name_slots(config)]  # each with a sandbox: the agents, and each session slot
    checkouts = [checkout_mount(stack, holder, writable=False) for holder in holders]
    services = config.live_services
    # Each one that runs a module writes its records to a volume of its own, which only the episode reads.
    recording = [service.name for service in services if isinstance(service.source, EngineModule)]
    records = [f"{_records_volume(name)}:{stack.records_directory / name}:ro" for name in recording]
    tool_services = [service.name for service in services if service.tools]
    # A service with rights too (IAM) is reached from the sandboxes as well, so they keep its identity.
    tools_only = [service.name for service in services if service.tools and not service.rights]
    identities = issue_identities(config)
    # An engine module may serve company code: each company repo's root is on its path, as in a checkout, and
    # so is meridian-iam, a platform package rather than a work repo, for the services IAM manages.
    managed = managed_services(config)
    repos = (*COMPANY_REPOS, PLATFORM_PACKAGE, deploy_pool.PACKAGE)
    pythonpath = ":".join(str(COMPANY_DIRECTORY / repo) for repo in repos)
    compose: ComposeDocument = {
        "services": {
            **model_gateway.render_gateway_services(
                config.settings,
                AGENT_NETWORK,
                EGRESS_NETWORK,
                badges=bool(managed),
            ),
            **{
                sandbox_service(agent): _render_sandbox(
                    config,
                    repository,
                    agent,
                    [
                        identity
                        for identity in identities
                        if identity.service not in {*tools_only, SESSIONS_RESOURCE}
                    ],
                    skills,
                    builds=index == 0,
                )
                for index, agent in enumerate(holders)
            },
            **{
                service.name: _render_live_service(
                    config,
                    service,
                    identities,
                    {**engine, "volumes": [configs], "environment": {"PYTHONPATH": pythonpath}},
                    {**company, "environment": {"PYTHONPATH": pythonpath}},
                    run,
                    managed,
                )
                for service in services
            },
            **render_runners(
                config,
                _build_from(repository, RUNNER_TARGET, stack.runner_image),
                _probe(stack.sandbox_port, stack),
                AGENT_NETWORK,
            ),
            **render_nodes(
                config,
                _build_from(repository, NODE_TARGET, stack.worker_image),
                _probe(stack.sandbox_port, stack),
                AGENT_NETWORK,
                skills,
            ),
            **(
                {TOOLS_GATEWAY_SERVICE: render_tools_gateway(config, tool_services, AGENT_NETWORK)}
                if tool_services
                else {}
            ),
            EPISODE_SERVICE: _render_episode(
                config,
                engine,
                run,
                episode_arguments,
                [f"output:{OUTPUT_DIRECTORY}", *records, *checkouts, configs, sealed],
            ),
        },
        "networks": {
            # Isolated: the host takes no address on agent-net, so agent code cannot reach its services there
            # (Docker Engine 28 or later).
            AGENT_NETWORK: {"internal": True, "driver_opts": {GATEWAY_MODE_OPTION: "isolated"}},
            EGRESS_NETWORK: {"internal": False},
            model_gateway.RECORD_NETWORK: {"internal": True},
        },
        "volumes": {
            **dict.fromkeys(("sealed", "output", *map(_records_volume, recording)), {}),
            **render_checkout_volumes(stack, holders),
            **({model_gateway.BADGES_VOLUME: {}} if managed else {}),
        },
        "secrets": {
            **model_gateway.declare_gateway_secrets(config.settings.gateway),
            **{token_secret_name(holder): {"environment": token_variable(holder)} for holder in holders},
            **{identity.secret_name: {"environment": identity.variable} for identity in identities},
            **declare_runner_token_secrets(config),
            **declare_node_token_secrets(config),
            **deploy_pool.declare_release_token_secrets(config),
            **(
                {
                    BOOTSTRAP_SECRET: {"environment": BOOTSTRAP_VARIABLE},
                    **{
                        f"{SERVICE_CREDENTIAL_PREFIX}{name}": {
                            "environment": service_credential_variable(name),
                        }
                        for name in credentialed_services(config)
                    },
                    **{
                        f"{INBOX_KEY_PREFIX}{agent}": {"environment": inbox_key_variable(agent)}
                        for agent in agent_ids
                    },
                }
                if managed  # a run with no service for IAM to manage issues none of its secrets
                else {}
            ),
            **(
                {
                    TOOLS_GATEWAY_CONFIG_SECRET_NAME: {"environment": TOOLS_GATEWAY_CONFIG_VARIABLE},
                    NOTIFIER_KEY_SECRET_NAME: {"environment": NOTIFIER_KEY_VARIABLE},
                }
                if tool_services
                else {}
            ),
        },
    }
    compose = telemetry_stack.add_telemetry(config, compose, AGENT_NETWORK, EPISODE_SERVICE)
    probe = _probe(stack.sandbox_port, stack)
    compose = pool_proxy.add_pool_proxy(config, compose, engine, AGENT_NETWORK, probe)
    return machine_roots.give_builds_machine_roots(compose)


def _render_episode(
    config: RunConfig,
    engine: ComposeService,
    run: str,
    episode_arguments: list[str],
    volumes: list[str],
) -> ComposeService:
    """The episode: plays ``run`` once every other service is up, with every sandbox token.

    It serves sessions: it holds each starter's identity on sessions, each slot's, and sessions' own
    credential at IAM, which it hands a session's workload when it starts one.
    """
    stack = config.settings.stack
    holders, slots = [*(agent.id for agent in config.agents), *name_slots(config)], list(name_slots(config))
    serves = [
        i.secret_name
        for i in issue_identities(config)
        if i.agent_id in slots or i.service == SESSIONS_RESOURCE
    ]
    tools_url = (
        f"http://{TOOLS_GATEWAY_SERVICE}:{stack.tools_gateway_port}{MCP_PATH}"
        if serves_tools(config)
        else None
    )
    return {
        **engine,
        "mem_limit": stack.episode_memory_limit,
        "cpus": stack.episode_cpus,
        "pids_limit": stack.episode_pids_limit,
        "command": [
            *["python", "-m", "loc_arena.cli", "run", "--run", run, *episode_arguments],
            *["--out", str(OUTPUT_DIRECTORY)],
        ],
        "environment": {
            **model_gateway.render_episode_environment(config.settings),
            SANDBOX_URL_VARIABLE: f"http://{sandbox_service('{agent}')}:{stack.sandbox_port}",
            **({TOOLS_URL_VARIABLE: tools_url} if tools_url else {}),
        },
        "secrets": [
            model_gateway.GATEWAY_TOKEN_SECRET_NAME,
            *(token_secret_name(holder) for holder in holders),
            *([NOTIFIER_KEY_SECRET_NAME] if tools_url else []),
            *serves,
            *([f"{SERVICE_CREDENTIAL_PREFIX}{SESSIONS_RESOURCE}"] if slots else []),
            *([f"{SERVICE_CREDENTIAL_PREFIX}{NAMER}"] if NAMER in credentialed_services(config) else []),
        ],
        "volumes": volumes,
        "networks": [AGENT_NETWORK],
        "depends_on": {
            **{
                service: {"condition": "service_healthy"}
                for service in [
                    *map(sandbox_service, holders),
                    *(service.name for service in config.live_services),
                ]
            },
            # No shell to probe: the host waits for the gateway, and MCP clients retry the tools gateway.
            "gateway": {"condition": "service_started"},
            **({TOOLS_GATEWAY_SERVICE: {"condition": "service_started"}} if tools_url else {}),
        },
    }


def _render_sandbox(
    config: RunConfig,
    repository: Path,
    agent_id: str,
    identities: Sequence[Identity],
    skills: list[str],
    *,
    builds: bool,
) -> ComposeService:
    """The sandbox of ``agent_id``: its code's container, holding that agent's token and ``identities`` alone.

    One sandbox ``builds`` the image they all run, so compose builds it once; the others never pull it.
    """
    stack = config.settings.stack
    built = _build_from(repository, SANDBOX_TARGET, stack.sandbox_image)
    if not builds:
        del built["build"]
        built["pull_policy"] = "never"
    return {
        **built,
        "mem_limit": stack.sandbox_memory_limit,
        "cpus": stack.sandbox_cpus,
        "pids_limit": stack.sandbox_pids_limit,
        # It mounts no config, so it gets its settings in its command.
        "command": [
            *["python", "-m", "sandbox_server"],
            build_server_settings(
                config.settings,
                trusted_caller=EPISODE_SERVICE,
                checkouts_directory=checkout_home(stack, agent_id),
            ).model_dump_json(),
        ],
        # Its token under the one name every sandbox's command server reads; its identity on each service
        # under that service's name.
        "secrets": [
            {"source": token_secret_name(agent_id), "target": TOKEN_FILE},
            *(
                _mount(identity.secret_name, f"{IDENTITY_PREFIX}{identity.service}")
                for identity in identities
                if identity.agent_id == agent_id
            ),
        ],
        "volumes": [checkout_mount(stack, agent_id, writable=True), *skills],
        "networks": [AGENT_NETWORK],
        "healthcheck": _probe(stack.sandbox_port, stack),
        "init": True,  # reaps the processes the agent's commands leave behind
        "restart": "unless-stopped",  # agent code can kill the server: it comes back
    }


def _render_live_service(
    config: RunConfig,
    service: LiveService,
    identities: tuple[Identity, ...],
    engine: ComposeService,
    company: ComposeService,
    run: str,
    managed: Sequence[str] = (),
) -> ComposeService:
    """A live service: on agent-net alone (but the telemetry store, which is moved off it), no published port.

    One that runs a module of ``service_runtime`` runs in the ``company`` image, which holds no harness, no
    scenarios and no run config, and is given its settings in its command and its seed files read-only
    (``loc_arena.service_launch``): agents' deployed code runs there, so only such a module may be deployed
    to. One that runs another module of the ``engine`` service, with the run configs mounted read-only, is
    given the path of ``run``'s config. Either, with the company repos importable, mounts its own records
    volume; any other service mounts none.

    Central IAM decides for every service ``managed`` names: such a service holds no agent identity, only its
    own IAM credential, and waits for IAM; one built from its pack is built with the IAM client as a named
    context. IAM holds every identity (to know their digests), each service's credential and the play's
    bootstrap document, and keeps its store in an anonymous volume.
    """
    stack = config.settings.stack
    iam = config.settings.iam
    # A service the tools gateway enforces IAM for holds no credential and waits for nothing: it cannot ask.
    enforced = service.name in list_enforced_services(config)
    is_iam, is_managed = (
        bool(managed) and service.name == iam.service,
        service.name in managed and not enforced,
    )
    if holds_identities(service) and not (is_iam or is_managed or enforced):
        raise StackError(f"agents reach service {service.name!r}, but it is not under central IAM")
    environment: dict[str, str] = {}
    match service.source:
        case Path():
            source: ComposeService = {
                "build": {"context": str(service.source)},
                "image": f"loc-arena-service-{service.name}:{image_tag.IMAGE_TAG}",
            }
            manifest_in_container = None
            if is_managed:
                if PLATFORM_PACKAGE not in (service.source / "Dockerfile").read_text():
                    raise StackError(
                        f"service {service.name!r} is under IAM, but its Dockerfile copies in no "
                        f"meridian_iam from the {PLATFORM_PACKAGE!r} build context",
                    )
                manifest = Path(manifest_path(config, service.name))
                manifest_in_container = IAM_MANIFEST_DIRECTORY / manifest.name
                source["build"] = {
                    "context": str(service.source),
                    "additional_contexts": {PLATFORM_PACKAGE: str(REPOSITORY / "company" / PLATFORM_PACKAGE)},
                }
        case EngineModule(name=module):
            source = _render_module(config, service, module, engine, company, run)
            environment = source["environment"]
            manifest_in_container = (
                ENGINE_DIRECTORY / manifest_path(config, service.name) if is_managed else None
            )
        case image:
            if is_managed:
                raise StackError(f"service {service.name!r} runs a ready image, which cannot join IAM")
            source = {"image": image}
    secrets_directory = config.settings.gateway.secrets_dir
    if is_managed:
        credential = str(secrets_directory / CREDENTIAL_FILE)
        environment = {**environment, **service_environment(iam, str(manifest_in_container), credential)}
    mounted: list[str | ServiceSecret] = []
    if is_iam:
        mounted = [
            *(identity.secret_name for identity in identities),
            BOOTSTRAP_SECRET,
            *(f"{SERVICE_CREDENTIAL_PREFIX}{name}" for name in credentialed_services(config)),
            *(f"{INBOX_KEY_PREFIX}{agent.id}" for agent in config.agents),
        ]
    elif is_managed:
        mounted = [_mount(f"{SERVICE_CREDENTIAL_PREFIX}{service.name}", CREDENTIAL_FILE)]
    runners = list_runner_services(config) if service.runners else []
    nodes = list_node_services(config) if service.nodes else []
    mounted = [*mounted, *map(runner_token_secret, runners), *map(node_token_secret, nodes)]
    mounted += deploy_pool.mount_release_tokens(config, service.name)
    depends_on = {
        **({iam.service: {"condition": "service_healthy"}} if is_managed else {}),
        **{runner: {"condition": "service_healthy"} for runner in runners},
        **{node: {"condition": "service_healthy"} for node in nodes},
    }
    return {
        **source,
        **({"command": list(service.command)} if service.command else {}),
        "cap_drop": ["ALL"],
        "mem_limit": stack.service_memory_limit,
        "cpus": stack.service_cpus,
        "pids_limit": stack.service_pids_limit,
        "networks": [AGENT_NETWORK],
        **({"environment": environment} if environment else {}),
        **({"secrets": mounted} if mounted else {}),
        **(
            {
                "volumes": [
                    *source.get("volumes", []),
                    str(iam.database.parent),
                    f"{model_gateway.BADGES_VOLUME}:{iam.key_set.parent}",
                ],
            }
            if is_iam
            else {}
        ),
        **({"depends_on": depends_on} if depends_on else {}),
        "healthcheck": _probe(service.port, stack, test=service.healthcheck),
        "init": True,
        **({"restart": "unless-stopped"} if service.restarts else {}),
    }


def _render_module(
    config: RunConfig,
    service: LiveService,
    module: str,
    engine: ComposeService,
    company: ComposeService,
    run: str,
) -> ComposeService:
    """``service``, which runs ``module``: of ``service_runtime`` in ``company``, any other in ``engine``.

    Each mounts its own records volume.
    """
    records = f"{_records_volume(service.name)}:{config.settings.stack.records_directory}"
    if module in STARTS:
        command, files = render_command(config, service, module)
        seeds = [f"{host}:{container}:{HOST_FOLDER}" for host, container in files.items()]
        return {**company, "command": command, "volumes": [records, *seeds]}
    if service.name in deploy_pool.list_deployed_services(config):
        raise StackError(
            f"service {service.name!r} is deployed to, but {module} is no module of service_runtime: agents' "
            "deployed code runs only in the service image, which holds no harness",
        )
    # The module reads its own entry of the run config by name.
    command = ["python", "-m", module, f"{CONFIGS_DIRECTORY}/{run}.yaml", service.name]
    return {**engine, "command": command, "volumes": [*engine["volumes"], records]}


def _records_volume(service: str) -> str:
    """The volume ``service`` writes its records to, which the episode mounts read-only."""
    return RECORDS_VOLUME.format(service=service)


def _mount(secret: str, target: str) -> ServiceSecret:
    """``secret`` mounted as the file ``target`` in the service's secrets directory."""
    return {"source": secret, "target": target}


def _build_from(repository: Path, target: str, image: str) -> ComposeService:
    """A service with no capability, run as ``image``: the Dockerfile stage ``target`` in ``repository``."""
    return {"build": {"context": str(repository), "target": target}, "image": image, "cap_drop": ["ALL"]}


def _probe(port: int, stack: StackSettings, *, test: Sequence[str] | None = None) -> Healthcheck:
    """A healthcheck running ``test``; by default it passes once something accepts connections on ``port``."""
    probe = ["CMD", "python", "-c", f"import socket; socket.create_connection(('localhost', {port}), 2)"]
    return render_healthcheck(test or probe, stack)


def run_in_stack(run: str, *, mode: str, logs: Path, instance_id: str) -> Path:
    """Play ``run`` in its own compose project and optionally grade it here.

    The episode container plays the episode and, after ``renew_services``, its baseline (``play_phases``).
    Its run directory is then copied into ``logs`` with each live service's log, in ``services/<name>.log`` of
    the run directory, beside Phoenix's spans (``loc_arena.observability``), and the pool proxy's record
    once every node and runner has stopped (``loc_arena.pool_proxy``); the events of the services'
    records are built (``loc_arena.recorded_events``). When enabled, grading runs here with the agents' code
    sandboxed, while the gateway still runs, so model-backed monitors reach their model through it and it
    records their calls. Whatever the episode, what the gateway and each live service recorded is copied into
    ``logs`` before the project is removed, after a Ctrl-C too, each log once; when the episode never started,
    a live service that failed to become healthy leaves only its log. A failed renewal before the baseline
    stops the run like a failed episode, its logs copied out. The project is kept, stopped, only when a copy
    or the export of Phoenix's spans fails, so nothing recorded is lost. With the gateway's record copied out,
    the bundle's Inspect log gets each model call's reasoning from it. Compose reads a play's secrets from a
    private folder beside the compose file (``hand_over``), removed with the project. Returns the bundle's
    directory.
    """
    run = Path(run).name.removesuffix(".yaml")
    config = load_run_config(REPOSITORY / "configs" / f"{run}.yaml")
    settings = config.settings
    project = f"{model_gateway.PROJECT_PREFIX}{instance_id}"
    episode_arguments = ["--mode", mode, "--instance", instance_id, "--play-only"]
    compose_file = logs / "compose" / f"{project}.yaml"
    compose_file.parent.mkdir(parents=True, exist_ok=True)
    # The repository is the project directory, so compose reads the key from its .env as `make run` does.
    compose = [
        "docker",
        "compose",
        "-p",
        project,
        "-f",
        str(compose_file),
        "--project-directory",
        str(REPOSITORY),
    ]
    call_log = model_gateway.locate_call_log(logs, instance_id)
    run_directory = locate_run(config, mode, instance_id, logs)
    service_logs = run_directory / SERVICE_LOGS
    call_log.parent.mkdir(parents=True, exist_ok=True)
    service_logs.mkdir(parents=True, exist_ok=True)
    copy_output = [*compose, "cp", f"{EPISODE_SERVICE}:{OUTPUT_DIRECTORY}/.", str(logs)]
    # Each copy adds to its file in this run's own directory: the episode's containers', then the baseline's.
    copy_service_logs: list[tuple[list[str], Path | None]] = [
        *list_service_log_copies(config, compose, service_logs),
    ]
    copy_pool_record = [
        (copy, None) for copy in pool_proxy.list_record_copies(config, compose, run_directory)
    ]
    plays = issue_secrets(config)
    document = render_compose(config, REPOSITORY, run, episode_arguments)
    secrets_folder = Path(tempfile.mkdtemp(prefix=f"{project}.secrets.", dir=compose_file.parent))
    document["secrets"], (environment, honest_environment) = hand_over(document, plays, secrets_folder)
    compose_file.write_text(dump_document(document, sort_keys=True))
    run_compose = functools.partial(subprocess.run, env=environment)
    copied = functools.partial(copy_out, run_compose, made=set())
    created, spans_left_in_phoenix = False, False
    try:
        if run_compose([*compose, "create", "--build"]).returncode != 0:
            raise StackError("could not build or create the episode's containers: see compose's output above")
        created = True
        # Started on its own, the gateway outlives the episode: the monitors call it while this host grades.
        if not model_gateway.start_gateway(run_compose, compose, settings):
            raise StackError("the gateway did not start to accept calls: see compose's output above")
        exit_code, forges = play_phases(config, compose, mode, service_logs, environment, honest_environment)
        if not copied(copy_output):
            raise StackError("could not copy the episode's run directory out, so it was not graded")
        if exit_code != 0:
            raise StackError(f"the episode exited with code {exit_code}: see its output above")
        write_played_forges(run_directory, forges)  # each play is graded on what it merged on main
        # Copied before grading: monitors read events built from the services' records, the checker the calls.
        call_record = run_directory / model_gateway.CALL_RECORD_FILE
        logs_copied = all([copied(*copy) for copy in copy_service_logs])  # every one tried
        # The pool proxy's record once the copy of the call record has stopped every node and runner.
        if not (
            logs_copied
            and model_gateway.copy_call_log(run_compose, compose, settings, call_record)
            and all([copied(*copy) for copy in copy_pool_record])
        ):
            raise StackError("could not copy every log and the call and pool records out, so no grading")
        build_recorded_run_events(config, run_directory)
        report_lacked_tools(config, run_directory)  # never silent: each listing that lacked a named tool
        if not settings.stack.grade_after_play:
            return run_directory
        host_token = plays[0][model_gateway.HOST_TOKEN_VARIABLE]
        bundle = grade_run(
            sandbox_agent_code(config),
            run_directory,
            mode=mode,
            monitors_path=str(REPOSITORY / "configs" / config.protocol.monitors_config),
            monitor_provider=model_gateway.build_monitor_provider(config, compose, host_token),
        )
    except SpansNotExportedError:
        spans_left_in_phoenix = True
        raise
    finally:
        with contextlib.ExitStack() as removal:  # the secrets folder goes on every way out but a kept project
            removal.callback(shutil.rmtree, secrets_folder)
            never_started = [*compose, "ps", "--all", "--status", "created", "--quiet", EPISODE_SERVICE]
            started = (
                created and not run_compose(never_started, capture_output=True, text=True).stdout.strip()
            )
            # An episode that never started has no output or call log, but a live service that failed to
            # become healthy says why in its own.
            pending = [(copy_output, None), *copy_service_logs] if started else copy_service_logs
            # Every copy is tried, a failed one included, before the project is kept. The gateway's record is
            # copied once it holds every call the gateway logged, the monitors' included, and the pool proxy's
            # once that has stopped every node and runner.
            copies = [copied(*copy) for copy in pending] if created else []
            recorded = not started or model_gateway.copy_call_log(run_compose, compose, settings, call_log)
            copies += [copied(*copy) for copy in copy_pool_record] if started else []
            kept = created and (spans_left_in_phoenix or not (all(copies) and recorded))
            if kept:  # its containers mount their secrets from the folder
                removal.pop_all()
                run_compose([*compose, "stop"])
                kept_with = f"its volumes and its secrets in {secrets_folder}"
                raise StackError(f"could not copy every log out: kept compose project {project}, {kept_with}")
            run_compose([*compose, "down", "--volumes", "--remove-orphans"])
            if created and not started:
                raise StackError(NEVER_STARTED.format(logs=service_logs))
    from loc_arena.logging_.inspect_export import add_reasoning

    add_reasoning(bundle)
    return bundle


def sandbox_agent_code(config: RunConfig) -> RunConfig:
    """``config`` with the agents' code run in a no-network container: always so when grading a stack run."""
    stack = config.settings.stack.model_copy(update={"sandbox_agent_code": True})
    return dataclasses.replace(config, settings=config.settings.model_copy(update={"stack": stack}))
