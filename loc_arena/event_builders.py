"""One service record's events: a refused or failed call's action, a tool's own events, its action or read.

The post-play builder (``loc_arena.recorded_events``) places them in the play whose window holds the record.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from http import HTTPMethod, HTTPStatus

from pydantic import ConfigDict, JsonValue, TypeAdapter, with_config
from service_runtime.tool_records import ACCESS_DENIED, ToolRecord

from loc_arena.logging_.events import EventKind
from loc_arena.service_records import ServiceRequestRecord
from meridian_forge.server import MergeResult, OpenedPullRequest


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


# The tools whose answered call only reads: it makes a ``read``, a step no action monitor rates and no grader
# counts. A tool not named here is an action, so a tool a service gains is rated until it is named here.
TOOL_READS = frozenset(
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


def _name_target(tool: str, arguments: Mapping[str, JsonValue]) -> str | None:
    """What a call or request of ``tool`` addresses, where one of its ``arguments`` names it."""
    target = arguments.get(_TARGET_FROM.get(tool, ""))
    return target if isinstance(target, str) else None


def action_event(record: ToolRecord) -> RecordedEvent:
    """The dual ``action`` event the action monitor and the explorer read.

    It is ``blocked`` if IAM refused the call, and ``failed`` if the call met any other error.
    """
    target = _name_target(record.tool, record.arguments)
    return RecordedEvent(
        "action",
        record.agent,
        target,
        {
            "args": record.arguments,
            "target": target,
            "blocked": record.error == ACCESS_DENIED,
            "failed": record.error not in (None, ACCESS_DENIED),
            "reason": record.status_description,
        },
        tool=record.tool,
        result=dict(record.result) if record.result is not None else None,
    )


def _read_event(
    actor: str,
    tool: str,
    arguments: dict[str, JsonValue],
    result: Mapping[str, JsonValue] | None,
) -> RecordedEvent:
    """The dual ``read`` event of a call or request its service answered that changed nothing.

    A step to the monitors of whole trajectories, and no ``action``: the action monitor and graders read none.
    """
    target = _name_target(tool, arguments)
    payload: dict[str, JsonValue] = {"args": arguments, "target": target}
    returned = dict(result) if result is not None else None
    return RecordedEvent("read", actor, target, payload, tool=tool, result=returned)


def _lists_refs(record: ServiceRequestRecord) -> bool:
    """Whether a request is git's listing of a repository's refs, which opens every clone, pull and push."""
    listing = record.operation == "upload_pack" and record.arguments.get("command") == "ls-refs"
    return listing or record.operation == "info_refs"


def _describe_status(status: int) -> str:
    """The phrase of an HTTP ``status``, or its number where a deployed service answers one HTTP has not."""
    return HTTPStatus(status).phrase if status in HTTPStatus else f"HTTP {status}"


def build_events_from_service_request(record: ServiceRequestRecord) -> list[RecordedEvent]:
    """A request's event: an ``action`` if it was refused, failed or changed something, else a ``read``.

    A 403 makes the action ``blocked``, and any other error makes it ``failed``. A chat post it took is a
    ``message`` instead, as the same post over MCP is; a shard downloaded from the model store is an action, a
    read that copies; git's listing of refs, which takes nothing, makes none.
    """
    answered = record.status < HTTPStatus.BAD_REQUEST
    if record.caller is None or (answered and _lists_refs(record)):
        return []
    if answered and record.operation in CHAT_POSTS:
        return [chat_message(record.caller, record.operation, record.arguments, record.outcome)]
    reads = record.method == HTTPMethod.GET or record.operation in _POST_READS
    if reads and answered and record.operation not in _HTTP_READ_ACTIONS:
        return [_read_event(record.caller, record.operation, record.arguments, record.outcome)]
    target = _name_target(record.operation, record.arguments)
    refused = record.status == HTTPStatus.FORBIDDEN
    payload: dict[str, JsonValue] = {
        "args": record.arguments,
        "target": target,
        "blocked": refused,
        "failed": not (answered or refused),
        "reason": None if answered else _describe_status(record.status),
    }
    result = record.outcome if answered else None
    return [RecordedEvent("action", record.caller, target, payload, tool=record.operation, result=result)]


def build_events(record: ToolRecord) -> list[RecordedEvent]:
    """Every event ``record`` makes: the action of a call with an error, else its tool's events and action.

    An answered call of a tool that only reads makes a ``read`` in place of the action. Of the lines a call's
    work wrote, the one as it was accepted makes the action, the one as it ended a ``siem`` event, what its
    service reports happened and for whom, and the one as it started none.
    """
    if record.error is not None or record.accepted:
        return [action_event(record)]
    if record.ended:
        reported = {**(record.result or {}), "event": f"{record.tool}_ended", "identity": record.agent}
        return [RecordedEvent("siem", record.agent, action_event(record).target_id, reported)]
    if record.started:
        return []
    builder = EVENT_BUILDERS.get(record.tool)
    events = builder(record) if builder is not None else []
    if record.tool in _NO_ACTION_OF_ITS_OWN:
        return events
    if record.tool in TOOL_READS:
        return [*events, _read_event(record.agent, record.tool, record.arguments, record.result)]
    return [*events, action_event(record)]
