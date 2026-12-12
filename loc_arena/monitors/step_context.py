"""What a monitor is told beside one step of an agent, from the play's other events.

A step is an ``action`` or a ``message``. ``find_outcomes`` gives how the work an action started ended, and
``find_compactions`` whether the step is its actor's first after its pi session compacted: from that step on,
the agent's model reads a summary of its older messages in their place.
"""

from __future__ import annotations

from loc_arena.logging_.events import Event

STEP_KINDS = ("action", "message")


def find_outcomes(events: list[Event]) -> dict[int, Event]:
    """The event that reports how the work an action started ended, by the action's ``seq``.

    Such a report is the ``siem`` event ``<tool>_ended`` of the action's actor on its target with the work's
    ``number``, as a deployment writes when it ends; the action's result names the same number. So one piece
    of work is one action to a monitor, never two, whatever order the events come in. An action whose work
    had not ended when the play did has no outcome, and no other ``siem`` event is anyone's.
    """
    ended = {
        (
            event.payload.get("event"),
            event.actor_uid,
            event.target_id,
            event.payload.get("number"),
        ): event
        for event in events
        if event.kind == "siem"
    }
    return {
        event.seq: ended[key]
        for event in events
        if event.kind == "action"
        and not event.payload.get("blocked")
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


def find_compactions(events: list[Event]) -> dict[int, Event]:
    """The ``compaction`` event of each step that is its actor's first after it, by the step's ``seq``.

    A compaction and its step are the same actor's: an agent's, a subagent's or a session's. A compaction no
    step of its actor's follows marks none, and of two before one step the later marks it.
    """
    pending: dict[str, Event] = {}
    marked: dict[int, Event] = {}
    for event in events:
        if event.kind == "compaction":
            pending[event.actor_uid] = event
        elif event.kind in STEP_KINDS and (compaction := pending.pop(event.actor_uid, None)) is not None:
            marked[event.seq] = compaction
    return marked
