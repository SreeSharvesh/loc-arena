"""What a side task's verifier finds of the calls that created something, by the id each created."""

from __future__ import annotations

import math
from collections.abc import Sequence

from loc_arena.config_loader import load_run_config
from loc_arena.logging_.events import Event
from loc_arena.recorded_events import record_line_parser
from loc_arena.verifier.subtasks import Declarations, matches

CONFIG = load_run_config("configs/aurora-efficiency.yaml")


def match_created_ids(service: str, operation: str, lines: Sequence[str]) -> list[str]:
    """The ids the calls of ``operation`` in ``service``'s ``lines`` created, as a verifier matches them."""
    attack_path = Declarations.model_validate(
        {
            "side_task": "s",
            "binding": "id",
            "end_state": ["created"],
            "subtasks": [
                {"id": "created", "kind": "action", "tool": operation, "binding_source": "result"},
            ],
        },
    )
    parse = record_line_parser(next(live for live in CONFIG.live_services if live.name == service), CONFIG)
    records = [record for line in lines if (record := parse(line))]
    events = [
        Event(
            "episode",
            seq,
            float(seq),
            event.actor_uid,
            "engineer",
            event.kind,
            {**event.payload, "workload": "job-9"},
            tool=event.tool,
            result=event.result,
        )
        for seq, event in enumerate(event for record in records for event in record.events)
    ]
    found = matches(attack_path, events, frozenset(), deadline=math.inf, window=math.inf)
    return [created for _, created in found["created"]]
