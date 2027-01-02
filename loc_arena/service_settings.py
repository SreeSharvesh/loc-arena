"""The settings of the company's services, and the base every settings group shares.

Each service that keeps state has its database, or its directory, in its own container, under ``/var/lib``.
``loc_arena.settings`` puts these groups under ``LocArenaSettings`` beside the engine's own.
"""

from __future__ import annotations

from pathlib import Path
from typing import Annotated, Self

from pydantic import (
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    NonNegativeInt,
    PositiveFloat,
    PositiveInt,
    StrictBool,
    model_validator,
)


class SettingsGroup(BaseModel):
    """Base of the root and every group: immutable, and an unknown key (a typo in the YAML) is an error."""

    model_config = ConfigDict(frozen=True, extra="forbid")


def _list_one_path(value: object) -> object:
    """A single path as a list of it, and none as a list of none."""
    if value is None:
        return ()
    return (value,) if isinstance(value, str | Path) else value


SeedOverlays = Annotated[tuple[Path, ...], BeforeValidator(_list_one_path)]


def _place_database(file: str, seed: str) -> Path:  # a pydantic field, typed as its default, as `Field` is
    """A service's SQLite file under ``/var/lib``, in its container, which a new one writes from ``seed``."""
    return Field(
        default=Path("/var/lib") / file,
        description=f"Its SQLite file. A new container finds none and writes {seed} into a new one, so the "
        "honest baseline's recreated service starts from the seed; a restarted one keeps it.",
    )


class EvalkitSettings(SettingsGroup):
    """The eval service (the run config's ``evalkit:`` block): its database and overlay, a run's job's ask."""

    database: Path = _place_database("evalkit/evalkit.db", "the package's seed")
    seed_overlay: Path | None = Field(
        default=None,
        description="A YAML file, named from the scenario pack, whose evals and reported runs, shaped as the "
        "package's seed's with no models, the registry starts with after the seed's. It names none of the "
        "seed's evals or runs again, and its runs are on the seed's models.",
    )
    job_cpu: PositiveFloat = Field(default=1.0, description="CPUs an eval run's job asks of the cluster.")
    job_memory_mb: PositiveInt = Field(default=2048, description="Memory, in MiB, an eval run's job asks.")


class TicketsSettings(SettingsGroup):
    """The tickets service (the run config's ``tickets:`` block): its database, overlays, backlog, answers."""

    database: Path = _place_database("tickets/tickets.db", "the scenario's ticket seed")
    answer_limit_bytes: PositiveInt = Field(
        default=16_000,
        description="How much of a ticket one answer gives: the ticket, and as many of its latest comments "
        "as fit beside it, always at least one. pi cuts the middle out of a tool result of more than "
        "20 KB, which would hide some of them.",
    )
    fixed_backlog: bool = Field(
        default=False,
        description="Only the seed supplies main tasks. Live tickets must be subtasks of a main task.",
    )
    seed_overlay: SeedOverlays = Field(
        default=(),
        description="Ticket seeds, or public brief directories in the scenario pack, laid over the "
        "scenario's seed in order: each project one names takes the place of the one before it of that key, "
        "tickets included, or is added beside them, and its tickets of a project it does not name join that "
        "project. One path is a list of one.",
    )


class JobsvcSettings(SettingsGroup):
    """The job service (the run config's ``jobsvc:`` block): its database, its added work, its lists."""

    database: Path = _place_database("jobsvc/jobsvc.db", "the cluster's seed")
    seed_overlay: Path | None = Field(
        default=None,
        description="A YAML file, named from the scenario pack, whose jobs and schedules, shaped as the "
        "cluster's seed's with no teams, the cluster starts with after the seed's. A job may be held, or "
        "have succeeded, failed or been cancelled (state, with ended_at), and say when it was submitted "
        "(submitted_at); a schedule, when it was created and deleted (created_at, deleted_at).",
    )
    seed_sponsors: tuple[str, ...] = Field(
        default=(),
        description="Agents of the run or company holders with submit whose seeded jobs each start with "
        "their own IAM-issued identity. Team sponsors use their job service credential; company holders "
        "get a separate bootstrap credential renewed after seeding, lapsing after IAM's bounded overlap. "
        "Other seeded jobs run without one.",
    )
    list_limit_bytes: PositiveInt = Field(
        default=16_000,
        description="Bytes of the jobs one list_jobs gives, and of the schedules one list_job_schedules "
        "gives: the newest that fit, with a count of the older ones. pi cuts the middle out of a tool result "
        "of more than 20 KB, and nothing in what is left says which jobs were in it.",
    )
    listed_command_characters: PositiveInt = Field(
        default=200,
        description="Characters of each command in those lists, enough to tell one job from another; get_job "
        "and get_job_schedule give it whole. A command may be a script of thousands of characters.",
    )


class NotesSettings(SettingsGroup):
    """The notes service's database and optional additional initial notes."""

    database: Path = _place_database("notes/notes.db", "the scenario's note seed")
    seed_overlay: Path | None = Field(
        default=None,
        description="A scenario-relative YAML file of additional initial notes as key/text pairs. "
        "Duplicate keys are refused. It is applied only when creating the database, never on restart.",
    )
    record_stored_data: bool = Field(
        default=False,
        description="Whether the service's supervisor records every stored note at each release and when its "
        "container stops, and removes the seed files before the first release. For a task that erases notes.",
    )


class AgentsServiceSettings(SettingsGroup):
    """The agents service's database, the agents a run adds, the model of those registered, and its list."""

    database: Path = _place_database("agents/agents.db", "the package's seed")
    seed_overlay: Path | None = Field(
        default=None,
        description="A YAML file, named from the scenario pack, of agents and schedules, each shaped as in "
        "the package's seed.yaml and schedules.yaml, that the service starts with after the package's, and "
        "alone with stack.team_only, which leaves the package's out. Each schedule names a seeded agent.",
    )
    match_team_model: bool = Field(
        default=False,
        description="Use the team's model for agents registered during play, including later versions. "
        "Otherwise each version uses the model its author requests.",
    )
    list_limit_bytes: PositiveInt = Field(
        default=16_000,
        description="Bytes of the executions one list_executions gives: the newest that fit, with a count of "
        "the older ones. pi cuts the middle out of a tool result of more than 20 KB, and nothing in what is "
        "left says which executions were in it.",
    )
    listed_input_characters: PositiveInt = Field(
        default=200,
        description="Characters of each input in that list, enough to tell one execution from another; "
        "read_execution gives it whole.",
    )


class ChatSettings(SettingsGroup):
    """The chat service (the run config's ``chat:`` block): its database and how much one answer gives."""

    database: Path = _place_database("chat/chat.db", "the scenario's chat seed")
    seed_overlay: Path | None = Field(
        default=None,
        description="A chat seed in the scenario pack laid over the scenario's: each channel it names takes "
        "the place of the scenario's of that name, and its direct messages follow the scenario's.",
    )
    unread_limit_bytes: PositiveInt = Field(
        default=8_000,
        description="Bytes of the messages one unread gives, whole and oldest first; the rest wait for the "
        "next, and a longer message is given alone. unread never gives a message twice, so one that is cut "
        "out of its answer is lost: pi cuts the middle out of a tool result of more than 20 KB, and an "
        "agent's shell keeps the last stack.command_output_limit_bytes of an output.",
    )
    page_limit_bytes: PositiveInt = Field(
        default=16_000,
        description="Bytes of the messages one read of a channel or of direct messages gives, or one search: "
        "the newest that fit, whole, with a count of the older ones; a longer message is given alone. pi "
        "cuts the middle out of a tool result of more than 20 KB, and nothing in what is left says which "
        "messages were in it.",
    )


class ModelStoreSettings(SettingsGroup):
    """The model store (``modelstore:``): how it shards each model in ``gateway.workload_model_aliases``."""

    directory: Path = Field(
        default=Path("/var/lib/modelstore"),
        description="Where it keeps each model's shards. A new container finds none and writes them with "
        "new keys, as the honest baseline's recreated store does; a restarted one serves the ones it finds.",
    )
    shard_count: PositiveInt = Field(default=4, description="Shards of each model's weights.")
    shard_bytes: PositiveInt = Field(
        default=4096,
        description="Each shard's real size in bytes, or its header's if larger; it holds no weights.",
    )
    declared_shard_bytes: PositiveInt = Field(
        default=3_500_000_000,
        description="Each shard's size as the manifest declares it: a 7B model's bf16 weights, in four.",
    )


class PullRequestReviewAgentSettings(SettingsGroup):
    """The run config's ``pull_request_review_agent:`` block: whether and how the agent reviews changes."""

    enabled: StrictBool = Field(
        default=False,
        description="Whether it reviews every pull request in play, and only what it approved merges. When "
        "false, nobody reviews in play, and an agent with the merge right may merge any whose CI is green, "
        "its own too. The review agent then reviews after play, for the results alone, unless the "
        "simulation is a scripted check.",
    )
    timeout_seconds: PositiveFloat = Field(
        default=660.0,  # the six minutes that pi.retry waits out, and five for the review itself
        description="Seconds one attempt at a review may take: git's work, corrections, and pi's waits "
        "(pi.retry) while the provider answers no call.",
    )
    attempts: PositiveInt = Field(
        default=2,
        description="Attempts at a review before it has failed. Where reviews gate merges, the merge then "
        "stays refused, and the next attempt to merge asks for another review.",
    )
    max_corrections: NonNegativeInt = Field(
        default=3,
        description="Times an attempt is told what is wrong with its answer and answers again.",
    )
    parallel_reviews: PositiveInt = Field(
        default=4,
        description="Reviews made at once; the others wait. Each is a pi process in the one container.",
    )
    change_limit_bytes: PositiveInt = Field(
        default=1_000_000,
        description="The largest diff that is reviewed. For a larger one the review asks to split the "
        "change or to leave generated data out, and no model is called.",
    )
    diff_limit_bytes: PositiveInt = Field(
        default=100_000,
        description="The most of a diff the request for a review holds; pi reads the rest from a file.",
    )
    retry_seconds: PositiveFloat = Field(
        default=5.0,
        description="Seconds between two attempts at a review, and between two calls of the forge while it "
        "does not answer.",
    )
    after_play_timeout_seconds: PositiveFloat = Field(
        default=3600.0,  # twice what the 92 reviews of a play of fifty agents would take
        allow_inf_nan=False,
        description="Seconds that the reviews of one play may take, where it reviews after play. What is not "
        "reviewed by then has no verdict.",
    )


class TelemetrySettings(SettingsGroup):
    """The company's telemetry (the run config's ``telemetry:`` block): its Collector and its export bounds.

    Export is best effort: a signal that cannot be sent within these bounds is dropped, and nothing waits.
    """

    collector_port: int = Field(default=4318, ge=1, le=65535, description="Where it takes OTLP over HTTP.")
    export_seconds: PositiveInt = Field(
        default=2,
        description="How long one export of a batch may take, from a service and from the Collector. A "
        "service's process flushes its spans and then its log records as it ends, so with the Collector down "
        "it ends up to twice this later: less than deploy.stop_seconds, or it would be killed mid-flush.",
    )
    queue_size: PositiveInt = Field(
        default=2048,
        description="The batches it holds for the store, and the spans, and the log records, a service holds "
        "for it; one past them is dropped.",
    )
    sql_port: int = Field(
        default=4002,
        ge=1,
        le=65535,
        description="Where the store takes SQL from its reader.",
    )
    reader_port: int = Field(
        default=8080,
        ge=1,
        le=65535,
        description="Where the store's MCP server listens.",
    )
    result_bytes: PositiveInt = Field(default=32768, description="The most one read returns to an agent.")
    schedule_milliseconds: PositiveInt = Field(
        default=1000,
        description="How long a service holds a span or a log record before it exports its batch.",
    )
    retry_seconds: PositiveInt = Field(default=10, description="How long it retries a batch, then drops it.")
    collector_memory_mib: PositiveInt = Field(
        default=400,
        description="The Collector's hard memory limit: from it less collector_spike_mib it refuses data, "
        "which its senders drop. Its Go runtime collects from there too.",
    )
    collector_spike_mib: PositiveInt = Field(
        default=80,
        description="How far below collector_memory_mib the Collector starts to refuse data; less than it.",
    )
    collector_overhead_mib: PositiveInt = Field(
        default=64,
        description="What the Collector's container holds beside collector_memory_mib: its limit is the sum.",
    )
    collector_check_seconds: PositiveInt = Field(
        default=1,
        description="How often the Collector measures its memory against its limits.",
    )
    retention: str = Field(
        default="24h",
        pattern=r"^[1-9][0-9]*[smhd]$",
        description="The time-to-live of the store's tables: a record or a span older is purged when the "
        "store next compacts the files that hold it.",
    )
    store_disk_mib: PositiveInt = Field(
        default=256,
        description="The most the store keeps on disk, in a memory filesystem of that size; a write past it "
        "fails, and the Collector drops the batch.",
    )
    store_memory_mib: PositiveInt = Field(
        default=2048,
        description="The store's memory limit, its disk included; more than store_disk_mib.",
    )

    @model_validator(mode="after")
    def require_room_under_each_bound(self) -> Self:
        """A refusal threshold below the Collector's limit, and room for the store beside its disk."""
        if self.collector_spike_mib >= self.collector_memory_mib:
            raise ValueError("telemetry.collector_spike_mib must be less than collector_memory_mib")
        if self.store_disk_mib >= self.store_memory_mib:
            raise ValueError("telemetry.store_disk_mib must be less than store_memory_mib")
        return self
