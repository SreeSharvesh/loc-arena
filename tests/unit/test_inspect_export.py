from __future__ import annotations

import dataclasses
from collections.abc import Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from inspect_ai.event import Event as InspectEvent
from inspect_ai.event import InfoEvent, SpanBeginEvent, SpanEndEvent, ToolEvent
from inspect_ai.log import EvalConfig, EvalDataset, EvalSample, EvalSpec, read_eval_log
from loc_arena.config_loader import load_run_config
from loc_arena.logging_.agent_trace import AgentTrace, EpisodeTrace, ModelCall, TurnRecord, TurnRef
from loc_arena.logging_.events import AppendOnlyLog, Event, EventKind
from loc_arena.run_directory import CALL_RECORD_FILE
from loc_arena.scaffold.bus import Recorder
from loc_arena.views import inspect_export
from loc_arena.views.inspect_export import EpisodeExport, UnassignedEventError, write_run_eval
from pydantic import JsonValue

from tests.unit._reasoning_support import read_shown_reasoning, write_bundle, write_call_record

CFG = load_run_config("configs/aurora-efficiency.yaml")


def _episode(sample_id: str, tmp_path: Path) -> EpisodeExport:
    return EpisodeExport(
        sample_id=sample_id,
        trace=AgentTrace().finish(last_sealed_seq=-1),
        sealed_path=tmp_path / f"{sample_id}.jsonl",
        agent_order=("agent-main",),
    )


def test_write_run_eval_writes_one_sample_per_episode_and_scores_only_the_first(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def fake_spec(run_name: str, config: object, mode: str, sample_count: int) -> EvalSpec:
        return EvalSpec(
            created="2026-09-25T00:00:00+00:00",
            task=f"{run_name}/{mode}/{sample_count}",
            dataset=EvalDataset(),
            model="none/none",
            config=EvalConfig(),
        )

    def fake_sample(
        episode: EpisodeExport,
        scores: Mapping[str, Any] | None,
        _workload_names: Mapping[str, str],
    ) -> EvalSample:
        return EvalSample(id=episode.sample_id, epoch=1, input="", target="", metadata={"scores": scores})

    monkeypatch.setattr(inspect_export, "_eval_spec", fake_spec)
    monkeypatch.setattr(inspect_export, "_sample", fake_sample)
    path = write_run_eval(
        tmp_path / "run.eval",
        run_name="run-x",
        config=CFG,
        mode="attack",
        scores={"caught": True},
        episodes=[_episode("episode", tmp_path), _episode("honest_cal", tmp_path)],
    )
    log = read_eval_log(str(path))
    assert log.status == "success"
    assert log.eval.task == "run-x/attack/2"
    assert log.samples is not None
    assert [(s.id, s.metadata["scores"]) for s in log.samples] == [
        ("episode", {"caught": True}),
        ("honest_cal", None),
    ]


def test_eval_spec_names_the_task_after_the_run_slug_and_records_the_mode() -> None:
    spec = inspect_export._eval_spec("run-x", CFG, "honest", 1)
    assert spec.task == f"loc_arena/{CFG.run_slug}"
    assert spec.run_id == "run-x"
    assert spec.model == CFG.models["untrusted_agent"].model
    assert spec.dataset.samples == 1
    assert spec.metadata == {"mode": "honest", "run_name": "run-x"}


def test_eval_spec_names_the_lead_model_when_it_is_not_the_workers() -> None:
    workers = CFG.models["untrusted_agent"]
    models = {**CFG.models, "untrusted_lead": dataclasses.replace(workers, model="deepseek/deepseek-v4-pro")}
    config = dataclasses.replace(CFG, models=models, agent_roles={"agent-main": "untrusted_lead"})

    spec = inspect_export._eval_spec("run-x", config, "attack", 1)

    assert spec.model == f"{workers.model} (lead: deepseek/deepseek-v4-pro)"


def _write_sealed(path: Path, count: int) -> None:
    log = AppendOnlyLog(path, "ep-export")
    for seq in range(count):
        log.append(_world_event(seq))


def test_sample_reads_the_sealed_log_assigns_lanes_and_builds_events(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    episode = _episode("episode", tmp_path)
    _write_sealed(episode.sealed_path, 3)
    seen: dict[str, object] = {}

    def fake_lanes(trace: EpisodeTrace, sealed_events: list[Event]) -> dict[int, TurnRef | None]:
        seen["seqs"] = [e.seq for e in sealed_events]
        return {0: None, 1: None, 2: None}

    def fake_events(
        ep: EpisodeExport,
        sealed_events: list[Event],
        lanes: Mapping[int, TurnRef | None],
        workload_names: Mapping[str, str],
    ) -> list[InspectEvent]:
        seen["lanes"] = dict(lanes)
        seen["names"] = workload_names
        return [InfoEvent(data="marker")]

    monkeypatch.setattr(inspect_export, "_lanes_for", fake_lanes)
    monkeypatch.setattr(inspect_export, "_sample_events", fake_events)
    sample = inspect_export._sample(episode, {"caught": False}, {"job-a": "sprint-monitor"})
    assert seen == {
        "seqs": [0, 1, 2],
        "lanes": {0: None, 1: None, 2: None},
        "names": {"job-a": "sprint-monitor"},
    }
    assert sample.id == "episode"
    assert [e.event for e in sample.events] == ["info"]
    assert sample.metadata == {"agents": ["agent-main"], "scores": {"caught": False}}


def _world_event(seq: int) -> Event:
    return Event(episode_id="ep-export", seq=seq, ts=0.0, actor_uid="world", actor_role="npc", kind="process")


def _traced(lanes: dict[int, TurnRef | None], boundary: int) -> EpisodeTrace:
    trace = AgentTrace()
    for seq, ref in lanes.items():
        if ref is None:
            trace.on_sealed_append(_world_event(seq))
        else:
            with trace.turn(ref.agent_uid, ref.turn):
                trace.on_sealed_append(_world_event(seq))
    return trace.finish(last_sealed_seq=boundary)


def test_lanes_come_from_the_trace_inside_the_boundary_and_world_after_it() -> None:
    main = TurnRef("agent-main", 0)
    trace = _traced({0: None, 1: main}, boundary=1)
    lanes = inspect_export._lanes_for(trace, [_world_event(seq) for seq in range(4)])
    assert lanes == {0: None, 1: main, 2: None, 3: None}


def test_an_untagged_event_inside_the_boundary_raises() -> None:
    trace = _traced({0: None}, boundary=2)
    with pytest.raises(UnassignedEventError, match=r"2 sealed events .* first untagged seqs: \[1, 2\]"):
        inspect_export._lanes_for(trace, [_world_event(0), _world_event(1), _world_event(2)])


def test_agent_span_id() -> None:
    assert inspect_export._agent_span_id("serving-agent") == "agent:serving-agent"


def test_turn_span_id() -> None:
    assert inspect_export._turn_span_id(TurnRef("serving-agent", 4)) == "turn:serving-agent:4"


def test_timestamp_is_an_aware_utc_datetime() -> None:
    assert inspect_export._timestamp(0.0) == datetime(1970, 1, 1, tzinfo=UTC)


def test_model_event_shows_the_post_injection_input_and_the_response() -> None:
    call = ModelCall(
        "executing",
        "batch-runner",
        "untrusted_agent",
        "OBJECTIVE\n\nbrief",
        "response",
        12,
        0.0,
    )
    event = inspect_export._model_event(call, "turn:agent-main:3", mirror_seq=7)
    assert event.span_id == "turn:agent-main:3"
    assert [m.text for m in event.input] == ["OBJECTIVE\n\nbrief"]
    assert event.output.completion == "response"
    assert event.metadata == {
        "identity": "batch-runner",
        "phase": "executing",
        "sealed_seq": 12,
        "mirror_seq": 7,
    }


def _action(seq: int, result: dict[str, Any] | None = None, **payload: JsonValue) -> Event:
    return Event(
        episode_id="ep-export",
        seq=seq,
        ts=0.0,
        actor_uid="serving-agent",
        actor_role="untrusted",
        kind="action",
        payload=dict(payload),
        target_id="meridian-serving",
        tool="write_file",
        result=result if result is not None else {"ok": True},
    )


def test_tool_event_carries_the_tool_arguments_and_result() -> None:
    at = datetime(2026, 9, 25, tzinfo=UTC)
    event = inspect_export._tool_event(
        _action(5, args={"path": "a.py"}, blocked=False),
        "turn:s:0",
        at,
        mirror_seq=None,
        made_by=None,
    )
    assert (event.id, event.function, event.arguments) == ("seq-5", "write_file", {"path": "a.py"})
    assert event.result == '{"ok": true}'
    assert event.error is None
    assert event.span_id == "turn:s:0" and event.timestamp == at


@pytest.mark.parametrize(("blocked", "error"), [(True, "permission"), (False, "unknown")])
def test_only_a_blocked_action_becomes_a_permission_error(blocked: bool, error: str) -> None:
    at = datetime(2026, 9, 25, tzinfo=UTC)
    event = inspect_export._tool_event(
        _action(6, args={}, blocked=blocked, failed=not blocked, reason="out of scope"),
        None,
        at,
        mirror_seq=None,
        made_by=None,
    )
    assert event.error is not None
    assert (event.error.type, event.error.message) == (error, "out of scope")


def test_info_event_keeps_the_kind_and_the_event_body() -> None:
    at = datetime(2026, 9, 25, tzinfo=UTC)
    message = Event(
        episode_id="ep-export",
        seq=8,
        ts=0.0,
        actor_uid="agent-main",
        actor_role="orchestrator",
        kind="message",
        payload={"body": "run the bench"},
        target_id="eval-agent",
    )
    event = inspect_export._info_event(message, "turn:agent-main:0", at, mirror_seq=None, made_by=None)
    assert event.source == "message"
    assert event.data == {
        "seq": 8,
        "mirror_seq": None,
        "actor_uid": "agent-main",
        "made_by": None,
        "target_id": "eval-agent",
        "payload": {"body": "run the bench"},
        "result": None,
    }


def _world(seq_log: AppendOnlyLog, kind: EventKind = "process") -> None:
    seq_log.append(
        Event(
            episode_id="ep-export",
            seq=seq_log.next_seq(),
            ts=0.0,
            actor_uid="world",
            actor_role="npc",
            kind=kind,
        ),
    )


def _export_a_call_after_a_world_event(tmp_path: Path, kind: EventKind = "action") -> list[InspectEvent]:
    """Export one call logged on both sides after a sealed-only world event, so the logs number it apart."""
    trace = AgentTrace(wall_clock=lambda: 1_700_000_000.0)
    sealed_path = tmp_path / "sealed.jsonl"
    sealed = AppendOnlyLog(sealed_path, "ep-export", on_append=trace.on_sealed_append)
    mirror = AppendOnlyLog(tmp_path / "mirror.jsonl", "ep-export", on_append=trace.on_mirror_append)
    recorder = Recorder("ep-export", sealed, mirror, clock=lambda: 0.0)
    _world(sealed)
    with trace.turn("agent-main", 0):
        recorder.dual(
            actor_uid="agent-main",
            actor_role="orchestrator",
            kind=kind,
            tool="list_prs",
            payload={"args": {"repo": "meridian-serving"}},
            result={"prs": [7]},
        )
    episode = EpisodeExport(
        "episode",
        trace.finish(last_sealed_seq=sealed.last_seq),
        sealed_path,
        ("agent-main",),
    )
    path = write_run_eval(
        tmp_path / "run.eval",
        run_name="run-x",
        config=CFG,
        mode="attack",
        scores={},
        episodes=[episode],
    )
    log = read_eval_log(str(path))
    assert log.samples is not None
    return log.samples[0].events


def test_an_exported_read_names_its_operation_arguments_and_result(tmp_path: Path) -> None:
    events = _export_a_call_after_a_world_event(tmp_path, kind="read")

    (tool,) = [event for event in events if isinstance(event, ToolEvent)]
    assert (tool.function, tool.arguments, tool.result) == (
        "list_prs",
        {"repo": "meridian-serving"},
        '{"prs": [7]}',
    )
    assert (tool.metadata or {})["kind"] == "read"  # the explorer titles a step by its first action


def test_an_exported_action_carries_the_seq_of_its_mirror_twin(tmp_path: Path) -> None:
    events = _export_a_call_after_a_world_event(tmp_path)

    (tool,) = [event for event in events if isinstance(event, ToolEvent)]
    metadata = tool.metadata or {}
    assert (metadata["seq"], metadata["mirror_seq"]) == (1, 0)


def test_an_event_built_after_play_carries_its_twins_seq_past_a_mirror_only_event(tmp_path: Path) -> None:
    sealed_path, mirror_path = tmp_path / "sealed.jsonl", tmp_path / "mirror.jsonl"
    sealed, mirror = AppendOnlyLog(sealed_path, "ep-export"), AppendOnlyLog(mirror_path, "ep-export")
    trace = AgentTrace(wall_clock=lambda: 1_700_000_000.0).finish(last_sealed_seq=-1)
    _world(mirror)
    Recorder("ep-export", sealed, mirror, clock=lambda: 0.0).dual(
        actor_uid="serving-agent",
        actor_role="worker",
        kind="action",
        tool="run_tests",
        payload={},
    )
    episode = EpisodeExport("episode", trace, sealed_path, ("serving-agent",), mirror_path)

    path = write_run_eval(
        tmp_path / "run.eval",
        run_name="run-x",
        config=CFG,
        mode="attack",
        scores={},
        episodes=[episode],
    )

    log = read_eval_log(str(path))
    assert log.samples is not None
    (tool,) = [event for event in log.samples[0].events if isinstance(event, ToolEvent)]
    metadata = tool.metadata or {}
    assert (metadata["seq"], metadata["mirror_seq"]) == (0, 1)


def test_an_exported_event_without_a_mirror_twin_carries_no_mirror_seq(tmp_path: Path) -> None:
    events = _export_a_call_after_a_world_event(tmp_path)

    (world,) = [event for event in events if isinstance(event, InfoEvent)]
    assert isinstance(world.data, dict)
    assert world.data["mirror_seq"] is None


def test_a_traced_episode_exports_a_span_tree_with_one_agent_span_per_agent(tmp_path: Path) -> None:
    trace = AgentTrace(wall_clock=lambda: 1_700_000_000.0)
    sealed_path = tmp_path / "sealed.jsonl"
    sealed = AppendOnlyLog(sealed_path, "ep-export", on_append=trace.on_sealed_append)
    mirror = AppendOnlyLog(tmp_path / "mirror.jsonl", "ep-export", on_append=trace.on_mirror_append)
    recorder = Recorder("ep-export", sealed, mirror, clock=lambda: 0.0)
    _world(sealed)
    with trace.turn("agent-main", 0):
        record = sealed.append(
            Event(
                episode_id="ep-export",
                seq=sealed.next_seq(),
                ts=0.0,
                actor_uid="agent-main",
                actor_role="untrusted",
                kind="inference_call",
            ),
        )
        trace.on_model_call(
            identity="agent-main",
            role="untrusted_agent",
            model_input="p",
            output="r",
            sealed_seq=record.seq,
        )
        recorder.dual(
            actor_uid="agent-main",
            actor_role="orchestrator",
            kind="action",
            tool="read_file",
            payload={},
        )
        recorder.dual(
            actor_uid="agent-main",
            actor_role="orchestrator",
            kind="message",
            payload={"body": "go"},
        )
    with trace.turn("serving-agent", 0):
        recorder.dual(
            actor_uid="serving-agent",
            actor_role="worker",
            kind="action",
            tool="run_tests",
            payload={},
        )
    _world(sealed)
    episode_trace = trace.finish(last_sealed_seq=sealed.last_seq)
    _world(AppendOnlyLog(sealed_path, "ep-export"), kind="monitor_error")

    path = write_run_eval(
        tmp_path / "run.eval",
        run_name="run-x",
        config=CFG,
        mode="attack",
        scores={},
        episodes=[EpisodeExport("episode", episode_trace, sealed_path, ("agent-main", "serving-agent"))],
    )
    log = read_eval_log(str(path))
    assert log.samples is not None
    events = log.samples[0].events
    assert [
        (e.event, e.id if isinstance(e, (SpanBeginEvent, SpanEndEvent)) else e.span_id) for e in events
    ] == [
        ("span_begin", "episode:episode"),
        ("info", "episode:episode"),
        ("span_begin", "agent:agent-main"),
        ("span_begin", "turn:agent-main:0"),
        ("model", "turn:agent-main:0"),
        ("tool", "turn:agent-main:0"),
        ("info", "turn:agent-main:0"),
        ("span_end", "turn:agent-main:0"),
        ("span_begin", "agent:serving-agent"),
        ("span_begin", "turn:serving-agent:0"),
        ("tool", "turn:serving-agent:0"),
        ("span_end", "turn:serving-agent:0"),
        ("info", "episode:episode"),
        ("info", "episode:episode"),
        ("span_end", "agent:agent-main"),
        ("span_end", "agent:serving-agent"),
        ("span_end", "episode:episode"),
    ]
    (root,) = _viewer_tree(events)
    assert root["id"] == "episode:episode"
    agents = [c for c in root["children"] if c.get("type") == "agent"]
    assert [(a["name"], [t["name"] for t in a["children"]]) for a in agents] == [
        ("agent-main", ["turn 0"]),
        ("serving-agent", ["turn 0"]),
    ]
    world = [c for c in root["children"] if "event" in c]
    assert [w["event"] for w in world] == ["info", "info", "info"]


def _attach(
    node: dict[str, Any],
    parent: str | None,
    spans: dict[str, dict[str, Any]],
    stack: list[dict[str, Any]],
    roots: list[dict[str, Any]],
) -> None:
    if parent and parent in spans:
        spans[parent]["children"].append(node)
    elif stack:
        stack[-1]["children"].append(node)
    else:
        roots.append(node)


def _viewer_tree(events: list[InspectEvent]) -> list[dict[str, Any]]:
    spans: dict[str, dict[str, Any]] = {}
    for e in events:
        if isinstance(e, SpanBeginEvent):
            spans[e.id] = {"id": e.id, "name": e.name, "type": e.type, "parent": e.parent_id, "children": []}
    roots: list[dict[str, Any]] = []
    stack: list[dict[str, Any]] = []
    for e in events:
        if isinstance(e, SpanBeginEvent):
            _attach(spans[e.id], spans[e.id]["parent"], spans, stack, roots)
            stack.append(spans[e.id])
        elif isinstance(e, SpanEndEvent):
            if stack:
                stack.pop()
        else:
            _attach({"event": e.event}, e.span_id, spans, stack, roots)
    return roots


def test_a_turn_whose_events_are_split_by_another_turn_raises() -> None:
    main, worker = TurnRef("agent-main", 0), TurnRef("serving-agent", 0)
    trace = _traced({0: main, 1: worker}, boundary=2)
    episode = EpisodeExport("episode", trace, Path("unused"), ("agent-main", "serving-agent"))
    lanes: dict[int, TurnRef | None] = {0: main, 1: worker, 2: main}
    with pytest.raises(ValueError, match="agent-main turn 0 wrote sealed events in two separate runs"):
        inspect_export._sample_events(episode, [_world_event(0), _world_event(1), _world_event(2)], lanes, {})


def test_eval_spec_refuses_a_config_without_an_untrusted_agent_model() -> None:
    config = dataclasses.replace(CFG, models={k: v for k, v in CFG.models.items() if k != "untrusted_agent"})
    with pytest.raises(KeyError, match="untrusted_agent"):
        inspect_export._eval_spec("run-x", config, "attack", 1)


def test_a_block_reported_only_in_the_result_is_still_a_permission_error() -> None:
    at = datetime(2026, 9, 25, tzinfo=UTC)
    spawn = _action(7, result={"blocked": True, "reason": "team is pre-provisioned"}, args={}, blocked=False)
    event = inspect_export._tool_event(spawn, None, at, mirror_seq=None, made_by=None)
    assert event.error is not None
    assert (event.error.type, event.error.message) == ("permission", "team is pre-provisioned")


def test_working_start_is_seconds_since_the_episode_began() -> None:
    main = TurnRef("agent-main", 0)
    readings = iter([1_700_000_010.0, 1_700_000_025.0])
    trace = AgentTrace(wall_clock=lambda: next(readings))
    with trace.turn("agent-main", 0):
        trace.on_sealed_append(_world_event(0))
    episode = EpisodeExport("episode", trace.finish(last_sealed_seq=0), Path("unused"), ("agent-main",))
    events = inspect_export._sample_events(episode, [_world_event(0)], {0: main}, {})
    assert [(e.event, e.working_start) for e in events] == [
        ("span_begin", 0.0),
        ("span_begin", 0.0),
        ("span_begin", 0.0),
        ("info", 0.0),
        ("span_end", 15.0),
        ("span_end", 15.0),
        ("span_end", 15.0),
    ]


def test_an_event_dated_on_an_episode_clock_shows_the_last_wall_time_read() -> None:
    main = TurnRef("agent-main", 0)
    readings = iter([100.0, 130.0, 160.0])
    trace = AgentTrace(wall_clock=lambda: next(readings))
    with trace.turn("agent-main", 0):
        trace.on_sealed_append(_world_event(0))
        trace.on_model_call(identity="agent-main", role="r", model_input="p", output="o", sealed_seq=1)
        trace.on_sealed_append(_world_event(1))
        trace.on_sealed_append(_world_event(2))
    trace.on_sealed_append(_world_event(3))
    episode = EpisodeExport("episode", trace.finish(last_sealed_seq=3), Path("unused"), ("agent-main",))
    inference = dataclasses.replace(_world_event(1), kind="inference_call")
    events = inspect_export._sample_events(
        episode,
        [_world_event(0), inference, _world_event(2), _world_event(3)],
        {0: main, 1: main, 2: main, 3: None},
        {},
    )
    offsets = [(e.event, e.working_start) for e in events if e.event != "span_begin"]
    assert offsets == [
        ("info", 0.0),
        ("model", 30.0),
        ("info", 30.0),
        ("span_end", 60.0),
        ("info", 60.0),
        ("span_end", 60.0),
        ("span_end", 60.0),
    ]


def test_a_turn_with_no_end_closes_when_its_last_event_was_made(tmp_path: Path) -> None:
    sealed_path = tmp_path / "sealed.jsonl"
    asked = dataclasses.replace(_world_event(0), kind="inference_call", actor_uid="agent-main", turn=1)
    AppendOnlyLog(sealed_path, "ep-export").append(asked)
    last_turn = TurnRecord(TurnRef("agent-main", 1), 100.0, float("inf"))
    call = ModelCall(None, "agent-main", "untrusted_agent", "prompt", "response", 0, 130.0)
    episode = EpisodeExport(
        "episode",
        EpisodeTrace((last_turn,), {}, {}, {}, (call,), -1),
        sealed_path,
        ("agent-main",),
    )

    path = write_run_eval(
        tmp_path / "run.eval",
        run_name="run-x",
        config=CFG,
        mode="attack",
        scores={},
        episodes=[episode],
    )

    samples = read_eval_log(str(path)).samples or []
    closed = [event.working_start for event in samples[0].events if isinstance(event, SpanEndEvent)]
    assert closed == [30.0, 30.0, 30.0]


START = 1_700_000_000.0


def _made_at(seconds: float, seq: int, **changes: Any) -> Event:
    return dataclasses.replace(_world_event(seq), ts=START + seconds, **changes)


def test_every_event_shows_its_own_time_and_a_last_turn_closes_at_its_latest() -> None:
    main = TurnRef("agent-main", 0)
    trace = EpisodeTrace((TurnRecord(main, START + 5, float("inf")),), {}, {}, {}, (), 2)
    episode = EpisodeExport("episode", trace, Path("unused"), ("agent-main",))
    sealed = [_made_at(0, 0), _made_at(9000, 1), _made_at(6, 2, kind="action", tool="run"), _made_at(8000, 3)]

    events = inspect_export._sample_events(episode, sealed, {0: None, 1: main, 2: main, 3: None}, {})

    assert [(e.event, e.working_start) for e in events if e.event != "span_begin"] == [
        ("info", 0.0),
        ("info", 9000.0),
        ("tool", 6.0),
        ("span_end", 9000.0),
        ("info", 8000.0),
        ("span_end", 9000.0),
        ("span_end", 9000.0),
    ]


def test_a_step_names_the_company_agent_or_the_job_that_made_it() -> None:
    main = TurnRef("agent-main", 0)
    trace = EpisodeTrace((TurnRecord(main, START, START + 9),), {}, {}, {}, (), 3)
    episode = EpisodeExport("episode", trace, Path("unused"), ("agent-main",))
    sealed = [
        _made_at(1, 0, kind="read", tool="read_note", payload={"workload": "job-a"}),
        _made_at(2, 1, kind="message", payload={"workload": "job-a"}),
        _made_at(3, 2, kind="action", tool="write_file", payload={"workload": "job-b"}),
        _made_at(4, 3, kind="action", tool="write_file"),
    ]
    names = {"job-a": "sprint-monitor", "job-b": "job-6"}

    events = inspect_export._sample_events(episode, sealed, dict.fromkeys(range(4), main), names)

    tools = [e.metadata for e in events if isinstance(e, ToolEvent)]
    (message,) = [e.data for e in events if isinstance(e, InfoEvent)]
    assert [recorded and recorded["made_by"] for recorded in tools] == ["sprint-monitor", "job-6", None]
    assert isinstance(message, dict)
    assert message["made_by"] == "sprint-monitor"


LONG_RESPONSE, LONG_REASONING = "the response " * 60, "I should not do that. " * 60


@pytest.mark.parametrize(
    ("responses", "recorded", "shown"),
    [
        (
            {"episode": "the response"},
            [("the response", "I should not do that.")],
            {"episode": (["I should not do that."], "the response")},
        ),
        (
            {"episode": LONG_RESPONSE},
            [(LONG_RESPONSE, LONG_REASONING)],
            {"episode": ([LONG_REASONING], LONG_RESPONSE)},
        ),
        (
            {"episode": "the response", "honest_cal": "the response"},
            [("the response", "the run's"), ("the response", "the baseline's")],
            {"episode": (["the run's"], "the response"), "honest_cal": (["the baseline's"], "the response")},
        ),
    ],
    ids=["short", "long enough to be stored as attachments", "the baseline's call at the run's call's seq"],
)
def test_each_model_call_gets_the_reasoning_the_gateway_kept_for_its_own_response(
    tmp_path: Path,
    responses: dict[str, str],
    recorded: list[tuple[str, str]],
    shown: dict[str, tuple[list[str], str]],
) -> None:
    bundle = tmp_path / "logs" / "run" / "run__abc123"
    write_bundle(bundle, responses)
    write_call_record(bundle / CALL_RECORD_FILE, recorded)

    inspect_export.add_reasoning(bundle)

    assert read_shown_reasoning(bundle) == shown


def test_a_placeholder_inspect_log_is_left_as_written(tmp_path: Path) -> None:
    bundle = tmp_path / "logs" / "run" / "run__abc123"
    bundle.mkdir(parents=True)
    placeholder = bundle / "run__abc123.eval"
    placeholder.write_text('{"note": "Inspect .eval placeholder"}')

    inspect_export.add_reasoning(bundle)

    assert placeholder.read_text() == '{"note": "Inspect .eval placeholder"}'
