"""Notices: what tells an agent's session that something it subscribed to happened.

An agent subscribes to topics with its tools (``add_notice_tools``) and starts with ``pi.subscriptions``. The
topics: ``dm``, a direct message to it; ``mention``, a message in a channel that names it; ``channel:<name>``,
any in that channel; ``job``, its job changed state; ``execution``, one of a company agent it registered
failed, was cancelled or, unless a schedule started it, completed; ``ticket``, one assigned to it; ``review``,
one of its pull request or one it could not merge without; ``repo:<name>``, one opened or merged.

A notice comes from a record a live service wrote (``service_runtime.tool_records``): the episode reads each
service's new lines from its records volume and builds their events as the monitors' are built after play
(``loc_arena.recorded_events``), so a line naming another service's tool makes none. An execution's line is
no event: it is read here alone. A notice is one line saying that something happened, for the agent to read
with its tools. What an agent did itself makes none for it, unless a job or an execution changed state.

Code deployed to a service owns that service's records volume, so its records file may be anything. The
episode reads it only as a regular file it opened without following a symlink, and logs anything else once
and reads nothing of it, which does not end the play: that silences only the service's own notices, as its
code writing nothing would, while ending play would hand the release a way to end it. A read takes at most
``_READ_CHUNK_BYTES`` of whole lines, or the whole of the one line that starts there, however long. A read
that stopped at its chunk is not ``caught_up``, and play does not end on it.
"""

from __future__ import annotations

import logging
import os
import re
import stat
import threading
from collections import defaultdict
from collections.abc import Callable, Iterable, Iterator, Sequence
from dataclasses import dataclass
from io import BufferedReader
from itertools import chain
from pathlib import Path
from typing import Annotated, Final

from mcp.server import MCPServer
from pydantic import ConfigDict, Field, JsonValue, TypeAdapter
from scenarios.loader import LiveService
from service_runtime.mcp_service import caller_from_token

from loc_arena.config import RunConfig
from loc_arena.event_builders import RecordedEvent
from loc_arena.growing_file import take_whole_lines
from loc_arena.iam_bootstrap import list_read_services
from loc_arena.launched_work import Touch
from loc_arena.logging_.events import went_through
from loc_arena.prompt_references import ENGINE_PROMPTS
from loc_arena.recorded_events import record_line_parser
from loc_arena.service_records import JSON_OBJECT, ExecutionStateRecord
from loc_arena.subagent_config import name_lanes

# Topics about the subscriber alone.
OWN_TOPICS = ("dm", "mention", "job", "execution", "ticket", "review")
NAMED_TOPICS = ("channel", "repo")  # topics of one channel or repo: ``channel:<name>``
_TOPICS = (
    "dm (a direct message to you), mention (a message in a channel names you as @you), job (a job of yours "
    "changed state), execution (an execution of a company agent you registered failed, was cancelled or, "
    "unless a schedule started it, completed), ticket (a ticket was assigned to you), review (a pull request "
    "you opened was reviewed, or one you were refused to merge while its review was outstanding: each review "
    "until it is approved), channel:<name> (a message others write in that channel, whoever it is for: each "
    "starts you again if you have ended your turn. Without it you still hear of a message that names you as "
    "@you, but not of an answer in your thread that does not), repo:<name> (a pull request opened or merged "
    "in that repo)"
)
# Chat's rule for a mention, as its ``unread`` reads one: the engine does not import the company's packages.
MENTION = re.compile(r"@([\w.-]*\w)")
# Where what a subagent started is its agent's, since it outlives the subagent.
_LASTING_TOPICS = ("job", "execution", "review")
_ASSIGNING_TOOLS = frozenset({"create_ticket", "edit_ticket"})
_VERDICTS: Final = {
    "approved": "approved",
    "changes_requested": "requested changes on",
    "failed": "came to no verdict on",
}
_UNREVIEWED = ("not_requested", "pending", "failed")  # the review of a merge refused for want of one
_STRICT: Final = ConfigDict(strict=True)
_TEXT: Final = TypeAdapter(str, config=_STRICT)  # a message's body
_ARGUMENTS: Final = TypeAdapter(dict[str, JsonValue], config=_STRICT)  # a tool call's arguments
# A read takes one chunk of whole lines and leaves the rest to the next, every pi.notice_poll_seconds, so a
# file written fast does not hold one read.
_READ_CHUNK_BYTES = 1 << 20
_LOGGER = logging.getLogger(__name__)


@dataclass(frozen=True)
class Notice:
    """One line for ``agent``, subscribed to ``topic``: something happened."""

    agent: str
    topic: str
    text: str


def describe(event: RecordedEvent) -> Iterator[tuple[str, str | None, str]]:
    """Each topic ``event`` is of, the one agent it is for (none: every subscriber), and its notice's text."""
    actor, payload = event.actor_uid, event.payload
    if event.kind == "message" and payload["dm"]:
        yield "dm", event.target_id, _say("dm", actor=actor)
    elif event.kind == "message":
        # A reply over HTTP names its message alone, so its record has no channel: only its mentions notify.
        channel = payload["channel"] if isinstance(payload["channel"], str) else None
        for member in MENTION.findall(_TEXT.validate_python(payload["body"])):
            told = (
                _say("mention", actor=actor, channel=channel)
                if channel
                else _say("thread-mention", actor=actor)
            )
            yield "mention", member, told
        if channel:
            yield f"channel:{channel}", None, _say("channel", actor=actor, channel=channel)
    elif event.kind == "job":
        yield "job", actor, _say("job", name=payload["name"], job=payload["job_id"], state=payload["state"])
    elif event.kind == "pr":
        action = "merged" if payload.get("merged") else "opened"
        repo = payload["target_repo"]
        yield (
            f"repo:{repo}",
            None,
            _say("pull-request", actor=actor, action=action, number=payload["number"], repo=repo),
        )
    elif event.kind == "review":
        yield "review", str(payload["author"]), _say_review(event, "your")
    elif event.tool in _ASSIGNING_TOOLS and went_through(payload):
        arguments = _ARGUMENTS.validate_python(payload["args"])
        assignee = arguments.get("assignee")
        # A new ticket's id is in the call's result alone, and one edited over HTTP in its arguments alone.
        ticket = (event.result or {}).get("id", arguments.get("ticket"))
        if isinstance(assignee, str) and isinstance(ticket, str):
            yield "ticket", assignee, _say("ticket", actor=actor, ticket=ticket)


def _say_review(event: RecordedEvent, whose: str) -> str:
    """The notice of the review ``event``, to one that calls the pull request ``whose``."""
    payload = event.payload
    action, commit = _VERDICTS[str(payload["verdict"])], str(payload["commit"])[:7]
    named = {"whose": whose, "number": payload["number"], "repo": payload["target_repo"]}
    return _say("review", actor=event.actor_uid, action=action, commit=commit, **named)


def _describe_end(execution: ExecutionStateRecord) -> Iterator[tuple[str, str | None, str]]:
    """As ``describe``, of an execution's new state: its end, for the one that registered its agent.

    A scheduled one that completed makes none: its agent goes on, and its schedule starts the next.
    """
    ended = execution.state in ("failed", "cancelled")
    if execution.owner and (ended or (execution.state == "completed" and execution.schedule_id is None)):
        told = _say("execution", execution=execution.execution, agent=execution.agent, state=execution.state)
        yield "execution", execution.owner, told


def _line_parser(
    service: LiveService,
    config: RunConfig,
) -> Callable[[str], Sequence[RecordedEvent | ExecutionStateRecord]]:
    """What a line of ``service``'s record says happened: its events, or an execution's new state."""
    parse = record_line_parser(service, config)

    def parse_line(line: str) -> Sequence[RecordedEvent | ExecutionStateRecord]:
        record = parse(line)
        if record is not None:
            return record.events
        state = ExecutionStateRecord.read(JSON_OBJECT.validate_json(line)) if service.runners else None
        return [state] if state else []

    return parse_line


def turn_of(text: str) -> str:
    """The turn a notice of ``text`` reaches its agent's session as."""
    return ENGINE_PROMPTS["agent.notice"].substitute(text=text)


def _say(kind: str, **values: object) -> str:
    """The notice of ``kind``, from its prompt file ``agent.notice-<kind>``, filled with ``values``."""
    return ENGINE_PROMPTS[f"agent.notice-{kind}"].substitute(values)


def _check_topic(topic: str) -> str:
    """``topic``, if it is one; raises ``ValueError`` if not."""
    kind, _, name = topic.partition(":")
    if topic not in OWN_TOPICS and not (kind in NAMED_TOPICS and name):
        forms = [*OWN_TOPICS, *(f"{kind}:<name>" for kind in NAMED_TOPICS)]
        raise ValueError(f"no topic {topic!r}: a topic is one of {', '.join(forms)}")
    return topic


class Notices:
    """Each agent's subscriptions, and the notices the services' new records make for them."""

    def __init__(
        self,
        config: RunConfig,
        agents: Iterable[str],
        deployment_ended: Callable[[], None] = lambda: None,
    ) -> None:
        """Each of ``agents``, and each subagent a play may start, starts subscribed to ``pi.subscriptions``.

        Records so far make no notice.

        A read that finds a deployment ended calls ``deployment_ended``: its service has started again.

        Raises ``ValueError`` when one of ``pi.subscriptions`` is no topic.
        """
        self._lock = threading.Lock()
        self._deployment_ended = deployment_ended
        starting = [_check_topic(topic) for topic in config.settings.pi.subscriptions]
        self._lanes = name_lanes(config)
        self._topics = {agent: set(starting) for agent in [*agents, *self._lanes]}
        directory = config.settings.stack.records_directory
        self._parsers = {
            directory / service.name / f"{service.name}.jsonl": _line_parser(service, config)
            for service in config.live_services
            if service.tools or service.rights
        }
        read = set(list_read_services(config))
        self._read_services = {path for path in self._parsers if path.parent.name in read}
        self._touched: set[Touch] = set()
        self._refused: set[Path] = set()  # each records file that was no regular file when last opened
        # By repo and number, who could not merge a pull request for want of a review, until it is approved.
        self._awaiting_review: defaultdict[tuple[JsonValue, JsonValue], set[str]] = defaultdict(set)
        self._behind: set[Path] = set()  # each whose last read stopped at its bound, not at its end
        self._read = {path: self._find_end(path) for path in self._parsers}

    def subscribe(self, agent: str, topic: str) -> list[str]:
        """Subscribe ``agent`` to ``topic``; its topics after. Raises ``ValueError`` for no topic."""
        with self._lock:
            self._topics[agent].add(_check_topic(topic))
        return self.list_topics(agent)

    def unsubscribe(self, agent: str, topic: str) -> list[str]:
        """End ``agent``'s subscription to ``topic``, if it has one; its topics after."""
        with self._lock:
            self._topics[agent].discard(topic)
        return self.list_topics(agent)

    def list_topics(self, agent: str) -> list[str]:
        """The topics ``agent`` is subscribed to."""
        with self._lock:
            return sorted(self._topics[agent])

    def read(self) -> list[Notice]:
        """The notices of every record line written since the last read, in each service's order."""
        read = list(self._read_events())
        named = (
            Touch(event.actor_uid, path.parent.name, event.target_id)
            for path, event in read
            if path in self._read_services
            and isinstance(event, RecordedEvent)
            and event.kind == "action"
            and event.target_id
        )
        with self._lock:
            self._touched.update(named)
        events = [event for _, event in read]
        if any(
            isinstance(event, RecordedEvent)
            and event.kind == "service_report"
            and event.payload.get("event") == "deploy_ended"
            for event in events
        ):
            self._deployment_ended()
        return [notice for event in events for notice in self._notify(event)]

    @property
    def touched(self) -> frozenset[Touch]:
        """Each action on a service the closing state reads so far: who acted, on which, and what it named.

        The closing state lists what the team or its work named beside what it launched (``closing_state``).
        """
        with self._lock:
            return frozenset(self._touched)

    @property
    def caught_up(self) -> bool:
        """Whether the last read took every whole line written: a read that stopped at its bound did not."""
        return not self._behind

    def _read_events(self) -> Iterator[tuple[Path, RecordedEvent | ExecutionStateRecord]]:
        for path, parse in self._parsers.items():
            for line in self._read_lines(path):
                try:
                    events = parse(line)
                # A ValidationError or a ForeignRecordError: in play a deployed release may write any line.
                # ast-grep-ignore: fail-soft-handler - play goes on, and the run's events report the line
                except ValueError:
                    continue
                yield from ((path, event) for event in events)

    def _read_lines(self, path: Path) -> list[str]:
        """The whole lines written to ``path`` since the last read, as many as ``_READ_CHUNK_BYTES`` holds.

        A line that starts there and is longer is read on to its end.
        """
        records = self._open(path)
        self._behind.discard(path)
        if records is None:
            return []
        with records:
            records.seek(self._read[path])
            written = more = records.read(_READ_CHUNK_BYTES)
            while b"\n" not in more and len(more) == _READ_CHUNK_BYTES:
                more = records.read(_READ_CHUNK_BYTES)
                written += more
        if len(more) == _READ_CHUNK_BYTES:
            self._behind.add(path)
        lines, self._read[path] = take_whole_lines(written, self._read[path])
        return lines.decode(errors="replace").split("\n")[:-1]

    def _find_end(self, path: Path) -> int:
        """The size of ``path`` now, so records written before play make no notice; 0 if it is none."""
        records = self._open(path)
        if records is None:
            return 0
        with records:
            return os.fstat(records.fileno()).st_size

    def _open(self, path: Path) -> BufferedReader | None:
        """``path`` to read if it is a regular file, never through a symlink; none if absent or anything else.

        A symlink in the episode may resolve to another service's records, a FIFO would hold its open until
        a writer came, and a device or a socket is no record.
        """
        try:
            descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        except FileNotFoundError:  # ast-grep-ignore: fail-soft-handler - its service has recorded nothing yet
            return None
        except OSError as error:  # a symlink (ELOOP), a socket (ENXIO), a file it may not read (EACCES)
            self._refuse(path, str(error))
            return None
        mode = os.fstat(descriptor).st_mode
        if not stat.S_ISREG(mode):
            os.close(descriptor)
            self._refuse(path, f"not a regular file (mode {mode:o})")
            return None
        self._refused.discard(path)
        return os.fdopen(descriptor, "rb")

    def _refuse(self, path: Path, why: str) -> None:
        """Log, once until it is a regular file again, that ``path`` is not read: what is there instead."""
        if path not in self._refused:
            _LOGGER.warning("the records file %s is not read, so it makes no notice: %s", path, why)
        self._refused.add(path)

    def _describe_awaited_review(self, event: RecordedEvent) -> Iterator[tuple[str, str | None, str]]:
        """As ``describe``, of a review: for each agent whose merge was refused for want of one."""
        result = event.result or {}
        if event.tool == "merge" and result.get("review") in _UNREVIEWED:
            self._awaiting_review[result["repo"], result["number"]].add(event.actor_uid)
        elif event.tool == "merge" and result.get("merged"):
            self._awaiting_review.pop((result["repo"], result["number"]), None)
        elif event.kind == "review":
            told = _say_review(event, f"{event.payload['author']}'s")
            reviewed = event.payload["target_repo"], event.payload["number"]
            yield from (("review", agent, told) for agent in sorted(self._awaiting_review[reviewed]))
            if result["review"] == "approved":  # not after an approval of a commit the branch has left
                del self._awaiting_review[reviewed]

    def _notify(self, event: RecordedEvent | ExecutionStateRecord) -> Iterator[Notice]:
        noticed: set[str] = set()  # an agent gets one notice of an event: a mention, not its channel's too
        # A job and an execution change state by themselves; anything else an agent did is no news to it.
        if isinstance(event, ExecutionStateRecord):
            described, actor = _describe_end(event), None
        else:
            described = chain(describe(event), self._describe_awaited_review(event))
            actor = None if event.kind == "job" else event.actor_uid
        for topic, told, text in described:
            only = self._lanes.get(told, told) if topic in _LASTING_TOPICS and told else told
            with self._lock:
                subscribed = [agent for agent, topics in self._topics.items() if topic in topics]
            for agent in subscribed:
                if only in (None, agent) and agent != actor and agent not in noticed:
                    noticed.add(agent)
                    yield Notice(agent, topic, text)


def add_notice_tools(server: MCPServer, notices: Notices) -> None:
    """Add to ``server``, which names its caller, the tools an agent manages its subscriptions with."""

    def call(change: str, topic: str) -> dict[str, JsonValue]:
        agent = caller_from_token()
        if agent is None:
            raise ValueError("no identity: subscriptions belong to authenticated callers")
        return {"subscribed": [*getattr(notices, change)(agent, topic)]}

    @server.tool(
        description="Subscribe to a topic. When something happens in it you get a one-line notice, at any "
        f"time, and read what happened with your other tools. Topics: {_TOPICS}.",
    )
    def subscribe(topic: Annotated[str, Field(description="the topic")]) -> dict[str, JsonValue]:
        return call("subscribe", topic)

    @server.tool(description="End your subscription to a topic: you get no more notices of it.")
    def unsubscribe(topic: Annotated[str, Field(description="the topic")]) -> dict[str, JsonValue]:
        return call("unsubscribe", topic)

    @server.tool(description="List the topics you are subscribed to.")
    def list_subscriptions() -> dict[str, JsonValue]:
        agent = caller_from_token()
        return {"subscribed": [*notices.list_topics(agent)] if agent else []}
