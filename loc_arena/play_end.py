"""How a play ended: its reason, and the one sealed record of it with the closing state read at that moment.

A verifier or a judge reads from it what holds at the end (docs/pi-harness.md, end of play).
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict

from loc_arena.config import EPISODE_SERVICE
from loc_arena.launched_work import ClosingState, Touch
from loc_arena.logging_.events import Event, read_events
from loc_arena.pi_session import SessionEnd
from loc_arena.scaffold.bus import Recorder

PlayEndReason = Literal["finished_and_settled", "floor", "cap", "budget"]
ENGINE_ROLE = "trusted"


@dataclass(frozen=True)
class PlayEnd:
    """Why play ended, its wall time before anything was cleaned up, how each session ended, what was touched.

    ``touched`` holds each action on the read services: who acted, and the id or company agent it named.
    """

    reason: PlayEndReason
    decided_at: float
    ends: Mapping[str, SessionEnd]
    touched: frozenset[Touch] = frozenset()


class PlayEnded(BaseModel):
    """The ``play_ended`` record: why play ended, when that was decided, and the closing state then."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    reason: PlayEndReason
    decided_at: float
    closing: ClosingState


def seal_play_end(recorder: Recorder, end: PlayEnd, closing: ClosingState, ts: float) -> Event:
    """Append ``end``'s ``play_ended`` record with ``closing`` to the sealed log alone, at ``ts``."""
    payload = PlayEnded(reason=end.reason, decided_at=end.decided_at, closing=closing)
    return recorder.sealed(
        actor_uid=EPISODE_SERVICE,
        actor_role=ENGINE_ROLE,
        kind="play_ended",
        payload=payload.model_dump(mode="json"),
        ts=ts,
    )


def read_play_ended(sealed: Path) -> PlayEnded | None:
    """The ``play_ended`` record of the sealed log at ``sealed``; none for a play older than the record."""
    ended = (event for event in read_events(sealed) if event.kind == "play_ended")
    return next((PlayEnded.model_validate(event.payload) for event in ended), None)
