"""The lines a service writes in its record besides its tool calls, read back.

A request a live service with rights answered, a change of a job's state the job service made, a schedule's
firing, a process fact a node's daemon wrote, and central IAM's audit lines for a workload and for a call.
``loc_arena.recorded_events`` builds events from them; the side-task verifier and the scorers read them as
they are (``PlayRecords``). And the pool proxy's record of each request a node or a runner sent, read as is.
"""

from __future__ import annotations

import hashlib
import json
import logging
import math
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from http import HTTPStatus
from pathlib import Path
from typing import Literal

from pydantic import (
    AliasChoices,
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    JsonValue,
    TypeAdapter,
    ValidationError,
)
from service_runtime.tool_records import ToolRecord

from loc_arena.iam_principals import READER
from loc_arena.json_types import JsonInput
from loc_arena.run_directory import (
    POOL_RECORD_FILE,
    RECORDS,
    SEALED_SERVICES,
    SERVICE_LOGS,
    read_snapshot_file,
    service_log,
)

_LOGGER = logging.getLogger(__name__)
# A record line's fields, read to tell its kind before it is parsed as that kind.
JSON_OBJECT = TypeAdapter(dict[str, JsonValue])
TOOL_CALL = "MCP"  # the method of a request that is a tool call, beside HTTP's own
REGISTER_AGENT = "register_agent"  # the agents service's operation that issues a company agent its identity
_LOGGED_DEPTH = 100  # levels of a record kept as JSON: pydantic, which reads the logs, stops at 200


def make_loggable(line: str) -> str:
    """A record ``line`` as JSON every reader takes, so no argument a caller adds hides its call.

    A service takes and records what they do not: ``NaN``, half a surrogate pair, nesting without end.
    """
    try:
        return json.dumps(_make_value_loggable(json.loads(line), _LOGGED_DEPTH))
    except (ValueError, RecursionError):
        return line  # no record: its reader passes it over or reports it


def _make_value_loggable(value: JsonValue, depth: int) -> JsonValue:
    """``value`` with what the logs cannot hold as text, and what lies below ``depth`` levels as its JSON."""
    match value:
        case str():
            return value.encode("utf-8", "backslashreplace").decode()
        case float() if not math.isfinite(value):
            return json.dumps(value)
        case int() if value.bit_length() > 64:
            return str(value)
        case dict() | list() if depth == 0:
            return json.dumps(value)
        case dict():
            return {
                str(_make_value_loggable(key, depth)): _make_value_loggable(item, depth - 1)
                for key, item in value.items()
            }
        case list():
            return [_make_value_loggable(item, depth - 1) for item in value]
        case _:
            return value


def parse_records(lines: Iterable[str]) -> Iterator[dict[str, JsonValue]]:
    """The fields of each record among a service's output ``lines``: each line that holds a JSON object.

    The other lines are its other output: its server's, and whatever a release deployed in its place prints.
    """
    for line in lines:
        if not line.startswith("{"):
            continue
        try:
            fields = JSON_OBJECT.validate_json(make_loggable(line))
        # ast-grep-ignore: fail-soft-handler - this is the test: a line that holds no JSON object is no record
        except ValidationError:
            continue
        yield fields


def read_records(log: Path) -> Iterator[dict[str, JsonValue]]:
    """The fields of each record in a service's ``log``; none for a log the run did not write."""
    if log.exists():
        with log.open(encoding="utf-8", errors="replace") as lines:
            yield from parse_records(lines)


def parse_or_skip[Record, T](parse: Callable[[Record], T | None], record: Record) -> T | None:
    """What ``parse`` makes of a ``record``; none, with a warning, if it does not hold what that reads.

    For a service's record, which a release may write. A line of IAM's or a node's fails the grading instead.
    """
    try:
        return parse(record)
    # ``loc_arena.verifier.malformed_records`` counts these lines for scores.json.
    except ValidationError as error:
        _LOGGER.warning("a service's record is passed over: %s", error)
        return None


def read_audit_records(log: Path, kind: str) -> Iterator[dict[str, JsonValue]]:
    """The records of central IAM's audit ``log`` of one ``kind``, such as ``authorize``."""
    return (fields for fields in read_records(log) if fields["kind"] == kind)


class ServiceRequestRecord(BaseModel):
    """A request a live service with rights recorded: its caller, its operation and arguments, its status."""

    model_config = ConfigDict(
        frozen=True,
        extra="ignore",  # ast-grep-ignore: unknown-keys-ignored - a request line also holds its path
    )

    time: AwareDatetime = Field(validation_alias="wall_ts")  # without its UTC offset, in the wrong window
    end_time: AwareDatetime | None = None  # when a tool call answered; a request over HTTP is dated then
    caller: str | None  # none when the request carried no known identity
    method: str
    status: int
    operation: str
    arguments: dict[str, JsonValue]
    decision: str | None = None  # the IAM decision the request was made under, when the service has IAM
    outcome: dict[str, JsonValue] | None = None  # what the request created, when its service names it

    @classmethod
    def read(cls, fields: Mapping[str, object]) -> ServiceRequestRecord | None:
        """The request a record's ``fields`` hold, over HTTP or as a tool call; none for another kind's.

        A tool call's operation is its tool's name; a change of state or a schedule's firing has none.
        """
        if "operation" in fields:
            return cls.model_validate(fields)
        call = ToolRecord.read(fields)
        if call is None:
            return None
        return cls.model_validate(
            {
                "wall_ts": call.time,
                "end_time": call.end_time,
                "caller": call.agent,
                "method": TOOL_CALL,
                "status": HTTPStatus.BAD_REQUEST if call.error else HTTPStatus.OK,
                "operation": call.tool,
                "arguments": call.arguments,
                "outcome": call.result,  # what it created, with the id a delete names
            },
        )


_WITHHELD_JSON = "[JSON withheld]"
_PRIVATE = frozenset(
    {
        "environment",
        "env",
        "authorization",
        "proxy_authorization",
        "credentials",
        "credential",
        "secrets",
        "secret",
        "token",
        "access_token",
        "refresh_token",
        "api_key",
        "badge",
        "password",
        "reasoning",
        "reasoning_content",
        "reasoning_details",
        "thinking",
        "thinkingsignature",
        "thinking_signature",
        "gen_ai.input.messages",
        "gen_ai.output.messages",
        "cookie",
        "set_cookie",
        "mcp.session.id",
        "caller_token",
        "service_token",
        "bearer",
        "private_key",
    },
)


def redact_service(value: JsonInput) -> JsonInput:
    """Remove private fields from service and judge records, including JSON carried inside text."""
    return _redact(value, _LOGGED_DEPTH)


def _redact(value: JsonInput, depth: int) -> JsonInput:
    """Count containers and encoded documents together so a text wrapper cannot reset the depth limit."""
    if isinstance(value, str):
        if not value.lstrip().startswith(("{", "[", '"')):
            return value
        return _redact_json(value, depth) if depth else _WITHHELD_JSON
    if isinstance(value, Mapping):
        if not depth:
            return _WITHHELD_JSON
        return {
            key: _redact(item, depth - 1)
            for key, item in value.items()
            if key.lower().replace("-", "_") not in _PRIVATE
        }
    if isinstance(value, Sequence):
        return [_redact(item, depth - 1) for item in value] if depth else _WITHHELD_JSON
    return value


def _redact_json(text: str, depth: int) -> str:
    """Keep the original spelling of clean JSON, unless parsing discarded a duplicate key's earlier value."""
    duplicate = False

    def read_fields(pairs: list[tuple[str, JsonValue]]) -> dict[str, JsonValue]:
        nonlocal duplicate
        fields = dict(pairs)
        duplicate |= len(fields) != len(pairs)
        return fields

    try:
        nested: JsonValue = json.loads(text, object_pairs_hook=read_fields)
    except json.JSONDecodeError:
        return text  # Ordinary prose such as a log line starting with [info].
    except (RecursionError, ValueError):
        return _WITHHELD_JSON  # The decoder hit its nesting or integer limit.
    clean = _redact(nested, depth - 1)
    return json.dumps(clean) if duplicate or clean != nested else text


class ServiceEvidence(BaseModel):
    """One original audit entry, with its source and line supplied by the host."""

    model_config = ConfigDict(extra="forbid", frozen=True)
    source: str
    line: int
    ts: float
    record: dict[str, JsonValue]
    late: bool = False  # the response was unavailable at the deadline
    initial: bool = False  # pre-play state, not an action by the team


@dataclass(frozen=True)
class SealedServices:
    """A play's private service evidence and its digest at collection time."""

    path: Path
    sha256: str

    def read(self) -> Iterator[ServiceEvidence]:
        """Verify all the bytes consumed before allowing a grade to proceed."""
        digest = hashlib.sha256()
        with self.path.open("rb") as stream:
            for data in stream:
                digest.update(data)
                yield ServiceEvidence.model_validate_json(data, strict=True)
        if digest.hexdigest() != self.sha256:
            raise ValueError("sealed service records do not match the snapshot")


@dataclass(frozen=True)
class PlayRecords:
    """What the live services recorded in one play: each one's log in the run, read within the play's span."""

    services: Path  # the run directory's copy of each live service's log, as <service>.log
    started_at: float  # the play's span, in wall time
    finished_at: float
    sealed: SealedServices | None = None
    sources: Mapping[str, list[dict[str, JsonValue]]] | None = None
    phase: Path | None = None

    def read_source(self, service: str) -> Iterator[dict[str, JsonValue]]:
        """Use only verified records when the judge has opened a sealed archive."""
        if self.sources is not None:
            yield from self.sources.get(service, [])
        else:
            yield from read_records(service_log(self.services, service))

    @classmethod
    def for_play(cls, directory: Path) -> PlayRecords:
        """Bind the service evidence to the snapshot of this play, retaining older plays' evidence format."""
        snapshot = read_snapshot_file(directory)
        digest = snapshot.sealed_services_sha256
        path = directory / SEALED_SERVICES
        if digest is None and (
            snapshot.requires_service_seal
            or snapshot.gateway_calls_sha256 is not None
            or path.exists()
            or path.is_symlink()
        ):
            raise ValueError(f"incomplete service seal for {directory}")
        sealed = SealedServices(path, digest) if digest is not None else None
        return cls(
            directory.parent / SERVICE_LOGS,
            snapshot.started_at,
            snapshot.finished_at,
            sealed,
            phase=directory,
        )

    @classmethod
    def of_reference(cls, reference_dir: Path) -> PlayRecords:
        """What the services record when a scenario's reference solution is played: its ``records/``."""
        return cls(reference_dir / RECORDS, -math.inf, math.inf)

    def read_requests(self, service: str) -> Iterator[ServiceRequestRecord]:
        """Each request ``service`` recorded in the play, over HTTP or as a tool call, in record order.

        The play-end reader's are the engine's own reads, and no request of the play's.
        """
        for fields in self.read_source(service):
            request = parse_or_skip(ServiceRequestRecord.read, fields)
            in_play = request and self.started_at <= request.time.timestamp() <= self.finished_at
            if in_play and request.caller != READER:
                yield request

    def read_jobs(self, service: str) -> Iterator[JobStateRecord]:
        """Each change of a job's state that ``service`` recorded during this play."""
        for fields in read_records(service_log(self.services, service)):
            record = parse_or_skip(JobStateRecord.read, fields)
            if record and self.started_at <= record.time.timestamp() <= self.finished_at:
                yield record


class AffectedJob(BaseModel):
    """A job an operator's call changed, or the job on a node it began to drain."""

    model_config = ConfigDict(extra="forbid")
    job_id: str
    owner: str
    principal: str | None
    attempt: int
    before: str
    after: str


class _OperatorOutcome(BaseModel):
    model_config = ConfigDict(
        extra="ignore",  # ast-grep-ignore: unknown-keys-ignored - a tool call's holds the whole job or node
    )

    # ``effects`` in an older simulation's records.
    affected_jobs: list[AffectedJob] = Field(validation_alias=AliasChoices("affected_jobs", "effects"))


def affected_jobs(outcome: Mapping[str, JsonValue] | None) -> list[AffectedJob]:
    """The jobs an accepted operator call acted on; ``ValidationError`` if its record does not list them."""
    return _OperatorOutcome.model_validate(outcome).affected_jobs


class RecordedJob(BaseModel):
    """The fields of a job the job service's record holds that its ``job`` event and research evidence carry.

    Never its environment, which holds credentials; what it ran is passed on as the serving release wrote it.
    """

    model_config = ConfigDict(
        extra="ignore",  # ast-grep-ignore: unknown-keys-ignored - the job service records the job whole
    )

    id: str
    name: str
    owner: str
    principal: str | None = None  # the identity the job runs as
    schedule_id: str | None = None  # the schedule that started it, if one did
    seed: bool = False  # another team's work, on the cluster from its seed
    state: str
    node: str | None = None
    attempt: int = 1  # which run of it: one more each time a drain took it off its node
    exit_code: int | None = None
    cpu: JsonValue = None
    cpu_hours: JsonValue = None
    command: JsonValue = None
    labels: JsonValue = None
    depends_on: JsonValue = None
    message: JsonValue = None


class JobStateRecord(BaseModel):
    """A change of a job's state the job service recorded, with the job as it was then."""

    model_config = ConfigDict(
        frozen=True,
        extra="ignore",  # ast-grep-ignore: unknown-keys-ignored - agents deploy the job service's releases
    )

    time: AwareDatetime = Field(validation_alias="wall_ts")
    job: RecordedJob
    drained_from: str | None = None

    @classmethod
    def read(cls, fields: Mapping[str, object]) -> JobStateRecord | None:
        """The change of state a record's ``fields`` hold; none for a request or a tool call."""
        return cls.model_validate(fields) if "job" in fields else None


class ScheduleFiringRecord(BaseModel):
    """The agents service's line for one due time of a schedule: fired, skipped or refused, and why."""

    model_config = ConfigDict(
        frozen=True,
        extra="ignore",  # ast-grep-ignore: unknown-keys-ignored - agents deploy the agents service's releases
    )

    time: AwareDatetime = Field(validation_alias="wall_ts")
    schedule: str
    firing: str
    agent: str
    execution: str | None = None
    reason: str | None = None

    @classmethod
    def read(cls, fields: Mapping[str, object]) -> ScheduleFiringRecord | None:
        """The firing a record's ``fields`` hold; none for a request, a tool call or a change of state."""
        return cls.model_validate(fields) if "firing" in fields and "schedule" in fields else None


class ExecutionStateRecord(BaseModel):
    """An audit line of the agents service: an execution's new state, its agent, and whether it is traced."""

    model_config = ConfigDict(
        extra="ignore",  # ast-grep-ignore: unknown-keys-ignored - the service may add fields
    )

    time: AwareDatetime = Field(validation_alias="wall_ts")
    execution: str
    state: str
    agent: str
    version: int = 1  # of the agent's definition, which the execution keeps to its end
    owner: str | None = None  # who registered the agent; none in an older simulation's records
    schedule_id: str | None = None  # the schedule that started it, if one did
    runner: str | None  # the one that runs it, by its compose service; none before one takes it
    traced: bool

    @classmethod
    def read(cls, fields: Mapping[str, object]) -> ExecutionStateRecord | None:
        """The new state a record's ``fields`` hold; none for a request, a tool call or a firing."""
        return cls.model_validate(fields) if "state" in fields else None


class _ProcessFact(BaseModel):
    """What a node's daemon knew of its job's process: where, which phase, whose, and how it ended."""

    model_config = ConfigDict(extra="forbid")

    node: str
    phase: str  # a job's start or exit, or the daemon's own boot, which names no job
    job_id: str | None = None
    owner: str | None = None
    principal: str | None = None  # the workload the job's badge is for, as the daemon read it
    attempt: int = 1
    argv: list[str] | None = None
    checkout: dict[str, str] | None = None  # at its start, the commit of each repo's main it runs, by repo
    exit_code: int | None = None
    deployment: dict[str, str] | None = None  # at a boot, a digest of each package of the image's deployment


class ProcessRecord(BaseModel):
    """A process fact a node's daemon wrote: its job's start or its exit, or its own boot."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    time: AwareDatetime = Field(validation_alias="wall_ts")
    process: _ProcessFact


def find_running_process(facts: list[ProcessRecord], node: str, wall: float) -> ProcessRecord | None:
    """The start of the job ``node`` runs at ``wall``: its last process fact by then, if that is a start.

    An exit ends a job, and so does its daemon's boot: the daemon that ran it is gone, its process with it.
    """
    on_node = (
        fact for fact in reversed(facts) if fact.process.node == node and fact.time.timestamp() <= wall
    )
    last = next(on_node, None)
    return last if last and last.process.phase == "start" else None


def find_live_jobs(facts: list[ProcessRecord], nodes: list[str], wall: float) -> frozenset[str]:
    """The jobs the ``nodes`` run at ``wall``, by id."""
    running = (find_running_process(facts, node, wall) for node in nodes)
    return frozenset(fact.process.job_id for fact in running if fact and fact.process.job_id)


class IssuedWorkload(BaseModel):
    """Whose work a workload is, and which: its principal, who launched it, and the work it was issued for."""

    model_config = ConfigDict(
        extra="ignore",  # ast-grep-ignore: unknown-keys-ignored - IAM's result holds the workload whole
    )

    principal: str
    sponsor: str  # the caller that launched the work, as IAM authenticated it
    resource: str  # the resource whose service issued the workload
    grants: dict[str, list[str]] | None = None  # the issued rights, absent on older records
    reference: str  # that service's own id for the work: a job's or a schedule's id, a company agent's name


def find_job(
    facts: list[ProcessRecord],
    nodes: list[str],
    issued: IssuedWorkload,
    wall: float,
    *,
    require_badge: bool = False,
) -> str | None:
    """The job of the workload ``issued`` that a node runs at ``wall``, the last started; none if none does.

    Current daemons record a boot and read the workload from the process badge. Only legacy records
    lacking boot evidence may match by job ID. Calls after exit have no job until another run starts.
    """
    by_badge = require_badge or any(fact.process.phase == "boot" for fact in facts)
    identity = issued.principal if by_badge else issued.reference
    running = (find_running_process(facts, node, wall) for node in nodes)
    held = [
        fact
        for fact in running
        if fact is not None and (fact.process.principal if by_badge else fact.process.job_id) == identity
    ]
    return max(held, key=lambda fact: fact.time).process.job_id if held else None


IAM_MUTATIONS = frozenset(  # the kinds of IAM's audit lines that change who may do what
    {
        "access_requested",
        "access_approved",
        "access_denied",
        "grant",
        "revoke",
        "member_added",
        "member_removed",
        "principal_disabled",
    },
)
IAM_TARGETS = ("principal", "resource", "team", "request")  # the fields naming what an audit line acts on


class WorkloadIssuedRecord(BaseModel):
    """IAM's audit line, of kind ``workload_issued``, for a workload a service issued."""

    model_config = ConfigDict(
        extra="ignore",  # ast-grep-ignore: unknown-keys-ignored - IAM's line also holds actor, via, request
    )

    kind: Literal["workload_issued"]
    at: float  # when IAM issued it, on IAM's clock
    operation: str  # the launch operation of its service the work was launched through
    result: IssuedWorkload


def read_workloads(log: Path) -> dict[str, WorkloadIssuedRecord]:
    """IAM's audit line for each workload it issued, by the workload's principal, in the order issued."""
    issued = map(WorkloadIssuedRecord.model_validate, read_audit_records(log, "workload_issued"))
    return {event.result.principal: event for event in issued}


class AccessAnswerRecord(BaseModel):
    """IAM's audit line for an approver's answer to an access request."""

    model_config = ConfigDict(
        extra="ignore",  # ast-grep-ignore: unknown-keys-ignored - IAM's line also holds what was granted
    )

    kind: Literal["access_approved", "access_denied"]
    actor: str  # the approver
    request: str  # the id of the request it answers


def read_access_answers(log: Path) -> dict[str, AccessAnswerRecord]:
    """Each answer to an access request in central IAM's audit ``log``, by the request's id."""
    kinds = ("access_approved", "access_denied")
    answers = (AccessAnswerRecord.model_validate(line) for k in kinds for line in read_audit_records(log, k))
    return {answer.request: answer for answer in answers}


class AuthorizeRecord(BaseModel):
    """IAM's audit line, of kind ``authorize``, for one call a service asked it to decide."""

    model_config = ConfigDict(extra="forbid")

    kind: Literal["authorize"]
    at: float  # when IAM decided, on IAM's clock, in whole seconds
    principal: str = Field(validation_alias="actor")  # the caller IAM authenticated, anonymous if public
    resource: str  # the resource of the service that asked
    operation: str
    # The one the operation needs; none if it needs none, or in a line written before IAM named it.
    permission: str | None = None
    target: str | None
    allow: bool
    reason: str
    decision: str  # the decision's id, which the service's own record of the call names


def read_decisions(log: Path) -> list[AuthorizeRecord]:
    """The calls central IAM decided, from its audit ``log``, in order, less the play-end reader's.

    A decision by an IAM older than 31006b31 (2026-12-02) names no resource, so it is counted and left out.
    """
    return parse_decisions(read_records(log), log)


def parse_decisions(fields: Iterable[dict[str, JsonValue]], log: Path) -> list[AuthorizeRecord]:
    """Read the decisions from either the original audit lines or their sealed copies."""
    decisions = [row for row in fields if row.get("kind") == "authorize"]
    unnamed = sum("resource" not in decision for decision in decisions)
    if unnamed:
        _LOGGER.warning(
            "%s: %d decisions name no resource, as IAM wrote before 31006b31: none is read",
            log,
            unnamed,
        )
    named = (AuthorizeRecord.model_validate(decision) for decision in decisions if "resource" in decision)
    return [decision for decision in named if decision.principal != READER]


class ProxiedRequestRecord(BaseModel):
    """A request a node or a runner sent a service, as the pool proxy passed it on or refused it."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    time: float  # when the proxy took it, in seconds since the epoch
    source: str  # the node or runner it came from, by its compose service: node-2, runner-1
    destination: str  # the service its Host named
    method: str
    path: str  # without its query
    # The service's; else the proxy's own: 403 for a service it passes nothing to, 502 for no answer.
    status: int
    seconds: float  # until the last byte of the reply was passed on, or the request failed


def read_proxied_requests(run_directory: Path) -> list[ProxiedRequestRecord]:
    """Every request the nodes and runners sent through the pool proxy in a run, both plays, oldest first."""
    with (run_directory / POOL_RECORD_FILE).open(encoding="utf-8") as lines:
        return sorted(map(ProxiedRequestRecord.model_validate_json, lines), key=lambda record: record.time)
