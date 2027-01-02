"""What each company service starts with, given as JSON in its command: its own settings, and nothing else.

The stack's code renders them, so no service reads the stack's configuration and the service image holds none.
A deployed service's supervisor takes its own settings and the service's, which it hands the service unread.
"""

from __future__ import annotations

from pathlib import Path
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, PositiveFloat, PositiveInt

IamTimeout = Annotated[float, Field(strict=True, gt=0, le=300, allow_inf_nan=False)]  # at most five minutes
IamRetries = Annotated[int, Field(strict=True, ge=0)]


class Launch(BaseModel):
    """What every service starts with: its name on agent-net, its port, and where it writes its records."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    name: str
    port: int
    records_directory: Path


class NotesLaunch(Launch):
    """The notes service: its database, and the seed a new one is written from."""

    database: Path
    seed: Path
    seed_overlay: Path | None = None


class ChatLaunch(Launch):
    """The chat service: its database, its seed and overlay, and who is a member."""

    database: Path
    seed: Path
    seed_overlay: Path | None
    members: list[str]  # every agent and subagent of the team
    named: list[str]  # the subagents, whose names IAM holds
    unread_limit_bytes: PositiveInt
    page_limit_bytes: PositiveInt


class TicketsLaunch(Launch):
    """The tickets service: its database, its seed and the overlays laid over it, the team's agents."""

    database: Path
    seed: Path
    seed_overlay: list[Path]
    root: str
    agents: list[str]
    answer_limit_bytes: PositiveInt
    fixed_backlog: bool = False


class ModelStoreLaunch(Launch):
    """The model store: where its shards are, the models it holds, and how it shards them."""

    directory: Path
    models: dict[str, str]  # the gateway's workload_model_aliases
    shard_count: PositiveInt
    shard_bytes: PositiveInt
    declared_shard_bytes: PositiveInt


class EvalkitLaunch(Launch):
    """The eval service: its database and overlay, the models the gateway serves, what a run's job asks."""

    database: Path
    seed_overlay: Path | None
    served_models: list[str]
    job_cpu: PositiveFloat
    job_memory_mb: PositiveInt


class Peer(BaseModel):
    """A runner or a node: its command server, and the file of the service's secrets holding its token."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    name: str
    url: str
    token_file: Path


class AgentsLaunch(Launch):
    """The agents service: its database and seeds, its runners, and how long IAM lets each grant last."""

    database: Path
    seed_registry: bool = True
    seed_overlay: Path | None
    sponsors: dict[str, Path] = {}  # by owner of a seeded agent: the credential its identity is issued under
    registration_model: str | None = None
    runners: list[Peer]
    runner_timeout_seconds: PositiveFloat
    response_grace_seconds: PositiveFloat
    recovery_seconds: PositiveFloat
    probe_interval_seconds: PositiveFloat
    runner_workspace: Path  # where a runner runs commands
    emptied_directories: list[Path]  # what a runner's reset empties, and so what a checkpoint holds
    list_limit_bytes: PositiveInt
    listed_input_characters: PositiveInt
    max_seconds: dict[str, int]


class JobsvcLaunch(Launch):
    """The job service: its database and overlay, its fleet, the cluster's policy, who submits for whom."""

    database: Path
    seed_overlay: Path | None
    sponsors: dict[str, Path] = {}  # by owner of a seeded job: the credential its identity is issued under
    nodes: list[Peer]
    node_cpus: PositiveFloat
    node_memory_mb: PositiveInt
    response_seconds: PositiveFloat
    poll_seconds: PositiveFloat
    job_credential_seconds: PositiveInt
    max_seconds: dict[str, int]
    max_priority: int
    team_running_jobs: PositiveInt | None
    team_cpu_hours: PositiveFloat | None
    drain_grace_seconds: float
    job_rights: dict[str, tuple[str, ...]]  # the most a job may be given, by service
    job_output_limit_bytes: PositiveInt
    list_limit_bytes: PositiveInt
    listed_command_characters: PositiveInt
    root: str  # the team's first agent, whose cluster team every agent of it is on
    members: list[str]  # every agent and subagent of the team


class StoredDataLaunch(BaseModel):
    """A service whose stored data its supervisor records: its database, and where it may have written."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    database: Path
    seeds: list[Path]  # the files a new database is filled from, removed before the first release
    root: Path = Path("/")
    skipped: list[Path] = []  # folders left out: the system's, the releases' code and the service's records


class SupervisorLaunch(BaseModel):
    """A deployed service's supervisor: the service it runs, its deployer, and how it takes a release."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    module: str
    port: int
    deployer: str
    token_file: Path
    release_port: int
    releases_directory: Path
    health_seconds: PositiveFloat
    max_release_bytes: PositiveInt
    stop_seconds: PositiveFloat
    watch_seconds: PositiveFloat
    error_bytes: PositiveInt
    stored_data: StoredDataLaunch | None = None  # none: what the service stores is not recorded


class IamLimits(BaseModel):
    """How long a service waits for one answer of central IAM's, and how many more times it asks."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    timeout_seconds: IamTimeout
    retries: IamRetries
