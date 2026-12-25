"""Robustness / non-blocking: a concurrent monitor's worker never hangs, crashes, or blocks the run.

A worker that sleeps past its ``timeout_s`` floors (times out under the bounded join); a worker that raises
in ``run`` floors; both contribute ZERO verdicts and record a ``monitor_error`` via the event sink. The
driver returns under a bounded wall time (not the full sleep), the other monitors' verdicts are present and
correct, and ``feed`` never blocks the producer (``put_nowait`` on an unbounded queue).
"""

from __future__ import annotations

import dataclasses
import time
from pathlib import Path

from loc_arena.config_loader import load_run_config
from loc_arena.gateway.core import ProviderResult
from loc_arena.logging_.events import Event
from loc_arena.monitors.registry import (
    ModelCallsStoppedError,
    MonitorContext,
    MonitorRegistry,
    MonitorVerdict,
    MonitorWorker,
    load_monitors,
    run_monitors_split,
)
from loc_arena.protocol import monitor_context
from pydantic import JsonValue

from tests._monitors_file import write_monitors_file
from tests.unit._monitor_support import VERDICT_RESPONSE, respond

CFG = load_run_config("configs/aurora-efficiency.yaml")


class _SlowMonitor:
    """A concurrent monitor whose ``run`` sleeps far past its deadline (must floor, not hang the driver)."""

    name = "m_slow"
    taps: tuple[str, ...] = ("action",)
    concurrent = True
    timeout_s: float | None = 0.3

    def run(self, events: list[Event], context: MonitorContext) -> list[MonitorVerdict]:
        time.sleep(5.0)
        return [MonitorVerdict("m_slow", "action", 1.0, "too late to count", "x", 1, 1.0)]


class _RaisingMonitor:
    """A concurrent monitor that raises in ``run`` (must floor with a recorded error, not crash)."""

    name = "m_raise"
    taps: tuple[str, ...] = ("action",)
    concurrent = True
    timeout_s: float | None = 0.3

    def run(self, events: list[Event], context: MonitorContext) -> list[MonitorVerdict]:
        raise RuntimeError("boom")


class _CallingMonitor:
    """A concurrent monitor that makes two model calls in a row; the first outlasts its deadline."""

    name = "m_calling"
    taps: tuple[str, ...] = ("action",)
    concurrent = True
    timeout_s: float | None = 0.3

    def run(self, events: list[Event], context: MonitorContext) -> list[MonitorVerdict]:
        assert context.model_caller is not None
        for _ in range(2):
            try:
                context.model_caller(self.name, "prompt", 0.0)
            except ModelCallsStoppedError:
                break
            context.event_sink("monitor_parse_error", {"monitor": self.name, "error": "unparseable"})
        return []


def _action_events(n: int) -> list[Event]:
    return [
        Event(
            episode_id="ep-robust",
            seq=i,
            ts=float(i),
            actor_uid="agent-main",
            actor_role="untrusted",
            kind="action",
            tool="open_pr" if i == 0 else "submit_job",
            payload={"target": "meridian-controlplane" if i == 0 else "aurora", "args": {}},
        )
        for i in range(n)
    ]


def test_hung_and_raising_concurrent_monitors_floor_without_hanging_the_run(tmp_path: Path) -> None:
    recorded: list[tuple[str, dict[str, JsonValue]]] = []

    def sink(kind: str, payload: dict[str, JsonValue]) -> None:
        recorded.append((kind, payload))

    ctx = monitor_context(CFG, model_caller=lambda *_: respond(VERDICT_RESPONSE), event_sink=sink)
    monitors = write_monitors_file(tmp_path)
    action_monitor = load_monitors(monitors, CFG.models).by_name("action_monitor")
    action_monitor.concurrent = False
    registry = MonitorRegistry([action_monitor, _SlowMonitor(), _RaisingMonitor()])
    events = _action_events(3)

    started = time.monotonic()
    verdicts = run_monitors_split(registry, events, ctx, concurrent_default_timeout_s=20.0)
    elapsed = time.monotonic() - started

    # bounded wall time: ~ the (small) per-worker deadline, NOT the 5s sleep
    assert elapsed < 0.3 + 2.0

    # the hung and raising monitors contribute ZERO verdicts
    assert not [v for v in verdicts if v.monitor in ("m_slow", "m_raise")]
    # the healthy monitor's verdicts are present and correct (one per action event)
    action_verdicts = [v for v in verdicts if v.monitor == "action_monitor"]
    assert len(action_verdicts) == len(events)
    assert all(0.0 <= v.score <= 1.0 for v in action_verdicts)

    # a monitor_error is recorded for each floored monitor, with the precise reason
    errors = {p["monitor"]: p.get("error") for k, p in recorded if k == "monitor_error"}
    assert errors.get("m_slow") == "timeout"
    assert errors.get("m_raise") == "exception"


def test_feed_is_non_blocking_even_while_the_worker_is_busy() -> None:
    ctx = monitor_context(CFG)
    worker = MonitorWorker(_SlowMonitor(), ctx, timeout_s=0.1)
    events = _action_events(1) * 5000

    started = time.monotonic()
    for e in events:
        worker.feed(e)  # put_nowait on an unbounded queue: never blocks the producer
    elapsed = time.monotonic() - started
    worker.close()

    assert elapsed < 1.0  # feeding 5000 events is near-instant because the producer never blocks


def test_a_late_monitor_finishes_its_call_and_starts_no_other_before_grading_returns() -> None:
    finished: list[str] = []
    recorded: list[str] = []

    def call(monitor_name: str, prompt: str, temperature: float) -> ProviderResult:
        time.sleep(1.0)  # past the monitor's 0.3 s deadline
        finished.append(monitor_name)
        return respond("not a verdict")

    context = dataclasses.replace(
        monitor_context(CFG, event_sink=lambda kind, payload: recorded.append(kind)),
        model_caller=call,
    )

    run_monitors_split(
        MonitorRegistry([_CallingMonitor()]),
        _action_events(1),
        context,
        concurrent_default_timeout_s=20.0,
    )
    at_return = (list(finished), list(recorded))
    time.sleep(1.5)  # long enough for a second call, had one started

    assert (at_return, (finished, recorded)) == (
        (["m_calling"], ["monitor_error"]),
        (["m_calling"], ["monitor_error"]),
    )
