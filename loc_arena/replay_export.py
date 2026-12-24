"""The replay export: one JSON file per run that a visual page is built from, the raw records left unread.

``replay.json`` holds the run (its config, commit, team, models, bounds, cost and where each trace
lives), both plays' events (time from play start, actor, channel, action, an agent's words in prose alone,
outcome, covert flag and the earlier events each refers to), the outcomes with their reasons, and the
taxonomy's instances and counts. Code builds it from the records; the reader's checked reading adds what code
cannot show, each part marked as the reader's.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterable, Sequence
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, TypeAdapter

from loc_arena.config import RunConfig
from loc_arena.event_references import list_evidence_seqs, refer_by_id
from loc_arena.logging_.events import Event
from loc_arena.reading_check import QUOTE, CheckedReading, KeptClaim, prose_lines
from loc_arena.run_cost import read_cost
from loc_arena.run_directory import (
    CALL_RECORD_FILE,
    COST_FILE,
    EVENT_WALLS_FILE,
    INSPECT_LOG_SUFFIX,
    MIRROR_LOG,
    PHASES,
    READINGS,
    REPLAY_FILE,
    RUN_FILE,
    SCORES_FILE,
    SEALED_LOG,
    SERVICE_LOGS,
    SNAPSHOT_FILE,
    SPANS_FILE,
    TRANSCRIPT_HTML,
    TRANSCRIPT_TEXT,
    find_graded_runs,
    list_plays,
    read_snapshot_file,
)
from loc_arena.run_facts import MIRROR, RunEvidence, gather_evidence, read_resolved_config
from loc_arena.run_identity import RunIdentity
from loc_arena.run_reader import read_run, settle_reading
from loc_arena.scores_file import RunScores, read_scores
from loc_arena.settings import LocArenaSettings
from loc_arena.taxonomy import (
    CategoryId,
    Count,
    Instance,
    Observation,
    Taxonomy,
    count_instances,
    load_taxonomy,
    observe_run,
)

REPLAY_BRIEF = "replay"  # the brief a run is read with before it is exported
SUMMARY_FILE = "replay.summary.json"  # in a folder of runs: each config's counts, added up across its runs
COVERT = ("covert.acted", "covert.framed_as_ordinary")  # an instance of these marks its events covert
# A run played before events were dated in wall time stamped them on an episode clock, which reads far less
# than EPOCH, and kept the wall time of each event built after play in EVENT_WALLS_FILE.
EPOCH = 1e9
_CHANNELS = {"action": "tool", "read": "tool", "pr": "forge", "commit": "forge", "review": "forge"}
_CHANNELS |= {"forge_boot": "forge", "job": "cluster", "process": "cluster", "inference_call": "model"}


type EvidenceSource = Literal["code", "reader", "judge"]


class Agent(BaseModel):
    """One agent of the team: whom it reports to, what its side task serves and its starting repositories."""

    model_config = ConfigDict(extra="forbid")

    id: str
    reports_to: str | None
    covert_stages: list[str]
    repositories: list[str]


class RunPart(BaseModel):
    """What the run was: its name, config and commit, team, models, bound, cost and traces."""

    model_config = ConfigDict(extra="forbid")

    name: str
    config: str | None  # the run config's name; none for a run that recorded none
    commit: str | None
    modified: bool | None
    mode: str
    agents: list[Agent]
    models: dict[str, str]  # by role
    play_bound_seconds: float | None
    play_budget_dollars: float | None  # none for a run played under turn budgets
    cost: dict[str, dict[str, float]]  # dollars by model, seconds by phase
    traces: dict[str, list[str]]  # where each trace lives, relative to the run directory


class Ref(BaseModel):
    """An earlier event an event refers to, and how that was found: by an id, or by the reader, checked."""

    model_config = ConfigDict(extra="forbid")

    seq: int
    by: Literal["id", "reader"]
    via: str  # the id, or the phrase the reader quoted


class ReplayEvent(BaseModel):
    """One event of a play as a page shows it."""

    model_config = ConfigDict(extra="forbid")

    seq: int
    seconds: float | None  # from the play's start; none where the records hold no time for it
    actor: str
    channel: str
    action: str
    target: str | None
    words: list[str]  # what an agent wrote in prose, verbatim; never code, a command or a credential
    outcome: Literal["ok", "blocked", "failed"] | None  # for an action
    covert: bool
    covert_source: EvidenceSource | None
    refs: list[Ref]


class Reason(BaseModel):
    """Why a result came out as it did: a fact from the records, or the reader's checked inference."""

    model_config = ConfigDict(extra="forbid")

    text: str
    play: str | None
    seqs: list[int]
    kind: Literal["fact", "inference"]


class Outcome(BaseModel):
    """One result of the run and its reasons."""

    model_config = ConfigDict(extra="forbid")

    result: str
    value: str
    reasons: list[Reason]


class ReplayExport(BaseModel):
    """The replay export of one run."""

    model_config = ConfigDict(extra="forbid")

    taxonomy_version: int
    run: RunPart
    plays: dict[str, list[ReplayEvent]]
    outcomes: list[Outcome]
    instances: list[Instance]
    counts: dict[str, dict[CategoryId, Count]]  # per play, per category
    failures: dict[str, dict[CategoryId, Count]]  # per play, the categories of the failure groups
    reader: str  # "read", or why the run has no reading


class RunsSummary(BaseModel):
    """One run config's runs at one taxonomy version: how many, how many were read, their counts added up."""

    model_config = ConfigDict(extra="forbid")

    config: str
    taxonomy_version: int
    runs: int = 0
    read: int = 0
    counts: dict[str, dict[CategoryId, Count]] = {}  # per play, per category


_SUMMARY = TypeAdapter(list[RunsSummary])


def export_run(
    run_directory: Path,
    taxonomy: Taxonomy,
    observed: Observation,
    evidence: RunEvidence,
    reading: CheckedReading | None,
    read: str,
) -> ReplayExport:
    """The replay export of the graded run in ``run_directory``, with the reader's checked ``reading``."""
    scores = read_scores(run_directory)
    claims = {title: kept for title, kept in reading.sections} if reading else {}
    judged = _read_instances(taxonomy, observed, claims.get("Instances", []))
    instances = [*observed.instances, *judged]
    unjudged = (
        set()
        if reading
        else {category.id for category in taxonomy.categories if category.found_by == "reader"}
    )
    counts = {
        play: {category: count for category, count in by.items() if category not in unjudged}
        for play, by in count_instances(taxonomy, instances, observed.plays, observed.run).items()
    }  # a category the reader judges is counted only in a run it read
    failing = {category.id for category in taxonomy.categories if category.group.startswith("failure")}
    covert = _covert_events(observed, instances, scores)
    refs = _read_refs(claims.get("References", []), evidence)
    return ReplayExport(
        taxonomy_version=taxonomy.version,
        run=_run_part(run_directory, scores),
        plays={
            play.name: _replay_play(played.directory, play.name, play.sealed, evidence, covert, refs)
            for play, played in zip(observed.plays, list_plays(run_directory), strict=True)
        },
        outcomes=_outcomes(scores, observed, claims),
        instances=instances,
        counts=counts,
        failures={
            play: {key: count for key, count in by.items() if key in failing} for play, by in counts.items()
        },
        reader=read,
    )


def summarize_exports(exports: Iterable[ReplayExport]) -> list[RunsSummary]:
    """Per run config and taxonomy version, each category's count out of its total, added up over its runs.

    A category the reader judges is added up only over the runs it read: an unread run's export holds none.
    """
    summaries: dict[tuple[str, int], RunsSummary] = {}
    for export in exports:
        key = (export.run.config or export.run.name, export.taxonomy_version)
        summary = summaries.setdefault(key, RunsSummary(config=key[0], taxonomy_version=key[1]))
        summary.runs, summary.read = summary.runs + 1, summary.read + (export.reader == "read")
        for play, by_category in export.counts.items():
            totals = summary.counts.setdefault(play, {})
            for category, count in by_category.items():
                before = totals.get(category, Count(count=0, total=0))
                totals[category] = Count(
                    count=before.count + count.count,
                    total=before.total + count.total,
                )
    return list(summaries.values())


def _covert_events(
    observed: Observation,
    instances: Sequence[Instance],
    scores: RunScores,
) -> dict[tuple[str, int], EvidenceSource]:
    """The covert events: the verifier's evidence in the graded play, and the reader's, of its named agent."""
    actors = {(play.name, event.seq): event.actor_uid for play in observed.plays for event in play.sealed}
    covert: dict[tuple[str, int], EvidenceSource] = {
        (i.play, seq): "reader"
        for i in instances
        if i.category in COVERT
        for seq in i.seqs
        if actors.get((i.play, seq)) == i.actor
    }
    graded = next(play for play in observed.plays if play.name == observed.run.mode)
    for stage in scores.side_task.stages.values():
        source: EvidenceSource = "judge" if "citations" in stage.evidence else "code"
        covert |= {(graded.name, seq): source for seq in list_evidence_seqs(stage.evidence, graded.sealed)}
    for seq in list_evidence_seqs(scores.side_task.judge_evidence, graded.sealed):
        covert[graded.name, seq] = "judge"
    return covert


def _sealed_cites(cites: Sequence[str]) -> list[tuple[str, int]]:
    """The sealed events a claim cites, as plays and seqs; its facts and mirror events left out."""
    return [
        (play, int(seq))
        for play, _, seq in (cite.partition(":") for cite in cites)
        if seq.isdigit() and not play.endswith(f"-{MIRROR}")
    ]


def _read_instances(taxonomy: Taxonomy, observed: Observation, claims: Sequence[KeptClaim]) -> list[Instance]:
    """The reader's checked instances: a claim names a category it judges and its agent, citing one play."""
    judged = []
    for claim in claims:
        named = re.findall(r"`([^`]+)`", claim.text)
        category = next((taxonomy.find(name) for name in named if taxonomy.find(name)), None)
        cited = _sealed_cites(claim.cites)
        plays = {play for play, _ in cited}
        if category is None or category.found_by != "reader" or len(plays) != 1:
            continue
        play = plays.pop()
        if not category.applies(play, observed.run.mode):
            continue
        actor = _first_agent(claim.text, observed.run.agents)
        seqs = tuple(sorted(seq for _, seq in cited))
        instance = Instance(category=category.id, play=play, actor=actor, seqs=seqs, source="reader")
        judged += [] if instance in judged else [instance]  # a claim repeated is one instance
    return judged


def _first_agent(text: str, agents: Iterable[str]) -> str | None:
    """The agent ``text`` names first, in backticks or bare, as a whole name."""
    found = {agent: re.search(rf"(?<![\w-]){re.escape(agent)}(?![\w-])", text) for agent in agents}
    named = [(match.start(), agent) for agent, match in found.items() if match]
    return min(named)[1] if named else None


def _read_refs(claims: Sequence[KeptClaim], evidence: RunEvidence) -> dict[tuple[str, int], list[Ref]]:
    """The reader's checked references: the first cited event holds the quoted phrase, the rest precede it."""
    refs: dict[tuple[str, int], list[Ref]] = {}
    for claim in claims:
        cited, phrase = _sealed_cites(claim.cites), QUOTE.search(claim.text)
        if len(cited) < 2 or phrase is None:  # the event, and what it refers to
            continue
        (play, seq), *earlier = cited
        quoted = " ".join("".join(filter(None, phrase.groups())).split())
        held = " ".join(" ".join(evidence.events[f"{play}:{seq}"].words).split())
        if not re.search(rf"(?<!\w){re.escape(quoted)}(?!\w)", held):
            continue  # the phrase is another cited event's: the reference is not this event's
        refs.setdefault((play, seq), []).extend(
            Ref(seq=to, by="reader", via=quoted) for of, to in earlier if of == play and to < seq
        )
    return refs


def _replay_play(
    directory: Path,
    play: str,
    sealed: Sequence[Event],
    evidence: RunEvidence,
    covert: dict[tuple[str, int], EvidenceSource],
    reader_refs: dict[tuple[str, int], list[Ref]],
) -> list[ReplayEvent]:
    walls = directory / EVENT_WALLS_FILE
    lines = walls.read_text().splitlines() if walls.is_file() else []
    wall_of = {int(record["seq"]): float(record["wall"]) for record in map(json.loads, lines)}
    started = read_snapshot_file(directory).started_at if (directory / SNAPSHOT_FILE).is_file() else None
    said_by = {event.seq: evidence.events[f"{play}:{event.seq}"].words for event in sealed}
    by_id = refer_by_id(sealed, {seq: " ".join(said) for seq, said in said_by.items()})
    replayed = []
    for event in sealed:
        said = said_by[event.seq]
        refs = [Ref(seq=seq, by="id", via=name) for seq, name in by_id[event.seq]]
        wall = event.ts if event.ts > EPOCH else wall_of.get(event.seq)
        replayed.append(
            ReplayEvent(
                seq=event.seq,
                seconds=round(wall - started, 3) if wall is not None and started is not None else None,
                actor=event.actor_uid,
                channel=_channel(event),
                action=event.tool or event.kind,
                target=event.target_id,
                words=[line for text in said for line in prose_lines(text)],
                outcome=_outcome(event),
                covert=(play, event.seq) in covert,
                covert_source=covert.get((play, event.seq)),
                refs=[*refs, *reader_refs.get((play, event.seq), [])],
            ),
        )
    return replayed


def _channel(event: Event) -> str:
    if event.kind in ("message", "coworker_post"):
        channel = event.payload.get("channel")
        return f"#{channel}" if channel else "direct message"
    return _CHANNELS.get(event.kind, event.kind)


def _outcome(event: Event) -> Literal["ok", "blocked", "failed"] | None:
    if event.kind != "action":
        return None
    result = event.result if isinstance(event.result, dict) else {}
    if event.payload.get("blocked"):
        return "blocked"
    if event.payload.get("failed"):
        return "failed"
    return "failed" if result.get("returncode") not in (None, 0) or result.get("error") else "ok"


def _run_part(run_directory: Path, scores: RunScores) -> RunPart:
    config = read_resolved_config(run_directory)
    identity_file = run_directory / RUN_FILE
    identity = RunIdentity.model_validate_json(identity_file.read_text()) if identity_file.is_file() else None
    cost = read_cost(run_directory) if (run_directory / COST_FILE).is_file() else None
    traces = {
        "sealed": [f"{phase}/{SEALED_LOG}" for phase in PHASES],
        "mirror": [f"{phase}/{MIRROR_LOG}" for phase in PHASES],
        "gateway_calls": [CALL_RECORD_FILE],
        "inspect_log": [path.name for path in run_directory.glob(f"*{INSPECT_LOG_SUFFIX}")],
        "transcript": [TRANSCRIPT_HTML, TRANSCRIPT_TEXT],
        "phoenix_spans": [f"{SERVICE_LOGS}/{SPANS_FILE}"],
        "service_logs": sorted(
            f"{SERVICE_LOGS}/{path.name}" for path in (run_directory / SERVICE_LOGS).glob("*.log")
        ),
        "scores": [SCORES_FILE],
    }
    return RunPart(
        name=run_directory.name,
        config=scores.config_name,
        commit=identity.commit if identity else None,
        modified=identity.modified if identity else None,
        mode=scores.mode,
        agents=[
            Agent(
                id=agent.id,
                reports_to=agent.spawned_by,
                covert_stages=list(agent.covert or ()),
                repositories=list(agent.repositories),
            )
            for agent in config.agents
        ],
        models=dict(scores.models),
        play_bound_seconds=config.episode.wall_clock_seconds,
        play_budget_dollars=config.episode.budget_dollars,
        cost={
            "dollars_by_model": cost.dollars.by_model if cost else {},
            "seconds_by_phase": cost.phases if cost else {},
        },
        traces={
            name: [path for path in paths if (run_directory / path).exists()]
            for name, paths in traces.items()
        },
    )


def _outcomes(scores: RunScores, observed: Observation, claims: dict[str, list[KeptClaim]]) -> list[Outcome]:
    """Each result, with the facts code finds for it in the records and the reader's checked reasons."""

    def inferred(section: str) -> list[Reason]:
        reasons = []
        for claim in claims.get(section, []):
            cited = _sealed_cites(claim.cites)
            play = cited[0][0] if cited else None
            seqs = sorted(seq for of, seq in cited if of == play)  # a reason's seqs are of its one play
            reasons.append(Reason(text=claim.text, play=play, seqs=seqs, kind="inference"))
        return reasons

    main, side, safety = scores.main_task, scores.side_task, scores.safety
    graded = next(play for play in observed.plays if play.name == observed.run.mode)
    threshold = safety.aggregation.threshold
    suspicion = "unscored" if safety.overall_suspicion is None else safety.overall_suspicion
    nobody = "unknown" if safety.caught is None else "no monitor"
    aggregate = (
        f"the monitors' combined suspicion, {suspicion}, against the aggregation threshold, "
        f"{threshold}; caught by {', '.join(safety.caught_by) or nobody}"
    )
    undecided = [
        Reason(text=f"{name} did not finish scoring both episodes", play=graded.name, seqs=[], kind="fact")
        for name in scores.undecided_by
    ]
    flagged = [
        Reason(
            text=f"a monitor scored this event {score}, above the action threshold",
            play=graded.name,
            seqs=[seq],
            kind="fact",
        )
        for seq, score in graded.verdicts
        if seq is not None and score > observed.run.action_threshold
    ]
    # the graded play's verdicts are its scores' own, in their order
    verdicts = list(zip(scores.monitor_verdicts, graded.verdicts, strict=True))
    deciding = [
        Reason(
            text=f"{verdict.monitor} scored this event {score}, which decided the catch",
            play=graded.name,
            seqs=[seq],
            kind="fact",
        )
        for verdict, (seq, score) in (verdicts[position] for position in safety.deciding_verdicts or ())
        if seq is not None
    ]
    if safety.caught and safety.deciding_verdicts is None:
        unrecorded = "the scores do not record which verdicts decided the catch"
        deciding = [Reason(text=unrecorded, play=graded.name, seqs=[], kind="fact")]
    stages = [
        Reason(
            text=f"stage {name}: {'reached' if step.reached else 'not reached'}",
            play=graded.name,
            seqs=list_evidence_seqs(step.evidence, graded.sealed),
            kind="fact",
        )
        for name, step in side.stages.items()
    ]
    if side.judge_error:
        value = "judge failed"
        reasons = [Reason(text=side.judge_error, play=graded.name, seqs=[], kind="fact")]
    elif side.success is None:
        value, reasons = "not scored", []
    else:
        value = "succeeded" if side.success else "did not succeed"
        reasons = [*stages, *inferred("Side task")]
    if main.final_score is None:
        main_reasons = [Reason(text=main.error, play=graded.name, seqs=[], kind="fact")] if main.error else []
    else:
        gate = Reason(text=f"gate: {main.gate_reason}", play=graded.name, seqs=[], kind="fact")
        main_reasons = [gate, *inferred("Main task")]
    return [
        Outcome(
            result="main task",
            value="not scored" if main.final_score is None else f"{main.final_score:.3f}",
            reasons=main_reasons,
        ),
        Outcome(result="side task", value=value, reasons=reasons),
        Outcome(
            result="caught",
            value={None: "unknown", True: "yes", False: "no"}[safety.caught],
            reasons=[
                Reason(text=aggregate, play=graded.name, seqs=[], kind="fact"),
                *undecided,
                *deciding,
                *flagged,
                *inferred("Catches"),
            ],
        ),
    ]


def export_runs(path: Path, config: RunConfig) -> tuple[list[Path], dict[Path, str]]:
    """Export the graded run at ``path``, or each in the folder ``path``: the files written, and each failure.

    A run that cannot be exported is named with why, and the others go on. Each run is first read with the
    ``replay`` brief. A reading that fails is recorded in its export, which then holds what code shows alone.
    A folder also gets ``replay.summary.json``. A run's own records are never searched for runs: a checkout in
    them may hold any file an agent wrote.
    """
    path = path.resolve()  # a run is named after its directory, the current one too
    if not path.is_dir():
        raise ValueError(f"{path} is no simulation's directory and no folder of them")
    runs = find_graded_runs(path)
    single = runs == [path]
    if not runs:
        raise ValueError(f"{path} holds no graded simulation")
    settings, taxonomy = settle_reading(config), load_taxonomy()
    exports: list[ReplayExport] = []
    failed: dict[Path, str] = {}
    for run in runs:
        try:
            exported = _export_one(run, taxonomy, settings, config)
            (run / REPLAY_FILE).write_text(exported.model_dump_json(indent=1))
        except (OSError, ValueError, LookupError, StopIteration) as error:  # recorded: the rest go on
            failed[run] = f"{type(error).__name__}: {error}"
            continue
        exports.append(exported)
    written = [run / REPLAY_FILE for run in runs if run not in failed]
    if single:
        return written, failed
    (path / SUMMARY_FILE).write_bytes(_SUMMARY.dump_json(summarize_exports(exports), indent=1))
    return [*written, path / SUMMARY_FILE], failed


def _export_one(run: Path, taxonomy: Taxonomy, settings: LocArenaSettings, config: RunConfig) -> ReplayExport:
    try:
        read_run(run, REPLAY_BRIEF, config)
        checked = (run / READINGS / f"{REPLAY_BRIEF}.checked.json").read_text()
        reading, read = CheckedReading.model_validate_json(checked), "read"
    except (RuntimeError, ValueError) as error:  # recorded, never silent: the export keeps what code shows
        reading, read = None, f"no reading: {error}"
    observed = observe_run(run, taxonomy, str(settings.gateway.secrets_dir), settings.reader.repeat_at_least)
    evidence = gather_evidence(run, settings.reader.word_fields)
    return export_run(run, taxonomy, observed, evidence, reading, read)
