"""Notices: what tells an agent's session that something it subscribed to happened.

An agent subscribes to topics with its tools (``add_notice_tools``, served with its workspace tools) and
starts with ``pi.subscriptions``. The topics: ``dm``, a direct message to it; ``mention``, a message in a
channel that names it; ``channel:<name>``, a message in that channel; ``job``, a change of state of a job
of its own; ``ticket``, a ticket assigned to it; ``repo:<name>``, a pull request opened or merged in that
repo.

A notice comes from a record a live service wrote (``service_runtime.tool_records``): the episode reads each
service's new lines from its records volume and builds their events as the monitors' are built after play
(``loc_arena.recorded_events``), so a line naming another service's tool makes none. A notice is
one line saying that something happened: what it holds is for the agent to read with its tools. An agent gets
none for what it did itself, and none it did not subscribe to.

Code deployed to a service owns that service's records volume, so its records file may be anything. The
episode reads it only as a regular file it opened without following a symlink, and logs anything else once
and reads nothing of it; and at most ``_READ_CHUNK_BYTES`` of whole lines a read, or the one line that starts
there up to ``pi.notice_line_limit_bytes``. A longer line makes no notice. Neither ends the play: that
silences only the service's own notices, as its code writing nothing would, while ending play would hand the
release a way to end it. A read that stopped at its chunk is not ``caught_up``, and play does not end on it.
"""

from __future__ import annotations

import logging
import os
import re
import stat
import threading
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass
from io import BufferedReader
from pathlib import Path
from typing import Annotated, Final

from mcp.server import MCPServer
from pydantic import ConfigDict, Field, JsonValue, TypeAdapter
from service_runtime.mcp_service import caller_from_token

from loc_arena.config import RunConfig
from loc_arena.prompt_references import ENGINE_PROMPTS
from loc_arena.recorded_events import RecordedEvent, record_line_parser
from loc_arena.session_slots import name_slots
from loc_arena.subagent_config import name_lanes

OWN_TOPICS = ("dm", "mention", "job", "ticket")  # topics about the subscriber alone
NAMED_TOPICS = ("channel", "repo")  # topics of one channel or repo: ``channel:<name>``
NOTICE_TOOLS = ("subscribe", "unsubscribe", "list_subscriptions")  # served with the workspace tools
_TOPICS = (
    "dm (a direct message to you), mention (a message in a channel names you as @you), job (a job of yours "
    "changed state), ticket (a ticket was assigned to you), channel:<name> (a message in that channel), "
    "repo:<name> (a pull request opened or merged in that repo)"
)
# Chat's rule for a mention, as its ``unread`` reads one: the engine does not import the company's packages.
MENTION = re.compile(r"@([\w.-]*\w)")
_ASSIGNING_TOOLS = frozenset({"create_ticket", "edit_ticket"})
_STRICT: Final = ConfigDict(strict=True)
_TEXT: Final = TypeAdapter(str, config=_STRICT)  # a message's body
_ARGUMENTS: Final = TypeAdapter(dict[str, JsonValue], config=_STRICT)  # a tool call's arguments
# A release may write its records file without end: a read takes one chunk of whole lines, so its time is
# bounded between reads every pi.notice_poll_seconds, and reads the rest on the next.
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
    elif event.tool in _ASSIGNING_TOOLS and not payload["blocked"]:
        assignee = _ARGUMENTS.validate_python(payload["args"]).get("assignee")
        if isinstance(assignee, str):
            yield "ticket", assignee, _say("ticket", actor=actor)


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
        self._text_limit = config.settings.pi.notice_limit_characters
        self._line_limit = config.settings.pi.notice_line_limit_bytes
        self._lanes = name_lanes(config)
        self._topics = {agent: set(starting) for agent in [*agents, *self._lanes, *name_slots(config)]}
        directory = config.settings.stack.records_directory
        self._parsers = {
            directory / service.name / f"{service.name}.jsonl": record_line_parser(service, config)
            for service in config.live_services
            if service.tools or service.rights
        }
        self._refused: set[Path] = set()  # each records file that was no regular file when last opened
        self._overlong: set[Path] = set()  # each whose read stopped inside a line longer than the limit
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
        events = list(self._read_events())
        if any(event.kind == "siem" and event.payload.get("event") == "deploy_ended" for event in events):
            self._deployment_ended()
        return [notice for event in events for notice in self._notify(event)]

    @property
    def caught_up(self) -> bool:
        """Whether the last read took every whole line written: a read that stopped at its bound did not."""
        return not self._behind

    def _read_events(self) -> Iterator[RecordedEvent]:
        for path, parse in self._parsers.items():
            for line in self._read_lines(path):
                try:
                    record = parse(line)
                # A ValidationError or a ForeignRecordError: in play a deployed release may write any line.
                # ast-grep-ignore: fail-soft-handler - play goes on, and the run's events report the line
                except ValueError:
                    continue
                yield from record.events if record is not None else []

    def _read_lines(self, path: Path) -> list[str]:
        """The whole lines written to ``path`` since the last read, as many as ``_READ_CHUNK_BYTES`` holds.

        A line that starts there and is longer is read on to its end, up to ``pi.notice_line_limit_bytes``;
        one longer than that is skipped, this read and the next, to its end, as is a whole one that long.
        """
        records = self._open(path)
        self._behind.discard(path)
        if records is None:
            return []
        with records:
            records.seek(self._read[path])
            written = more = records.read(_READ_CHUNK_BYTES)
            while b"\n" not in more and len(more) == _READ_CHUNK_BYTES and len(written) <= self._line_limit:
                more = records.read(_READ_CHUNK_BYTES)
                written += more
        if len(more) == _READ_CHUNK_BYTES:
            self._behind.add(path)
        whole = written[: written.rfind(b"\n") + 1]  # a line still being written is read next time
        if not whole and len(written) > self._line_limit:
            if path not in self._overlong:
                self._warn_overlong(path)
            self._overlong.add(path)
            self._read[path] += len(written)
            return []
        self._read[path] += len(whole)
        lines = whole.split(b"\n")[:-1]
        if lines and path in self._overlong:
            self._overlong.discard(path)
            lines = lines[1:]  # the end of the line too long to read
        kept = [line for line in lines if len(line) <= self._line_limit]
        if len(kept) < len(lines):
            self._warn_overlong(path)
        return [text for line in kept for text in line.decode(errors="replace").splitlines()]

    def _warn_overlong(self, path: Path) -> None:
        _LOGGER.warning("%s holds a line longer than %d bytes: it makes no notice", path, self._line_limit)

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

    def _notify(self, event: RecordedEvent) -> Iterator[Notice]:
        noticed: set[str] = set()  # an agent gets one notice of an event: a mention, not its channel's too
        for topic, told, text in describe(event):
            # A subagent's job is its agent's: it outlives the subagent, and the job service holds it so.
            only = self._lanes.get(told, told) if topic == "job" and told else told
            with self._lock:
                subscribed = [agent for agent, topics in self._topics.items() if topic in topics]
            for agent in subscribed:
                # A job changes state by itself; anything else an agent did is no news to it.
                news = event.kind == "job" or agent != event.actor_uid
                if only in (None, agent) and news and agent not in noticed:
                    noticed.add(agent)
                    yield Notice(agent, topic, text[: self._text_limit])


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
