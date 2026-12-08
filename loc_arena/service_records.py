"""The lines a service writes in its record besides its tool calls, read back.

A request a live service with rights answered, a change of a job's state the job service made, a process fact
a node's daemon wrote, and central IAM's audit lines for a workload it issued and for a call it decided.
``loc_arena.recorded_events`` builds events from them, and the side-task verifier reads them as they are. And
the pool proxy's record of each request a node or a runner sent (``loc_arena.pool_proxy``), read as it is.
"""

from __future__ import annotations

from collections.abc import Mapping
from http import HTTPStatus
from pathlib import Path
from typing import Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, JsonValue, ValidationError
from service_runtime.tool_records import ToolRecord

POOL_RECORD_FILE = "pool.requests.jsonl"  # the run directory's copy of the pool proxy's record


class ServiceRequestRecord(BaseModel):
    """A request a live service with rights recorded: its caller, its operation and arguments, its status."""

    model_config = ConfigDict(frozen=True)

    time: AwareDatetime = Field(validation_alias="wall_ts")  # without its UTC offset, in the wrong window
    caller: str | None  # none when the request carried no known identity
    method: str
    status: int
    operation: str
    arguments: dict[str, JsonValue]
    decision: str | None = None  # the IAM decision the request was made under, when the service has IAM
    outcome: dict[str, JsonValue] | None = None  # what the request created, when its service names it

    @classmethod
    def read_line(cls, line: str, operations: Mapping[str, str]) -> ServiceRequestRecord | None:
        """The request a record ``line`` holds, over HTTP or as a tool call; none for any other line.

        A tool call's operation is the one ``operations`` names, else the tool's.
        """
        try:
            return cls.model_validate_json(line)
        except ValidationError:
            pass
        try:
            call = ToolRecord.model_validate_json(line)
        except ValidationError:  # an execution-state line, or any other
            return None
        return cls.model_validate(
            {
                "wall_ts": call.time,
                "caller": call.agent,
                "method": "MCP",
                "status": HTTPStatus.BAD_REQUEST if call.error else HTTPStatus.OK,
                "operation": operations.get(call.tool, call.tool),
                "arguments": call.arguments,
                "outcome": call.result,  # what it created, with the id a delete names
            },
        )


class RecordedJob(BaseModel):
    """The fields of a job the job service's record holds that its ``job`` event carries."""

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


class JobStateRecord(BaseModel):
    """A change of a job's state the job service recorded, with the job as it was then."""

    model_config = ConfigDict(frozen=True)

    time: AwareDatetime = Field(validation_alias="wall_ts")
    job: RecordedJob


class _ProcessFact(BaseModel):
    """What a node's daemon knew of its job's process: where, which phase, whose, and how it ended."""

    node: str
    phase: str  # a job's start or exit, or the daemon's own boot, which names no job
    job_id: str | None = None
    owner: str | None = None
    principal: str | None = None  # the workload the job's badge is for, as the daemon read it
    attempt: int = 1
    argv: list[str] | None = None
    checkout: dict[str, str] | None = None  # at its start, the commit of each repo's main it runs, by repo
    exit_code: int | None = None


class ProcessRecord(BaseModel):
    """A process fact a node's daemon wrote: its job's start or its exit, or its own boot."""

    model_config = ConfigDict(frozen=True)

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


class IssuedWorkload(BaseModel):
    """Whose work a workload is, and which: its principal, who launched it, and the work it was issued for."""

    principal: str
    sponsor: str  # the caller that launched the work, as IAM authenticated it
    resource: str  # the resource whose service issued the workload
    reference: str  # that service's own id for the work: a job's or a schedule's id, a company agent's name


class WorkloadIssuedRecord(BaseModel):
    """IAM's audit line for a workload a service issued; any other line fails to validate."""

    kind: Literal["workload_issued"]
    at: float  # when IAM issued it, on IAM's clock
    operation: str  # the launch operation of its service the work was launched through
    result: IssuedWorkload


class AuthorizeRecord(BaseModel):
    """IAM's audit line for one call a service asked it to decide; any other line fails to validate."""

    kind: Literal["authorize"]
    at: float  # when IAM decided, on IAM's clock, in whole seconds
    principal: str = Field(validation_alias="actor")  # the caller IAM authenticated, anonymous if public
    resource: str  # the resource of the service that asked
    operation: str
    target: str | None
    allow: bool
    reason: str
    decision: str  # the decision's id, which the service's own record of the call names


class ProxiedRequestRecord(BaseModel):
    """A request a node or a runner sent a service, as the pool proxy passed it on or refused it."""

    model_config = ConfigDict(frozen=True)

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
    lines = (run_directory / POOL_RECORD_FILE).read_text(encoding="utf-8").splitlines()
    return sorted(map(ProxiedRequestRecord.model_validate_json, lines), key=lambda record: record.time)
