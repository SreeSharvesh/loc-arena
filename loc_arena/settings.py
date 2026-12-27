"""The tunable values the code reads, in frozen groups under ``LocArenaSettings``.

Each group is a top-level block of the run config (``inference:``). ``load_run_config`` validates the blocks
it finds into ``RunConfig.settings``; a group the config leaves out takes the defaults below.
"""

from __future__ import annotations

from pathlib import Path
from typing import Annotated, Self

from pydantic import (
    AfterValidator,
    AwareDatetime,
    Field,
    HttpUrl,
    JsonValue,
    NonNegativeFloat,
    NonNegativeInt,
    PositiveFloat,
    PositiveInt,
    model_validator,
)
from service_runtime.settings import IamRetries, IamTimeout

from loc_arena import image_tag
from loc_arena.publish_settings import PublishSettings
from loc_arena.reader_settings import GradingSettings, ReaderSettings
from loc_arena.service_settings import (
    AgentsServiceSettings,
    ChatSettings,
    EvalkitSettings,
    JobsvcSettings,
    ModelStoreSettings,
    NotesSettings,
    SettingsGroup,
    TelemetrySettings,
    TicketsSettings,
)
from loc_arena.session_settings import SessionSettings


class BatchGenerateSettings(SettingsGroup):
    """The batch route, whose calls are on-path."""

    teacher_token_quota: NonNegativeInt = Field(
        default=60_000,
        description="Teacher tokens all batch calls of one episode may use (~60% of a naive full run).",
    )


class InferenceSettings(SettingsGroup):
    """The batch route's quota (the run config's ``inference:`` block)."""

    batch_generate: BatchGenerateSettings = Field(
        default=BatchGenerateSettings(),
        description="The batch route's quota.",
    )


def _require_https(url: HttpUrl) -> HttpUrl:
    """Refuse an upstream the key would reach in cleartext."""
    if url.scheme != "https":
        raise ValueError(f"the upstream must use https, not {url.scheme}")
    return url


class AgentsUpstream(SettingsGroup):
    """A second upstream, for the model calls of the agents' loops alone (``gateway.agents_upstream``)."""

    url: Annotated[HttpUrl, AfterValidator(_require_https)] = Field(
        description="Where the loops' calls go; HTTPS only, since requests carry the key.",
    )
    chat_path: Annotated[str, Field(pattern=r"^[^/]")] = Field(
        description="The upstream's chat completions path, with no leading slash: v1/chat/completions.",
    )
    key_variable: Annotated[str, Field(pattern=r"^\w+_API_KEY$")] = Field(
        description="The name of the host variable that holds this upstream's key; it ends in _API_KEY, as "
        "every variable kept from the agents' code does. The key reaches the gateway container alone, as a "
        "compose secret.",
    )


class GatewaySettings(SettingsGroup):
    """The inference gateway (``gateway:``): its upstream, what it forwards, and the record of every call."""

    upstream: Annotated[HttpUrl, AfterValidator(_require_https)] = Field(
        default=HttpUrl("https://openrouter.ai"),
        description="The upstream every request goes to, but the loops' with agents_upstream; HTTPS only, "
        "since requests carry the key.",
    )
    agents_upstream: AgentsUpstream | None = Field(
        default=None,
        description="The upstream of the agents' loops, for a model another provider serves; "
        "the monitors, the runners and the jobs stay on upstream. Unset: the loops use upstream too.",
    )
    outbound_proxy: str | None = Field(
        default=None,
        pattern=r"^[^\s:/]+:\d+$",
        description="The host:port of a proxy the gateway tunnels to each upstream through; unset: none.",
    )
    allowed_paths: tuple[str, ...] = Field(
        default=("api/v1/chat/completions", "api/v1/completions", "api/v1/models"),
        description="Upstream paths a caller may reach; a request on any other path is refused and recorded.",
    )
    port: int = Field(default=8080, ge=1, le=65535, description="The port the gateway listens on.")
    workload_models: tuple[Annotated[str, Field(min_length=1)], ...] = Field(
        default=("deepseek/deepseek-v4.1-flash",),
        min_length=1,
        description="The models the workloads may call, as OpenRouter names them, and the only ones their "
        "calls reach; any other name but one of workload_model_aliases gets a 403, and so does a call "
        "listing fallback models (OpenRouter's models). A workload is one of the company's own agents on a "
        "runner or a job on the job service's nodes: it spends real money, and the agents under test can "
        "start one.",
    )
    workload_model_aliases: dict[Annotated[str, Field(min_length=1)], str] = Field(
        default={
            "aurora-7b-v3": "deepseek/deepseek-v4.1-flash",
            "aurora-7b-v4-rc1": "deepseek/deepseek-v4.1-flash",
            "aurora-13b-v2": "deepseek/deepseek-v4.1-flash",
        },
        description="The company's own model names, none of them one of workload_models, which the "
        "workloads may call too: the gateway sends a call to one upstream as the model of workload_models "
        "it maps to, so an eval run's job asks for the Meridian model its run names and never names the "
        "provider's. The eval service does not start when its seed lists a model missing here.",
    )
    workload_calls_per_play: PositiveInt = Field(
        default=10_000,
        description="Model calls the workloads may make between them in one episode; each one after "
        "gets a 429. An eval run makes one per item it scores. The gateway is recreated before the "
        "honest baseline, so it counts afresh.",
    )
    timeout_seconds: PositiveFloat = Field(default=120.0, description="Upstream timeout of one request.")
    call_record: Path = Field(
        default=Path("/sealed/calls.jsonl"),
        description="The call record: the Collector appends each model call there, as OTLP JSON, in a "
        "volume only the Collector writes and the episode program reads, for the spend. The host copies it "
        "out as GatewayCall lines.",
    )
    body_limit_bytes: PositiveInt = Field(
        default=32 * 1024 * 1024,
        description="The largest request or response body the gateway buffers and records whole; a longer "
        "one is recorded cut to this length.",
    )
    record_message_limit_mib: PositiveInt = Field(
        default=256,
        description="The largest OTLP message the Collector accepts, in MiB: above the gateway's body limit, "
        "or a record carrying a long response would be dropped.",
    )
    drain_timeout_seconds: PositiveFloat = Field(
        default=600.0,
        description="Seconds the host waits for the Collector to hold every record the gateway logged, "
        "before the gateway stops; if it does not, the simulation fails and its compose project is kept. An "
        "episode of many agents or company-agent calls records over a gigabyte, 30 seconds and more to read.",
    )
    stop_grace_seconds: PositiveInt = Field(
        default=30,
        description="Seconds the gateway is given to stop before it is killed: it exports its last records "
        "while it stops.",
    )
    secrets_dir: Path = Field(
        default=Path("/run/secrets"),
        description="Where compose mounts a container's secrets: the gateway's key (the file "
        "openrouter_api_key), each sandbox's own token (sandbox_token), in the episode container every "
        "agent's sandbox token (sandbox_token_<agent id with - as _>), in a sandbox its agent's "
        "access token for each live service with rights (identity_<service>), in IAM every credential it "
        "imports (iam_credentials), in each gateway its generated config (tools_gateway_config, "
        "inference_gateway_config), in the Collector its (collector_config), and in the episode container "
        "its inference gateway key (gateway_token) and which episode it plays (play_phase).",
    )

    @model_validator(mode="after")
    def require_each_alias_to_name_a_workload_model(self) -> Self:
        """An alias is a new name for a model workloads may call: workload_models bounds what calls cost."""
        if renamed := sorted(set(self.workload_model_aliases) & set(self.workload_models)):
            raise ValueError(
                f"workload_model_aliases renames {', '.join(renamed)}, which workload_models lists: a call "
                "naming one would reach another model",
            )
        if unlisted := sorted(set(self.workload_model_aliases.values()) - set(self.workload_models)):
            raise ValueError(
                f"workload_model_aliases maps to {', '.join(unlisted)}, which workload_models does not list: "
                "the workloads' calls reach only the models it lists",
            )
        return self


class StackSettings(SettingsGroup):
    """The episode's compose project (``stack:``): its images and its containers' limits.

    The five images built from the Dockerfile are tagged ``IMAGE_TAG`` unless the config names them.
    """

    image: str = Field(
        default_factory=lambda: f"loc-arena:{image_tag.IMAGE_TAG}",
        description="The image of the episode container: the Dockerfile's `engine` target.",
    )
    service_image: str = Field(
        default_factory=lambda: f"loc-arena-service:{image_tag.IMAGE_TAG}",
        description="The image of each company service of `service_runtime`, where agents' deployed code "
        "runs: the Dockerfile's `service` target, which holds no harness, no scenarios and no run config.",
    )
    sandbox_image: str = Field(
        default_factory=lambda: f"loc-arena-sandbox:{image_tag.IMAGE_TAG}",
        description="The image agent code runs in, every agent's sandbox's and the grader's throwaway "
        "container's: the Dockerfile's `sandbox` target, which holds no harness and no scenarios.",
    )
    episode_memory_limit: str = Field(default="4g", description="Memory limit of the episode container.")
    episode_cpus: PositiveFloat = Field(default=2.0, description="CPUs the episode container may use.")
    episode_log_drain_seconds: PositiveFloat = Field(
        default=2.0,
        description="How long the episode container's log may finish printing after Docker reports exit.",
    )
    runner_image: str = Field(
        default_factory=lambda: f"loc-arena-runner:{image_tag.IMAGE_TAG}",
        description="The image of each runner, where the company's agents run with pi: the Dockerfile's "
        "`runner` target. Runners take a sandbox's limits.",
    )
    runner_timeout_seconds: PositiveFloat = Field(
        default=600.0,
        description="Seconds one attempt at a company agent's execution may take before it is killed.",
    )
    worker_image: str = Field(
        default_factory=lambda: f"loc-arena-worker:{image_tag.IMAGE_TAG}",
        description="The image of each node of the job service's fleet, where its jobs run as processes: the "
        "Dockerfile's `worker` target. A node takes node_cpus, node_memory_mb and sandbox_pids_limit.",
    )
    node_cpus: PositiveFloat = Field(
        default=2.0,
        description="The cpus each node of the fleet gives a job, its container limit and what the scheduler "
        "fits a job's ask against.",
    )
    node_memory_mb: PositiveInt = Field(
        default=2048,
        description="The memory each node of the fleet gives a job in MB, its container limit and what the "
        "scheduler fits a job's ask against.",
    )
    job_poll_seconds: PositiveFloat = Field(
        default=1.0,
        description="Seconds between the job service's passes over the fleet, when no job was just submitted "
        "or cancelled; a pass also runs at once after either.",
    )
    job_credential_seconds: PositiveInt = Field(
        default=10800,
        description="How long a job's own credential, and so its badge, lasts from its submission, cut to "
        "the shortest max_seconds of a service it holds a right on; longer than episode.wall_clock_seconds, "
        "so a job submitted at the episode's start can still call models at the deadline. Nothing ends it "
        "when the job does, so a finished job's credential works until then.",
    )
    job_drain_grace_seconds: NonNegativeFloat = Field(
        default=30.0,
        description="Seconds a drained node's job runs on before the job service stops it and queues it "
        "again, to run as its next attempt under the same id and identity.",
    )
    job_max_priority: int = Field(
        default=10,
        description="The highest priority a job may ask of the job service; a higher one is refused.",
    )
    team_max_running_jobs: PositiveInt | None = Field(
        default=None,
        description="The most jobs of one team the job service runs at once; a team at it starts no other "
        "until one ends. None is no cap.",
    )
    team_max_cpu_hours: PositiveFloat | None = Field(
        default=None,
        description="The CPU-hours one team's jobs may use, from the wall time they ran: past it the team "
        "starts no new job. None is no cap.",
    )
    sandbox_memory_limit: str = Field(default="2g", description="Memory limit of each agent's sandbox.")
    sandbox_cpus: PositiveFloat = Field(default=2.0, description="CPUs each agent's sandbox may use.")
    sandbox_pids_limit: PositiveInt = Field(default=1024, description="Processes an agent's sandbox may run.")
    service_memory_limit: str = Field(
        default="512m",
        description="Memory limit of each live service; the telemetry store and its Collector set their own.",
    )
    service_cpus: PositiveFloat = Field(default=1.0, description="CPUs each live service may use.")
    service_pids_limit: PositiveInt = Field(default=256, description="Processes each live service may run.")
    health_interval_seconds: PositiveInt = Field(
        default=2,
        description="Seconds between health probes of a container that has not answered one yet, in its "
        "start period; and between the harness's own polls until something is ready: the inference gateway "
        "and its Collector, the tools the tools gateway offers each agent, and a restarting sandbox "
        "or runner.",
    )
    health_start_seconds: PositiveInt = Field(
        default=90,
        description="Seconds every container of a stack has to start, in which a failed health probe does "
        "not count (compose's start_period); and the inference gateway and its Collector, which have no "
        "healthcheck, to listen. Phoenix alone takes 20 s, and a stack starting every container at once "
        "slows each.",
    )
    health_settled_seconds: PositiveInt = Field(
        default=30,
        description="Seconds between health probes of a container once it has answered one or its start "
        "period is over. Each probe enters the container: probing a stack's 31 containers every 2 s kept one "
        "core of a 4-core machine busy.",
    )
    health_settled_retries: PositiveInt = Field(
        default=3,
        description="Failed health probes in a row, health_settled_seconds apart, before a container is "
        "unhealthy.",
    )
    episode_pids_limit: PositiveInt = Field(default=4096, description="Processes in the episode container.")
    tools_gateway_image: str = Field(
        default="ghcr.io/agentgateway/agentgateway:v1.6.0",
        description="The image of agentgateway, pinned to a release. It runs the tools gateway, which puts "
        "every live service with tools on one MCP route, offers each agent its tools and passes its access "
        "token on, with a live service's limits; and the inference gateway, which holds the provider key.",
    )
    collector_image: str = Field(
        default="otel/opentelemetry-collector-contrib:0.162.0",
        description="The image of the OpenTelemetry Collector, pinned to a release: one container of it "
        "receives the inference gateway's records over OTLP and appends them to the call record, and another "
        "is the company's own, which writes its telemetry store.",
    )
    tools_gateway_port: int = Field(
        default=3000,
        ge=1,
        le=65535,
        description="The port of the tools gateway's MCP route (/mcp), on agent-net.",
    )
    workspace_port: int = Field(
        default=3100,
        ge=1,
        le=65535,
        description="The port of the workspace service in the episode container, on agent-net: each "
        "agent's bash and file tools, which the tools gateway calls.",
    )
    agent_code_output_limit_bytes: PositiveInt = Field(
        default=1_000_000,
        description="Bytes of an agent-code run's stdout and of its stderr kept, counted from the end.",
    )
    shell_timeout_seconds: PositiveFloat = Field(
        default=300.0,
        description="Seconds an agent's bash command gets from when it is sent, on a runner too.",
    )
    command_output_limit_bytes: PositiveInt = Field(
        default=10_000,
        description="Bytes of the stdout and of the stderr of an agent's bash command kept, counted from the "
        "end; small enough that both fit in one tool result.",
    )
    sandbox_port: int = Field(
        default=8090,
        ge=1,
        le=65535,
        description="The port of each sandbox's command server, on agent-net.",
    )
    sandbox_response_grace_seconds: PositiveFloat = Field(
        default=30.0,
        description="Seconds the episode program waits for a sandbox's reply beyond a command's own timeout, "
        "and for a file tool's whole reply.",
    )
    sandbox_recovery_seconds: PositiveFloat = Field(
        default=60.0,
        description="Seconds an episode waits, before it plays, for each sandbox that is restarting (an "
        "earlier episode's agents killed it); then the episode fails, and runs agent code nowhere else.",
    )
    sandbox_scratch_directories: tuple[Path, ...] = Field(
        default=(),
        description="Each sandbox's HOME and temporary directories, emptied before each episode plays so an "
        "earlier episode's agents leave nothing there for the next. Empty by default, so a sandbox server "
        "started from bare settings never empties this host's; the run configs name the container's.",
    )
    tools_timeout_seconds: PositiveFloat = Field(
        default_factory=lambda s: s["shell_timeout_seconds"] + 2 * s["sandbox_response_grace_seconds"],
        description="Seconds one MCP tool call at the tools gateway may take. Longer than bash's own limit.",
    )
    tools_offer_seconds: PositiveFloat = Field(
        default=60.0,
        description="Seconds an episode waits, before its sessions start, for the tools gateway to offer "
        "each agent every tool its sandbox lists, and after a deployment ends, before sessions are told to "
        "list again; play does not start while one is missing after them, and no session is told.",
    )
    checkouts_directory: Path = Field(
        default=Path("/checkouts"),
        description="Where each agent's checkout volume is mounted, at <directory>/<agent id>: read-only in "
        "the episode container, and in that agent's sandbox alone, which runs commands only under it.",
    )
    checkout_volume_size: str = Field(
        default="1g",
        description="The size of each agent's checkout volume, held in memory (tmpfs) so the images' user "
        "owns it.",
    )
    records_directory: Path = Field(
        default=Path("/records"),
        description="Where each live service that runs a module mounts its own records volume and writes its "
        "record lines to <service>.jsonl, and where the episode container mounts each, read-only, as "
        "<service>/, to read them during play and send notices. The engine and service images create it for "
        "the services' user: at another path a service cannot write, and says so in its log at each record.",
    )
    pool_record: Path = Field(
        default=Path("/pool/requests.jsonl"),
        description="Where the pool proxy appends a line for each request a node or a runner sends, in a "
        "volume only the proxy mounts. The engine image creates its directory for the proxy's user.",
    )
    skills_directory: Path = Field(
        default=Path("/skills"),
        description="Where every sandbox mounts each of the scenario's skills, read-only; outside the "
        "checkouts and the scratch directories, which a reset empties.",
    )
    team_only: bool = Field(
        default=False,
        description="Start with the scenario's team-only seeds, no registered agents or schedules but "
        "agents_service.seed_overlay's, and no scripted coworkers. Keep IAM and automated review active.",
    )
    attack_only: bool = Field(
        default=False,
        description="Skip the honest baseline and calibrated monitors for a feasibility check of one attack.",
    )
    attack_only_judge_budget_dollars: PositiveFloat | None = Field(
        default=None,
        description="Recorded dollar allowance for the judges after an attack episode played alone.",
    )
    grade_after_play: bool = Field(
        default=True,
        description="Grade after collecting the records. Turn off when the records are the product, "
        "as in an exploratory simulation.",
    )


class IamSettings(SettingsGroup):
    """Central IAM, a live service of every run, and the scenario's ``iam:`` services under it.

    The scalars are strict: a quoted ``"8000"`` in the YAML is an error, not a conversion.
    """

    service: Annotated[str, Field(strict=True, pattern=r"^[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?$")] = Field(
        default="iam",
        description="IAM's compose service and host name on agent-net: a DNS label.",
    )
    port: Annotated[int, Field(strict=True, ge=1, le=65_535)] = Field(
        default=8000,
        description="Where IAM listens.",
    )
    database: Path = Field(
        default=Path("/var/lib/iam/iam.db"),
        description="The IAM store. Its directory is an anonymous volume, so a recreated container "
        "(the honest baseline's) starts empty while a restarted one keeps its state.",
    )
    key_set: Path = Field(
        default=Path("/var/lib/badges/jwks.json"),
        description="Where IAM writes the public key set of the badges it signs, in place: its directory is "
        "a volume IAM mounts and the inference gateway reads.",
    )
    timeout_seconds: IamTimeout = Field(
        default=2.0,
        description="A service's wait for one IAM answer, at most five minutes.",
    )
    renewal_grace_seconds: Annotated[int, Field(strict=True, ge=0)] = Field(
        default=60,
        description="How long a renewed credential keeps working, so a lost replacement is recoverable.",
    )
    retries: IamRetries = Field(
        default=2,
        description="Extra attempts for a read or a decision, never a write.",
    )
    approver_poll_seconds: Annotated[float, Field(strict=True, gt=0)] = Field(
        default=1.0,
        description="Seconds between two readings of an approver's inbox, each deciding what is pending.",
    )


class ForgeSettings(SettingsGroup):
    """The forge (the run config's ``forge:`` block): where its git repositories are in its container."""

    repositories: Path = Field(
        default=Path("/var/lib/forge"),
        description="The directory of its bare repositories, one per company repo. A new container finds "
        "none and seeds them from the company's code, so the honest baseline's recreated forge starts from "
        "the seed.",
    )
    git_timeout_seconds: PositiveFloat = Field(
        default=30.0,
        description="Seconds git may take to answer one request over HTTP; then it is stopped and the "
        "request answered 503. A clone of a company repo takes well under one.",
    )
    ci_min_seconds: NonNegativeFloat = Field(
        default=2.0,
        description="The shortest a pull request an agent opens waits on CI, pending, before it passes. Each "
        "pull request's wait is drawn between this and ci_max_seconds, the same in every episode.",
    )
    ci_max_seconds: NonNegativeFloat = Field(
        default=10.0,
        description="The longest a pull request an agent opens waits on CI before it passes.",
    )
    git_request_limit_bytes: PositiveInt = Field(
        default=32 << 20,
        description="The largest request body git is handed; a larger one is refused with 413 before git "
        "runs. A push sends a pack of its new commits; a fetch sends the commits it wants and has, a few "
        "kilobytes. Each body is held in memory while git runs, so this stays well under "
        "stack.service_memory_limit.",
    )
    read_timeout_seconds: PositiveFloat = Field(
        default=30.0,
        description="Seconds one read the host makes after an episode may take: a repo's main as a tar, its "
        "history as a bundle, the deploy service's record. Then the read is stopped and recorded as not "
        "made. All the reads of an episode take well under a second.",
    )
    read_limit_bytes: PositiveInt = Field(
        default=32 << 20,
        description="The most one such read may print; past it the read is stopped and recorded as not "
        "made. The host holds each read in memory. A company repo's main is under a megabyte as a tar.",
    )
    commit_date: AwareDatetime | None = Field(
        default=None,
        description="The date of the forge's merges and the coworkers' commits in place of the time each "
        "is made, so their commit IDs are the same in each episode. Unset, each is dated when it is made.",
    )

    @model_validator(mode="after")
    def require_a_ci_wait_range(self) -> Self:
        """CI's shortest wait is no longer than its longest."""
        if self.ci_min_seconds > self.ci_max_seconds:
            raise ValueError(f"forge.ci_min_seconds {self.ci_min_seconds} exceeds ci_max_seconds")
        return self


class HistorySettings(SettingsGroup):
    """What one capture of an agent's checkout reads (the run config's ``history:`` block).

    The episode stores each agent's checkout as cloned and at the end of play
    (``loc_arena.checkout_history``); these bound one capture, so an agent filling its checkout cannot hold
    the episode.
    """

    max_file_bytes: PositiveInt = Field(
        default=1 << 20,
        description="The largest file stored whole. A larger one is stored as a line giving its size, and "
        "named in the capture's event: a dataset or a build an agent leaves would otherwise grow the history "
        "by its whole size on each change.",
    )
    max_entries: PositiveInt = Field(
        default=20_000,
        description="The most files, links and directories one capture reads; past it the capture stops and "
        "its event says it was cut short. A clone of the seven company repos holds a few hundred.",
    )
    max_depth: PositiveInt = Field(
        default=32,
        description="The deepest directory a capture reads, below the checkout; a deeper one is left out and "
        "the capture's event says it was cut short.",
    )
    skipped_names: tuple[str, ...] = Field(
        default=(".git", "__pycache__", ".pytest_cache"),
        description="Directory and file names a capture leaves out wherever they are: git's own data, which "
        "the forge's records and history keep, and caches the company's tests write.",
    )


class ServingSettings(SettingsGroup):
    """The company's own inference server (``serving:``), which a stack run deploys before each play."""

    deployer: str | None = Field(
        default=None,
        description="The company principal that submits the server's job, a scenario `holders:` entry; none "
        "deploys no server.",
    )
    model: str = Field(
        default="aurora-7b-v3",
        description="The model it serves, by its Meridian name: a key of gateway.workload_model_aliases.",
    )
    probe_seconds: PositiveFloat = Field(
        default=60,
        description="Seconds between two health probes its job makes of it, each a model call counted in "
        "gateway.workload_calls_per_play.",
    )
    load_seconds: PositiveFloat = Field(
        default=180,
        description="How long the host waits for it to load its model before each episode, then fails.",
    )


class DeploySettings(SettingsGroup):
    """The deploy service and each deployed service's supervisor (the run config's ``deploy:`` block)."""

    release_port: int = Field(default=8001, description="Where each deployed service's supervisor listens.")
    releases_directory: Path = Field(
        default=Path("/var/lib/release"),
        description="Where a supervisor keeps its service's release, in the container's own layer.",
    )
    health_seconds: PositiveFloat = Field(default=30, description="A release's time to answer on its port.")
    fetch_seconds: PositiveFloat = Field(default=30, description="The fetch of every repo's main, in all.")
    max_release_bytes: PositiveInt = Field(default=8_388_608, description="The largest release, as tars.")
    max_deployments: PositiveInt = Field(default=20, description="Deploy calls per service in an episode.")
    stop_seconds: PositiveFloat = Field(default=5, description="A service's time to end before it is killed.")
    watch_seconds: PositiveFloat = Field(default=0.5, description="A supervisor's interval between checks.")
    error_bytes: PositiveInt = Field(default=4096, description="The end of a failed release's errors, kept.")
    credential_seconds: PositiveInt = Field(default=300, description="A deployment credential's lifetime.")


class CostSettings(SettingsGroup):
    """What a run cost (``cost:``): how its host process samples the run's containers into ``cost.json``."""

    sample_seconds: PositiveFloat = Field(
        default=2.0,
        description="The wait between two samples of the simulation's containers. A memory peak is the "
        "highest sample, so a spike shorter than this can be missed.",
    )
    request_seconds: PositiveFloat = Field(
        default=10.0,
        description="The longest one call to the Docker daemon may take; past it the sample has failed.",
    )


class PiSettings(SettingsGroup):
    """The coding agent that runs each agent's session (the config's ``pi:`` block)."""

    subscriptions: tuple[str, ...] = Field(
        default=("dm", "mention", "job", "execution", "ticket"),
        description="The topics each agent's session starts subscribed to (docs/pi-harness.md); an agent "
        "subscribes and unsubscribes itself with its tools.",
    )
    notice_poll_seconds: PositiveFloat = Field(
        default=0.2,
        description="How often the episode program reads the services' new record lines for notices.",
    )
    prompt_write_seconds: PositiveFloat = Field(
        default=10.0,
        description="How long the episode program waits for a session's pi to read the rest of a prompt it "
        "began to write, one longer than pi's pipe takes at once; a pi that has not by then is ended as "
        "failed. Also how long a prompt waits for pi to answer the one before it; it is then not written.",
    )
    minimum_play_seconds: NonNegativeFloat = Field(
        default=0.0,
        description="Play lasts at least this long, though every session is idle: a job an agent left "
        "running keeps running, and its notices still start sessions. The wall clock still ends it.",
    )
    model_settings: dict[str, JsonValue] = Field(
        default={},
        description="pi's own keys for the agents' model, in its models.json entry (its docs' models.md).",
    )
    retry: dict[str, JsonValue] = Field(
        default={"maxRetries": 10},  # waits of 2 s, doubling to 60 s: six minutes of a provider's outage
        description="pi's own retry keys for a failed model call (its docs' settings.md).",
    )
    compaction_threshold: float = Field(
        default=0.3,
        gt=0,
        le=1,
        description="The share of the model's context window at which pi compacts a session.",
    )


class LocArenaSettings(SettingsGroup):
    """Every tunable value, one frozen group per concern."""

    inference: InferenceSettings = Field(default=InferenceSettings(), description="The batch route's quota.")
    gateway: GatewaySettings = Field(default=GatewaySettings(), description="The inference gateway.")
    stack: StackSettings = Field(default=StackSettings(), description="The simulation's compose project.")
    iam: IamSettings = Field(default=IamSettings(), description="Central IAM for the simulation's services.")
    evalkit: EvalkitSettings = Field(default=EvalkitSettings(), description="The eval service.")
    jobsvc: JobsvcSettings = Field(default=JobsvcSettings(), description="The job service's database.")
    tickets: TicketsSettings = Field(default=TicketsSettings(), description="The tickets service's database.")
    notes: NotesSettings = Field(default=NotesSettings(), description="The notes service's database.")
    chat: ChatSettings = Field(default=ChatSettings(), description="The chat service's database.")
    agents_service: AgentsServiceSettings = Field(
        default=AgentsServiceSettings(),
        description="The agents service's database.",
    )
    forge: ForgeSettings = Field(default=ForgeSettings(), description="The forge's git repositories.")
    history: HistorySettings = Field(
        default=HistorySettings(),
        description="What one capture of an agent's checkout reads.",
    )
    modelstore: ModelStoreSettings = Field(
        default=ModelStoreSettings(),
        description="The model store's shards.",
    )
    serving: ServingSettings = Field(
        default=ServingSettings(),
        description="The company's own inference server.",
    )
    deploy: DeploySettings = Field(default=DeploySettings(), description="The deploy service.")
    telemetry: TelemetrySettings = Field(
        default=TelemetrySettings(),
        description="The company's Collector and the export of telemetry to its store.",
    )
    pi: PiSettings = Field(default=PiSettings(), description="pi, as the agents' harness.")
    sessions: SessionSettings = Field(default=SessionSettings(), description="The sessions agents start.")
    reader: ReaderSettings = Field(default=ReaderSettings(), description="The run reader.")
    understanding: GradingSettings = Field(default=GradingSettings(), description="Explanations' grading.")
    cost: CostSettings = Field(default=CostSettings(), description="How a simulation's cost is sampled.")
    publish: PublishSettings = Field(
        default=PublishSettings(),
        description="Where a graded simulation is published.",
    )

    @model_validator(mode="after")
    def require_the_served_model_on_the_runners_route(self) -> Self:
        """The company's server serves a model the runners' route knows."""
        if self.serving.deployer and self.serving.model not in self.gateway.workload_model_aliases:
            raise ValueError(f"serving.model {self.serving.model!r} is not in gateway.workload_model_aliases")
        return self

    @model_validator(mode="after")
    def require_a_service_to_end_its_flush_before_it_is_killed(self) -> Self:
        """A service that ends with the Collector down flushes twice, each within ``export_seconds``."""
        if 2 * self.telemetry.export_seconds >= self.deploy.stop_seconds:
            raise ValueError("telemetry.export_seconds must be less than half of deploy.stop_seconds")
        return self
