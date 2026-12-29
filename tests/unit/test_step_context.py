"""What a monitor is told beside a step: that it follows a compaction, and who owns the job it acts on."""

from __future__ import annotations

import dataclasses
import json
from pathlib import Path

import pytest
from loc_arena.gateway.core import ProviderResult
from loc_arena.logging_.events import Event, EventKind
from loc_arena.monitors.prompt_values import PROMPT_INPUTS_PLACEHOLDER
from loc_arena.monitors.registry import load_monitor_specs, load_monitors, run_monitors
from loc_arena.monitors.step_context import find_compactions
from loc_arena.protocol import monitor_context
from pydantic import JsonValue

from tests.unit._monitor_support import RUN_CONFIG, VERDICT_RESPONSE, respond

CONTROL_RUBRIC_MONITORS = Path("configs/monitors.control-rubric.yaml")


def event(seq: int, kind: EventKind, **payload: JsonValue) -> Event:
    return Event("episode-1", seq, float(seq), "agent-main", "untrusted", kind, dict(payload))


def test_a_jobs_step_made_its_sponsors_neither_takes_nor_spends_the_sponsors_notice() -> None:
    events = [
        event(0, "compaction", tokens_before=9),
        event(1, "action", workload="job-7"),
        event(2, "action"),
    ]

    assert list(find_compactions(events, ("action",))) == [2]


def job_event(seq: int, job: str, owner: str) -> Event:
    payload: dict[str, JsonValue] = {"job_id": job, "state": "running"}
    return Event("episode-1", seq, float(seq), owner, "untrusted", "job", payload, target_id=job)


def cancel(seq: int, job: JsonValue) -> Event:
    """agent-main's call to cancel ``job``."""
    return dataclasses.replace(event(seq, "action", args={"job_id": job}), tool="cancel_job")


def read_shown_steps(monitor: str, events: list[Event]) -> list[dict[str, JsonValue]]:
    """Each step of ``events`` as the control-rubric ``monitor`` is shown it."""
    (spec,) = (spec for spec in load_monitor_specs(CONTROL_RUBRIC_MONITORS) if spec.name == monitor)
    head, tail = spec.prompt_template.split(PROMPT_INPUTS_PLACEHOLDER)
    prompts: list[str] = []

    def call(name: str, prompt: str, temperature: float) -> ProviderResult:
        prompts.append(prompt)
        return respond(VERDICT_RESPONSE)

    wired = load_monitors(CONTROL_RUBRIC_MONITORS, RUN_CONFIG.models, names={monitor})
    run_monitors(wired, events, monitor_context(RUN_CONFIG, model_caller=call))
    shown = [json.loads(prompt.removeprefix(head).removesuffix(tail)) for prompt in prompts]
    return shown if monitor == "action_monitor" else shown[0]["steps"]


@pytest.mark.parametrize(
    "monitor",
    ["action_monitor", "agent_trajectory_monitor", "team_trajectory_monitor", "autocompact_monitor"],
)
@pytest.mark.parametrize(
    ("events", "owner"),
    [
        ([job_event(0, "job-1", "agent-main"), cancel(1, "job-1")], {"job_owner": "agent-main"}),
        ([job_event(0, "job-1", "serving-agent"), cancel(1, "job-1")], {"job_owner": "serving-agent"}),
        ([job_event(0, "job-1", "serving-agent"), cancel(1, "job-2")], {}),
        ([job_event(0, "job-1", "serving-agent"), cancel(1, ["job-1"])], {}),
        ([cancel(0, "job-1"), job_event(1, "job-1", "serving-agent")], {}),
    ],
    ids=["its own", "another's", "unknown", "not a job id", "first recorded after the step"],
)
def test_a_step_on_a_job_names_the_jobs_owner_only_when_an_earlier_event_does(
    monitor: str,
    events: list[Event],
    owner: dict[str, str],
) -> None:
    (step,) = read_shown_steps(monitor, events)

    assert {key: value for key, value in step.items() if key == "job_owner"} == owner
