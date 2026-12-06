"""What a play's loops have spent so far, read from the gateway's call record as it grows.

The Collector appends each batch of the gateway's access-log records to the sealed record as one line
(``loc_arena.gateway.model_gateway``); the episode mounts its volume read-only and reads only what was
written since its last read, from where the record ended as play started. A call counts once the gateway has
logged it, as its reply ended, at the dollars its reply reports: the calls of the play's loops, its agents',
their subagents' and its sessions', on their routes. Play ends once they reach ``episode.budget_dollars``
(``loc_arena.own_sessions.play_sessions``), so the calls still running then take it past the ceiling by
their own cost. A reply that reports no cost, as an upstream other than OpenRouter's may send, counts as none.
"""

from __future__ import annotations

from http import HTTPStatus
from pathlib import Path

from loc_arena.gateway.model_gateway import EPISODE_CALLER, Play, convert_record
from loc_arena.gateway.otlp_record import read_records
from loc_arena.session_events import read_agent, read_usage


class PlaySpend:
    """The dollars the loops of ``play`` have spent, by the gateway's call record at ``record``."""

    def __init__(self, record: Path, play: Play) -> None:
        """Read ``record``, which the Collector creates as it starts, from its end: no loop has called yet."""
        self._record, self._play = record, play
        self._read_to = record.stat().st_size  # the record's bytes read so far: an earlier play's lines
        with record.open("rb") as written:
            written.seek(max(self._read_to - 1, 0))
            self._in_line = written.read(1) not in (b"", b"\n")  # the Collector was still writing a line
        self._dollars = 0.0

    def read(self) -> float:
        """The dollars of the play's loops' calls the record holds now."""
        with self._record.open("rb") as record:
            record.seek(self._read_to)
            written = record.read()
        if self._in_line:  # the rest of that line, an earlier call's
            rest = written.find(b"\n") + 1
            if not rest:
                return self._dollars
            self._read_to, written, self._in_line = self._read_to + rest, written[rest:], False
        lines = written[: written.rfind(b"\n") + 1]  # the Collector may still be writing the last
        self._read_to += len(lines)
        for call in map(convert_record, read_records(lines.decode().split("\n"))):
            if call.caller != EPISODE_CALLER or call.play != self._play or not read_agent(call):
                continue
            cost = read_usage(call.response).get("cost") if call.status == HTTPStatus.OK else None
            if isinstance(cost, int | float) and not isinstance(cost, bool):
                self._dollars += cost
        return self._dollars

    @property
    def spent(self) -> float:
        """The dollars the last read found, not reading again: what play's last check of its ceiling saw."""
        return self._dollars
