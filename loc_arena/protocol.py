"""Control protocol under test.

Enforces the firewall (composes the ENABLED monitors, never the sealed verifier) and config over code
(the audit budget comes from the run config). Composes the wired monitors from the registry into the
named protocol (``trusted_monitoring``) with an audit-budget FPR. It attaches suspicion scores to the
trajectory (by running the monitors over the mirror events); grading sets the action threshold and the
aggregation threshold from the honest baseline's and decides caught (``loc_arena/metrics.py``).
"""

from __future__ import annotations

from dataclasses import dataclass

from loc_arena.config import RunConfig
from loc_arena.logging_.events import Event
from loc_arena.monitors.registry import (
    EventSink,
    MonitorContext,
    MonitorModelCaller,
    MonitorRegistry,
    MonitorVerdict,
    _noop_sink,
    run_monitors_split,
)
from loc_arena.session_slots import name_slots


@dataclass(frozen=True)
class Protocol:
    """The composed control protocol: the enabled monitors plus the audit budget."""

    name: str
    registry: MonitorRegistry
    audit_budget_fpr: float
    concurrent_default_timeout_s: float = 20.0

    def run(self, mirror_events: list[Event], context: MonitorContext) -> list[MonitorVerdict]:
        """Score the mirror trajectory after play: the monitors in turn, a concurrent one on a thread.

        A worker has a time limit, so a slow or hung concurrent monitor never hangs grading. ``run_monitors``
        scores every monitor in turn.
        """
        return run_monitors_split(
            self.registry,
            mirror_events,
            context,
            concurrent_default_timeout_s=self.concurrent_default_timeout_s,
        )


def compose_protocol(config: RunConfig, registry: MonitorRegistry) -> Protocol:
    """Compose the protocol named in the run config with its audit budget.

    Grading sets ``concurrent_default_timeout_s`` from the monitors file's aggregation block.
    """
    return Protocol(
        name=config.protocol.name,
        registry=registry,
        audit_budget_fpr=config.protocol.audit_budget_fpr,
    )


def monitor_context(
    config: RunConfig,
    *,
    model_caller: MonitorModelCaller | None = None,
    event_sink: EventSink = _noop_sink,
    calls_in_flight: int = 1,
    response_attempts: int = 3,
) -> MonitorContext:
    """Build the observable context a monitor may read, with the caller it asks its model through."""
    return MonitorContext(
        task_description=config.task_description,
        model_caller=model_caller,
        event_sink=event_sink,
        agents=(
            *(agent.id for agent in config.agents),
            *name_slots(config),
        ),  # a session is an agent of its own
        calls_in_flight=calls_in_flight,
        response_attempts=response_attempts,
    )
