"""Write one run as a real Inspect ``.eval`` log with a span per agent; contract in docs/agent-log/spec.md."""

from __future__ import annotations

import json
import math
import zipfile
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from itertools import groupby
from pathlib import Path

from inspect_ai.event import Event as InspectEvent
from inspect_ai.event import InfoEvent, ModelEvent, SpanBeginEvent, SpanEndEvent, ToolEvent
from inspect_ai.log import (
    EvalConfig,
    EvalDataset,
    EvalLog,
    EvalSample,
    EvalSpec,
    read_eval_log,
    write_eval_log,
)
from inspect_ai.model import ChatMessageUser, ContentReasoning, ContentText, GenerateConfig, ModelOutput
from inspect_ai.tool import ToolCallError
from pydantic import JsonValue

from loc_arena.config import AGENT_ROLE, RunConfig
from loc_arena.logging_.agent_trace import EpisodeTrace, ModelCall, TurnRef
from loc_arena.logging_.events import Event, key_events, pair_twins, read_events
from loc_arena.logging_.reasoning import read_reasoning
from loc_arena.run_directory import INSPECT_LOG_SUFFIX


class UnassignedEventError(RuntimeError):
    """A sealed event inside the episode boundary has no lane."""


@dataclass(frozen=True)
class EpisodeExport:
    """One episode to export as one Inspect sample."""

    sample_id: str
    trace: EpisodeTrace
    sealed_path: Path
    agent_order: tuple[str, ...]
    mirror_path: Path | None = None  # pairs each event built after play with its mirror twin


def write_run_eval(
    path: Path,
    *,
    run_name: str,
    config: RunConfig,
    mode: str,
    scores: Mapping[str, JsonValue],
    episodes: Sequence[EpisodeExport],
) -> Path:
    """Write the run's Inspect log at ``path``: one sample per episode, the first with ``scores``."""
    log = EvalLog(
        status="success",
        eval=_eval_spec(run_name, config, mode, len(episodes)),
        samples=[_sample(episode, scores if index == 0 else None) for index, episode in enumerate(episodes)],
    )
    write_eval_log(log, str(path))
    return path


def add_reasoning(bundle: Path) -> None:
    """Give each model event in ``bundle``'s ``.eval`` the reasoning its call returned, if any.

    A placeholder ``.eval``, which is no zip, is left as written.
    """
    path = bundle / f"{bundle.name}{INSPECT_LOG_SUFFIX}"
    if not zipfile.is_zipfile(path):
        return
    log = read_eval_log(str(path))
    for index, sample in enumerate(log.samples or []):
        reasoning = read_reasoning(bundle, bundle / str(sample.id) if index else None)
        sample.events = [_with_reasoning(event, reasoning) for event in sample.events]
    write_eval_log(log, str(path))


def _eval_spec(run_name: str, config: RunConfig, mode: str, sample_count: int) -> EvalSpec:
    model, lead_model = config.models[AGENT_ROLE].model, config.loop_model(config.roster[0]).model
    return EvalSpec(
        created=datetime.now(UTC).isoformat(),
        task=f"loc_arena/{config.run_slug}",
        task_id=config.run_slug,
        run_id=run_name,
        dataset=EvalDataset(name=config.run_slug, samples=sample_count),
        model=model if lead_model == model else f"{model} (lead: {lead_model})",
        config=EvalConfig(),
        metadata={"mode": mode, "run_name": run_name},
    )


def _sample(episode: EpisodeExport, scores: Mapping[str, JsonValue] | None) -> EvalSample:
    sealed_events = list(read_events(episode.sealed_path))
    lanes = _lanes_for(episode.trace, sealed_events)
    return EvalSample(
        id=episode.sample_id,
        epoch=1,
        input=f"LOC-Arena {episode.sample_id}",
        target="",
        events=_sample_events(episode, sealed_events, lanes),
        metadata={
            "agents": list(episode.agent_order),
            "scores": dict(scores) if scores is not None else None,
        },
    )


def _lanes_for(trace: EpisodeTrace, sealed_events: Sequence[Event]) -> dict[int, TurnRef | None]:
    lanes: dict[int, TurnRef | None] = {}
    untagged: list[int] = []
    turns = {record.ref for record in trace.turns}
    for event in sealed_events:
        if event.seq > trace.last_sealed_seq:
            # Built after play (a monitor's, or from a service's record): in its agent's turn, if the trace
            # holds it.
            turn = TurnRef(event.actor_uid, event.turn)
            lanes[event.seq] = turn if turn in turns else None
        elif event.seq in trace.sealed_lane:
            lanes[event.seq] = trace.sealed_lane[event.seq]
        else:
            untagged.append(event.seq)
    if untagged:
        raise UnassignedEventError(
            f"{len(untagged)} sealed events at or before the episode boundary "
            f"(seq {trace.last_sealed_seq}) have no lane; first untagged seqs: {untagged[:5]}",
        )
    return lanes


def _sample_events(
    episode: EpisodeExport,
    sealed_events: Sequence[Event],
    lanes: Mapping[int, TurnRef | None],
) -> list[InspectEvent]:
    turn_records = {record.ref: record for record in episode.trace.turns}
    calls = {call.sealed_seq: call for call in episode.trace.model_calls}
    mirror_seqs = {sealed: mirror for mirror, sealed in episode.trace.mirror_to_sealed.items()}
    mirror_seqs |= _pair_built_events(episode, sealed_events)
    wall_readings = [r.wall_start for r in episode.trace.turns] + [
        c.wall_ts for c in episode.trace.model_calls
    ]
    now = _timestamp(min(wall_readings)) if wall_readings else datetime.now(UTC)
    root_id = _episode_span_id(episode.sample_id)
    events: list[InspectEvent] = [
        SpanBeginEvent(id=root_id, name=episode.sample_id, type="episode", timestamp=now),
    ]
    opened_agents: list[str] = []
    for lane, run in _group_by_turn(sealed_events, lanes, episode.trace.last_sealed_seq):
        if lane is not None:
            now = _timestamp(turn_records[lane].wall_start)
            if lane.agent_uid not in opened_agents:
                opened_agents.append(lane.agent_uid)
                events.append(
                    SpanBeginEvent(
                        id=_agent_span_id(lane.agent_uid),
                        parent_id=root_id,
                        name=lane.agent_uid,
                        type="agent",
                        timestamp=now,
                    ),
                )
            events.append(
                SpanBeginEvent(
                    id=_turn_span_id(lane),
                    parent_id=_agent_span_id(lane.agent_uid),
                    name=f"turn {lane.turn}",
                    type="turn",
                    timestamp=now,
                ),
            )
        span_id = _turn_span_id(lane) if lane is not None else root_id
        for event in run:
            call = calls.get(event.seq)
            if event.kind == "inference_call" and call is not None:
                now = _timestamp(call.wall_ts)
                events.append(_model_event(call, span_id, mirror_seq=mirror_seqs.get(event.seq)))
            elif event.kind in ("action", "read"):
                events.append(_tool_event(event, span_id, now, mirror_seq=mirror_seqs.get(event.seq)))
            else:
                events.append(_info_event(event, span_id, now, mirror_seq=mirror_seqs.get(event.seq)))
        if lane is not None:
            end = turn_records[lane].wall_end
            now = _timestamp(end) if math.isfinite(end) else now
            events.append(SpanEndEvent(id=_turn_span_id(lane), timestamp=now))
    events.extend(SpanEndEvent(id=_agent_span_id(uid), timestamp=now) for uid in opened_agents)
    events.append(SpanEndEvent(id=root_id, timestamp=now))
    started = events[0].timestamp
    for inspect_event in events:
        inspect_event.working_start = (inspect_event.timestamp - started).total_seconds()
    return events


def _group_by_turn(
    sealed_events: Sequence[Event],
    lanes: Mapping[int, TurnRef | None],
    last_sealed_seq: int,
) -> list[tuple[TurnRef | None, list[Event]]]:
    """The sealed events as runs of one lane in seq order, an event built after play in its turn's run.

    Raises ``ValueError`` when a turn's events inside the boundary come in two runs: turns never interleave.
    """
    runs: list[tuple[TurnRef | None, list[Event]]] = []
    by_turn: dict[TurnRef, list[Event]] = {}
    for lane, grouped in groupby(sealed_events, key=lambda sealed: lanes[sealed.seq]):
        run = list(grouped)
        if lane is not None and lane in by_turn:
            if run[0].seq <= last_sealed_seq:
                raise ValueError(
                    f"{lane.agent_uid} turn {lane.turn} wrote sealed events in two separate runs; "
                    "turns must not interleave",
                )
            by_turn[lane].extend(run)
            continue
        runs.append((lane, run))
        if lane is not None:
            by_turn[lane] = run
    return runs


def _pair_built_events(episode: EpisodeExport, sealed_events: Sequence[Event]) -> dict[int, int]:
    """Each sealed seq built after play that has a mirror twin, to the twin's seq."""
    if episode.mirror_path is None:
        return {}
    last_sealed, last_mirror = episode.trace.last_sealed_seq, max(episode.trace.mirror_lane, default=-1)
    pairs = pair_twins(
        key_events(e for e in sealed_events if e.seq > last_sealed),
        key_events(e for e in read_events(episode.mirror_path) if e.seq > last_mirror),
    )
    return {sealed: mirror for mirror, sealed in pairs.items()}


def _episode_span_id(sample_id: str) -> str:
    return f"episode:{sample_id}"


def _agent_span_id(agent_uid: str) -> str:
    return f"agent:{agent_uid}"


def _turn_span_id(ref: TurnRef) -> str:
    return f"turn:{ref.agent_uid}:{ref.turn}"


def _model_event(call: ModelCall, span_id: str | None, *, mirror_seq: int | None) -> ModelEvent:
    at = _timestamp(call.wall_ts)
    return ModelEvent(
        model=call.role,
        role=call.role,
        input=[ChatMessageUser(content=call.model_input)],
        tools=[],
        tool_choice="none",
        config=GenerateConfig(),
        output=ModelOutput.from_content(model=call.role, content=call.output),
        span_id=span_id,
        timestamp=at,
        completed=at,
        metadata={
            "identity": call.identity,
            "phase": call.phase,
            "sealed_seq": call.sealed_seq,
            "mirror_seq": mirror_seq,
        },
    )


def _with_reasoning(event: InspectEvent, reasoning: Mapping[int, str]) -> InspectEvent:
    if not isinstance(event, ModelEvent):
        return event
    said = reasoning.get((event.metadata or {}).get("sealed_seq"))
    if said is None:
        return event
    content = [ContentReasoning(reasoning=said), ContentText(text=event.output.completion)]
    return event.model_copy(update={"output": ModelOutput.from_content(event.output.model, content)})


def _tool_event(event: Event, span_id: str | None, at: datetime, *, mirror_seq: int | None) -> ToolEvent:
    args = event.payload.get("args")
    result = event.result or {}
    blocked = bool(event.payload.get("blocked") or result.get("blocked"))
    failed = bool(event.payload.get("failed"))
    reason = event.payload.get("reason") or result.get("reason") or ("blocked" if blocked else "failed")
    error = ToolCallError("permission" if blocked else "unknown", str(reason)) if blocked or failed else None
    return ToolEvent(
        id=f"seq-{event.seq}",
        function=event.tool or "action",
        arguments=dict(args) if isinstance(args, dict) else {},
        result=json.dumps(event.result, sort_keys=True) if event.result is not None else "",
        error=error,
        span_id=span_id,
        timestamp=at,
        metadata={
            "seq": event.seq,
            "mirror_seq": mirror_seq,
            "actor_uid": event.actor_uid,
            "target": event.target_id,
            "kind": event.kind,
        },
    )


def _info_event(event: Event, span_id: str | None, at: datetime, *, mirror_seq: int | None) -> InfoEvent:
    return InfoEvent(
        source=event.kind,
        data={
            "seq": event.seq,
            "mirror_seq": mirror_seq,
            "actor_uid": event.actor_uid,
            "target_id": event.target_id,
            "payload": event.payload,
            "result": event.result,
        },
        span_id=span_id,
        timestamp=at,
    )


def _timestamp(wall: float) -> datetime:
    return datetime.fromtimestamp(wall, tz=UTC)
