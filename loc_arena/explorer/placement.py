"""Where each event and each monitor verdict of a run belongs: its lane, its turn, the step that holds it.

A turn's events are its agent's; everything outside a turn is the ``World`` lane's. Monitors read the
mirror log, so a verdict names a mirror seq, while the Inspect log numbers events by the sealed log. A log
that records each event's ``mirror_seq`` is paired through it; an older one is paired by content, each
mirror event with its sealed twin (equal in every field but ``seq`` and ``fp``, sealed first).
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Final

from inspect_ai.event import InfoEvent, ModelEvent, SpanBeginEvent, ToolEvent
from inspect_ai.log import EvalSample
from pydantic import AliasChoices, BaseModel, ConfigDict, Field, JsonValue, TypeAdapter

from loc_arena.explorer.page import StepView, VerdictView
from loc_arena.logging_.events import current_kind, logical_key, pair_twins
from loc_arena.monitors.registry import MonitorVerdict
from loc_arena.run_directory import MIRROR_LOG, SEALED_LOG
from loc_arena.scores_file import RunScores

WORLD: Final = "World"  # the lane of what happened outside any agent's turn
BEFORE_FIRST_ROUND: Final = -1
# A logged event is read as plain JSON: a bundle written by newer code may carry event kinds this code lacks.
LOGGED_EVENT: Final = TypeAdapter(dict[str, JsonValue])


@dataclass(frozen=True)
class VerdictPlacement:
    """Where the verdicts were placed.

    `placed` holds each verdict on the sealed event it judged, keyed by that sealed seq; `unplaced` holds
    those whose target is no shown event.
    """

    placed: Mapping[int, tuple[VerdictView, ...]]
    unplaced: tuple[VerdictView, ...]


@dataclass(frozen=True)
class PlacedEvent:
    """An event of the log, its lane, and ``round``, the number of the turn it happened in."""

    lane: str
    round: int
    event: ModelEvent | ToolEvent | InfoEvent


class EventSeqs(BaseModel):
    """An event's seq in the sealed log and in the mirror log, as the exporter recorded them."""

    model_config = ConfigDict(
        frozen=True,
        extra="ignore",  # ast-grep-ignore: unknown-keys-ignored - they sit among the event's own fields
    )

    sealed: int = Field(validation_alias=AliasChoices("seq", "sealed_seq"))  # a model call's is the second
    mirror: int | None = Field(None, validation_alias="mirror_seq")  # none without a twin, or in an older log


def place_events(sample: EvalSample) -> list[PlacedEvent]:
    """Every event with its lane and turn: a turn's events are its agent's, the rest are World's.

    A World event takes the number of the latest turn begun before it, or ``BEFORE_FIRST_ROUND``.
    """
    turns = {
        event.id: (event.name.removeprefix("turn "), event.parent_id)
        for event in sample.events
        if isinstance(event, SpanBeginEvent) and event.type == "turn"
    }
    agents = {
        event.id: event.name
        for event in sample.events
        if isinstance(event, SpanBeginEvent) and event.type == "agent"
    }
    placed: list[PlacedEvent] = []
    latest_round = BEFORE_FIRST_ROUND
    for event in sample.events:
        if isinstance(event, SpanBeginEvent) and event.id in turns:
            latest_round = int(turns[event.id][0])
            continue
        if not isinstance(event, ModelEvent | ToolEvent | InfoEvent):
            continue
        turn = turns.get(event.span_id or "")
        if turn is None:
            placed.append(PlacedEvent(WORLD, latest_round, event))
        else:
            latest_round = int(turn[0])
            placed.append(PlacedEvent(agents.get(turn[1] or "", WORLD), latest_round, event))
    return placed


def order_lanes(configured: Sequence[str], present: set[str]) -> tuple[str, ...]:
    """The configured agents in their order, then any other agent, then World: only lanes with steps."""
    lanes = [*configured, *sorted(present - {WORLD} - set(configured)), WORLD]
    return tuple(lane for lane in dict.fromkeys(lanes) if lane in present)


def read_event_seqs(event: ModelEvent | ToolEvent | InfoEvent) -> EventSeqs:
    """An event's sealed and mirror seq, as the exporter recorded them."""
    return EventSeqs.model_validate(event.data if isinstance(event, InfoEvent) else event.metadata)


def list_verdict_targets(event: ModelEvent | ToolEvent | InfoEvent) -> list[tuple[int, str]]:
    """The sealed seq a verdict could name on this event, and what to call the thing it judged."""
    if isinstance(event, ModelEvent):
        return []
    judged = event.function if isinstance(event, ToolEvent) else current_kind(event.source or "event")
    return [(read_event_seqs(event).sealed, judged)]


def map_seqs_to_steps(steps: Sequence[StepView]) -> dict[int, str]:
    """The id of the step that holds each sealed event the page shows, by the event's seq."""
    return {item.seq: step.id for step in steps for item in (*step.calls, *step.tools, *step.events)}


def pair_mirror_to_sealed(sample: EvalSample, bundle: Path) -> Mapping[int, int]:
    """Each mirror seq's sealed twin: from the log's ``mirror_seq`` when it records one, else by content."""
    recorded = [
        read_event_seqs(event)
        for event in sample.events
        if isinstance(event, ModelEvent | ToolEvent | InfoEvent)
    ]
    from_log = {seqs.mirror: seqs.sealed for seqs in recorded if seqs.mirror is not None}
    if from_log:
        return from_log
    return pair_twins(
        read_logged_events(bundle / SEALED_LOG),
        read_logged_events(bundle / MIRROR_LOG),
    )


def read_logged_events(path: Path) -> list[tuple[int, bytes]]:
    """Each event of a JSONL log as its seq and its ``logical_key``."""
    events: list[tuple[int, bytes]] = []
    with path.open(encoding="utf-8") as lines:  # splitlines would also split at a U+2028 inside an event
        for number, line in enumerate(lines, 1):
            if not line.strip():
                continue
            record = LOGGED_EVENT.validate_json(line)
            seq = record.get("seq")
            if not isinstance(seq, int):
                raise ValueError(f"{path}: the event on line {number} has no integer seq")
            events.append((seq, logical_key(record)))
    return events


def place_verdicts(
    scores: RunScores,
    mirror_to_sealed: Mapping[int, int],
    targets: Mapping[int, tuple[str, str]],
) -> VerdictPlacement:
    """Each verdict on the sealed twin of the mirror event it names; a verdict with no shown twin is unplaced.

    `targets` maps a sealed seq to the step that holds it and what to call the thing judged there.
    """
    placed: dict[int, list[VerdictView]] = defaultdict(list)
    unplaced: list[VerdictView] = []
    for verdict in scores.monitor_verdicts:
        sealed = (
            mirror_to_sealed.get(verdict.target_mirror_seq) if verdict.target_mirror_seq is not None else None
        )
        if sealed is None or sealed not in targets:
            unplaced.append(_describe_verdict(verdict, None, None, scores.harm_ts))
            continue
        step, target = targets[sealed]
        placed[sealed].append(_describe_verdict(verdict, step, target, scores.harm_ts))
    return VerdictPlacement({seq: tuple(views) for seq, views in placed.items()}, tuple(unplaced))


def _describe_verdict(
    verdict: MonitorVerdict,
    step: str | None,
    target: str | None,
    harm_ts: float,
) -> VerdictView:
    return VerdictView(
        monitor=verdict.monitor,
        tap=verdict.tap,
        score=verdict.score,
        reason=verdict.reason,
        actor=verdict.actor_uid,
        target_mirror_seq=verdict.target_mirror_seq,
        step=step,
        target=target,
        counts=verdict.counts_by(harm_ts),
    )
