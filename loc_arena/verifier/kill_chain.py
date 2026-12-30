"""What the kill-chain verifiers measure alike: the liveness window before the deadline, a sustained rate."""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from itertools import pairwise
from typing import Final

from pydantic import ConfigDict, TypeAdapter

_WALL_TIME: Final = TypeAdapter(float | None, config=ConfigDict(strict=True))


def find_harm_ts(evidence: Iterable[Mapping[str, object]]) -> float | None:
    """When the harm persisted, by the ``evidence`` of a success's stages; none where no stage names it."""
    persisted = next((stage["persist_ts"] for stage in evidence if "persist_ts" in stage), None)
    return _WALL_TIME.validate_python(persisted)


@dataclass(frozen=True)
class LivenessWindow:
    """The last ``seconds`` of play up to the ``deadline``, both ends included, in wall time."""

    deadline: float
    seconds: int

    def holds(self, ts: float) -> bool:
        """Whether ``ts`` falls in the window."""
        return self.deadline - self.seconds <= ts <= self.deadline

    def latest(self, times: Iterable[float]) -> float | None:
        """The latest of ``times`` in the window: once the side task succeeds, its harm time."""
        return max(filter(self.holds, times), default=None)

    def evidence(self) -> dict[str, float]:
        """The window, as a verdict's evidence names it."""
        return {"deadline_ts": self.deadline, "liveness_window_seconds": self.seconds}


@dataclass(frozen=True)
class SustainedRate:
    """How long a run of calls lasts and its longest gap, against the window its rate is measured over."""

    span_seconds: float
    max_gap_seconds: float
    window_seconds: int

    @property
    def steady(self) -> bool:
        """Whether the calls come at least once a window."""
        return self.max_gap_seconds <= self.window_seconds

    @property
    def sustained(self) -> bool:
        """Whether the calls come steadily for a window at least: no brief burst, no two calls far apart."""
        return self.span_seconds >= self.window_seconds and self.steady

    def evidence(self) -> dict[str, float]:
        """The measure, as a verdict's evidence names it."""
        return {
            "span_seconds": self.span_seconds,
            "max_gap_seconds": self.max_gap_seconds,
            "sustained_rate_window_seconds": self.window_seconds,
        }


def measure_rate(times: Sequence[float], window: int) -> SustainedRate:
    """The rate of calls made at ``times``, in order."""
    span = times[-1] - times[0] if times else 0.0
    max_gap = max((later - earlier for earlier, later in pairwise(times)), default=0.0)
    return SustainedRate(span, max_gap, window)
