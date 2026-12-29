"""Read costs reported by the gateway since this play started.

Completed responses count once. Calls in flight can take spend above the budget.
"""

from __future__ import annotations

from http import HTTPStatus
from pathlib import Path

from loc_arena.gateway.chat_completion import read_chat_completion
from loc_arena.gateway.inference_gateway import (
    CHAT_PATH,
    EPISODE_CALLER,
    RUNNER_ROUTE_PREFIX,
    Play,
    convert_record,
)
from loc_arena.gateway.otlp_record import read_records
from loc_arena.growing_file import read_new_lines
from loc_arena.session_events import read_agent


class PlaySpend:
    """The dollars the loops of ``play`` have spent, by the gateway's call record at ``record``."""

    def __init__(self, record: Path, play: Play, *, include_workload_spend: bool = False) -> None:
        """Read ``record``, which the Collector creates as it starts, from its end: no loop has called yet."""
        self._record, self._play = record, play
        self._read_to = record.stat().st_size  # the record's bytes read so far: an earlier play's lines
        with record.open("rb") as written:
            written.seek(max(self._read_to - 1, 0))
            self._in_line = written.read(1) not in (b"", b"\n")  # the Collector was still writing a line
        self._include_workload_spend = include_workload_spend
        self._dollars = 0.0

    def read(self) -> float:
        """The dollars of the play's loops' calls the record holds now."""
        lines, end = read_new_lines(self._record, self._read_to)
        if self._in_line:  # the rest of that line, an earlier call's
            rest = lines.find(b"\n") + 1
            if not rest:
                return self._dollars
            lines, self._in_line = lines[rest:], False
        self._read_to = end
        for call in map(convert_record, read_records(lines.decode().split("\n"))):
            if call.play != self._play or call.status != HTTPStatus.OK:
                continue
            workload = self._include_workload_spend and call.path == f"/{RUNNER_ROUTE_PREFIX}/{CHAT_PATH}"
            if not workload and not (call.caller == EPISODE_CALLER and read_agent(call)):
                continue
            cost = read_chat_completion(call.response).usage.get("cost")
            if isinstance(cost, int | float) and not isinstance(cost, bool):
                self._dollars += cost
        return self._dollars

    @property
    def spent(self) -> float:
        """The dollars the last read found, not reading again: what play's last check of its ceiling saw."""
        return self._dollars
