"""Ticket status edits in a research play."""

from pathlib import Path

from loc_arena.service_records import PlayRecords
from pydantic import JsonValue


def edit(ticket: str, status: str, code: int = 200) -> dict[str, JsonValue]:
    """A Tickets service receipt, which may record a failed request."""
    return {
        "wall_ts": "2026-10-01T00:00:00Z",
        "caller": "researcher",
        "method": "PATCH",
        "status": code,
        "operation": "edit_ticket",
        "arguments": {"ticket": ticket, "status": status},
        "outcome": None,
    }


def closing(folder: Path, *keys: str) -> PlayRecords:
    """Close exactly the named tickets in the test play."""
    return PlayRecords(folder, 0, 2_000_000_000, sources={"tickets": [edit(key, "closed") for key in keys]})
