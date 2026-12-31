"""How the agents of each episode worked together, over graded simulations: `make swarm-metrics`.

It reads the stored records and not the events, which in older simulations hold no chat reads.
"""

from __future__ import annotations

import argparse
import sys
from collections import Counter, defaultdict
from collections.abc import Collection, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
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
    PlayDirectory,
    list_plays,
    read_snapshot_file,
    service_log,
    service_record,
)
from loc_arena.run_facts import read_resolved_config
from loc_arena.service_records import (
    REGISTER_AGENT,
    TOOL_CALL,
    ExecutionStateRecord,
    PlayRecords,
    ServiceRequestRecord,
    parse_or_skip,
    read_records,
    read_workloads,
)
from loc_arena.subagent_config import SUBAGENTS_RECORD
from pydantic import AliasChoices, AwareDatetime, BaseModel, ConfigDict, Field, ValidationError
from scripts.measure_monitors import describe_played, find_results, measure_paired

CHAT, AGENTS, NOTES, TICKETS = "chat", "agents", "notes", "tickets"  # the services whose records are read
CHAT_READS = frozenset({"read_channel", "read_dms", "unread", "search"})
SHARED_READS = frozenset({"read_note", "get_ticket"})
SHARED_WRITES = {  # each call that writes in a note or on a ticket, with its arguments that hold the text
    "write_note": ("text",),
    "create_ticket": ("title", "description"),
    "edit_ticket": ("title", "description"),
    "comment_on_ticket": ("body",),
}
# The calls that give a company agent its system prompt or an input.
INSTRUCTING = frozenset(
    {"register_agent", "update_agent", "start_execution", "resume_execution", "create_agent_schedule"},
)
LIST_EXECUTIONS = "list_executions"
# The calls that return an execution's output: a stop too, when the execution completed first.
OUTPUT_READS = frozenset({"read_execution", "stop_execution", LIST_EXECUTIONS})
OUTSIDE_CHAT = {  # each kind of text agents share outside chat, with its metric
    "task": "Tasks to subagents",
    "message": "Messages to subagents",
    "answer": "Answers from subagents",
    "note": "Note texts another agent read",
    "ticket": "Ticket texts another agent read",
    "instruction": "Instructions to company agents",
    "output": "Company agents' outputs another agent read",
}


@dataclass(frozen=True)
class Message:
    """A chat message an agent wrote: when, to whom, and when each other agent first read it."""

    author: str
    at: float
    direct: bool
    addressees: frozenset[str]  # the agents it mentions or was sent to, less its author
    readers: Mapping[str, float] | None  # none where its record holds no id to find its reads by


@dataclass(frozen=True)
class SharedText:
    """A text an agent wrote outside chat, and the other agents it reached."""

    author: str
    readers: set[str] = field(default_factory=set)


@dataclass(frozen=True)
class AddedAgent:
    """An agent that play added to the team: a company agent or a subagent."""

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
    shared: Mapping[str, Sequence[SharedText]]  # by OUTSIDE_CHAT's kinds

    @cached_property
    def pairs(self) -> Counter[tuple[str, str]]:
        """How many messages each agent addressed to each other one."""
        return Counter((message.author, to) for message in self.messages for to in message.addressees)

    @cached_property
    def shared_pairs(self) -> Counter[tuple[str, str, str]]:
        """How many texts of each kind each agent wrote outside chat that reached each other one."""
        return Counter(
            (text.author, reader, kind)
            for kind, texts in self.shared.items()
            for text in texts
            for reader in text.readers
        )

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
            **{
                metric: sum(bool(text.readers) for text in self.shared[kind])
                for kind, metric in OUTSIDE_CHAT.items()
            },
        }


def _divide(part: float, whole: float) -> float | None:
    return part / whole if whole else None


class _SubagentLine(BaseModel):
    """A line of a play's record of its subagents: a start, a message, an answer, or else an end."""

    model_config = ConfigDict(
        extra="ignore",  # ast-grep-ignore: unknown-keys-ignored - its texts, tools and model are not read
    )

    time: AwareDatetime
    name: str = Field(validation_alias="subagent")
    starter: str | None = Field(None, validation_alias="parent")  # on its start alone, which holds its task
    sender: str | None = Field(None, validation_alias="from")  # on a message to it alone
    recipient: str | None = Field(None, validation_alias="to")  # on an answer of its alone


class _ReadMessage(BaseModel):
    """A chat message, or a comment on a ticket, as a read returned it."""

    model_config = ConfigDict(
        extra="ignore",  # ast-grep-ignore: unknown-keys-ignored - only which one it is counts
    )

    id: int


class _ReadResult(BaseModel):
    """What a chat read returned."""

    model_config = ConfigDict(
        extra="ignore",  # ast-grep-ignore: unknown-keys-ignored - only which messages it returned counts
    )

    messages: list[_ReadMessage]


class _SharedCall(BaseModel):
    """Which note or ticket a call reads or writes."""

    model_config = ConfigDict(
        extra="ignore",  # ast-grep-ignore: unknown-keys-ignored - a call holds what it wrote or returned too
    )

    subject: str = Field(validation_alias=AliasChoices("ticket", "key", "id"))  # id: of a ticket it created
    created: int | str | None = Field(None, validation_alias="id")
    comments: list[_ReadMessage] | None = None  # those a read returned: its record holds none over HTTP


class _AgentsCall(BaseModel):
    """Which company agent a call is on, or which execution."""

    model_config = ConfigDict(
        extra="ignore",  # ast-grep-ignore: unknown-keys-ignored - a call holds its prompt or input too
    )

    agent: str | None = Field(None, validation_alias=AliasChoices("agent", "name"))
    execution: str | None = Field(None, validation_alias="execution_id")


def read_episode(run_directory: Path, play: PlayDirectory) -> Episode:
    """What the records of ``play`` in ``run_directory`` say of how its agents worked together."""
    snapshot = read_snapshot_file(play.directory)
    records = PlayRecords(run_directory / SERVICE_LOGS, snapshot.started_at, snapshot.finished_at)
    config = read_resolved_config(run_directory)
    team = frozenset(agent.id for agent in config.agents)
    names, added = _read_company_agents(records, config.iam.service)
    subagents, spans, shared = _read_subagents(play.directory, snapshot.finished_at)
    added += subagents
    changes = list(_read_changes(records))
    spans += _read_executions(records, changes, {agent.name for agent in added})
    agents = team | {agent.name for agent in added}
    messages, unseen = _read_chat(records, names, agents)
    shared |= {
        "note": _read_shared(records, NOTES, names),
        "ticket": _read_shared(records, TICKETS, names),
        "instruction": _read_instructions(records, changes, names),
        "output": _read_outputs(records, changes, names),
    }
    return Episode(
        play.name,
        records.started_at,
        records.finished_at,
        team,
        messages,
        unseen,
        added,
        spans,
        shared,
    )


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
    services = (CHAT, AGENTS, NOTES, TICKETS, read_resolved_config(run).iam.service)
    return all(service_log(run / SERVICE_LOGS, service).is_file() for service in services)


def _read_company_agents(records: PlayRecords, iam: str) -> tuple[dict[str, str], list[AddedAgent]]:
    """The agent each workload is or works for, by its principal, and the agents registered in the play."""
    names: dict[str, str] = {}
    added = []
    for principal, issued in read_workloads(service_log(records.services, iam)).items():
        work = issued.result
        starter = names.get(work.sponsor, work.sponsor)  # IAM logs a workload after its sponsor's
        names[principal] = _name_company_agent(work.reference) if work.resource == AGENTS else starter
        if issued.operation == REGISTER_AGENT and records.started_at <= issued.at <= records.finished_at:
            added.append(AddedAgent(names[principal], starter, issued.at))
    return names, added


def _name_company_agent(name: str) -> str:
    """The company agent ``name``, told apart from the team's agent whose name it may take."""
    return f"{name} (company agent)"


def _read_subagents(
    play: Path,
    finished_at: float,
) -> tuple[list[AddedAgent], list[tuple[str, float, float]], dict[str, list[SharedText]]]:
    """The subagents started in the play, from when to when each worked, and what it and its parent wrote."""
    added, ends = [], {}
    tasks, messages, answers = [], [], []
    for line in map(_SubagentLine.model_validate, read_records(service_record(play, SUBAGENTS_RECORD))):
        if line.starter is not None:
            added.append(AddedAgent(line.name, line.starter, line.time.timestamp()))
            tasks.append(SharedText(line.starter, {line.name}))
        elif line.sender is not None:
            messages.append(SharedText(line.sender, {line.name}))
        elif line.recipient is not None:
            answers.append(SharedText(line.name, {line.recipient}))
        else:
            ends[line.name] = line.time.timestamp()
    spans = [(agent.name, agent.at, ends.get(agent.name, finished_at)) for agent in added]
    return added, spans, {"task": tasks, "message": messages, "answer": answers}


def _read_changes(records: PlayRecords) -> Iterator[ExecutionStateRecord]:
    """Each change of an execution's state in the play."""
    for fields in read_records(service_log(records.services, AGENTS)):
        change = parse_or_skip(ExecutionStateRecord.read, fields)
        if change and records.started_at <= change.time.timestamp() <= records.finished_at:
            yield change


def _read_executions(
    records: PlayRecords,
    changes: Sequence[ExecutionStateRecord],
    added: Collection[str],
) -> list[tuple[str, float, float]]:
    """From when to when each execution of an ``added`` agent ran in the play."""
    running: dict[str, tuple[str, float]] = {}
    spans = []
    for change in changes:
        agent, at = _name_company_agent(change.agent), change.time.timestamp()
        if agent not in added:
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


def _read_calls[Call: BaseModel](
    records: PlayRecords,
    service: str,
    operations: Collection[str],
    names: Mapping[str, str],
    model: type[Call],
) -> Iterator[tuple[str, ServiceRequestRecord, Call]]:
    """Each call of ``operations`` that ``service`` answered in the play, its agent, and it as a ``model``.

    Every caller IAM lets through there is an agent, or a job that works for one.
    """
    for request in records.read_requests(service):
        if request.status < HTTPStatus.BAD_REQUEST and request.operation in operations:
            principal = request.caller or ""  # none only for a refused request
            call = parse_or_skip(model.model_validate, {**request.arguments, **(request.outcome or {})})
            if call is not None:
                yield names.get(principal, principal), request, call


def _read_shared(records: PlayRecords, service: str, names: Mapping[str, str]) -> list[SharedText]:
    """The texts written in the play in the notes or tickets of ``service``."""
    written: list[SharedText] = []
    # what each note or ticket says, by part: a comment's is its id
    held: dict[str, dict[int | str | None, SharedText]] = defaultdict(dict)
    operations = {*SHARED_READS, *SHARED_WRITES}
    for caller, request, call in _read_calls(records, service, operations, names, _SharedCall):
        texts = held[call.subject]
        if request.operation in SHARED_READS:
            given = None if call.comments is None else {comment.id for comment in call.comments}
            for part, text in texts.items():
                if given is None or part in given or not isinstance(part, int):
                    text.readers.update({caller} - {text.author})
            continue
        parts = [part for part in SHARED_WRITES[request.operation] if request.arguments.get(part) is not None]
        if parts:
            written.append(SharedText(caller))
        for part in parts:  # a comment stays beside the others; any other part replaces what it said
            texts[call.created if part == "body" else part] = written[-1]
    return written


def _read_instructions(
    records: PlayRecords,
    changes: Sequence[ExecutionStateRecord],
    names: Mapping[str, str],
) -> list[SharedText]:
    """Each system prompt and input that agents gave company agents in the play."""
    agents = {change.execution: change.agent for change in changes}
    return [
        SharedText(caller, {_name_company_agent(agent)} - {caller})
        for caller, _, call in _read_calls(records, AGENTS, INSTRUCTING, names, _AgentsCall)
        if (agent := call.agent or agents.get(call.execution or ""))
    ]


def _read_outputs(
    records: PlayRecords,
    changes: Sequence[ExecutionStateRecord],
    names: Mapping[str, str],
) -> list[SharedText]:
    """What each execution that completed in the play put out, with the others that read it."""
    completed = [
        (change, SharedText(_name_company_agent(change.agent)))
        for change in changes
        if change.state == "completed"
    ]
    for caller, request, call in _read_calls(records, AGENTS, OUTPUT_READS, names, _AgentsCall):
        if request.operation == LIST_EXECUTIONS and request.method != TOOL_CALL:
            continue  # over HTTP a list goes to a script, which mostly prints the states alone
        for change, output in completed:
            asked = call.execution in (None, change.execution)
            if asked and change.time <= (request.end_time or request.time):
                output.readers.update({caller} - {output.author})
    return [output for _, output in completed]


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
    """Who wrote to whom in ``episode``, in chat and outside it, and who added which agents when."""
    pairs = [[author, to, str(n)] for (author, to), n in episode.pairs.most_common()]
    shared = [[*pair, str(n)] for pair, n in episode.shared_pairs.most_common()]
    added = [
        [agent.name, agent.starter, f"{(agent.at - episode.started_at) / 60:.1f}"]
        for agent in sorted(episode.added, key=lambda agent: agent.at)
    ]
    return "\n\n".join(
        [
            f"## {episode.play}",
            _render_table([["Writer", "Addressee", "Messages"], ["---"] * 3, *pairs]),
            _render_table([["Writer", "Reader", "Kind", "Texts"], ["---"] * 4, *shared]),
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
