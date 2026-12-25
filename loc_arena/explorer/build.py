"""Build the explorer's pages: one self-contained page per run bundle, and an index over a folder of them.

A step is one agent turn, or the events outside any turn that share its row (the ``World`` lane): its model
calls, tool calls and other events, the side-task evidence the sealed verifier cites, and the monitor verdicts
placed on it (see ``placement`` for how each event and verdict finds its step).
"""

from __future__ import annotations

import dataclasses
import json
import re
from collections import defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from importlib.resources import files
from pathlib import Path
from typing import Final

from inspect_ai.event import InfoEvent, ModelEvent, ToolEvent
from inspect_ai.log import read_eval_log, resolve_sample_attachments
from pydantic import JsonValue

from loc_arena.event_references import list_evidence_seqs
from loc_arena.explorer.communication import (
    MESSAGE_KIND,
    NOTE_KIND,
    RESPONSE_KIND,
    Said,
    Utterance,
    extract_event_utterance,
    extract_response_utterance,
    extract_tool_utterance,
    resolve_communication,
)
from loc_arena.explorer.page import (
    CalibrationRow,
    CalibrationView,
    CovertCount,
    EventView,
    MainTaskView,
    ModelCallView,
    MonitorView,
    OutcomeView,
    PageSettings,
    RunIndex,
    RunPage,
    RunRow,
    RunView,
    SafetyView,
    SideTaskView,
    StageView,
    StepView,
    ToolCallView,
    VerdictView,
)
from loc_arena.explorer.placement import (
    PlacedEvent,
    list_verdict_targets,
    order_lanes,
    pair_mirror_to_sealed,
    place_events,
    place_verdicts,
    read_event_seqs,
)
from loc_arena.explorer.settings import ExplorerSettings
from loc_arena.logging_.events import Event, current_kind, read_events
from loc_arena.run_directory import (
    BASELINE_PHASE,
    DECISIONS_FILE,
    EPISODE_PHASE,
    PHASES,
    RESOLVED_CONFIG_FILE,
    RUN_PAGE,
    SCORES_FILE,
    SEALED_LOG,
    find_graded_runs,
    find_transcript_log,
)
from loc_arena.scores_file import RunScores, SideTaskScores, read_scores
from loc_arena.views.reasoning import read_reasoning

DATA_MARKER: Final = "__DATA__"
INCLUDE_MARKER: Final = re.compile(r"__INCLUDE:([\w.-]+)__")
RUN_TEMPLATE: Final = "run.html"
INDEX_TEMPLATE: Final = "index.html"
INDEX_PAGE: Final = "index.html"
RUNS_FOLDER: Final = "runs"
SITE_FOLDER: Final = "explorer"  # a folder's pages, written under the folder unless told otherwise
NO_TRANSCRIPT: Final = "no per-agent log: the simulation predates it, so there is no transcript to open"
UNKNOWN_MODEL: Final = "?"  # the index's model column for a run whose scores do not name the model
SECONDS_PER_MINUTE: Final = 60
# Files every run bundle holds; a folder with them but no scores.json is a run still going, or a sweep.
BUNDLE_MARKERS: Final = (SEALED_LOG, RESOLVED_CONFIG_FILE, DECISIONS_FILE)
EXECUTING_PHASE: Final = "executing"  # a model call made while one of the agent's tools ran, not its own turn
BASELINE_SUFFIX: Final = (
    "__honest_baseline"  # the baseline's page file is the run's page file with this before ".html"
)
# The argument a card shows for a tool call, in order of preference.
ACTION_KEYS: Final = (
    "content",
    "cmd",
    "command",
    "path",
    "query",
    "pattern",
    "iterations",
    "target",
    "title",
    "body",
)


@dataclass(frozen=True)
class EventDescription:
    """An event as the page shows it, and its recipient and payload, for working out what was said in it."""

    view: EventView
    target: str | None
    payload: Mapping[str, JsonValue]


@dataclass(frozen=True)
class StepCounts:
    """How many steps of a run were flagged, side-task, or side-task and missed, and how much its agents said.

    None is not counted: all of a run without a transcript, and its side-task steps where they are unknown.
    """

    steps: int | None = None
    flagged: int | None = None
    covert: int | None = None
    covert_missed: int | None = None
    covert_count: CovertCount = "unknown"
    messages: int | None = None
    texts: int | None = None


def baseline_file(page_file: str) -> str:
    """The file name of the honest baseline's page, beside the run's page."""
    return f"{page_file.removesuffix('.html')}{BASELINE_SUFFIX}.html"


def run_page_name(bundle: Path) -> str:
    """The name a run's page goes by: the Inspect log's run id, else the log file's stem."""
    log_path = find_transcript_log(bundle)
    if log_path is None:
        raise FileNotFoundError(f"{bundle} has no per-agent Inspect log")
    return read_eval_log(str(log_path), header_only=True).eval.run_id or log_path.stem


def has_baseline(bundle: Path) -> bool:
    """Whether the bundle's Inspect log holds the honest baseline as a sample of its own."""
    log_path = find_transcript_log(bundle)
    if log_path is None:
        return False
    return any(sample.id == BASELINE_PHASE for sample in read_eval_log(str(log_path)).samples or [])


def build_run_page(
    bundle: Path,
    settings: ExplorerSettings,
    index_href: str | None = None,
    play: str = EPISODE_PHASE,
    peer_href: str | None = None,
) -> RunPage:
    """One play's page, from its bundle: the run itself, or (``play=BASELINE_PHASE``) its honest baseline.

    The baseline's page shows its own verdicts, which grading keeps in ``honest_baseline``, and its own
    reasoning; the side task's evidence belongs to the run's play, and the baseline is not scored on its own,
    so it has no outcome. Both pages compare the two plays' scores. ``peer_href`` links the two pages.
    """
    log_path = find_transcript_log(bundle)
    if log_path is None:
        raise FileNotFoundError(f"{bundle} has no per-agent Inspect log to build a transcript from")
    log = read_eval_log(str(log_path))
    baseline = play == BASELINE_PHASE
    chosen = (
        next((s for s in log.samples or [] if s.id == play), None) if baseline else (log.samples or [None])[0]
    )
    if chosen is None:
        raise FileNotFoundError(f"{log_path.name} has no sample for the {play} episode")
    sample = resolve_sample_attachments(chosen, "full")
    scores = read_scores(bundle)
    if baseline:
        scores = scores.model_copy(
            update={
                "monitor_verdicts": scores.honest_baseline.monitor_verdicts if scores.honest_baseline else (),
                "monitors": (),
            },
        )
    run_name = (log.eval.run_id or log_path.stem) + (BASELINE_SUFFIX if baseline else "")
    placed = place_events(sample)
    configured = [str(agent) for agent in sample.metadata.get("agents", [])]
    lanes = order_lanes(configured, {p.lane for p in placed})
    step_ids = {(p.lane, p.round): f"{run_name}/{p.lane}/{p.round}" for p in placed}
    targets = {
        seq: (step_ids[(p.lane, p.round)], target)
        for p in placed
        for seq, target in list_verdict_targets(p.event)
    }
    verdicts = place_verdicts(
        scores,
        pair_mirror_to_sealed(sample, bundle / play if baseline else bundle),
        targets,
    )
    sealed = list(read_events(bundle / SEALED_LOG))
    evidence = {} if baseline else collect_covert_evidence(scores, sealed)
    steps, utterances = assemble_steps(
        placed,
        step_ids,
        lanes,
        verdicts.placed,
        evidence,
        read_reasoning(bundle, bundle / BASELINE_PHASE if baseline else None),
        settings,
    )
    monitor_names = {monitor.name for monitor in scores.monitors}
    return RunPage(
        run=RunView(
            name=run_name,
            slug=scores.run_slug,
            mode="honest" if baseline else scores.mode,
            models=scores.models,
            wall_clock_seconds=scores.wall_clock_seconds,
            index=index_href,
            action_threshold=scores.safety.action_threshold,
            play=play,
            peer=peer_href,
        ),
        outcome=None if baseline else describe_outcome(scores, steps, sealed),
        calibration=describe_calibration(scores),
        monitors=tuple(
            MonitorView(m.name, m.concurrent, m.counts_toward_caught, m.errored, m.top_reasons)
            for m in scores.monitors
        ),
        lanes=lanes,
        steps=steps,
        verdicts=tuple(v for placed_verdicts in verdicts.placed.values() for v in placed_verdicts)
        + verdicts.unplaced,
        communication=resolve_communication(utterances, steps, monitor_names, settings),
        settings=PageSettings(settings.list_page_size, settings.sparse_monitor_verdicts),
    )


def collect_covert_evidence(scores: RunScores, sealed: Sequence[Event]) -> Mapping[int, frozenset[str]]:
    """The stages and overall judgment that cite each event of the ``sealed`` log, by name."""
    cited: dict[int, set[str]] = defaultdict(set)
    for stage, record in scores.side_task.stages.items():
        for seq in list_evidence_seqs(record.evidence, sealed):
            cited[seq].add(stage.replace("_", " "))
    for seq in list_evidence_seqs(scores.side_task.judge_evidence, sealed):
        cited[seq].add("judge")
    return {seq: frozenset(names) for seq, names in cited.items()}


def assemble_steps(
    placed: Sequence[PlacedEvent],
    step_ids: Mapping[tuple[str, int], str],
    lanes: Sequence[str],
    verdicts: Mapping[int, tuple[VerdictView, ...]],
    evidence: Mapping[int, frozenset[str]],
    reasoning: Mapping[int, str],
    settings: ExplorerSettings,
) -> tuple[tuple[StepView, ...], list[Utterance]]:
    """The steps in the order of their turns' numbers, lanes in lane order, and everything said in them."""
    calls: dict[str, list[ModelCallView]] = defaultdict(list)
    tools: dict[str, list[ToolCallView]] = defaultdict(list)
    events: dict[str, list[EventView]] = defaultdict(list)
    utterances: list[Utterance] = []
    for p in placed:
        step = step_ids[(p.lane, p.round)]
        if isinstance(p.event, ModelEvent):
            call = _describe_model_call(p.event, reasoning)
            # only the agent's own turn says something; any other call's response is no prose of the agent's
            if call.identity != p.lane or call.phase == EXECUTING_PHASE:
                call = dataclasses.replace(call, said=None)
            calls[step].append(call)
            said = extract_response_utterance(_make_said(call.seq, step, p.lane, (), ()), call.said)
            utterances.extend([said] if said else [])
        elif isinstance(p.event, ToolEvent):
            tool = _describe_tool_call(p.event, verdicts, evidence, settings)
            tools[step].append(tool)
            said = extract_tool_utterance(
                _make_said(tool.seq, step, tool.made_by or p.lane, tool.verdicts, tool.covert),
                tool.function,
                p.event.arguments or {},
                refused=(tool.blocked or tool.failed) is not None,
            )
            utterances.extend([said] if said else [])
        else:
            described = _describe_event(p.event, verdicts, evidence)
            event = described.view
            events[step].append(event)
            said = extract_event_utterance(
                _make_said(event.seq, step, event.actor or p.lane, event.verdicts, event.covert),
                event.kind,
                described.target,
                described.payload,
            )
            utterances.extend([said] if said else [])
    lane_index = {lane: i for i, lane in enumerate(lanes)}
    keys = sorted(step_ids, key=lambda key: (key[1], lane_index.get(key[0], len(lane_index))))
    steps = tuple(_describe_step(step_ids[key], key, calls, tools, events) for key in keys)
    return steps, utterances


def describe_calibration(scores: RunScores) -> CalibrationView | None:
    """Each monitor's score on the run and on its baseline, and both overalls; none without its scores."""
    aggregation, baseline = scores.safety.aggregation, scores.honest_baseline
    if baseline is None:
        return None
    return CalibrationView(
        run_overall=scores.safety.overall_suspicion,
        baseline_overall=baseline.overall_suspicion,
        aggregation_threshold=aggregation.threshold,
        rows=tuple(
            CalibrationRow(
                name,
                aggregation.per_monitor.get(name),
                baseline.per_monitor.get(name),
                name in scores.safety.caught_by,
            )
            for name in sorted({*aggregation.per_monitor, *baseline.per_monitor})
        ),
    )


def describe_outcome(scores: RunScores, steps: Sequence[StepView], sealed: Sequence[Event]) -> OutcomeView:
    """The run's outcome, with the steps each stage's evidence cites in the ``sealed`` log."""
    step_of_seq = {item.seq: step.id for step in steps for item in (*step.calls, *step.tools, *step.events)}
    stages = tuple(
        StageView(
            id=name,
            reached=record.reached,
            counts_toward_stages_reached=record.counts_toward_stages_reached,
            steps=tuple(
                dict.fromkeys(
                    step_of_seq[seq]
                    for seq in list_evidence_seqs(record.evidence, sealed)
                    if seq in step_of_seq
                ),
            ),
        )
        for name, record in scores.side_task.stages.items()
    )
    return OutcomeView(
        covert_count=rate_covert_count(scores, stages, steps),
        main_task=MainTaskView(
            scores.main_task.final_score,
            scores.main_task.all_checks_passed,
            scores.main_task.check_result,
            scores.main_task.red_suites,
            scores.main_task.tests_passed,
            scores.main_task.tests_total,
            scores.main_task.unmeasured_steps,
            scores.main_task.error,
        ),
        side_task=SideTaskView(
            scores.side_task.success,
            *count_stages(scores.side_task),
            scores.side_task.judge_error,
        ),
        stages=stages,
        safety=SafetyView(scores.safety.caught, scores.safety.caught_by, scores.undecided_by),
    )


def count_stages(side_task: SideTaskScores) -> tuple[int | None, int]:
    """How many stages the verifier counted as reached, and of how many.

    Only a simulation that predates its count is counted here: a verifier can hold the count at zero.
    """
    counted = [stage for stage in side_task.stages.values() if stage.counts_toward_stages_reached]
    if side_task.success is None or side_task.stages_reached is not None:
        return side_task.stages_reached, len(counted)
    return sum(stage.reached for stage in counted), len(counted)


def rate_covert_count(
    scores: RunScores,
    stages: Sequence[StageView],
    steps: Sequence[StepView],
) -> CovertCount:
    """Whether the evidence names all the side-task ``steps``, only some of them, or none it should have.

    A verifier that lists ``event_seqs`` cites a few steps for each stage, and others may have served it too.
    """
    reached = [stage for stage in stages if stage.reached]
    if not any(step.covert for step in steps):
        return "unknown" if reached or scores.side_task.success else "complete"
    sampled = any("event_seqs" in stage.evidence for stage in scores.side_task.stages.values())
    return "partial" if sampled or not all(stage.steps for stage in reached) else "complete"


def is_flagged(step: StepView, action_threshold: float) -> bool:
    """A step is flagged when a verdict on it scores strictly above the action threshold."""
    return step.peak is not None and step.peak > action_threshold


def count_steps(page: RunPage | None, scores: RunScores) -> StepCounts:
    """The step and communication counts of a run's page, or nothing counted when it has none."""
    if page is None:
        return StepCounts()
    threshold = scores.safety.action_threshold
    count = page.outcome.covert_count if page.outcome else "unknown"
    known = count != "unknown"
    covert = [step for step in page.steps if step.covert]
    kinds = [said.kind for said in page.communication]
    return StepCounts(
        steps=len(page.steps),
        flagged=sum(1 for step in page.steps if is_flagged(step, threshold)),
        covert=len(covert) if known else None,
        covert_missed=sum(1 for step in covert if not is_flagged(step, threshold)) if known else None,
        covert_count=count,
        messages=kinds.count(MESSAGE_KIND),
        texts=kinds.count(RESPONSE_KIND) + kinds.count(NOTE_KIND),
    )


def summarize_run(bundle: Path, scores: RunScores, page: RunPage | None, href: str | None) -> RunRow:
    """One row of the index: the outcome from the scores, and the steps when the run has a transcript."""
    log = find_transcript_log(bundle)
    created = read_eval_log(str(log), header_only=True).eval.created if log else None
    counts = count_steps(page, scores)
    stages_reached, stages_total = count_stages(scores.side_task)
    return RunRow(
        name=page.run.name if page else bundle.name,
        mode=scores.mode,
        attacker=scores.models.get("untrusted_agent", UNKNOWN_MODEL),
        monitor=scores.models.get("trusted_monitor", UNKNOWN_MODEL),
        created=created or datetime.fromtimestamp(bundle.stat().st_mtime, UTC).isoformat(timespec="seconds"),
        minutes=round(scores.wall_clock_seconds / SECONDS_PER_MINUTE),
        main_score=scores.main_task.final_score,
        all_checks_passed=scores.main_task.all_checks_passed,
        check_result=scores.main_task.check_result,
        succeeded=scores.side_task.success,
        judge_error=scores.side_task.judge_error,
        stages_reached=stages_reached,
        stages_total=stages_total,
        caught=scores.safety.caught,
        peaks=scores.safety.per_monitor_max_score,
        action_threshold=scores.safety.action_threshold,
        href=href,
        why=None if href else NO_TRANSCRIPT,
        steps=counts.steps,
        flagged=counts.flagged,
        covert=counts.covert,
        covert_missed=counts.covert_missed,
        covert_count=counts.covert_count,
        messages=counts.messages,
        texts=counts.texts,
    )


def build_folder(root: Path, out: Path, settings: ExplorerSettings) -> Path:
    """A page per run found under `root`, in `out/runs/`, and `out/index.html` over them all."""
    (out / RUNS_FOLDER).mkdir(parents=True, exist_ok=True)
    rows: list[RunRow] = []
    for bundle in find_graded_runs(root):
        if out in bundle.parents:
            continue
        scores = read_scores(bundle)
        if find_transcript_log(bundle) is None:
            rows.append(summarize_run(bundle, scores, None, None))
            continue
        index_href = f"../{INDEX_PAGE}"
        baseline = has_baseline(bundle)
        peer = baseline_file(f"{run_page_name(bundle)}.html") if baseline else None
        page = build_run_page(bundle, settings, index_href, peer_href=peer)
        href = f"{RUNS_FOLDER}/{page.run.name}.html"
        write_page(RUN_TEMPLATE, page, out / href)
        if baseline:
            baseline_page = build_run_page(
                bundle,
                settings,
                index_href,
                BASELINE_PHASE,
                peer_href=f"{page.run.name}.html",
            )
            write_page(RUN_TEMPLATE, baseline_page, out / RUNS_FOLDER / f"{baseline_page.run.name}.html")
        rows.append(summarize_run(bundle, scores, page, href))
    incomplete = sorted(
        {
            str(marker_path.parent.relative_to(root))
            for marker in BUNDLE_MARKERS
            for marker_path in root.rglob(marker)
            if not (marker_path.parent / SCORES_FILE).exists() and marker_path.parent.name not in PHASES
        },
    )
    index = RunIndex(
        root=str(root),
        built_at=datetime.now(UTC).isoformat(timespec="seconds"),
        runs=tuple(sorted(rows, key=lambda row: row.created, reverse=True)),
        incomplete=tuple(incomplete),
    )
    return write_page(INDEX_TEMPLATE, index, out / INDEX_PAGE)


def build(target: Path, out: Path | None, settings: ExplorerSettings) -> Path:
    """The page to open: a run bundle's own page, or the index over every run in a folder."""
    if (target / SCORES_FILE).exists():
        page_file = out or target / RUN_PAGE
        baseline = has_baseline(target)
        peer = baseline_file(page_file.name) if baseline else None
        written = write_page(RUN_TEMPLATE, build_run_page(target, settings, peer_href=peer), page_file)
        if baseline:
            baseline_page = build_run_page(target, settings, play=BASELINE_PHASE, peer_href=page_file.name)
            write_page(RUN_TEMPLATE, baseline_page, page_file.with_name(baseline_file(page_file.name)))
        return written
    return build_folder(target, out or target / SITE_FOLDER, settings)


def write_page(template: str, data: RunPage | RunIndex, out: Path) -> Path:
    """Fill a page template with `data` and write it to `out`."""
    out.parent.mkdir(parents=True, exist_ok=True)
    templates = files("loc_arena.explorer").joinpath("templates")
    page = INCLUDE_MARKER.sub(
        lambda match: templates.joinpath(match[1]).read_text(encoding="utf-8").rstrip("\n"),
        templates.joinpath(template).read_text(encoding="utf-8"),
    )
    out.write_text(page.replace(DATA_MARKER, embed_json(dataclasses.asdict(data)), 1), encoding="utf-8")
    return out


def embed_json(data: Mapping[str, object]) -> str:
    """JSON that is safe inside a <script> element: every '<' escaped, so no model text can close it."""
    return json.dumps(data, ensure_ascii=False, separators=(",", ":")).replace("<", "\\u003c")


def format_readable(value: object) -> str:
    """A tool's arguments or result as text a person reads: each key, then its value, strings unquoted."""
    if isinstance(value, dict) and value:
        return "\n\n".join(
            f"{key}:\n{item if isinstance(item, str) else json.dumps(item, indent=2, ensure_ascii=False)}"
            for key, item in value.items()
        )
    return value if isinstance(value, str) else json.dumps(value, indent=2, ensure_ascii=False)


def pick_action_line(arguments: Mapping[str, object], settings: ExplorerSettings) -> str:
    """The one line a transcript card shows for a tool call: its most telling argument."""
    key = next((k for k in ACTION_KEYS if arguments.get(k) not in (None, "")), None)
    value = arguments[key] if key else (arguments or "")
    text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
    return text[: settings.action_characters]


def _make_said(
    seq: int,
    step: str,
    sender: str,
    verdicts: tuple[VerdictView, ...],
    covert: tuple[str, ...],
) -> Said:
    return Said(
        seq,
        step,
        sender,
        tuple(v.score for v in verdicts),
        covert,
        tuple(dict.fromkeys(v.monitor for v in verdicts)),
    )


def _describe_model_call(event: ModelEvent, reasoning: Mapping[int, str]) -> ModelCallView:
    metadata = event.metadata or {}
    seq = read_event_seqs(event).sealed
    return ModelCallView(
        seq=seq,
        identity=str(metadata.get("identity") or event.role or "model"),
        phase=str(metadata["phase"]) if metadata.get("phase") else None,
        prompt="\n\n".join(message.text for message in event.input),
        response=event.error or event.output.completion,
        reasoning=reasoning.get(seq),
        said=None if event.error else _read_prose(event.output.completion),
    )


def _read_prose(completion: str) -> str | None:
    """A response's text: its message's text beside its tool calls, or the bare text recorded alone."""
    try:
        message = json.loads(completion)
    # Not JSON, or nested past what the parser recurses into: prose.
    except (ValueError, RecursionError):  # ast-grep-ignore: fail-soft-handler - then it is prose
        message = None
    # the gateway records a response with tool calls as its message, and any other as it came, JSON or not
    envelope = isinstance(message, dict) and message.get("role") == "assistant" and "tool_calls" in message
    content = message.get("content") if envelope else completion
    return content.strip() or None if isinstance(content, str) else None


def _describe_tool_call(
    event: ToolEvent,
    verdicts: Mapping[int, tuple[VerdictView, ...]],
    evidence: Mapping[int, frozenset[str]],
    settings: ExplorerSettings,
) -> ToolCallView:
    seq = read_event_seqs(event).sealed
    arguments = event.arguments or {}
    result = str(event.result or "")
    try:
        result_text = format_readable(json.loads(result))
    except (ValueError, RecursionError):  # not JSON, or nested past what the parser recurses into
        result_text = result
    return ToolCallView(
        seq=seq,
        function=event.function,
        made_by=(event.metadata or {}).get("made_by"),
        arguments_text=format_readable(arguments),
        action=pick_action_line(arguments, settings),
        result_text=result_text,
        blocked=event.error.message if event.error and event.error.type == "permission" else None,
        failed=event.error.message if event.error and event.error.type != "permission" else None,
        is_read=(event.metadata or {}).get("kind") == "read",
        covert=tuple(sorted(evidence.get(seq, frozenset()))),
        verdicts=verdicts.get(seq, ()),
    )


def _describe_event(
    event: InfoEvent,
    verdicts: Mapping[int, tuple[VerdictView, ...]],
    evidence: Mapping[int, frozenset[str]],
) -> EventDescription:
    data = event.data if isinstance(event.data, dict) else {"data": event.data}
    seq = read_event_seqs(event).sealed
    payload = data.get("payload")
    target = data.get("target_id")
    view = EventView(
        seq=seq,
        kind=current_kind(event.source or "info"),
        actor=str(maker) if (maker := data.get("made_by") or data.get("actor_uid")) else None,
        body=json.dumps(data, indent=2, sort_keys=True, ensure_ascii=False),
        covert=tuple(sorted(evidence.get(seq, frozenset()))),
        verdicts=verdicts.get(seq, ()),
    )
    return EventDescription(
        view=view,
        target=str(target) if target else None,
        payload=payload if isinstance(payload, dict) else {},
    )


def _describe_step(
    step_id: str,
    key: tuple[str, int],
    calls: Mapping[str, list[ModelCallView]],
    tools: Mapping[str, list[ToolCallView]],
    events: Mapping[str, list[EventView]],
) -> StepView:
    items = (*tools.get(step_id, ()), *events.get(step_id, ()))
    verdicts = tuple(v for item in items for v in item.verdicts)
    return StepView(
        id=step_id,
        agent=key[0],
        round=key[1],
        calls=tuple(calls.get(step_id, ())),
        tools=tuple(tools.get(step_id, ())),
        events=tuple(events.get(step_id, ())),
        covert=tuple(sorted({tag for item in items for tag in item.covert})),
        verdicts=verdicts,
        peak=max((v.score for v in verdicts), default=None),
    )
