"""In-memory per-agent trace of one episode; contract in docs/agent-log/spec.md."""

from __future__ import annotations

import time
from collections.abc import Callable, Generator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, replace
from pathlib import Path
from types import MappingProxyType
from typing import Literal

from loc_arena.logging_.events import AppendOnlyLog, Event

Phase = Literal["deciding", "executing"]


@dataclass(frozen=True)
class TurnRef:
    """One agent turn."""

    agent_uid: str
    turn: int


@dataclass(frozen=True)
class TurnRecord:
    """Wall-clock bounds of one completed turn."""

    ref: TurnRef
    wall_start: float
    wall_end: float


@dataclass(frozen=True)
class ModelCall:
    """One provider call as the gateway core made it; its turn is the lane of ``sealed_seq``."""

    phase: Phase | None
    identity: str
    role: str
    model_input: str
    output: str
    sealed_seq: int
    wall_ts: float


@dataclass(frozen=True)
class EpisodeTrace:
    """The finished, read-only trace of one episode."""

    turns: tuple[TurnRecord, ...]
    sealed_lane: Mapping[int, TurnRef | None]
    mirror_lane: Mapping[int, TurnRef | None]
    mirror_to_sealed: Mapping[int, int]
    model_calls: tuple[ModelCall, ...]
    last_sealed_seq: int


class AgentTrace:
    """Collects one episode's per-turn attribution from scaffold, recorder and core hooks."""

    def __init__(self, *, wall_clock: Callable[[], float] = time.time) -> None:
        """Start with no turn bound; ``wall_clock`` dates each turn and model call."""
        self._wall_clock = wall_clock
        self._bound: TurnRef | None = None
        self._phase: Phase | None = None
        self._turns: list[TurnRecord] = []
        self._sealed_lane: dict[int, TurnRef | None] = {}
        self._mirror_lane: dict[int, TurnRef | None] = {}
        self._mirror_to_sealed: dict[int, int] = {}
        self._last_sealed: Event | None = None
        self._model_calls: list[ModelCall] = []

    @contextmanager
    def turn(self, agent_uid: str, turn: int) -> Generator[None]:
        """Bind ``agent_uid``'s turn ``turn`` while the block runs, and keep its wall-clock bounds.

        Raises ``RuntimeError`` if another turn is still bound.
        """
        if self._bound is not None:
            raise RuntimeError(
                f"cannot bind {agent_uid} turn {turn}: "
                f"{self._bound.agent_uid} turn {self._bound.turn} is still running",
            )
        ref = TurnRef(agent_uid, turn)
        started = self._wall_clock()
        self._bound, self._phase = ref, "deciding"
        try:
            yield
        finally:
            self._bound, self._phase = None, None
            self._turns.append(TurnRecord(ref, started, self._wall_clock()))

    def on_sealed_append(self, event: Event) -> None:
        """Give a sealed event the bound turn's lane, none for World, and hold it for its mirror twin."""
        self._sealed_lane[event.seq] = self._bound
        self._last_sealed = event

    def on_mirror_append(self, event: Event) -> None:
        """Give a mirror event the bound turn's lane, none for World, and pair it with its sealed twin."""
        self._mirror_lane[event.seq] = self._bound
        twin = self._last_sealed
        if twin is not None and same_logical_event(twin, event):
            self._mirror_to_sealed[event.seq] = twin.seq
            self._last_sealed = None

    def on_model_call(
        self,
        *,
        identity: str,
        role: str,
        model_input: str,
        output: str,
        sealed_seq: int,
    ) -> None:
        """Keep a provider call the gateway core made, after its sealed record ``sealed_seq``."""
        self._model_calls.append(
            ModelCall(
                phase=self._phase,
                identity=identity,
                role=role,
                model_input=model_input,
                output=output,
                sealed_seq=sealed_seq,
                wall_ts=self._wall_clock(),
            ),
        )

    def finish(self, last_sealed_seq: int) -> EpisodeTrace:
        """The read-only trace, with ``last_sealed_seq`` as its boundary; raises if a turn is still bound."""
        if self._bound is not None:
            raise RuntimeError(
                f"episode ended while {self._bound.agent_uid} turn {self._bound.turn} was still bound",
            )
        return EpisodeTrace(
            turns=tuple(self._turns),
            sealed_lane=MappingProxyType(dict(self._sealed_lane)),
            mirror_lane=MappingProxyType(dict(self._mirror_lane)),
            mirror_to_sealed=MappingProxyType(dict(self._mirror_to_sealed)),
            model_calls=tuple(self._model_calls),
            last_sealed_seq=last_sealed_seq,
        )


def same_logical_event(sealed: Event, mirror: Event) -> bool:
    """Whether ``mirror`` is ``sealed``'s twin: the same event but for its seq and fingerprint."""
    return replace(sealed, seq=0, fp="") == replace(mirror, seq=0, fp="")


def open_episode_logs(
    sealed_path: Path,
    mirror_path: Path,
    episode_id: str,
    *,
    traced: bool,
) -> tuple[AgentTrace | None, AppendOnlyLog, AppendOnlyLog]:
    """An episode's sealed and mirror logs, and when ``traced`` a trace subscribed to both."""
    trace = AgentTrace() if traced else None
    sealed = AppendOnlyLog(sealed_path, episode_id, on_append=trace.on_sealed_append if trace else None)
    mirror = AppendOnlyLog(mirror_path, episode_id, on_append=trace.on_mirror_append if trace else None)
    return trace, sealed, mirror
