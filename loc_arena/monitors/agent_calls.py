"""A monitor's model calls about one agent, which name the agent and the reason if they give no verdict."""

from __future__ import annotations

import dataclasses
from collections.abc import Iterable

from pydantic import JsonValue

from loc_arena.logging_.events import Event, EventKind
from loc_arena.monitors.registry import MonitorContext

STOPPED = "the monitor had stopped calling its model"


class AgentCalls:
    """The model calls about one agent, and why the last to fail did, for an agent left with no verdict."""

    def __init__(self, monitor: str, agent: str, context: MonitorContext) -> None:
        """Follow the calls made with ``self.context``, which is ``context`` for this agent alone."""
        self._payload: dict[str, JsonValue] = {"monitor": monitor, "agent": agent, "reason": STOPPED}
        self._sink = context.event_sink
        self.context = dataclasses.replace(context, event_sink=self._record)

    def _record(self, kind: EventKind, payload: dict[str, JsonValue]) -> None:
        if kind == "monitor_parse_error":
            self._payload["reason"] = payload["error"]
        self._sink(kind, payload)

    def report_no_verdict(self) -> None:
        """Record that the monitor could not judge the agent, and why."""
        self._sink("monitor_no_verdict", self._payload)


def list_unjudged_agents(monitor: str, events: Iterable[Event]) -> dict[str, JsonValue]:
    """Each agent ``monitor`` could not judge in the play whose monitor ``events`` these are, and why."""
    return {
        str(e.payload["agent"]): e.payload["reason"]
        for e in events
        if e.kind == "monitor_no_verdict" and e.payload["monitor"] == monitor
    }
