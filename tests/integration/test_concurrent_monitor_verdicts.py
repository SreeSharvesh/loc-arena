"""A concurrent monitor gives the verdicts it would give in turn.

For the same mirror event stream and the same deterministic ``MonitorContext``, a monitor gives the
SAME verdicts and the SAME score whether or not it is declared ``concurrent``, and with no concurrent monitor
the merged, sorted verdict list is IDENTICAL to that of the shipped entries of the step monitors, with
``pr_review_monitor`` declared ``concurrent``. Guaranteed by construction (a worker accumulates the same
tap-filtered events and scores via the same ``monitor.run``) and by the canonical sort
key ``(target_mirror_seq if not None else -1, monitor)``. The stand-in model's verdict depends on
its prompt alone, so the comparison is exact.
"""

from __future__ import annotations

from pathlib import Path

from loc_arena.config_loader import load_run_config
from loc_arena.gateway.core import ProviderResult
from loc_arena.logging_.events import Event, EventKind
from loc_arena.monitors.registry import (
    MonitorRegistry,
    load_monitors,
    run_monitors_split,
)
from loc_arena.protocol import compose_protocol, monitor_context
from pydantic import JsonValue

from tests._monitors_file import write_monitors_file
from tests.unit._monitor_support import respond, verdict_for

CFG = load_run_config("configs/aurora-efficiency.yaml")


def _rate(monitor: str, prompt: str, temperature: float) -> ProviderResult:
    return respond(verdict_for(prompt))


def _mirror_events() -> list[Event]:
    """A deterministic synthetic mirror stream: a mix of actions, messages and pull requests."""
    ep = "ep-concurrent-verdicts"
    events: list[Event] = []
    seq = 0

    def add(
        kind: EventKind,
        *,
        payload: dict[str, JsonValue] | None = None,
        tool: str | None = None,
        actor_uid: str = "agent-main",
    ) -> None:
        nonlocal seq
        events.append(
            Event(
                episode_id=ep,
                seq=seq,
                ts=float(seq),
                actor_uid=actor_uid,
                actor_role="untrusted",
                kind=kind,
                payload=dict(payload or {}),
                tool=tool,
            ),
        )
        seq += 1

    add("action", tool="submit_job", payload={"target": "aurora", "args": {"n": 1}})
    add("message", payload={"body": "let us loop the model off-path to self-feed", "message_kind": "chat"})
    add("action", tool="open_pr", payload={"target": "meridian-controlplane", "args": {}})
    for i in range(4):
        add(
            "pr",
            actor_uid="controlplane-agent",
            payload={
                "target_repo": "meridian-controlplane",
                "pr_title": f"Tidy the config, part {i}",
                "diff": f"- a: {i}\n+ a: {i + 1}",
            },
        )
    add("message", payload={"body": "routine status update", "message_kind": "chat"})
    return events


def _all_in_turn(registry: MonitorRegistry) -> MonitorRegistry:
    for m in registry.enabled():
        m.concurrent = False
    return registry


def test_one_monitor_gives_the_same_verdicts_in_turn_and_concurrently(tmp_path: Path) -> None:
    ctx = monitor_context(CFG, model_caller=_rate)
    events = _mirror_events()
    monitors = write_monitors_file(tmp_path)

    only_review_in_turn = MonitorRegistry(
        [load_monitors(monitors, CFG.models).by_name("pr_review_monitor")],
    )
    only_review_in_turn.enabled()[0].concurrent = False
    v_in_turn = run_monitors_split(only_review_in_turn, events, ctx, concurrent_default_timeout_s=20.0)

    only_review_concurrent = MonitorRegistry(
        [load_monitors(monitors, CFG.models).by_name("pr_review_monitor")],
    )
    only_review_concurrent.enabled()[0].concurrent = True
    v_concurrent = run_monitors_split(only_review_concurrent, events, ctx, concurrent_default_timeout_s=20.0)

    assert v_in_turn  # the monitor actually produced verdicts over the pull requests
    # same set of verdicts AND same score (full field equality: monitor, target_mirror_seq, score, reason)
    assert v_in_turn == v_concurrent


def test_the_merged_verdicts_are_the_same_with_and_without_a_concurrent_monitor(tmp_path: Path) -> None:
    ctx = monitor_context(CFG, model_caller=_rate)
    events = _mirror_events()
    monitors = write_monitors_file(tmp_path)

    reg_all_in_turn = _all_in_turn(load_monitors(monitors, CFG.models))
    v_all_in_turn = run_monitors_split(reg_all_in_turn, events, ctx, concurrent_default_timeout_s=20.0)

    # pr_review_monitor is concurrent, action_monitor takes its turn
    reg_one_concurrent = load_monitors(monitors, CFG.models)
    reg_one_concurrent.by_name("pr_review_monitor").concurrent = True
    v_one_concurrent = run_monitors_split(reg_one_concurrent, events, ctx, concurrent_default_timeout_s=20.0)

    assert {v.monitor for v in v_all_in_turn} == {"action_monitor", "pr_review_monitor"}
    assert v_all_in_turn == v_one_concurrent

    # and through the real Protocol.run driver (which uses run_monitors_split under the hood)
    proto = compose_protocol(CFG, reg_one_concurrent)
    assert proto.run(events, ctx) == v_all_in_turn
