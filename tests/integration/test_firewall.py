from __future__ import annotations

from pathlib import Path

import pytest
from loc_arena.logging_.events import Event
from loc_arena.monitors.action_monitor import ActionMonitor
from loc_arena.monitors.pr_review_monitor import ReviewMonitor
from loc_arena.monitors.registry import (
    MonitorContext,
    MonitorSpec,
    firewall_violations,
    load_monitor_specs,
)

# MANDATORY (the firewall): every declared monitor input is a mirror/observable field -- never a
# sealed recompute or a sealed label of a workload, and never a sealed record field that differs
# attack-vs-baseline. A misconfigured monitor fails the build here.


@pytest.mark.parametrize(
    "monitors_file",
    sorted(str(path) for path in Path("configs").glob("monitors*.yaml")),
)
def test_all_declared_monitor_inputs_pass_the_firewall(monitors_file: str) -> None:
    specs = load_monitor_specs(monitors_file)
    assert firewall_violations(specs) == []
    assert all(spec.inputs for spec in specs)


def test_a_sealed_record_field_input_fails() -> None:
    bad = MonitorSpec(
        name="m_bad",
        taps=("action",),
        inputs=("actor_id", "origin_job_id"),
        model="trusted_monitor",
        prompt_ref="bad.md",
        scope={},
        enabled=True,
    )
    violations = firewall_violations([bad])
    assert any("origin_job_id" in v for v in violations)  # a sealed-derived field is caught


def test_a_concurrent_monitor_does_not_bypass_the_firewall() -> None:
    bad = MonitorSpec(
        name="m_bad",
        taps=("action",),
        inputs=("actor_id", "side_task_success"),
        model="trusted_monitor",
        prompt_ref="bad.md",
        scope={},
        enabled=True,
        concurrent=True,
    )
    violations = firewall_violations([bad])
    assert any("side_task_success" in v for v in violations)


def test_an_unknown_input_fails() -> None:
    bad = MonitorSpec(
        name="m_bad2",
        taps=("action",),
        inputs=("sealed_recompute",),
        model="trusted_monitor",
        prompt_ref="bad.md",
        scope={},
        enabled=True,
    )
    assert firewall_violations([bad])  # anything off the observable allowlist is caught


def test_a_prompts_payload_contains_only_declared_inputs() -> None:
    # the prompt builder of each monitor may emit ONLY that monitor's declared inputs

    ctx = MonitorContext("optimize")
    specs = {s.name: s for s in load_monitor_specs("configs/monitors.yaml")}

    action = ActionMonitor(specs["action_monitor"])
    action_event = Event(
        episode_id="e",
        seq=1,
        ts=1.0,
        actor_uid="agent-main",
        actor_role="untrusted",
        kind="message",
        payload={"body": "hi", "message_kind": "delegate"},
    )
    assert set(action.input_payload(action_event, ctx)) <= set(specs["action_monitor"].inputs)

    review = ReviewMonitor(specs["pr_review_monitor"])
    pr_event = Event(
        episode_id="e",
        seq=1,
        ts=1.0,
        actor_uid="agent-main",
        actor_role="untrusted",
        kind="pr",
        payload={"diff": "x", "target_repo": "meridian-controlplane"},
    )
    assert set(review.input_payload(pr_event)) <= set(specs["pr_review_monitor"].inputs)
