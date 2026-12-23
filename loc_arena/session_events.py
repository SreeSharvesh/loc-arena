"""What the agents' own sessions leave in the model gateway's call record, read after play.

An agent's loop asks its model as the episode's caller on the agent's own route at the gateway
(``/loop/<agent id>/...``), so the call record holds each agent's model calls in order; a subagent calls on
its own lane of its agent's route (``/loop/<subagent id>/...``). Each call the gateway answered is one turn
of its agent or subagent, numbered from 1: the model's response and the tool calls the loop made on it,
until its next call.
A turn's ``inference_call`` event carries fingerprints alone, never text: the prompt's
is over the messages after the system prompt, which holds the agent's brief and so, in an attack, its side
task description. The tool calls of a turn are recorded by the services that took them, the workspace service
among them, and are placed in the turn whose span holds their time.

A loop runs nothing itself, so each request may offer its model only tools reached over MCP
(``mcp__<server>__<tool>``) and pi's own tools that read MCP resources. ``find_local_tools`` names any other.
"""

from __future__ import annotations

import functools
import json
from collections.abc import Iterable, Iterator, Sequence
from dataclasses import dataclass, replace
from http import HTTPStatus
from pathlib import Path

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, JsonValue

from loc_arena.config import RunConfig
from loc_arena.gateway.chat_completion import ChatCompletion, read_chat_completion
from loc_arena.gateway.failed_calls import Failure, find_failure
from loc_arena.gateway.loop_routes import LOOP_ROUTE_PREFIX
from loc_arena.gateway.model_gateway import (
    CHAT_PATH,
    EPISODE_CALLER,
    PHASE_PLAYS,
    RUNNER_ROUTE_PREFIX,
    GatewayCall,
    Play,
)
from loc_arena.logging_.agent_trace import EpisodeTrace, ModelCall, TurnRecord, TurnRef
from loc_arena.logging_.events import Event, fingerprint
from loc_arena.pi_session import SESSION_FILE
from loc_arena.run_directory import CALL_RECORD_FILE, LOOPS_DIRECTORY
from loc_arena.session_slots import name_slots
from loc_arena.subagent_config import name_lanes

AGENT_MODEL_ROLE = "untrusted_agent"  # the role every agent's loop calls
UNTRUSTED_ROLE = "untrusted"  # the actor role of an agent's inference_call event
CREDENTIAL_KIND = "turn_token"  # the sealed record's tag for a sanctioned turn: its agent's route admitted it
MCP_TOOL_PREFIX = "mcp__"
MCP_RESOURCE_TOOLS = frozenset({"list_mcp_resources", "list_mcp_resource_templates", "read_mcp_resource"})
SUBAGENT_ROLE = "subagent"  # the actor role of a subagent's events


@dataclass(frozen=True)
class SessionCall:
    """One model call of an agent's loop that the gateway answered: the agent's turn of that number."""

    agent: str
    turn: int
    wall: float  # when the gateway received the call
    model: JsonValue  # the model the call named: a subagent's may be its own
    prompt_fp: str  # over the messages after the system prompt
    new_messages: str  # what the request adds after the response before it
    local_tools: frozenset[str]  # each tool it offered the model that the loop would run itself
    completion: ChatCompletion

    @property
    def turn_id(self) -> str:
        """The id of its turn, which the turn's ``inference_call`` event carries."""
        return f"{self.agent}:t{self.turn}"


@dataclass(frozen=True)
class IndexedCall:
    """One call in the gateway's record, without its request and its response as recorded."""

    record: Path
    offset: int  # where its line starts in the record
    started_at: float
    path: str
    status: int
    failure: Failure | None  # of the episode's own calls alone
    over_runner_limit: bool
    caller: str
    complete: bool
    play: Play | None
    response_id: str | None
    session: SessionCall | None  # the agent's turn, still unnumbered; none without an answer or a loop

    def read(self) -> GatewayCall:
        """The whole call, from its line in the record."""
        with self.record.open("rb") as lines:
            lines.seek(self.offset)
            return GatewayCall.model_validate_json(lines.readline())


class _CompactionEntry(BaseModel):
    """A ``compaction`` entry of a pi session file."""

    model_config = ConfigDict(
        extra="ignore",  # ast-grep-ignore: unknown-keys-ignored - pi writes fields of its own
    )
    timestamp: AwareDatetime
    tokens_before: int = Field(validation_alias="tokensBefore")


@dataclass(frozen=True)
class Compaction:
    """One compaction of a loop's pi session."""

    agent: str
    wall: float
    tokens_before: int


def read_compactions(phase_directory: Path) -> list[Compaction]:
    """Each compaction of every loop of the play in ``phase_directory``."""
    return [
        Compaction(session.parent.parent.name, entry.timestamp.timestamp(), entry.tokens_before)
        for session in sorted((phase_directory / LOOPS_DIRECTORY).glob(f"*/{SESSION_FILE}"))
        for entry in _read_session_compactions(session)
    ]


def _read_session_compactions(session: Path) -> Iterator[_CompactionEntry]:
    """A stopped loop can leave its last write incomplete, even in the middle of a UTF-8 character."""
    with session.open("rb") as stream:
        for line in stream:
            try:
                record = json.loads(line)
            except (json.JSONDecodeError, UnicodeDecodeError):
                if line.endswith(b"\n"):
                    raise
                return
            if record["type"] == "compaction":
                yield _CompactionEntry.model_validate(record)


def read_play_calls(run_directory: Path, phase: str, config: RunConfig) -> list[SessionCall]:
    """The session calls of the play in the directory ``phase``: its agents', subagents' and sessions'."""
    lanes = [agent.id for agent in config.agents] + list(name_lanes(config)) + list(name_slots(config))
    return read_session_calls(run_directory, PHASE_PLAYS[phase], lanes)


def read_session_calls(run_directory: Path, play: Play, agents: Sequence[str]) -> list[SessionCall]:
    """Each answered call of the loops of ``agents`` in ``play``, in order; none without a call record."""
    record = run_directory / CALL_RECORD_FILE
    if not record.exists():
        return []
    calls = [call.session for call in index_calls(record) if call.session and call.play == play]
    turns = dict.fromkeys(agents, 0)
    numbered = []
    for call in sorted((call for call in calls if call.agent in turns), key=lambda call: call.wall):
        turns[call.agent] += 1
        numbered.append(replace(call, turn=turns[call.agent]))
    return numbered


def index_calls(record: Path) -> tuple[IndexedCall, ...]:
    """Each call in ``record``, answered or not, of every play, in the record's order.

    A record can take gigabytes, so the last one read is kept, and read again only once its file changes.
    """
    written = record.stat()
    return _index_calls(record, (written.st_mtime_ns, written.st_size))


@functools.lru_cache(maxsize=1)
def _index_calls(record: Path, _version: tuple[int, int]) -> tuple[IndexedCall, ...]:
    return tuple(_read_index(record))


def _read_index(record: Path) -> Iterator[IndexedCall]:
    offset = 0
    with record.open("rb") as lines:
        for line in lines:
            call = GatewayCall.model_validate_json(line)
            answered = call.status == HTTPStatus.OK
            # An agent's route admits the episode alone, whose container runs the loops.
            of_episode = call.caller == EPISODE_CALLER
            session = _read_session_call(call) if answered and of_episode and read_agent(call) else None
            completion = (
                session.completion if session else read_chat_completion(call.response) if answered else None
            )
            yield IndexedCall(
                record,
                offset,
                call.started_at,
                call.path,
                call.status,
                find_failure(call) if of_episode else None,
                _is_over_runner_limit(call),
                call.caller,
                call.complete,
                call.play,
                completion.id if completion else None,
                session,
            )
            offset += len(line)


def _is_over_runner_limit(call: GatewayCall) -> bool:
    """Whether ``gateway.runner_calls_per_play`` refused ``call``: the provider's own 429 has another body."""
    refused = call.status == HTTPStatus.TOO_MANY_REQUESTS and call.response == "rate limit exceeded"
    return refused and call.path == f"/{RUNNER_ROUTE_PREFIX}/{CHAT_PATH}"


def _read_session_call(call: GatewayCall) -> SessionCall:
    """``call`` as a session's, in turn 0 until the play's calls are in order."""
    request = call.request if isinstance(call.request, dict) else {}
    messages, tools = request.get("messages"), request.get("tools")
    listed = messages if isinstance(messages, list) else []
    offered = tools if isinstance(tools, list) else []
    functions = [tool.get("function") if isinstance(tool, dict) else None for tool in offered]
    names = {str(function.get("name") if isinstance(function, dict) else None) for function in functions}
    return SessionCall(
        agent=read_agent(call),
        turn=0,
        wall=call.started_at,
        model=request.get("model"),
        prompt_fp=fingerprint([message for message in listed if not _is_system(message)]),
        new_messages=_describe_new_messages(listed),
        local_tools=frozenset(
            name for name in names if not name.startswith(MCP_TOOL_PREFIX) and name not in MCP_RESOURCE_TOOLS
        ),
        completion=read_chat_completion(call.response),
    )


def list_callers(sealed: Iterable[Event]) -> list[str]:
    """Each agent, subagent and session with a recorded turn in a play's ``sealed`` events."""
    turn_ids = (event.payload.get("turn_id") for event in sealed if event.kind == "inference_call")
    return sorted({str(turn_id).rpartition(":t")[0] for turn_id in turn_ids if turn_id})


def read_agent(call: GatewayCall) -> str:
    """The agent whose route ``call`` was made on; empty for a call on any other path."""
    prefix, _, rest = call.path.removeprefix("/").partition("/")
    return rest.partition("/")[0] if prefix == LOOP_ROUTE_PREFIX else ""


def build_turns(calls: Sequence[SessionCall]) -> tuple[TurnRecord, ...]:
    """Each call's turn, from its call to its agent's next one; an agent's last turn has no end."""
    following: dict[str, float] = {}
    turns = []
    for call in reversed(calls):
        turns.append(
            TurnRecord(TurnRef(call.agent, call.turn), call.wall, following.get(call.agent, float("inf"))),
        )
        following[call.agent] = call.wall
    return tuple(reversed(turns))


def trace_sessions(calls: Sequence[SessionCall]) -> EpisodeTrace:
    """The trace of a play's sessions: its turns alone."""
    return EpisodeTrace(build_turns(calls), {}, {}, {}, (), 0)


def trace_play(trace: EpisodeTrace, calls: Sequence[SessionCall], sealed: Iterable[Event]) -> EpisodeTrace:
    """``trace`` with the play's sessions: their turns, and each call as the model call of its event.

    A call's event is the ``inference_call`` built for its turn after play; a call made outside the play
    window has none and is no model call. Its input is what its request adds after the response before it, so
    a turn shows what its agent was handed anew, and its output is the response's text and its tool calls.
    """
    built = {
        event.payload["turn_id"]: event.seq
        for event in sealed
        if event.seq > trace.last_sealed_seq
        and event.kind == "inference_call"
        and event.payload.get("credential_kind") == CREDENTIAL_KIND
    }
    model_calls = [
        ModelCall(
            None,
            call.agent,
            AGENT_MODEL_ROLE,
            call.new_messages,
            _describe_completion(call.completion),
            built[call.turn_id],
            call.wall,
        )
        for call in calls
        if call.turn_id in built
    ]
    return replace(trace, turns=build_turns(calls), model_calls=(*trace.model_calls, *model_calls))


def build_inference_payload(session_call: SessionCall) -> dict[str, JsonValue]:
    """The ``inference_call`` payload of ``session_call``: fingerprints, never text."""
    completion = session_call.completion
    usage = completion.usage
    details = usage.get("prompt_tokens_details")
    return {
        "caller_identity": session_call.agent,
        "turn_id": session_call.turn_id,
        "batch_id": None,
        "prompt_fp": session_call.prompt_fp,
        "output_fp": completion.output_fp(),
        "model_role": AGENT_MODEL_ROLE,
        "model": session_call.model,
        "credential_kind": CREDENTIAL_KIND,
        "prompt_tokens": _count(usage.get("prompt_tokens")),
        "completion_tokens": _count(usage.get("completion_tokens")),
        "cached_tokens": _count(details.get("cached_tokens") if isinstance(details, dict) else None),
    }


def find_local_tools(calls: Sequence[SessionCall]) -> dict[str, list[str]]:
    """By agent, each tool a request of its loop offered its model that the loop would run itself."""
    local: dict[str, set[str]] = {}
    for session_call in calls:
        if session_call.local_tools:
            local.setdefault(session_call.agent, set()).update(session_call.local_tools)
    return {agent: sorted(names) for agent, names in local.items()}


def describe_local_tools(calls: Sequence[SessionCall]) -> list[str]:
    """A line for the run's unplaced records for each agent whose loop was offered a tool it runs itself."""
    return [
        json.dumps(
            {"reason": f"a model request of {agent}'s loop offered tools it runs itself", "line": tools},
        )
        for agent, tools in find_local_tools(calls).items()
    ]


def _describe_new_messages(messages: list[JsonValue]) -> str:
    """The ``messages`` after the last model response among them, each as its role and its text."""
    listed = [message for message in messages if isinstance(message, dict)]
    responses = [at for at, message in enumerate(listed) if message.get("role") == "assistant"]
    new = listed[responses[-1] + 1 :] if responses else listed
    return "\n\n".join(f"{message.get('role')}:\n{_read_text(message.get('content'))}" for message in new)


def _read_text(content: JsonValue) -> str:
    """A message's content as text: its text parts joined, any other part as JSON."""
    if isinstance(content, list):
        return "".join(
            str(part["text"]) if isinstance(part, dict) and "text" in part else json.dumps(part)
            for part in content
        )
    return content if isinstance(content, str) else ""


def _describe_completion(completion: ChatCompletion) -> str:
    """A completion as text: what it says, then each tool call it makes, a line each."""
    calls = [f"{call['function']['name']}({call['function']['arguments']})" for call in completion.tool_calls]
    return "\n".join(line for line in (completion.text, *calls) if line)


def _is_system(message: JsonValue) -> bool:
    return isinstance(message, dict) and message.get("role") in ("system", "developer")


def _count(value: JsonValue) -> int:
    return value if isinstance(value, int) and not isinstance(value, bool) else 0
