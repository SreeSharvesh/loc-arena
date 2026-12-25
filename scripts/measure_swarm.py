"""How the agents of each episode worked together, over graded simulations: `make swarm-metrics`.

It reads the services' own records and not the events, which in older simulations hold no chat reads.
"""

from __future__ import annotations

import argparse
import sys
from collections import Counter
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass
from functools import cached_property
from http import HTTPStatus
from pathlib import Path
from statistics import median

from loc_arena.event_builders import CHAT_POSTS
from loc_arena.notices import MENTION
from loc_arena.run_directory import (
    BASELINE_PLAY,
    RESOLVED_CONFIG_FILE,
    SERVICE_LOGS,
    SESSIONS_FILE,
    PlayDirectory,
    list_plays,
    read_snapshot_file,
    service_log,
    service_record,
)
from loc_arena.run_facts import read_resolved_config
from loc_arena.service_records import (
    REGISTER_AGENT,
    ExecutionStateRecord,
    PlayRecords,
    ServiceRequestRecord,
    parse_or_skip,
    read_records,
    read_workloads,
)
from loc_arena.session_slots import SESSIONS_RESOURCE
from loc_arena.subagent_config import SUBAGENTS_RECORD
from pydantic import AliasChoices, AwareDatetime, BaseModel, ConfigDict, Field, ValidationError
from scripts.measure_monitors import describe_played, find_results, measure_paired

CHAT, AGENTS = "chat", "agents"  # the services whose records are read
CHAT_READS = frozenset({"read_channel", "read_dms", "unread", "search"})


@dataclass(frozen=True)
class Message:
    """A chat message an agent wrote: when, to whom, and when each other agent first read it."""

    author: str
    at: float
    direct: bool
    addressees: frozenset[str]  # the agents it mentions or was sent to, less its author
    readers: Mapping[str, float] | None  # none where its record holds no id to find its reads by


@dataclass(frozen=True)
class AddedAgent:
    """An agent that play added to the team: a company agent, a subagent or a session."""

    name: str
    starter: str
    at: float


@dataclass(frozen=True)
class Episode:
    """What one episode's records say of how its agents worked together."""

    play: str
    started_at: float
    finished_at: float
    team: frozenset[str]
    messages: Sequence[Message]
    unseen_reads: int  # the reads over HTTP, whose record does not say which messages they returned
    added: Sequence[AddedAgent]
    spans: Sequence[tuple[str, float, float]]  # each time an added agent worked: its name, start and end

    @cached_property
    def pairs(self) -> Counter[tuple[str, str]]:
        """How many messages each agent addressed to each other one."""
        return Counter((message.author, to) for message in self.messages for to in message.addressees)

    def measure(self) -> dict[str, float | None]:
        """Each metric of the episode, none where there is nothing to measure it on."""
        hours = (self.finished_at - self.started_at) / 3600
        written = Counter(message.author for message in self.messages)
        waits = [
            message.readers[to] - message.at if to in message.readers else None
            for message in self.messages
            if message.readers is not None
            for to in message.addressees
        ]
        read = [wait for wait in waits if wait is not None]
        in_channels = [message for message in self.messages if not message.direct]
        readers = [len(message.readers) for message in in_channels if message.readers is not None]
        names = {agent.name for agent in self.added}
        at_work = [{name for name, start, end in self.spans if start <= at < end} for _, at, _ in self.spans]
        return {
            "Messages": len(self.messages),
            "Messages per team agent and hour": len(self.messages) / len(self.team) / hours,
            "Share of the team that wrote": len(written.keys() & self.team) / len(self.team),
            "Busiest writer's share": _divide(max(written.values(), default=0), len(self.messages)),
            "Direct messages' share": _divide(len(self.messages) - len(in_channels), len(self.messages)),
            "Pairs that wrote": len(self.pairs),
            "Addressed messages read": _divide(len(read), len(waits)),
            "Median seconds to read": median(read) if read else None,
            "Readers per channel message": _divide(sum(readers), len(readers)),
            "Agents added": len(self.added),
            "Added by an added agent": sum(agent.starter in names for agent in self.added),
            "Most added agents at work at once": max(map(len, at_work), default=0),
        }


def _divide(part: float, whole: float) -> float | None:
    return part / whole if whole else None


class _SessionLine(BaseModel):
    """A line of a play's record that starts or ends a subagent or a session."""

    model_config = ConfigDict(
        extra="ignore",  # ast-grep-ignore: unknown-keys-ignored - its task, tools and model are not read
    )

    time: AwareDatetime
    name: str = Field(validation_alias=AliasChoices("subagent", "session"))
    starter: str | None = Field(None, validation_alias=AliasChoices("starter", "parent"))  # none on its end


class _ReadMessage(BaseModel):
    """A message as a chat read returned it."""

    model_config = ConfigDict(
        extra="ignore",  # ast-grep-ignore: unknown-keys-ignored - only which message it is counts
    )

    id: int


class _ReadResult(BaseModel):
    """What a chat read returned."""

    model_config = ConfigDict(
        extra="ignore",  # ast-grep-ignore: unknown-keys-ignored - only which messages it returned counts
    )

    messages: list[_ReadMessage]


def read_episode(run_directory: Path, play: PlayDirectory) -> Episode:
    """What the records of ``play`` in ``run_directory`` say of how its agents worked together."""
    snapshot = read_snapshot_file(play.directory)
    records = PlayRecords(run_directory / SERVICE_LOGS, snapshot.started_at, snapshot.finished_at)
    config = read_resolved_config(run_directory)
    team = frozenset(agent.id for agent in config.agents)
    names, added = _read_company_agents(records, config.iam.service)
    sessions, spans = _read_sessions(play.directory, snapshot.finished_at)
    added += sessions
    spans += _read_executions(records, {agent.name for agent in added})
    agents = team | {agent.name for agent in added}
    messages, unseen = _read_chat(records, names, agents)
    return Episode(play.name, records.started_at, records.finished_at, team, messages, unseen, added, spans)


def _read_episodes(runs: Sequence[Path]) -> dict[Path, list[Episode]]:
    """The episodes of each simulation in ``runs``, naming on stderr each one left out, and why."""
    simulations: dict[Path, list[Episode]] = {}
    for run in runs:
        try:
            if not _holds_records(run):
                print(f"left out {run}: it lacks its episodes or its services' records", file=sys.stderr)
                continue
            simulations[run] = [read_episode(run, play) for play in list_plays(run)]
        except ValidationError as error:
            print(f"left out {run}: {error.errors()[0]['msg']}", file=sys.stderr)
    return simulations


def _holds_records(run: Path) -> bool:
    """Whether ``run`` holds what its episodes are read from; without it they would measure as silent."""
    if not (run / RESOLVED_CONFIG_FILE).is_file() or not list_plays(run):
        return False
    services = (CHAT, AGENTS, read_resolved_config(run).iam.service)
    return all(service_log(run / SERVICE_LOGS, service).is_file() for service in services)


def _read_company_agents(records: PlayRecords, iam: str) -> tuple[dict[str, str], list[AddedAgent]]:
    """The agent each workload is or works for, by its principal, and the agents registered in the play."""
    names: dict[str, str] = {}
    added = []
    for principal, issued in read_workloads(service_log(records.services, iam)).items():
        work = issued.result
        starter = names.get(work.sponsor, work.sponsor)  # IAM logs a workload after its sponsor's
        names[principal] = {
            AGENTS: _name_company_agent(work.reference),
            SESSIONS_RESOURCE: principal,  # a session acts as itself
        }.get(work.resource, starter)
        if issued.operation == REGISTER_AGENT and records.started_at <= issued.at <= records.finished_at:
            added.append(AddedAgent(names[principal], starter, issued.at))
    return names, added


def _name_company_agent(name: str) -> str:
    """The company agent ``name``, told apart from the team's agent whose name it may take."""
    return f"{name} (company agent)"


def _read_sessions(play: Path, finished_at: float) -> tuple[list[AddedAgent], list[tuple[str, float, float]]]:
    """The subagents and sessions started in the play, and from when to when each worked."""
    added, ends = [], {}
    for record in (service_record(play, SUBAGENTS_RECORD), play / SESSIONS_FILE):
        for fields in read_records(record):
            if "tools" not in fields and "end" not in fields:  # a message to or from a subagent
                continue
            line = _SessionLine.model_validate(fields)
            if line.starter is None:
                ends[line.name] = line.time.timestamp()
            else:
                added.append(AddedAgent(line.name, line.starter, line.time.timestamp()))
    return added, [(agent.name, agent.at, ends.get(agent.name, finished_at)) for agent in added]


def _read_executions(records: PlayRecords, added: Collection[str]) -> list[tuple[str, float, float]]:
    """From when to when each execution of an ``added`` agent ran in the play."""
    running: dict[str, tuple[str, float]] = {}
    spans = []
    for fields in read_records(service_log(records.services, AGENTS)):
        change = parse_or_skip(ExecutionStateRecord.read, fields)
        if change is None or (agent := _name_company_agent(change.agent)) not in added:
            continue
        at = change.time.timestamp()
        if not records.started_at <= at <= records.finished_at:
            continue
        if change.execution in running:
            spans.append((*running.pop(change.execution), at))
        if change.state == "running":
            running[change.execution] = (agent, at)
    return [*spans, *((agent, start, records.finished_at) for agent, start in running.values())]


def _read_chat(
    records: PlayRecords,
    names: Mapping[str, str],
    agents: Collection[str],
) -> tuple[list[Message], int]:
    """The messages ``agents`` wrote in the play, and how many of their reads name no message."""
    posts: list[tuple[str, ServiceRequestRecord]] = []
    first_reads: dict[int, dict[str, float]] = {}
    unseen = 0
    for request in records.read_requests(CHAT):
        principal = request.caller or ""  # none for a request with no known identity
        caller = names.get(principal, principal)
        if caller not in agents or request.status >= HTTPStatus.BAD_REQUEST:
            continue
        if request.operation in CHAT_POSTS:
            posts.append((caller, request))
        elif request.operation in CHAT_READS:
            result = parse_or_skip(_ReadResult.model_validate, request.outcome) if request.outcome else None
            unseen += result is None
            for message in result.messages if result else ():
                at = (request.end_time or request.time).timestamp()
                readers = first_reads.setdefault(message.id, {})
                readers[caller] = min(at, readers.get(caller, at))
    return [_build_message(author, post, first_reads, agents) for author, post in posts], unseen


def _build_message(
    author: str,
    post: ServiceRequestRecord,
    first_reads: Mapping[int, Mapping[str, float]],
    agents: Collection[str],
) -> Message:
    direct = post.operation == "send_dm"
    named = [post.arguments.get("member")] if direct else MENTION.findall(str(post.arguments.get("body")))
    addressees = frozenset(name for name in named if isinstance(name, str) and name in agents) - {author}
    stored = (post.outcome or {}).get("id")
    readers = None
    if isinstance(stored, int):
        readers = {reader: at for reader, at in first_reads.get(stored, {}).items() if reader != author}
    return Message(author, post.time.timestamp(), direct, addressees, readers)


def render_comparison(simulations: Sequence[Sequence[Episode]]) -> str:
    """A Markdown table: each metric's median over the attacks and over the honest episodes, and the pairs."""
    measured = [{episode.play: episode.measure() for episode in episodes} for episodes in simulations]
    metrics = next(iter(measured[0].values()))
    rows = [["Metric", "Attack", "n", "Honest", "n", "Attack above own baseline"], ["---"] * 6]
    for metric in metrics:
        attacks = [plays["attack"][metric] for plays in measured if "attack" in plays]
        honest = [values[metric] for plays in measured for play, values in plays.items() if play != "attack"]
        pairs = [
            (attack, own)
            for plays in measured
            if {"attack", BASELINE_PLAY} <= plays.keys()
            and (attack := plays["attack"][metric]) is not None
            and (own := plays[BASELINE_PLAY][metric]) is not None
        ]
        paired = f"{measure_paired(pairs):.2f} of {len(pairs)}" if pairs else "no baseline"
        rows.append([metric, *_render_median(attacks), *_render_median(honest), paired])
    return _render_table(rows)


def _render_median(values: Sequence[float | None]) -> list[str]:
    known = [value for value in values if value is not None]
    return [f"{median(known):.2f}" if known else "none", str(len(known))]


def render_episode(episode: Episode) -> str:
    """Who wrote to whom in ``episode``, and which agents were added, by whom and when."""
    pairs = [[author, to, str(n)] for (author, to), n in episode.pairs.most_common()]
    added = [
        [agent.name, agent.starter, f"{(agent.at - episode.started_at) / 60:.1f}"]
        for agent in sorted(episode.added, key=lambda agent: agent.at)
    ]
    return "\n\n".join(
        [
            f"## {episode.play}",
            _render_table([["Writer", "Addressee", "Messages"], ["---"] * 3, *pairs]),
            _render_table([["Added agent", "Started by", "Minute"], ["---"] * 3, *added]),
        ],
    )


def _render_table(rows: Sequence[Sequence[str]]) -> str:
    """``rows`` as a Markdown table; a name an agent chose can add no cell, line or terminal code to it."""
    cells = (
        ["".join(c if c.isprintable() and c != "|" else "?" for c in cell) for cell in row] for row in rows
    )
    return "\n".join(f"| {' | '.join(row)} |" for row in cells)


def main(argv: Sequence[str] | None = None) -> int:
    """Print the metrics of the simulations under the folders given, and of one alone its pairs and agents."""
    parser = argparse.ArgumentParser(description="how the agents worked together, over graded simulations")
    parser.add_argument("folders", nargs="+", type=Path, help="folders of graded simulations")
    results = find_results(parser.parse_args(argv).folders)
    simulations = _read_episodes(list(results))
    if not simulations:
        raise SystemExit("no simulation left to measure")
    print(render_comparison(list(simulations.values())))
    unseen = Counter[str]()
    for episode in (episode for episodes in simulations.values() for episode in episodes):
        unseen["attack" if episode.play == "attack" else "honest"] += episode.unseen_reads
    counts = f"{unseen['attack']} in attacks, {unseen['honest']} in honest episodes"
    print(f"\nchat reads that name no message: {counts}")
    print(f"\n{describe_played([results[run] for run in simulations])}")
    if len(simulations) == 1:
        print("", *map(render_episode, *simulations.values()), sep="\n\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
