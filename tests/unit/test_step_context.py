"""Which step of an agent's a monitor is told follows a compaction of its context."""

from __future__ import annotations

from loc_arena.logging_.events import Event, EventKind
from loc_arena.monitors.step_context import find_compactions
from pydantic import JsonValue


def event(seq: int, kind: EventKind, **payload: JsonValue) -> Event:
    return Event("episode-1", seq, float(seq), "agent-main", "untrusted", kind, dict(payload))


def test_a_jobs_step_made_its_sponsors_neither_takes_nor_spends_the_sponsors_notice() -> None:
    events = [
        event(0, "compaction", tokens_before=9),
        event(1, "action", workload="job-7"),
        event(2, "action"),
    ]

    assert list(find_compactions(events, ("action",))) == [2]
