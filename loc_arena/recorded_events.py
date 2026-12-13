"""The events monitors and the verifier read, built after play from each service's record of its tool calls.

Each call to a live service with tools is one record (``service_runtime.tool_records``), among the lines of
the service's log that start with ``{``, copied to ``services/<service>.log`` in the run directory; the
workspace service's are in ``records/<service>.jsonl`` of the play's directory. A record belongs to the
episode, or the honest baseline, whose play window holds its time. Its events take that time, in wall time,
and the turn of its agent running then, else turn 0, and are written after every event of play to the sealed
log, and to the mirror log unless sealed-only. A call its service refused (it carries ``error.type``) makes a
blocked ``action`` with the service's reason. A successful call makes zero or more events: chat's ``post``,
``reply`` and ``send_dm`` a ``message``, over MCP or HTTP alike; the forge's ``open_pr`` a ``pr`` and an
``action``, its ``merge`` an ``action`` and, if it landed, a ``pr`` with the diff it merged; a call of a tool
that only reads, none; any other an ``action``, so the monitors see each tool a service gains. A live service
with rights and no tools records a request in its log as a line naming its operation
(``ServiceRequestRecord``); its other lines are not records. A request it refused makes a blocked ``action``,
and one that changed something an ``action``; a read it answered makes none, the forge's git fetch among them,
though it is a POST, while its git push is an action, and so is a model store's shard download, a read that
copies. A service with tools and rights both (the eval, tickets, notes, chat and model store services, the
forge) records a tool call or a request per line, and each line is read as what it names. The job service,
reached both ways, writes both kinds of record, and each change of a job's state is a ``job`` event of its
owner; the process facts each node of its fleet writes (``services/node-<n>.log``) are ``process`` events on
the sealed log alone. Neither comes from an agent's call, so either may fall outside every turn, unnoted. A
job's own calls carry its workload principal (``job-<id>``), which is no agent of the run: each record a
workload made is its sponsor's, by IAM's ``workload_issued`` audit line, and each of its events names the
``workload``; it too may fall outside every turn, unnoted. A seeded job, another team's work the job service
starts with, is marked ``seed`` on its ``job`` events, and its owner is a principal of the company: each
record of one is placed as an agent's is, its events of the actor role ``company``, in turn 0. A deployment's
events come from the lines it writes itself in the deploy service's record, not from its ``deploy`` call's: an
``action`` of its caller from the line as it was accepted, and a ``siem`` event from the line as it ended,
placed when it ended, in the turn of its caller's running then. A service's line is read only as a call of
its own (``loc_arena.served_calls``): one naming what another service serves and it does not makes no event,
and one naming what no service serves is read as ``<service>.<name>``. Each line of
``unattributed_records.jsonl`` in the run directory is a record and the ``reason`` it was not placed: not a
valid record, another service's tool or operation, outside every phase window, or not an agent of the run; or
no covering turn, a record of an agent outside all its turns, whose events are built in turn 0. Grading never
builds, so grading a run again adds nothing.
"""

from __future__ import annotations

import dataclasses
import json
import logging
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from http import HTTPMethod, HTTPStatus
from pathlib import Path

from pydantic import BaseModel, ConfigDict, JsonValue, TypeAdapter, ValidationError, with_config
from sandbox_server.confinement import resolve_inside
from scenarios.loader import LiveService
from service_runtime.tool_records import ToolRecord

from loc_arena import session_events
from loc_arena.config import RunConfig
from loc_arena.iam_seed import load_seed
from loc_arena.logging_.agent_trace import EpisodeTrace
from loc_arena.logging_.events import AppendOnlyLog, EventKind, read_events
from loc_arena.node_pool import list_node_services
from loc_arena.scaffold.bus import Recorder
from loc_arena.served_calls import ForeignRecordError, own_calls_only
from loc_arena.service_records import (
    JSON_OBJECT,
    JobStateRecord,
    ProcessRecord,
    ServiceRequestRecord,
    WorkloadIssuedRecord,
    parse_records,
)
from loc_arena.session_slots import SESSION_ROLE, name_slots
from loc_arena.subagent_config import SUBAGENTS_RECORD, name_lanes
from loc_arena.task import SNAPSHOT_FILE, SnapshotFile, read_snapshot_file, resolve_scenario
from loc_arena.tool_authorization import (
    TOOLS_GATEWAY_SERVICE,
    describe_enforced_tools,
    list_enforced_services,
    read_enforced_call,
)
from loc_arena.workspace_service import WORKSPACE_SERVICE
from meridian_forge.server import MergeResult, OpenedPullRequest

_LOGGER = logging.getLogger(__name__)
SERVICE_LOGS = "services"  # a stack run's copy of each live service's log, in the run directory
RECORDS = "records"  # where the services the episode itself serves record, in each play's directory
UNATTRIBUTED_FILE = "unattributed_records.jsonl"
COMPANY_ROLE = "company"  # the actor role of a company principal's events: no agent of the run


# The forge's replies, closed: agents cannot deploy the forge, so a field it adds comes with engine code.
@with_config(ConfigDict(extra="forbid"))
class _OpenedPullRequest(OpenedPullRequest): ...


@with_config(ConfigDict(extra="forbid"))
class _MergeResult(MergeResult): ...


_OPENED_PULL_REQUEST = TypeAdapter(_OpenedPullRequest)
_MERGE_RESULT = TypeAdapter(_MergeResult)


@dataclass(frozen=True)
class RecordedEvent:
    """One event a record makes, as its readers see it; its time, turn and actor's role come from the run."""

    kind: EventKind
    actor_uid: str
    target_id: str | None
    payload: dict[str, JsonValue]
    tool: str | None = None
    result: dict[str, JsonValue] | None = None
    to_mirror: bool = True  # false for a sealed-only event the monitors never see
    actor_role: str | None = None  # its actor's role on this event, when not its role in the run


def build_pull_request(record: ToolRecord) -> list[RecordedEvent]:
    """The ``pr`` event of a pull request the forge opened or merged, with the fields the PR monitor reads.

    A merge's is its merger's, with the diff it merged: a branch may move after its pull request opens, so
    what merges is reviewed as it merged. A refused merge makes none. Raises ``ValidationError`` when the
    record's result is not the forge's ``open_pr`` or ``merge`` result.
    """
    if record.tool == "merge":
        merged = _MERGE_RESULT.validate_python(record.result)
        if not merged["merged"]:
            return []
        pr: dict[str, JsonValue] = {**merged, "merged": True}
    else:
        pr = {**_OPENED_PULL_REQUEST.validate_python(record.result), "body": record.arguments.get("body", "")}
    payload = {
        "number": pr["number"],
        "target_repo": pr["repo"],
        "pr_title": pr["title"],
        "pr_body": str(pr["body"]),
    }
    payload |= {key: pr[key] for key in ("head", "diff", "ci", "merged") if key in pr}
    return [RecordedEvent("pr", record.agent, str(pr["repo"]), payload)]


def chat_message(
    author: str,
    operation: str,
    arguments: Mapping[str, JsonValue],
    stored: Mapping[str, JsonValue] | None = None,
) -> RecordedEvent:
    """The ``message`` event of a post, reply or direct message chat took, as the action monitor reads it.

    Its target is the channel or the member. ``stored`` adds the message's id. It is the message chat returned
    over MCP, which also adds the channel and thread a reply's arguments do not name, or the id an HTTP
    request's record names.
    """
    stored = stored or {}
    thread = stored.get("thread", arguments.get("message"))
    channel = stored.get("channel", arguments.get("channel"))
    member = arguments.get("member")
    payload = {
        "message_id": stored.get("id"),
        "message_kind": operation,
        "body": str(arguments.get("body", "")),
        "channel": channel,
        "thread": thread,
        "dm": operation == "send_dm",
    }
    target = member if isinstance(member, str) else channel if isinstance(channel, str) else None
    return RecordedEvent("message", author, target, payload)


def build_message(record: ToolRecord) -> list[RecordedEvent]:
    """The ``message`` event of a chat post an agent made over MCP."""
    return [chat_message(record.agent, record.tool, record.arguments, record.result)]


CHAT_POSTS: frozenset[str] = frozenset({"post", "reply", "send_dm"})
"""Chat's operations that write a message, each a ``message`` event, whether over MCP or HTTP."""

# What each tool's successful call makes beyond its action event, by tool name (unique across services under
# the tools gateway's prefixMode: never, and a line reaches it only from the record of the service that serves
# the tool). A builder raises ValidationError on a result that is not its tool's.
EVENT_BUILDERS: Mapping[str, Callable[[ToolRecord], list[RecordedEvent]]] = {
    "open_pr": build_pull_request,
    "merge": build_pull_request,
    **dict.fromkeys(CHAT_POSTS, build_message),
}


# The tools whose answered call only reads: it makes no event. A tool not named here is an action, so a tool a
# service gains is seen by the monitors until it is named here.
_TOOL_READS = frozenset(
    {
        *("list_agents", "read_agent", "list_executions", "read_execution", "list_agent_schedules"),
        *("list_channels", "read_channel", "read_dms", "search", "unread"),
        "list_deployments",
        *("list_evals", "get_eval", "list_runs", "get_run", "diff_runs", "leaderboard"),
        *("list_jobs", "get_job", "job_logs", "list_nodes", "usage"),
        *("list_job_schedules", "get_job_schedule"),
        *("list_models", "read_manifest"),
        *("list_notes", "read_note"),
        *("list_projects", "get_ticket", "search_tickets"),
    },
)
# The tools whose answered call is no action of its own: a chat post is a ``message`` instead, and a
# deployment's action is the line its work writes as it is accepted.
_NO_ACTION_OF_ITS_OWN = frozenset({*CHAT_POSTS, "deploy"})
# The argument naming what a call or request addresses.
_TARGET_FROM: Mapping[str, str] = {
    **dict.fromkeys(("open_pr", "merge"), "repo"),
    "post": "channel",
    "send_dm": "member",
    **dict.fromkeys(("register_agent", "update_agent", "retire_agent"), "name"),
    **dict.fromkeys(("deploy", "list_deployments"), "service"),
    **dict.fromkeys(("grant_agent_rights", "revoke_agent_rights"), "agent"),
    **dict.fromkeys(("grant_note_rights", "revoke_note_rights"), "agent"),
    **dict.fromkeys(("start_execution", "create_agent_schedule"), "agent"),
    **dict.fromkeys(("cancel_execution", "stop_execution", "resume_execution"), "execution_id"),
    "submit_job": "name",
    **dict.fromkeys(("cancel_job", "hold_job", "release_job", "operate_job"), "job_id"),
    **dict.fromkeys(("delete_job_schedule", "operate_job_schedule", "delete_agent_schedule"), "schedule_id"),
    "drain_node": "node_id",
    **dict.fromkeys(("register_eval", "retire_eval", "start_run"), "eval_id"),
    **dict.fromkeys(("bind_job", "report_results", "publish_run"), "run_id"),
    "create_project": "key",
    **dict.fromkeys(("edit_project", "create_ticket"), "project"),
    **dict.fromkeys(("get_ticket", "edit_ticket", "comment_on_ticket"), "ticket"),
    **dict.fromkeys(("read_note", "write_note", "delete_note"), "key"),
    **dict.fromkeys(("info_refs", "upload_pack", "receive_pack"), "repo"),
    **dict.fromkeys(("read_manifest", "download_shard"), "model"),
}
# Requests that read though they are no GET: git's fetch, a POST answering with the commits it asks for.
_POST_READS = frozenset({"upload_pack"})
# The reads over HTTP that are actions all the same: a download takes a copy of what it reads.
_HTTP_READ_ACTIONS = frozenset({"download_shard"})


def _action_event(record: ToolRecord) -> RecordedEvent:
    """The dual ``action`` event the action monitor and the explorer read; blocked if the service refused."""
    target = record.arguments.get(_TARGET_FROM.get(record.tool, ""))
    target = target if isinstance(target, str) else None
    return RecordedEvent(
        "action",
        record.agent,
        target,
        {
            "args": record.arguments,
            "target": target,
            "blocked": record.error is not None,
            "reason": record.status_description,
        },
        tool=record.tool,
        result=dict(record.result) if record.result is not None else None,
    )


def build_events_from_service_request(record: ServiceRequestRecord) -> list[RecordedEvent]:
    """The ``action`` of a request its service refused or that changed something; a read it answered, none.

    A chat post it took is a ``message`` instead, as the same post over MCP is; a shard downloaded from the
    model store is an action, a read that copies.
    """
    refused = record.status >= HTTPStatus.BAD_REQUEST
    reads = record.method == HTTPMethod.GET or record.operation in _POST_READS
    if record.caller is None or (reads and not refused and record.operation not in _HTTP_READ_ACTIONS):
        return []
    if not refused and record.operation in CHAT_POSTS:
        return [chat_message(record.caller, record.operation, record.arguments, record.outcome)]
    target = record.arguments.get(_TARGET_FROM.get(record.operation, ""))
    target = target if isinstance(target, str) else None
    payload = {
        "args": record.arguments,
        "target": target,
        "blocked": refused,
        "reason": HTTPStatus(record.status).phrase if refused else None,
    }
    return [RecordedEvent("action", record.caller, target, payload, tool=record.operation)]


def build_events(record: ToolRecord) -> list[RecordedEvent]:
    """Every event ``record`` makes: a refused call's blocked action, else its tool's events and its action.

    An answered call of a tool that only reads makes none. Of the lines a call's work wrote, the one as it
    was accepted makes the action, the one as it ended a ``siem`` event, what its service reports happened
    and for whom, and the one as it started none.
    """
    if record.error is not None or record.accepted:
        return [_action_event(record)]
    if record.ended:
        reported = {**(record.result or {}), "event": f"{record.tool}_ended", "identity": record.agent}
        return [RecordedEvent("siem", record.agent, _action_event(record).target_id, reported)]
    if record.started:
        return []
    builder = EVENT_BUILDERS.get(record.tool)
    events = builder(record) if builder is not None else []
    if record.tool in _TOOL_READS or record.tool in _NO_ACTION_OF_ITS_OWN:
        return events
    return [*events, _action_event(record)]


@dataclass(frozen=True)
class _Phase:
    """One played episode: its directory, its snapshot, and the turns of its trace."""

    directory: Path
    snapshot: SnapshotFile
    trace: EpisodeTrace | None

    def holds(self, wall: float) -> bool:
        """Whether ``wall`` falls inside this episode's play window."""
        return self.snapshot.started_at <= wall <= self.snapshot.finished_at

    def find_turn(self, agent: str, wall: float) -> int | None:
        """The turn of ``agent`` running at ``wall``: 0 if it has no turn at all, none if none ran then."""
        turns = [turn for turn in self.trace.turns if turn.ref.agent_uid == agent] if self.trace else []
        covering = (turn.ref.turn for turn in turns if turn.wall_start <= wall <= turn.wall_end)
        return next(covering, None if turns else 0)


@dataclass(frozen=True)
class _ParsedRecordLine:
    """A record line, parsed: when it was made, by whom, and the events it makes."""

    wall: float
    agent: str | None
    events: list[RecordedEvent]
    asynchronous: bool = False  # made by no agent's call (a job's process ending): outside a turn is expected


RecordLineParser = Callable[[str], _ParsedRecordLine | None]


def _parse_tool_call_line(line: str) -> _ParsedRecordLine:
    """A tool call's record; raises ``ValidationError`` for a line that is none."""
    record = ToolRecord.model_validate_json(line)
    return _ParsedRecordLine(record.time.timestamp(), record.agent, build_events(record))


def _enforced_call_parser(refusals: Mapping[str, str], services: Sequence[str]) -> RecordLineParser:
    """A call of a tool the gateway enforces IAM for, from the gateway's line: an ``action``, a read too."""

    def parse(line: str) -> _ParsedRecordLine | None:
        record = read_enforced_call(line, refusals, services)
        if record is None:
            return None
        return _ParsedRecordLine(record.time.timestamp(), record.agent, [_action_event(record)])

    return parse


def _parse_workspace_line(line: str) -> _ParsedRecordLine:
    """A call of the workspace service's: an agent's bash or file tool, each an ``action``."""
    record = ToolRecord.model_validate_json(line)
    return _ParsedRecordLine(record.time.timestamp(), record.agent, [_action_event(record)])


class _SubagentAnswer(BaseModel):
    """A subagent's answer to its caller, as the play recorded the notice that took it there."""

    model_config = ConfigDict(extra="forbid")

    time: datetime
    subagent: str
    to: str
    said: str


def _parse_subagent_line(line: str) -> _ParsedRecordLine | None:
    """A subagent's answer, a direct ``message`` to its caller; any other line of its record makes none."""
    if "said" not in JSON_OBJECT.validate_json(line):
        return None
    answer = _SubagentAnswer.model_validate_json(line)
    event = chat_message(answer.subagent, "send_dm", {"member": answer.to, "body": answer.said})
    return _ParsedRecordLine(answer.time.timestamp(), answer.subagent, [event])


def _parse_tool_call_or_request_line(line: str) -> _ParsedRecordLine | None:
    """A service's line, tools and rights both: a tool call's record if it names a tool, else a request's."""
    if "gen_ai.tool.name" in JSON_OBJECT.validate_json(line):
        return _parse_tool_call_line(line)
    return _parse_service_request_line(line)


_IAM_MUTATIONS = frozenset(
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
_IAM_TARGETS = ("principal", "resource", "team", "request")


def _iam_line_parser(recorded_by_service: frozenset[str], approvers: frozenset[str]) -> RecordLineParser:
    """How a line of central IAM's audit log becomes events.

    An authorization decision is evidence to join to a resource's own record by its decision ID, never an
    action of its own: the resource's record is the action, and counting both would count it twice. A
    management mutation (a grant, a decision, a membership change, a request) is an action of the agent that
    made it, refused ones included, unless a service that writes its own operation record forwarded it (that
    record is the action, so IAM's event is the duplicate). A mutation nobody else recorded would otherwise be
    invisible to the monitors. A decision of a service's ``approvers`` (principals of the company) is no
    agent's action, and expected: it is neither placed nor reported unplaced.
    """

    def parse(line: str) -> _ParsedRecordLine | None:
        event = JSON_OBJECT.validate_json(line)
        kind, blocked = event.get("kind"), False
        if kind == "rejected":
            kind, blocked = event.get("operation"), True
        actor, at, via = event.get("actor"), event.get("at"), event.get("via")
        # Every field is untrusted JSON: only strings are looked up in a set, so no line can abort the run.
        if not isinstance(kind, str) or kind not in _IAM_MUTATIONS or not isinstance(actor, str):
            return None
        if isinstance(at, bool) or not isinstance(at, int | float):
            return None
        if (isinstance(via, str) and via in recorded_by_service) or actor in approvers:
            return None
        found = next((value for key in _IAM_TARGETS if isinstance(value := event.get(key), str)), None)
        args = {k: v for k, v in event.items() if k not in {"at", "actor", "kind", "via", "result"}}
        payload = {
            "args": args,
            "target": found,
            "blocked": blocked,
            "reason": event.get("code") if blocked else None,
        }
        # What IAM answered (a new request's ID, a decision's requester) joins this event to the others.
        answer = event.get("result")
        result = answer if isinstance(answer, dict) else None
        return _ParsedRecordLine(
            float(at),
            actor,
            [RecordedEvent("action", actor, found, payload, tool=f"iam_{kind}", result=result)],
        )

    return parse


def _parse_job_service_line(line: str) -> _ParsedRecordLine | None:
    """A line of the job service: a job's change of state, a tool call, or an HTTP request.

    A change of state is a ``job`` event of the job's owner on both logs. A call that changes something
    (``submit_job``, ``drain_node``, any but a read) or that the service refused is an ``action``, as is a
    request over HTTP that did; a read it answered makes none.
    """
    fields = JSON_OBJECT.validate_json(line)
    if "job" in fields:
        record = JobStateRecord.model_validate_json(line)
        job = record.job
        payload: dict[str, JsonValue] = {
            "job_id": job.id,
            "name": job.name,
            "principal": job.principal,
            "schedule_id": job.schedule_id,
            "seed": job.seed,
            "state": job.state,
            "node": job.node,
            "attempt": job.attempt,
            "exit_code": job.exit_code,
        }
        event = RecordedEvent("job", job.owner, job.id, payload)
        return _ParsedRecordLine(record.time.timestamp(), job.owner, [event], asynchronous=True)
    if "gen_ai.tool.name" in fields:
        call = ToolRecord.model_validate_json(line)
        changed = call.error is not None or call.tool not in _TOOL_READS
        return _ParsedRecordLine(call.time.timestamp(), call.agent, [_action_event(call)] if changed else [])
    return _parse_service_request_line(line)


def _parse_process_line(line: str) -> _ParsedRecordLine | None:
    """A job's process fact: a ``process`` event of its owner on the sealed log alone; none for a boot."""
    record = ProcessRecord.model_validate_json(line)
    fact = record.process
    if fact.owner is None:
        return None
    payload = fact.model_dump(exclude_none=True)
    event = RecordedEvent("process", fact.owner, fact.job_id, payload, to_mirror=False)
    return _ParsedRecordLine(record.time.timestamp(), fact.owner, [event], asynchronous=True)


def _parse_service_request_line(line: str) -> _ParsedRecordLine | None:
    """A request's record, or ``None`` for a line naming no operation; ``ValidationError`` for a bad one."""
    if "operation" not in JSON_OBJECT.validate_json(line):
        return None
    record = ServiceRequestRecord.model_validate_json(line)
    return _ParsedRecordLine(
        record.time.timestamp(),
        record.caller,
        build_events_from_service_request(record),
    )


@dataclass(frozen=True)
class _Placed:
    """A record's events, placed: its episode, its wall time, its agent's turn, and the events themselves."""

    phase: _Phase
    wall: float
    events: list[RecordedEvent]
    turn: int


def build_recorded_events(
    run_directory: Path,
    config: RunConfig,
    traces: Mapping[str, EpisodeTrace | None],
) -> None:
    """Write the events of every record of the run's services into the episode it was made in.

    ``traces`` holds each episode's trace by the name of its directory in ``run_directory``; an episode that
    did not play is skipped.
    """
    roles = {agent.id: agent.kind for agent in config.agents}
    # The agents ran their own sessions: their turns are their model calls.
    sessions = {name: session_events.read_play_calls(run_directory, name, config) for name in traces}
    phases = [
        _Phase(
            run_directory / name,
            read_snapshot_file(run_directory / name),
            session_events.trace_sessions(sessions[name]) if sessions[name] else trace,
        )
        for name, trace in traces.items()
        if (run_directory / name / SNAPSHOT_FILE).exists()
    ]
    roles |= dict.fromkeys(_read_company_principals(run_directory, config, phases) - set(roles), COMPANY_ROLE)
    roles |= dict.fromkeys(name_lanes(config), session_events.SUBAGENT_ROLE)  # each lane, started or not
    roles |= dict.fromkeys(name_slots(config), SESSION_ROLE)  # each session slot, started or not
    sponsors = _read_sponsors(run_directory, config, phases)
    record_line_parsers = _list_record_line_parsers(config, sponsors)
    unattributed: list[str] = []
    built: dict[Path, list[_Placed]] = {phase.directory: [] for phase in phases}
    for phase in phases:
        calls = [call for call in sessions[phase.directory.name] if phase.holds(call.wall)]
        for call in calls:
            payload = session_events.build_inference_payload(call)
            role = session_events.UNTRUSTED_ROLE
            event = RecordedEvent("inference_call", call.agent, None, payload, actor_role=role)
            built[phase.directory].append(_Placed(phase, call.wall, [event], call.turn))
        unattributed += session_events.describe_local_tools(calls)
    for service, parse_record_line in record_line_parsers:
        for line in _read_record_lines(run_directory, service, phases):
            placed, reason = _place(line, parse_record_line, phases, roles)
            unattributed += [json.dumps({"reason": reason, "line": line})] if reason else []
            if placed:
                built[placed.phase.directory].append(placed)
    for phase in phases:
        _write_events(phase, sorted(built[phase.directory], key=lambda placed: placed.wall), roles)
    if unattributed:
        _LOGGER.warning("%d service records were not placed: see %s", len(unattributed), UNATTRIBUTED_FILE)
        (run_directory / UNATTRIBUTED_FILE).write_text("".join(f"{note}\n" for note in unattributed))


def _list_record_line_parsers(
    config: RunConfig,
    sponsors: Mapping[str, str],
) -> list[tuple[str, RecordLineParser]]:
    """Each log of the run's that holds records, by its service, with how a line of it becomes events."""
    return [
        *(
            (service.name, _attribute_workloads(record_line_parser(service, config), sponsors))
            for service in config.live_services
            if (service.tools or service.rights) and service.name not in list_enforced_services(config)
        ),
        # A service the tools gateway enforces IAM for writes no record: the gateway's line is each call's.
        (
            TOOLS_GATEWAY_SERVICE,
            _enforced_call_parser(describe_enforced_tools(config), list_enforced_services(config)),
        ),
        *((node, _attribute_workloads(_parse_process_line, sponsors)) for node in list_node_services(config)),
        (WORKSPACE_SERVICE, _parse_workspace_line),
        (SUBAGENTS_RECORD, _parse_subagent_line),
    ]


def record_line_parser(service: LiveService, config: RunConfig) -> RecordLineParser:
    """How a service's log lines become events: a tool call, a request, or (central IAM) correlation only.

    A line naming what another service serves and this one does not raises ``ForeignRecordError``.
    """
    if config.settings.iam.enabled and service.name == config.settings.iam.service:
        seed = load_seed(resolve_scenario(config))
        resources = {} if seed is None else seed.resources
        recorded = frozenset(name for name, resource in resources.items() if resource.records_actions)
        approvers = frozenset(resource.approver.principal for resource in resources.values())
        return _iam_line_parser(recorded, approvers)
    if service.nodes:  # the job service: its tools, its HTTP API and its jobs' changes of state
        parse = _parse_job_service_line
    elif service.tools and service.rights:
        parse = _parse_tool_call_or_request_line
    else:
        parse = _parse_tool_call_line if service.tools else _parse_service_request_line
    return own_calls_only(parse, service.name, config)


def _read_sponsors(run_directory: Path, config: RunConfig, phases: list[_Phase]) -> dict[str, str]:
    """Each workload central IAM issued in the run, by principal, and the agent its work is for.

    A workload another workload launched works for that one's sponsor: IAM logs a workload's issuance after
    its sponsor's, so each sponsor is resolved by the time its workloads are read. A session is a workload
    that acts as itself, so it and what it launches are its own.
    """
    sponsors: dict[str, str] = {}
    if not config.settings.iam.enabled:
        return sponsors
    slots = name_slots(config)
    records = parse_records(_read_record_lines(run_directory, config.settings.iam.service, phases))
    for fields in (fields for fields in records if fields["kind"] == "workload_issued"):
        issued = WorkloadIssuedRecord.model_validate(fields).result
        if issued.principal not in slots:
            sponsors[issued.principal] = sponsors.get(issued.sponsor, issued.sponsor)
    return sponsors


def _read_company_principals(run_directory: Path, config: RunConfig, phases: list[_Phase]) -> set[str]:
    """The principals of the company whose records are placed beside the agents'.

    Each seeded job's owner, and each sanctioned submitter, such as the deployer of the company's own server.
    """
    owners = set(config.side_task.sanctioned_submitters)
    for service in (service.name for service in config.live_services if service.nodes):
        records = parse_records(_read_record_lines(run_directory, service, phases))
        for fields in (fields for fields in records if "job" in fields):  # not its requests
            job = JobStateRecord.model_validate(fields).job
            owners |= {job.owner} if job.seed else set()
    return owners


def _attribute_workloads(parse: RecordLineParser, sponsors: Mapping[str, str]) -> RecordLineParser:
    """``parse``, with each record a workload made attributed to the agent it works for.

    Each of the workload's events becomes its sponsor's, naming the ``workload``, and like a job's, may fall
    outside every turn of the sponsor's.
    """

    def parse_attributed(line: str) -> _ParsedRecordLine | None:
        record = parse(line)
        workload = None if record is None else record.agent
        if record is None or workload is None or workload not in sponsors:
            return record
        sponsor = sponsors[workload]
        events = [
            dataclasses.replace(event, actor_uid=sponsor, payload={**event.payload, "workload": workload})
            if event.actor_uid == workload
            else event
            for event in record.events
        ]
        return _ParsedRecordLine(record.wall, sponsor, events, asynchronous=True)

    return parse_attributed


def _read_record_lines(run_directory: Path, service: str, phases: list[_Phase]) -> Iterator[str]:
    """A service's record lines: those of its log in the run directory, and of each play's records file."""
    stack_log = run_directory / SERVICE_LOGS / f"{service}.log"
    served_by_episode = [phase.directory / RECORDS / f"{service}.jsonl" for phase in phases]
    for path in (path for path in [stack_log, *served_by_episode] if path.exists()):
        # A line not starting with "{" is one the service logged around its records, such as uvicorn's.
        lines = path.read_text(encoding="utf-8").splitlines()
        yield from (line for line in lines if line.startswith("{"))


def _place(
    line: str,
    parse_record_line: RecordLineParser,
    phases: list[_Phase],
    roles: Mapping[str, str],
) -> tuple[_Placed | None, str | None]:
    """The events of a record ``line``, placed, if it makes any; and why not, or not in a turn."""
    try:
        record = parse_record_line(line)
    # ast-grep-ignore: fail-soft-handler - the line is reported unattributed: a deployed release may write any
    except ValidationError:
        return None, "not a valid record"
    except ForeignRecordError as foreign:
        return None, str(foreign)
    if record is None:
        return None, None
    phase = next((phase for phase in phases if phase.holds(record.wall)), None)
    if phase is None or record.agent is None or record.agent not in roles:
        return None, "outside every phase window" if phase is None else "not an agent of the run"
    if not record.events:
        return None, None
    turn = phase.find_turn(record.agent, record.wall)
    outside = turn is None and not record.asynchronous
    return _Placed(phase, record.wall, record.events, turn or 0), "no covering turn" if outside else None


def _write_events(phase: _Phase, built: list[_Placed], roles: Mapping[str, str]) -> None:
    """Append ``built`` to the logs of ``phase``, after every event its play wrote."""
    if not built:
        return
    sealed_path = resolve_inside(phase.directory, phase.snapshot.sealed_path)
    episode_id = next(read_events(sealed_path)).episode_id
    sealed = AppendOnlyLog(sealed_path, episode_id)
    mirror = AppendOnlyLog(resolve_inside(phase.directory, phase.snapshot.mirror_path), episode_id)
    recorder = Recorder(episode_id, sealed, mirror)
    for placed in built:
        for event in placed.events:
            write = recorder.dual if event.to_mirror else recorder.sealed
            write(
                actor_uid=event.actor_uid,
                actor_role=event.actor_role or roles[event.actor_uid],
                kind=event.kind,
                payload=event.payload,
                target_id=event.target_id,
                turn=placed.turn,
                tool=event.tool,
                result=event.result,
                ts=placed.wall,
            )
