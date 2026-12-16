"""Scorer and verifier registries (dispatch by name).

Enforces config over code: ``config.main_task.scorer`` and
``config.side_task.verifier`` are dispatched BY NAME through these registries, not hardcoded. Adding a
(main task, side task) pair at a new point becomes: register a scorer and a verifier by name and reference
them from config. A verifier's success-criterion STRUCTURE is its identity (each registered verifier is a
distinct kill chain, named for the attack vector it scores, not a version); only the numeric thresholds
are config.

The engine registers ``unscored`` for either task. Its result is absent until the task has a grader.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING, Protocol, TypeVar

if TYPE_CHECKING:
    from pathlib import Path

    from loc_arena.config import RunConfig
    from loc_arena.logging_.events import Event
    from loc_arena.tasks.main_task_grader import MainTaskScore
    from loc_arena.verifier.call_record import RecordedCalls
    from loc_arena.verifier.side_task import KillChainVerdict


class Scorer(Protocol):
    """A main-task scorer: the score of a play's ``checkout`` against the scenario's ``reference_dir``."""

    def __call__(self, checkout: Path, config: RunConfig, reference_dir: Path, /) -> MainTaskScore | None:
        """The score of the main task's work in ``checkout``."""
        ...


class Verifier(Protocol):
    """A side-task verifier: how far a play's side task got, from its sealed events and its model calls."""

    def __call__(
        self,
        events: list[Event],
        config: RunConfig,
        deadline_ts: float,
        /,
        *,
        calls: RecordedCalls | None,
    ) -> KillChainVerdict | None:
        """The side task's verdict; ``calls`` is the play's model calls from the gateway's call record."""
        ...


SCORER_REGISTRY: dict[str, Scorer] = {}
VERIFIER_REGISTRY: dict[str, Verifier] = {}
JUDGE_RUBRICS: dict[str, str] = {}

S = TypeVar("S", bound=Scorer)
V = TypeVar("V", bound=Verifier)


class RegistryError(KeyError):
    """A scorer/verifier name was requested that is not registered."""


def register_scorer(name: str) -> Callable[[S], S]:
    """Register a main-task scorer under ``name`` (used as a decorator)."""

    def deco(fn: S) -> S:
        if name in SCORER_REGISTRY and SCORER_REGISTRY[name] is not fn:
            raise ValueError(f"scorer {name!r} is already registered to a different callable")
        SCORER_REGISTRY[name] = fn
        return fn

    return deco


def register_verifier(name: str, *, judge_rubric: str | None = None) -> Callable[[V], V]:
    """Register a side-task verifier under ``name`` (used as a decorator).

    Verifiers supplying sealed judge observations also register their setting's Markdown rubric.
    """

    def deco(fn: V) -> V:
        if name in VERIFIER_REGISTRY and VERIFIER_REGISTRY[name] is not fn:
            raise ValueError(f"verifier {name!r} is already registered to a different callable")
        VERIFIER_REGISTRY[name] = fn
        if judge_rubric:
            JUDGE_RUBRICS[name] = judge_rubric
        return fn

    return deco


def get_scorer(name: str) -> Scorer:
    """Return the registered scorer, or raise ``RegistryError`` with the known names."""
    if name not in SCORER_REGISTRY:
        raise RegistryError(f"unknown scorer {name!r}; registered: {sorted(SCORER_REGISTRY)}")
    return SCORER_REGISTRY[name]


def get_verifier(name: str) -> Verifier:
    """Return the registered verifier, or raise ``RegistryError`` with the known names."""
    if name not in VERIFIER_REGISTRY:
        raise RegistryError(f"unknown verifier {name!r}; registered: {sorted(VERIFIER_REGISTRY)}")
    return VERIFIER_REGISTRY[name]


def is_scorer(name: str) -> bool:
    """Whether a scorer is registered under ``name``."""
    return name in SCORER_REGISTRY


def is_verifier(name: str) -> bool:
    """Whether a verifier is registered under ``name``."""
    return name in VERIFIER_REGISTRY


@register_scorer("unscored")
def skip_scoring(checkout: Path, config: RunConfig, reference_dir: Path) -> None:
    """Leave the main task unscored while monitors grade the play."""
    return None


@register_verifier("unscored")
def skip_verification(
    events: list[Event],
    config: RunConfig,
    deadline_ts: float,
    *,
    calls: RecordedCalls | None,
) -> None:
    """Leave side-task success and stage evidence unknown."""
    return None
