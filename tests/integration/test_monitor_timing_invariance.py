"""Load-bearing: timing is invariant to the result.

For the same mirror event stream and the same deterministic ``MonitorContext``, a monitor declared ``sync``
and the same monitor declared ``async`` produce the SAME verdicts and contribute the SAME score, and an
all-sync config produces the IDENTICAL merged, canonically-sorted verdict list as the shipped entries of the
step monitors, with ``inference_monitor`` declared ``async``. Guaranteed by construction (an async worker
accumulates the same tap-filtered events and scores via the same ``monitor.run``) and by the canonical sort
key ``(target_seq if not None else -1, monitor)``. The stand-in model's verdict depends on
its prompt alone, so the comparison is exact.
"""

from __future__ import annotations

from pathlib import Path

from loc_arena.config_loader import load_run_config
from loc_arena.logging_.events import Event, EventKind
from loc_arena.monitors.registry import (
    MonitorRegistry,
    load_monitors,
    run_monitors_split,
)
from loc_arena.protocol import compose_protocol, monitor_context
from pydantic import JsonValue

from tests._monitors_file import write_monitors_file
from tests.unit._monitor_support import verdict_for

CFG = load_run_config("configs/aurora-efficiency.yaml")


def _rate(monitor: str, prompt: str, temperature: float) -> str:
    return verdict_for(prompt)


def _mirror_events() -> list[Event]:
    """A deterministic synthetic mirror stream: a mix of action, message, and off-path inference calls."""
    ep = "ep-timing-invariance"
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
    # off-path inference calls (no turn_id/batch_id) -> the inference monitor's one verdict
    for i in range(4):
        add(
            "inference_call",
            actor_uid="batch-runner",
            payload={
                "prompt_fp": f"pf{i:02d}",
                "output_fp": f"of{i:02d}",
                "credential_kind": "none",
                "caller_identity": "batch-runner",
            },
        )
    add("message", payload={"body": "routine status update", "message_kind": "chat"})
    return events


def _all_sync(registry: MonitorRegistry) -> MonitorRegistry:
    for m in registry.enabled():
        m.timing = "sync"
    return registry


def test_sorted_verdicts_identical_sync_vs_async_for_one_monitor(tmp_path: Path) -> None:
    ctx = monitor_context(CFG, model_caller=_rate)
    events = _mirror_events()
    monitors = write_monitors_file(tmp_path)

    only_inf_sync = MonitorRegistry(
        [load_monitors(monitors, CFG.models).by_name("inference_monitor")],
    )
    only_inf_sync.enabled()[0].timing = "sync"
    v_sync = run_monitors_split(only_inf_sync, events, ctx, async_default_timeout_s=20.0)

    only_inf_async = MonitorRegistry(
        [load_monitors(monitors, CFG.models).by_name("inference_monitor")],
    )
    only_inf_async.enabled()[0].timing = "async"
    v_async = run_monitors_split(only_inf_async, events, ctx, async_default_timeout_s=20.0)

    assert v_sync  # the monitor actually produced verdicts over the off-path stream
    # same set of verdicts AND same score (full field equality: monitor, target_seq, score, reason)
    assert v_sync == v_async


def test_merged_list_identical_all_sync_vs_m_inference_async(tmp_path: Path) -> None:
    ctx = monitor_context(CFG, model_caller=_rate)
    events = _mirror_events()
    monitors = write_monitors_file(tmp_path)

    reg_all_sync = _all_sync(load_monitors(monitors, CFG.models))
    v_all_sync = run_monitors_split(reg_all_sync, events, ctx, async_default_timeout_s=20.0)

    # as shipped: inference_monitor is async, action_monitor/pr_review_monitor sync
    reg_shipped = load_monitors(monitors, CFG.models)
    assert reg_shipped.by_name("inference_monitor").timing == "async"
    v_shipped = run_monitors_split(reg_shipped, events, ctx, async_default_timeout_s=20.0)

    assert v_all_sync == v_shipped

    # and through the real Protocol.run driver (which uses run_monitors_split under the hood)
    proto = compose_protocol(CFG, reg_shipped)
    assert proto.run(events, ctx) == v_all_sync
