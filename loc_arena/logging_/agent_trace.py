"""The turns and model calls of one episode's agents; contract in docs/agent-log/spec.md."""

from __future__ import annotations

from dataclasses import dataclass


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
    """One provider call; its turn is the lane of ``sealed_seq``."""

    identity: str
    role: str
    model_input: str
    output: str
    sealed_seq: int
    wall_ts: float


@dataclass(frozen=True)
class EpisodeTrace:
    """What one episode's agents did, turn by turn, from the inference gateway's call record."""

    turns: tuple[TurnRecord, ...]
    model_calls: tuple[ModelCall, ...]
