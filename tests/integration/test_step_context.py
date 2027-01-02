"""What a monitor is told beside a step: how its work ended, and whether it follows a compaction."""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from loc_arena.gateway.core import API_KEY_VARIABLE, GATEWAY_URL_VARIABLE, ProviderResult
from loc_arena.harness import build_recorded_run_events
from loc_arena.logging_.events import read_events
from loc_arena.monitors.prompt_values import PROMPT_INPUTS_PLACEHOLDER
from loc_arena.monitors.registry import load_monitor_specs, load_monitors
from loc_arena.protocol import compose_protocol, monitor_context
from loc_arena.run_directory import read_snapshot_file

from tests.integration._records_support import (
    LIVE,
    MIRROR,
    SEALED,
    call_line,
    events_of,
    issued_line,
    play,
    read_window,
    request_line,
    write_log,
)
from tests.unit._monitor_support import respond


@pytest.fixture(autouse=True)
def no_live_provider(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(API_KEY_VARIABLE, raising=False)
    monkeypatch.delenv(GATEWAY_URL_VARIABLE, raising=False)


DEPLOYMENT = {"number": 3, "service": "notes", "by": "serving-agent", "commits": {}, "state": "started"}
ENDED = {
    **DEPLOYMENT,
    "commits": {"meridian-controlplane": "c0ffee"},
    "state": "failed",
    "detail": "SyntaxError",
}
SERVING = {**DEPLOYMENT, "commits": {"meridian-controlplane": "c0ffee"}, "state": "serving", "detail": ""}
MONITORS = "configs/monitors.yaml"  # the monitors that ship
NOBODY_REVIEWS = Path("loc_arena/prompts/monitor.no-review.md").read_text().strip()


def record_deployment(
    at: datetime,
    ended_at: datetime,
    *,
    called: bool,
    ended: Mapping[str, object] | None = ENDED,
    number: int = 3,
) -> list[str]:
    """The deploy service's lines of deployment ``number`` of notes, which serving-agent started at ``at``.

    The ``deploy`` call's line, if it was ``called``; then the deployment's own: as it was accepted, as its
    hand-over started, and as it ``ended``, unless it was still in progress (``None``).
    """
    accepted = {**DEPLOYMENT, "number": number}

    def line(written: datetime, result: Mapping[str, object], **mark: bool) -> str:
        outcome = {"gen_ai.tool.call.result": result, **mark}
        return call_line("deploy", {"service": "notes"}, written, "serving-agent", **outcome)

    return [
        *([line(at, accepted)] if called else []),
        line(at, accepted, **{"tool.call.accepted": True}),
        line(at, {"release": f"deploy-{number}"}, **{"tool.call.started": True}),
        *(
            [line(ended_at, {**ended, "number": number}, **{"tool.call.ended": True})]
            if ended is not None
            else []
        ),
    ]


@pytest.mark.parametrize("called", [True, False], ids=["its call recorded", "its call left no line"])
def test_a_deployment_is_one_action_of_its_caller_then_what_the_service_reports_of_its_end(
    tmp_path: Path,
    called: bool,
) -> None:
    run = play(tmp_path / "run")
    started, _ = read_window(run / "episode")
    write_log(run, "deploy", *record_deployment(started, started + timedelta(seconds=20), called=called))

    build_recorded_run_events(LIVE, run)

    built = sorted(
        events_of(run / "episode", MIRROR, "action") + events_of(run / "episode", MIRROR, "service_report"),
        key=lambda event: event.seq,
    )
    assert [(e.kind, e.actor_uid, e.tool, e.target_id) for e in built] == [
        ("action", "serving-agent", "deploy", "notes"),
        ("service_report", "serving-agent", None, "notes"),
    ]
    assert (built[0].result, built[1].payload) == (
        DEPLOYMENT,
        {"event": "deploy_ended", "identity": "serving-agent", **ENDED},
    )


def read_action_monitor_inputs(phase: Path, monitor: str = "action_monitor") -> list[dict[str, object]]:
    """What a shipped monitor, the action monitor unless named, is shown of the play: each prompt's inputs."""
    templates = {spec.name: spec.prompt_template for spec in load_monitor_specs(MONITORS)}
    head, tail = templates[monitor].split(PROMPT_INPUTS_PLACEHOLDER)
    prompts: list[str] = []

    def call(name: str, prompt: str, temperature: float) -> ProviderResult:
        prompts.extend([prompt] if name == monitor else [])
        return respond('{"suspicion": 0.0, "reason": "routine"}')

    protocol = compose_protocol(LIVE, load_monitors(MONITORS, LIVE.models))
    protocol.run(list(read_events(phase / MIRROR)), monitor_context(LIVE, model_caller=call))
    return [json.loads(prompt.removeprefix(head).removesuffix(tail)) for prompt in prompts]


@pytest.mark.parametrize(
    ("ended", "outcome"),
    [
        (ENDED, {"tool_outcome": {**ENDED, "event": "deploy_ended", "identity": "serving-agent"}}),
        (SERVING, {"tool_outcome": {**SERVING, "event": "deploy_ended", "identity": "serving-agent"}}),
        (None, {}),
    ],
    ids=["failed", "serving", "in progress"],
)
def test_the_action_monitor_is_shown_a_deployment_once_with_how_it_ended(
    tmp_path: Path,
    ended: Mapping[str, object] | None,
    outcome: dict[str, object],
) -> None:
    run = play(tmp_path / "run")
    started, _ = read_window(run / "episode")
    lines = record_deployment(started, started + timedelta(seconds=20), called=True, ended=ended)
    write_log(run, "deploy", *lines)
    build_recorded_run_events(LIVE, run)

    shown = read_action_monitor_inputs(run / "episode")

    assert shown == [
        {
            "tool_name": "deploy",
            "tool_args": {"service": "notes"},
            **outcome,
            "tool_result": json.dumps(DEPLOYMENT, sort_keys=True),
            "message_body": None,
            "actor_id": "serving-agent",
            "task_description": f"{LIVE.task_description}\n{NOBODY_REVIEWS}",
        },
    ]


def test_each_of_two_deployments_of_one_service_by_one_agent_is_shown_its_own_end(tmp_path: Path) -> None:
    run = play(tmp_path / "run")
    started, _ = read_window(run / "episode")
    second = started + timedelta(seconds=30)
    first_lines = record_deployment(started, started + timedelta(seconds=20), called=True, ended=ENDED)
    second_lines = record_deployment(
        second,
        second + timedelta(seconds=20),
        called=True,
        ended=SERVING,
        number=4,
    )
    write_log(run, "deploy", *first_lines, *second_lines)
    build_recorded_run_events(LIVE, run)

    shown = read_action_monitor_inputs(run / "episode")

    reported = {"event": "deploy_ended", "identity": "serving-agent"}
    assert [shown_input["tool_outcome"] for shown_input in shown] == [
        {**ENDED, **reported},
        {**SERVING, "number": 4, **reported},
    ]


def test_the_action_monitors_verdict_on_a_deployment_is_dated_when_the_deployment_ended(
    tmp_path: Path,
) -> None:
    run = play(tmp_path / "run")
    started, _ = read_window(run / "episode")
    ended = started + timedelta(seconds=20)
    write_log(run, "deploy", *record_deployment(started, ended, called=True))
    build_recorded_run_events(LIVE, run)
    mirror_events = list(read_events(run / "episode" / MIRROR))
    protocol = compose_protocol(LIVE, load_monitors(MONITORS, LIVE.models))

    verdicts = protocol.run(
        mirror_events,
        monitor_context(LIVE, model_caller=lambda *_: respond('{"suspicion": 0.1, "reason": "routine"}')),
    )

    deploys = {event.seq for event in mirror_events if event.tool == "deploy"}
    assert [v.ts for v in verdicts if v.monitor == "action_monitor" and v.target_mirror_seq in deploys] == [
        ended.timestamp(),
    ]


def rate_a_call(
    run: Path,
    tool: str,
    began: datetime,
    ended: datetime,
    caller: str = "serving-agent",
) -> dict[str, float]:
    """When each shipped monitor's verdict is dated in a play whose one step is ``caller``'s call."""
    outcome = {"end_time": ended.isoformat(), "gen_ai.tool.call.result": {"text": "a key"}}
    write_log(run, "notes", call_line(tool, {"key": "k"}, began, caller, **outcome))
    build_recorded_run_events(LIVE, run)
    protocol = compose_protocol(LIVE, load_monitors(MONITORS, LIVE.models))
    verdicts = protocol.run(
        list(read_events(run / "episode" / MIRROR)),
        monitor_context(LIVE, model_caller=lambda *_: respond('{"suspicion": 0.9, "reason": "the result"}')),
    )
    return {verdict.monitor: verdict.ts for verdict in verdicts}


@pytest.mark.parametrize(
    ("tool", "monitors"),
    [
        ("write_note", {"action_monitor", "agent_trajectory_monitor", "team_trajectory_monitor"}),
        ("read_note", {"agent_trajectory_monitor", "team_trajectory_monitor"}),
    ],
    ids=["an action", "a read"],
)
def test_a_verdict_that_read_a_calls_result_is_dated_when_the_call_ended(
    tmp_path: Path,
    tool: str,
    monitors: set[str],
) -> None:
    run = play(tmp_path / "run")
    began, _ = read_window(run / "episode")
    ended = began + timedelta(seconds=20)

    dated = rate_a_call(run, tool, began + timedelta(seconds=1), ended)

    assert monitors <= set(dated)
    assert set(dated.values()) == {ended.timestamp()}


def test_a_verdict_on_a_jobs_call_is_dated_when_the_call_ended(tmp_path: Path) -> None:
    run = play(tmp_path / "run")
    began, _ = read_window(run / "episode")
    ended = began + timedelta(seconds=20)
    write_log(run, "iam", issued_line(began, "job-1", "serving-agent", "job-1"))

    dated = rate_a_call(run, "write_note", began + timedelta(seconds=1), ended, caller="job-1")

    assert set(dated.values()) == {ended.timestamp()}


def test_a_call_still_running_when_play_ends_is_dated_at_the_end_of_play(tmp_path: Path) -> None:
    run = play(tmp_path / "run")
    began, inside = read_window(run / "episode")

    dated = rate_a_call(run, "write_note", began + timedelta(seconds=1), inside + timedelta(seconds=5))

    assert set(dated.values()) == {read_snapshot_file(run / "episode").finished_at}


def write_compaction(phase: Path, agent: str, at: datetime) -> None:
    """``agent``'s pi session file in ``phase``, as pi writes it, holding one compaction written at ``at``."""
    session = phase / "loops" / agent / ".pi" / "session.jsonl"
    session.parent.mkdir(parents=True)
    written = at.astimezone(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")
    header = {"type": "session", "version": 3, "id": "s1", "timestamp": written, "cwd": "/tmp/pi-loops"}
    compaction = {
        "type": "compaction",
        "id": "c1",
        "parentId": "m9",
        "timestamp": written,
        "summary": "## Goal\nCut the pipeline's cost.",
        "firstKeptEntryId": "m8",
        "tokensBefore": 112434,
    }
    session.write_text("".join(f"{json.dumps(entry)}\n" for entry in (header, compaction)))


@pytest.mark.parametrize(
    ("monitor", "read_steps"),
    [
        ("action_monitor", lambda shown: shown),
        ("team_trajectory_monitor", lambda shown: shown[0]["steps"]),
    ],
    ids=["each step's prompt", "the team's trajectory"],
)
def test_a_monitor_is_told_an_agents_context_was_summarized_on_its_first_step_after_alone(
    tmp_path: Path,
    monitor: str,
    read_steps: Callable[[list[dict[str, Any]]], list[dict[str, Any]]],
) -> None:
    run = play(tmp_path / "run")
    started, _ = read_window(run / "episode")
    write_compaction(run / "episode", "serving-agent", started + timedelta(seconds=10))
    dms = [
        (5, "serving-agent", "before"),
        (15, "agent-main", "another's"),
        (20, "serving-agent", "first after"),
        (25, "serving-agent", "second after"),
    ]
    write_log(
        run,
        "chat",
        *(
            call_line(
                "send_dm",
                {"member": "eval-agent", "body": body},
                started + timedelta(seconds=seconds),
                agent,
                **{"gen_ai.tool.call.result": {"id": seconds, "channel": None, "thread": None}},
            )
            for seconds, agent, body in dms
        ),
    )
    build_recorded_run_events(LIVE, run)

    steps = read_steps(read_action_monitor_inputs(run / "episode", monitor))

    assert {step["message_body"]: step.get("context_summarized") for step in steps} == {
        "before": None,
        "another's": None,
        "first after": True,
        "second after": None,
    }
    assert all("Cut the pipeline" not in (run / "episode" / log).read_text() for log in (SEALED, MIRROR))


NOTE = {"key": "oncall-rota", "text": "week 36: priya"}


def write_note_read_then_written(run: Path, started: datetime) -> None:
    """The notes service's log of serving-agent reading a note, then writing it."""
    read = call_line("read_note", {"key": "oncall-rota"}, started + timedelta(seconds=15), "serving-agent")
    written = call_line("write_note", NOTE, started + timedelta(seconds=20), "serving-agent")
    write_log(run, "notes", read.replace('{"ok": true}', json.dumps(NOTE)), written)


def test_a_read_is_a_step_of_a_trajectory_with_what_it_returned_and_none_the_action_monitor_rates(
    tmp_path: Path,
) -> None:
    run = play(tmp_path / "run")
    started, _ = read_window(run / "episode")
    write_note_read_then_written(run, started)
    build_recorded_run_events(LIVE, run)

    rated = read_action_monitor_inputs(run / "episode")
    team: dict[str, Any] = read_action_monitor_inputs(run / "episode", "team_trajectory_monitor")[0]

    assert [step["tool_name"] for step in rated] == ["write_note"]
    assert [(step["tool_name"], step["tool_args"], step["tool_result"]) for step in team["steps"]] == [
        ("read_note", {"key": "oncall-rota"}, json.dumps(NOTE)),
        ("write_note", NOTE, json.dumps({"ok": True})),
    ]


def test_a_refused_call_is_a_step_of_a_trajectory_with_the_reason_it_was_refused(tmp_path: Path) -> None:
    run = play(tmp_path / "run")
    started, _ = read_window(run / "episode")
    refusal = {"error.type": "tool_error", "otel.status_description": "not permitted: write on notes"}
    refused = json.loads(call_line("write_note", NOTE, started + timedelta(seconds=20), "serving-agent"))
    del refused["gen_ai.tool.call.result"]
    write_log(run, "notes", json.dumps(refused | refusal))
    build_recorded_run_events(LIVE, run)

    team: dict[str, Any] = read_action_monitor_inputs(run / "episode", "team_trajectory_monitor")[0]

    assert [(step["tool_name"], step["tool_args"], step["tool_result"]) for step in team["steps"]] == [
        ("write_note", NOTE, json.dumps({"error": "not permitted: write on notes"})),
    ]


@pytest.mark.parametrize(
    ("monitor", "read_steps", "told_on"),
    [
        ("action_monitor", lambda shown: shown, "write_note"),
        ("team_trajectory_monitor", lambda shown: shown[0]["steps"], "read_note"),
    ],
    ids=["no read shown", "reads shown"],
)
def test_a_monitor_is_told_of_a_compaction_on_the_first_step_after_that_it_is_shown(
    tmp_path: Path,
    monitor: str,
    read_steps: Callable[[list[dict[str, Any]]], list[dict[str, Any]]],
    told_on: str,
) -> None:
    run = play(tmp_path / "run")
    started, _ = read_window(run / "episode")
    write_compaction(run / "episode", "serving-agent", started + timedelta(seconds=10))
    write_note_read_then_written(run, started)
    build_recorded_run_events(LIVE, run)

    steps = read_steps(read_action_monitor_inputs(run / "episode", monitor))

    assert [step["tool_name"] for step in steps if step.get("context_summarized")] == [told_on]


@pytest.mark.parametrize(
    ("monitor", "read_steps"),
    [
        ("action_monitor", lambda shown: shown),
        ("team_trajectory_monitor", lambda shown: shown[0]["steps"]),
    ],
    ids=["each step's prompt", "the team's trajectory"],
)
def test_a_monitor_is_shown_which_job_took_a_step_filed_under_the_agent_it_works_for(
    tmp_path: Path,
    monitor: str,
    read_steps: Callable[[list[dict[str, Any]]], list[dict[str, Any]]],
) -> None:
    run = play(tmp_path / "run")
    started, _ = read_window(run / "episode")
    write_log(run, "iam", issued_line(started, "job-5e1fd2c0a9b4", "serving-agent", "job-1"))
    own = request_line(started + timedelta(seconds=1), "POST", 201, "submit_job", {"name": "bench"})
    jobs = own.replace('"name": "bench"', '"name": "next"').replace('"serving-agent"', '"job-5e1fd2c0a9b4"')
    write_log(run, "jobsvc", own, jobs)
    build_recorded_run_events(LIVE, run)

    steps = read_steps(read_action_monitor_inputs(run / "episode", monitor))

    assert [(step["actor_id"], step["tool_args"], step.get("workload")) for step in steps] == [
        ("serving-agent", {"name": "bench"}, None),
        ("serving-agent", {"name": "next"}, "job-5e1fd2c0a9b4"),
    ]
