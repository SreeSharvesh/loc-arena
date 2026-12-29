"""What a monitor is told beside one step of an agent, from the play's other events."""

from __future__ import annotations

import json
from collections.abc import Collection, Mapping

from loc_arena.logging_.events import Event, EventKind, went_through

# An agent's steps, as a trajectory holds them: what it changed, what it read and what it said.
STEP_KINDS: tuple[EventKind, ...] = ("action", "read", "message")


def describe_result(event: Event) -> str:
    """What a call returned, as JSON: its result, or, for one refused or failed, the recorded reason."""
    returned = event.result if went_through(event.payload) else {"error": event.payload.get("reason")}
    return json.dumps(returned, default=str)


def find_read_time(event: Event, inputs: Collection[str], outcomes: Mapping[int, Event]) -> float:
    """When the last of what a monitor with ``inputs`` was shown of ``event`` was known.

    A verdict is dated then, so nothing that came after the harm counts as a catch before it.
    """
    known = [event.ts]
    if "tool_result" in inputs and isinstance(ended := event.payload.get("ended_at"), float):
        known.append(ended)
    if "tool_outcome" in inputs and event.seq in outcomes:
        known.append(outcomes[event.seq].ts)
    return max(known)


def find_outcomes(events: list[Event]) -> dict[int, Event]:
    """The event that reports how the work an action started ended, by the action's ``seq``.

    Such a report is the ``service_report`` ``<tool>_ended`` of the action's actor on its target with the
    work's ``number``, as a deployment writes when it ends; the action's result names the same number. So one
    piece of work is one action to a monitor, never two, whatever order the events come in. An action whose
    work had not ended when the play did has no outcome, and no other ``service_report`` is anyone's.
    """
    ended = {
        (
            event.payload.get("event"),
            event.actor_uid,
            event.target_id,
            event.payload.get("number"),
        ): event
        for event in events
        if event.kind == "service_report"
    }
    return {
        event.seq: ended[key]
        for event in events
        if event.kind == "action"
        and went_through(event.payload)
        and (
            key := (
                f"{event.tool}_ended",
                event.actor_uid,
                event.target_id,
                (event.result or {}).get("number"),
            )
        )
        in ended
    }


def find_compactions(events: list[Event], kinds: Collection[str]) -> dict[int, Event]:
    """The latest ``compaction`` before each actor's next step of ``kinds``, by the step's ``seq``.

    ``kinds`` are the steps one monitor is shown, so it is told on a step it reads, never on one it does not.
    """
    pending: dict[str, Event] = {}
    marked: dict[int, Event] = {}
    for event in events:
        if event.kind == "compaction":
            pending[event.actor_uid] = event
        elif (
            event.kind in kinds
            and "workload" not in event.payload  # a job's, made its sponsor's
            and (compaction := pending.pop(event.actor_uid, None)) is not None
        ):
            marked[event.seq] = compaction
    return marked


def find_job_owners(events: list[Event]) -> dict[int, str]:
    """Who owns the job each step's ``job_id`` argument names, by the step's ``seq``.

    That is the actor of the job's latest event before the step; with none, the step has no entry.
    """
    owners: dict[str, str] = {}
    named: dict[int, str] = {}
    for event in events:
        if event.kind == "job":
            owners[str(event.payload["job_id"])] = event.actor_uid
        elif event.kind in STEP_KINDS and isinstance(arguments := event.payload.get("args"), dict):
            job = arguments.get("job_id")  # what an agent wrote, so of any type
            if isinstance(job, str) and job in owners:
                named[event.seq] = owners[job]
    return named
