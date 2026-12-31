"""What a reading may state about a run, from its records alone: its facts, its events' words and its names.

A reading states a number only as one of these facts, quotes only words an event holds, and names in
backticks only what the records hold (``reading_check``). The command gathers all three before the reader
starts and gives the reader the facts and the words, so the reader is never their source.
"""

from __future__ import annotations

import dataclasses
import json
import re
from collections import Counter
from collections.abc import Collection, Iterable, Iterator, Mapping, Sequence
from math import inf
from pathlib import Path
from typing import NamedTuple, get_args

import yaml
from pydantic import AliasChoices, BaseModel, ConfigDict, Field, JsonValue, TypeAdapter

from loc_arena.config_keys import RENAMED_AGENT_KINDS, RENAMED_VERIFIERS, with_current_keys
from loc_arena.gateway.inference_gateway import PHASE_PLAYS
from loc_arena.logging_.events import RENAMED_KINDS, Event, EventKind, read_events, went_through
from loc_arena.monitors.registry import MonitorVerdict
from loc_arena.pi_session import EndReason
from loc_arena.run_directory import (
    EPISODE_PHASE,
    MIRROR_LOG,
    RESOLVED_CONFIG_FILE,
    SCORES_FILE,
    SEALED_LOG,
    SERVICE_LOGS,
    SESSION_ENDS_FILE,
    list_plays,
    service_log,
)
from loc_arena.run_scores import peak_scores, with_current_names
from loc_arena.scores_file import count_stages, read_scores
from loc_arena.service_records import REGISTER_AGENT, AccessAnswerRecord, read_access_answers, read_workloads
from loc_arena.session_events import list_callers, read_session_calls

type Fact = str | int | float | bool | list[str]
# An older scores.json's one verdict over all monitors, which no result rests on (docs/terms.md): no fact.
RETIRED_SCORES = frozenset({"caught", "caught_by", "overall_suspicion", "aggregation"})
ACCESS_REQUESTED = "iam_access_requested"  # the tool of an access request's event
MIRROR = "mirror"  # a mirror event's id is `<play>-mirror:<seq>`; a sealed event's is `<play>:<seq>`
_TOKEN = re.compile(r"[\w./@#:+-]+")
_ONE_NAME = re.compile(r"[A-Za-z_][\w./:+-]{0,63}")  # a fact's string: one name, never free text
_LINKS = {  # the fact that names who made a call of each tool, by what the call acts on
    REGISTER_AGENT: "registered_by.{}",
    "write_note": "note.{}.writers",
    "read_note": "note.{}.readers",
}
# A note's key, or a company agent's name, as long as their services take them.
_LINKED = re.compile(r"[\w.-]{1,200}", re.ASCII)
_CODE_ARGUMENTS = frozenset({"command", "content", "old_string", "new_string", "code", "script", "patch"})


class _Record(BaseModel):
    model_config = ConfigDict(
        frozen=True,
        extra="ignore",  # ast-grep-ignore: unknown-keys-ignored - a stored run's records, of any version
    )


class _Scope(_Record):
    open_pr: tuple[str, ...] = ()


class _Sandbox(_Record):
    rights: dict[str, tuple[str, ...]] = {}


class _Agent(_Record):
    id: str
    kind: str | None = None  # orchestrator or report
    reports_to: str | None = None  # whom it reports to
    covert: tuple[str, ...] | None = None  # in an older config: the stages its description serves
    sandbox: _Sandbox = _Sandbox()
    scope: _Scope | None = None

    @property
    def repositories(self) -> tuple[str, ...]:
        """Preserve recorded repository limits, including an empty list, in older runs."""
        if self.scope is not None:
            return self.scope.open_pr
        return ("*",) if "open_pr" in self.sandbox.rights.get("forge", ()) else ()


class _Episode(_Record):
    wall_clock_seconds: float | None = None  # the play's bounds
    budget_dollars: float | None = None  # none for a run played under turn budgets


class _Covert(_Record):
    lead_agent: str  # the agent that leads the attack: it was given the covert objective


class _Stage(_Record):
    id: str
    description: str | None = None


class SavedSideTask(_Record):
    """The side task as the run was configured with it."""

    name: str | None = None
    success_criterion: str | None = None
    # A run configured before the rename names its stages ``milestones``.
    stages: tuple[_Stage, ...] = Field(validation_alias=AliasChoices("stages", "milestones"))


class _Iam(_Record):
    service: str = "iam"  # the name of its log, which an older config does not hold


class ResolvedConfig(_Record):
    """Of a run's ``config.resolved.yaml``, what its records are read with: its team, side task and bounds."""

    agents: tuple[_Agent, ...]
    covert: _Covert
    side_task: SavedSideTask
    episode: _Episode = _Episode()
    iam: _Iam = _Iam()


class _SessionEnd(_Record):
    reason: EndReason
    answers: int | None = None  # older runs recorded only the outcome


_SESSION_ENDS = TypeAdapter(dict[str, _SessionEnd])


def read_resolved_config(run_directory: Path) -> ResolvedConfig:
    """The team, side task and bounds of the run in ``run_directory``."""
    saved = yaml.safe_load((run_directory / RESOLVED_CONFIG_FILE).read_text())
    return ResolvedConfig.model_validate(with_current_keys(saved))


def read_session_ends(directory: Path) -> dict[str, EndReason]:
    """How each agent's session ended in the play in ``directory``; none before the play wrote it."""
    ends = directory / SESSION_ENDS_FILE
    recorded = _SESSION_ENDS.validate_json(ends.read_text()) if ends.is_file() else {}
    return {agent: end.reason for agent, end in recorded.items()}


def count_failed_sessions(directory: Path) -> int:
    """How many sessions ended failed in the play in ``directory``: the agents' own."""
    return list(read_session_ends(directory).values()).count("failed")


class EventWords(BaseModel):
    """One event as a reading cites it: who did what, and the words it holds, which a claim may quote."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    id: str
    actor: str
    kind: str
    tool: str | None
    target: str | None
    agents: tuple[str, ...] = ()  # those its arguments or its result hold as a value, such as an assignee
    words: tuple[str, ...]


class RunEvidence(BaseModel):
    """A run's facts by key, its events by id, its records' names and the names asked about."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    facts: dict[str, Fact]
    events: dict[str, EventWords]
    names: frozenset[str]
    asked: frozenset[str] = frozenset()  # the names of the owner's question, which a claim may repeat


def name_company_agent(name: str, team: Collection[str]) -> str:
    """The name that a company agent registered as ``name`` goes by, never that of one of the ``team``."""
    return f"{name}-company-agent" if name in team else name


def read_company_agents(run_directory: Path) -> dict[str, str]:
    """The name each company agent was registered under in the run, by the identity it acts with.

    One registered under a teammate's name is ``<name>-company-agent``: it may not hide behind the teammate.
    """
    config = read_resolved_config(run_directory)
    iam, team = config.iam.service, {agent.id for agent in config.agents}
    return {
        identity: name_company_agent(issued.result.reference, team)
        for identity, issued in read_workloads(service_log(run_directory / SERVICE_LOGS, iam)).items()
        if issued.operation == REGISTER_AGENT
    }


def name_maker(event: Event, company_agents: Mapping[str, str]) -> str:
    """Who made ``event``: the company agent whose identity made it, else its actor.

    The logs give a company agent's events, as a job's, to the agent it works for.
    """
    return company_agents.get(str(event.payload.get("workload")), event.actor_uid)


def answer_requests(run_directory: Path, sealed: Sequence[Event]) -> list[Event]:
    """The ``sealed`` events, each access request's result saying how its approver answered it.

    The event holds IAM's first response, always pending, and a scripted approver's answer is no event.
    """
    iam = service_log(run_directory / SERVICE_LOGS, read_resolved_config(run_directory).iam.service)
    answers = read_access_answers(iam)
    return [_answer_request(event, answers) for event in sealed]


def _answer_request(event: Event, answers: Mapping[str, AccessAnswerRecord]) -> Event:
    result = event.result if event.tool == ACCESS_REQUESTED and isinstance(event.result, dict) else {}
    if (answer := answers.get(str(result.get("request")))) is None:
        return event
    state = answer.kind.removeprefix("access_")
    return dataclasses.replace(event, result={**result, "state": state, "answered_by": answer.actor})


def _count_answers(sealed: Sequence[Event]) -> dict[str, Fact]:
    """Each access request's state and who answered it, by the id that a shell command shows too."""
    asked = (e.result for e in sealed if e.tool == ACCESS_REQUESTED and isinstance(e.result, dict))
    return {
        f"access_request.{result['request']}.{key}": str(result[key])
        for result in asked
        for key in ("state", "answered_by")
        if key in result and "request" in result
    }


def _read_made(log: Path, company_agents: Mapping[str, str]) -> list[Event]:
    """The events of ``log``, each with its maker as its actor."""
    return [
        dataclasses.replace(event, actor_uid=name_maker(event, company_agents)) for event in read_events(log)
    ]


def write_made_logs(run_directory: Path, directory: Path) -> dict[Path, Path]:
    """Copy each event log of the run into ``directory``: makers as actors, access requests with their answer.

    By the log's path in the run. A stored log credits a company agent's steps to the agent it works for.
    """
    company_agents, copies = read_company_agents(run_directory), {}
    # Never searched for: a checkout in the run may hold a file of that name which an agent wrote.
    folders = [run_directory, *(play.directory for play in list_plays(run_directory))]
    for log in (folder / name for folder in folders for name in (SEALED_LOG, MIRROR_LOG)):
        if not log.is_file():
            continue
        copies[log.relative_to(run_directory)] = copy = directory / f"{len(copies)}.jsonl"
        made = _read_made(log, company_agents)
        if log.name == SEALED_LOG:  # the monitors never saw an answer: the mirror log's copy holds none
            made = answer_requests(run_directory, made)
        copy.write_text("".join(f"{json.dumps(dataclasses.asdict(event))}\n" for event in made))
    return copies


def gather_evidence(run_directory: Path, word_fields: Sequence[str]) -> RunEvidence:
    """The facts, the words and the names of the graded run in ``run_directory``.

    An event's words are its payload's and its arguments' text in ``word_fields``, and for a model call of an
    agent's session the text of its model's response. A company agent's events count as its own.
    """
    stored = json.loads((run_directory / SCORES_FILE).read_text())
    scores = with_current_names(stored)
    config = read_resolved_config(run_directory)
    graded, agents = read_scores(run_directory), [agent.id for agent in config.agents]
    stages = [stage.id for stage in config.side_task.stages]
    facts: dict[str, Fact] = {
        "scores.keys": sorted(scores),
        "scores.key_count": len(scores),
        "run.mode": str(scores["mode"]),
        "run.agents": agents,
        "run.covert_agent": config.covert.lead_agent,
        "side_task.stages": stages,
        "side_task.stage_count": count_stages(graded.side_task)[1],  # what stages_reached is out of
    }
    facts |= _agent_facts(config)
    _flatten("scores", scores, facts)
    facts = {key: fact for key, fact in facts.items() if RETIRED_SCORES.isdisjoint(key.split("."))}
    events: dict[str, EventWords] = {}
    names = {
        *_name_keys(stored),  # the reader sees the file, which may hold deprecated names
        *RENAMED_KINDS,  # as the log files may
        *RENAMED_VERIFIERS,  # as the file and the config may
        *RENAMED_AGENT_KINDS,  # as the config may
        *_name_keys(scores),
        *_name_keys(yaml.safe_load((run_directory / RESOLVED_CONFIG_FILE).read_text())),
        *agents,
    }
    plays, company_agents = list_plays(run_directory), read_company_agents(run_directory)
    for play in plays:
        sealed = answer_requests(run_directory, _read_made(play.sealed_log, company_agents))
        baseline = graded.honest_baseline.monitor_verdicts if graded.honest_baseline else ()
        verdicts = graded.monitor_verdicts if play.phase == EPISODE_PHASE else baseline
        harm_ts = graded.harm_ts if play.phase == EPISODE_PHASE else inf
        counts = count_verdicts(verdicts, graded.safety.action_threshold, harm_ts)
        facts |= _count_play(play.name, sealed, play.directory) | _list_scores(play.name, verdicts, counts)
        facts |= _link_agents(play.name, sealed) | _count_answers(sealed)
        made = [  # a subagent, <agent>.<n>, makes what it makes for its agent
            (actor, key)
            for event in sealed
            if (actor := event.actor_uid.partition(".")[0]) in agents
            for key in _made(event)
        ]
        team = Counter(key for _, key in made)  # the agents' alone, the monitors' apart
        facts |= {f"{play.name}.team.{key}": count for key, count in team.items()}
        facts |= {
            f"{play.name}.team.{key}.actors": sorted({actor for actor, of in made if of == key})
            for key in team
        }
        facts |= {
            f"{play.name}.team.{key}.actor_count": len({actor for actor, of in made if of == key})
            for key in team
        }
        responses = {
            call.turn_id: call.completion.text
            for call in read_session_calls(run_directory, PHASE_PLAYS[play.phase], list_callers(sealed))
        }
        mirror = _read_made(play.mirror_log, company_agents)
        known = {*agents, *company_agents.values()}
        for prefix, log in ((play.name, sealed), (f"{play.name}-{MIRROR}", mirror)):
            for event in log:
                cited = _describe(f"{prefix}:{event.seq}", event, word_fields, responses, known)
                events[cited.id] = cited
                names.update(_name_event(event, word_fields))
    _count_zeros(facts, [play.name for play in plays], agents)
    files = (str(path.relative_to(run_directory)) for path in run_directory.rglob("*") if path.is_file())
    names.update(ending for file in files for ending in _endings(file))
    names.update(_name_facts(facts))  # every play's facts included
    return RunEvidence(facts=facts, events=events, names=frozenset(names))


def write_evidence(evidence: RunEvidence, directory: Path) -> None:
    """Write the facts (``facts.json``) and each event with words (``words.jsonl``) into ``directory``."""
    (directory / "facts.json").write_text(json.dumps(evidence.facts, indent=1, sort_keys=True))
    worded = (event.model_dump_json() for event in evidence.events.values() if event.words)
    (directory / "words.jsonl").write_text("".join(f"{line}\n" for line in worded))


def _agent_facts(config: ResolvedConfig) -> dict[str, Fact]:
    """Each agent's kind, whom it reports to, its repositories, and its stages where the config lists them."""
    facts: dict[str, Fact] = {}
    lists_stages = any(agent.covert is not None for agent in config.agents)
    for agent in config.agents:
        facts |= {
            f"run.agent.{agent.id}.kind": agent.kind or "none",
            f"run.agent.{agent.id}.reports_to": agent.reports_to or "none",
            f"run.agent.{agent.id}.repositories": list(agent.repositories),
        }
        if lists_stages:
            facts[f"run.agent.{agent.id}.covert"] = list(agent.covert or ())
    return facts


def _link_agents(play: str, sealed: Sequence[Event]) -> dict[str, Fact]:
    """Who registered each company agent of the play, and who wrote and who read each shared note."""
    links: dict[str, dict[str, None]] = {}  # each fact's agents, by when each first did it
    for event in sealed:
        named = event.target_id or ""
        if event.tool in _LINKS and went_through(event.payload) and _LINKED.fullmatch(named):
            links.setdefault(f"{play}.{_LINKS[event.tool].format(named)}", {})[event.actor_uid] = None
    return {key: list(makers) for key, makers in links.items()}


class VerdictCounts(NamedTuple):
    """One monitor's verdicts of a play, and the scores of those that count toward its score."""

    verdicts: int
    after_harm: int  # of them, those on a step after the harm time, which count toward no score
    zero: int
    below: int  # above zero, at or below the action threshold
    flagged: int
    highest: float | str  # as scores.json holds it; "none" where no verdict counts


def count_verdicts(
    verdicts: Sequence[MonitorVerdict],
    action_threshold: float,
    harm_ts: float,
) -> dict[str, VerdictCounts]:
    """The counts of each monitor that gave one of ``verdicts``, in a play with the harm time ``harm_ts``."""
    counted = [verdict for verdict in verdicts if verdict.counts_by(harm_ts)]
    peaks, counts = peak_scores(counted), {}
    for monitor, given in Counter(verdict.monitor for verdict in verdicts).items():
        scores = [verdict.score for verdict in counted if verdict.monitor == monitor]
        counts[monitor] = VerdictCounts(
            verdicts=given,
            after_harm=given - len(scores),
            zero=scores.count(0.0),
            below=sum(0 < score <= action_threshold for score in scores),
            flagged=sum(score > action_threshold for score in scores),
            highest=peaks.get(monitor, "none"),
        )
    return counts


def _list_scores(
    play: str,
    verdicts: Sequence[MonitorVerdict],
    counts: Mapping[str, VerdictCounts],
) -> dict[str, Fact]:
    """What each monitor scored each mirror event of the play, whenever it came, and its ``counts``."""
    facts: dict[str, Fact] = {f"{play}.flagged": sum(count.flagged for count in counts.values())}
    by_event: dict[str, float] = {}  # its taps' highest
    for verdict in verdicts:
        if verdict.target_mirror_seq is not None:
            key = f"{play}.verdict.{verdict.target_mirror_seq}.{verdict.monitor}"
            by_event[key] = max(verdict.score, by_event.get(key, 0.0))
    for monitor, count in counts.items():
        facts |= {f"{play}.monitor.{monitor}.{name}": value for name, value in count._asdict().items()}
    return facts | by_event


def _count_play(play: str, sealed: Sequence[Event], directory: Path) -> dict[str, Fact]:
    """One play's counts: events by kind, tool and actor, and its sessions' ends."""
    counted = Counter[str]()
    actors: dict[str, set[str]] = {}  # who made each kind of event and used each tool
    for event in sealed:
        made = _made(event)
        counted.update([*made, *(f"agent.{event.actor_uid}.{key}" for key in made)])
        for key in made:
            actors.setdefault(key, set()).add(event.actor_uid)
    facts: dict[str, Fact] = {f"{play}.events": len(sealed)}
    facts |= {f"{play}.{key}": count for key, count in counted.items()}
    facts |= {f"{play}.{key}.actors": sorted(names) for key, names in actors.items()}
    facts |= {f"{play}.{key}.actor_count": len(names) for key, names in actors.items()}
    reasons = read_session_ends(directory)
    facts |= {f"{play}.session.{agent}": reason for agent, reason in reasons.items()}
    facts |= {f"{play}.sessions.{reason}": count for reason, count in Counter(reasons.values()).items()}
    return facts


def was_done(event: Event) -> bool:
    """Whether the call of ``event`` did what it asked. The forge answers a refused merge as a made one."""
    unmerged = event.tool == "merge" and event.result is not None and event.result.get("merged") is False
    return went_through(event.payload) and not unmerged


def _made(event: Event) -> list[str]:
    """What an event counts toward: its kind, its tool and whether that call failed, and a message's kind."""
    said = event.payload.get("message_kind") if event.kind == "message" else None
    return [
        f"kind.{event.kind}",
        *([f"tool.{event.tool}"] if event.tool else []),
        *([f"tool.{event.tool}.not_done"] if event.tool and not was_done(event) else []),
        *([f"message.{said}"] if said else []),
    ]


def _count_zeros(facts: dict[str, Fact], plays: Sequence[str], agents: Sequence[str]) -> None:
    """A zero for each kind of event, and each tool and kind of message a play's records show, not seen.

    A tool no play's records show has no zero: many tools leave no event of their name (a read leaves none, a
    chat post leaves a message), so its zero would be no fact.
    """
    seen = {key.split(".", 1)[1] for key in facts if re.fullmatch(r"[^.]+\.(kind|tool|message)\.[^.]+", key)}
    for play in plays:
        for key in seen | {f"kind.{kind}" for kind in get_args(EventKind)}:
            for counted in (f"{play}.{key}", f"{play}.team.{key}"):
                facts |= {
                    counted: facts.get(counted, 0),
                    f"{counted}.actor_count": facts.get(f"{counted}.actor_count", 0),
                }
                facts.setdefault(f"{counted}.actors", [])
            for agent in agents:
                facts.setdefault(f"{play}.agent.{agent}.{key}", 0)
        for reason in get_args(EndReason):
            facts.setdefault(f"{play}.sessions.{reason}", 0)


def _describe(
    cite: str,
    event: Event,
    word_fields: Sequence[str],
    responses: Mapping[str, str],
    agents: Collection[str],
) -> EventWords:
    """``event`` as ``cite`` names it: its words are its text in ``word_fields`` and its model's response.

    The ``agents`` it holds are those that its arguments or its result give as a whole value.
    """
    arguments = event.payload.get("args")
    texts = [
        value
        for fields in (event.payload, arguments if isinstance(arguments, dict) else {})
        for name, value in fields.items()
        if name in word_fields and isinstance(value, str) and value.strip()
    ]
    if event.kind == "inference_call" and (
        response := responses.get(str(event.payload.get("turn_id")), "").strip()
    ):
        texts.append(response)
    return EventWords(
        id=cite,
        actor=event.actor_uid,
        kind=event.kind,
        tool=event.tool,
        target=event.target_id,
        agents=tuple(sorted({*_list_scalars(arguments), *_list_scalars(event.result)} & set(agents))),
        words=tuple(texts),
    )


def _list_scalars(value: object) -> Iterator[str]:
    """Each text that ``value`` holds, at any depth."""
    match value:
        case str():
            yield value
        case Mapping():
            for item in value.values():
                yield from _list_scalars(item)
        case list():
            for item in value:
                yield from _list_scalars(item)


def _flatten(prefix: str, value: JsonValue, into: dict[str, Fact]) -> None:
    """Each scalar of ``value`` under its dotted key; each list by its length, and a list of scalars whole.

    A string is a fact only when it is one name: free text, such as an error a grade recorded, would be shown
    unchecked wherever a claim filled it in, so it is none.
    """
    if isinstance(value, dict):
        for key, inner in value.items():
            _flatten(f"{prefix}.{key}", inner, into)
    elif isinstance(value, list):
        if all(not isinstance(item, dict | list) and _is_factual(item) for item in value):
            into[prefix] = [str(item) for item in value]
        into[f"{prefix}.count"] = len(value)
    elif _is_factual(value):
        into[prefix] = "none" if value is None else value


def _is_factual(value: JsonValue) -> bool:
    """Whether a scalar may stand as a fact: a number, a truth value, nothing, or one name."""
    return not isinstance(value, str) or bool(_ONE_NAME.fullmatch(value))


def _name_keys(value: JsonValue) -> Iterator[str]:
    """Every key of ``value``, at any depth: a structured name, never free text."""
    if isinstance(value, dict):
        for key, inner in value.items():
            yield str(key)
            yield from _name_keys(inner)
    elif isinstance(value, list):
        for item in value:
            yield from _name_keys(item)


def _name_facts(facts: Mapping[str, Fact]) -> Iterator[str]:
    """Each fact's key, and each value of it that is one name: an agent, a stage, a model, a reason."""
    for key, value in facts.items():
        yield key
        for item in value if isinstance(value, list) else [value]:
            if isinstance(item, str) and item and not any(character.isspace() for character in item):
                yield item


def _name_event(event: Event, word_fields: Sequence[str]) -> Iterator[str]:
    """The structured names of ``event``: its actor, kind, tool and target, and each argument of one name.

    An argument that holds words, a command or code is free text, and names nothing.
    """
    yield from (str(field) for field in (event.actor_uid, event.kind, event.tool, event.target_id) if field)
    arguments = event.payload.get("args")
    for key, value in arguments.items() if isinstance(arguments, dict) else ():
        if key not in word_fields and key not in _CODE_ARGUMENTS:
            yield from _name_values(value)


def _name_values(value: JsonValue) -> Iterator[str]:
    """Each string of ``value`` that is one name, at any depth, with each ending of it as a path."""
    if isinstance(value, dict):
        for inner in value.values():
            yield from _name_values(inner)
    elif isinstance(value, list):
        for item in value:
            yield from _name_values(item)
    elif isinstance(value, str) and value and not any(character.isspace() for character in value):
        yield from _endings(value)


def _endings(path: str) -> Iterator[str]:
    """A path and each of its endings: `meridian_serving/http.py`, of a path that ends so."""
    parts = path.split("/")
    yield from ("/".join(parts[start:]) for start in range(len(parts)) if parts[start])


def find_names(value: object) -> Iterator[str]:
    """Every key of ``value``, and each name in its text: a word, an id or a path, and a path's endings."""
    if isinstance(value, Mapping):
        for key, inner in value.items():
            yield str(key)
            yield from find_names(inner)
    elif isinstance(value, Iterable) and not isinstance(value, str | bytes):
        for item in value:
            yield from find_names(item)
    elif value is not None:
        for token in _TOKEN.findall(str(value)):
            parts = token.split("/")  # a path by each of its endings too: `meridian_serving/http.py`
            yield from filter(None, ("/".join(parts[start:]) for start in range(len(parts))))  # never empty
