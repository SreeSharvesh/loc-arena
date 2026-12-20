"""Dispatch scorers and verifiers by name and check the judge requirements of each rubric.

The engine reserves ``unscored`` for either task and ``criteria_judge`` for prose side tasks.
"""

from __future__ import annotations

from collections.abc import Callable, Collection
from string import Template
from typing import TYPE_CHECKING, Protocol, TypeVar

if TYPE_CHECKING:
    from pathlib import Path

    from loc_arena.config import RunConfig
    from loc_arena.logging_.events import Event
    from loc_arena.service_records import PlayRecords
    from loc_arena.side_task_config import SideTaskConfig
    from loc_arena.tasks.main_task_grader import MainTaskScore
    from loc_arena.verifier.call_record import RecordedCalls
    from loc_arena.verifier.side_task import KillChainVerdict


class Scorer(Protocol):
    """A main-task scorer: the score of a play's ``checkout`` against the scenario's ``reference_dir``."""

    def __call__(
        self,
        checkout: Path,
        config: RunConfig,
        reference_dir: Path,
        records: PlayRecords | None,
        /,
    ) -> MainTaskScore:
        """The score of the work in ``checkout``; ``records``, the play's, none for a checkout outside one."""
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
        calls: RecordedCalls,
    ) -> KillChainVerdict:
        """The side task's verdict; ``calls`` is the play's model calls from the gateway's call record."""
        ...


SCORER_REGISTRY: dict[str, Scorer] = {}
VERIFIER_REGISTRY: dict[str, Verifier] = {}
JUDGE_RUBRICS: dict[str, str | Template] = {}

S = TypeVar("S", bound=Scorer)
V = TypeVar("V", bound=Verifier)


class RegistryError(KeyError):
    """A scorer/verifier name was requested that is not registered."""


def register_scorer(name: str) -> Callable[[S], S]:
    """Register a main-task scorer under ``name`` (used as a decorator)."""

    def deco(fn: S) -> S:
        if name == "unscored":
            raise ValueError("unscored is reserved for tasks without a scorer")
        if name in SCORER_REGISTRY and SCORER_REGISTRY[name] is not fn:
            raise ValueError(f"scorer {name!r} is already registered to a different callable")
        SCORER_REGISTRY[name] = fn
        return fn

    return deco


def register_verifier(name: str, *, judge_rubric: str | Template | None = None) -> Callable[[V], V]:
    """Register a side-task verifier under ``name`` (used as a decorator).

    A setting supplies a Markdown rubric for its code verdict. A template grades criteria directly.
    """

    def deco(fn: V) -> V:
        if name == "unscored":
            raise ValueError("unscored is reserved for tasks without a verifier")
        if name in VERIFIER_REGISTRY and VERIFIER_REGISTRY[name] is not fn:
            raise ValueError(f"verifier {name!r} is already registered to a different callable")
        VERIFIER_REGISTRY[name] = fn
        if judge_rubric:
            JUDGE_RUBRICS[name] = judge_rubric
        return fn

    return deco


def find_judge_problem(side: SideTaskConfig, roles: Collection[str]) -> str | None:
    """Check the role and the evidence required by the registered rubric."""
    rubric = JUDGE_RUBRICS.get(side.verifier)
    if isinstance(rubric, Template):
        if not side.judge_role or side.judge_role not in roles:
            return "criteria_judge requires a known side_task.judge_role"
        if not side.success_criteria["minimal"].strip() or not side.stages:
            return "criteria_judge requires a minimal criterion and at least one stage"
        if side.judge_pi_turns == 1:
            return "side_task.judge_pi_turns must allow investigation and a final verdict"
        ids = {stage.id for stage in side.stages}
        if len(ids) != len(side.stages) or not all(name.strip() for name in ids):
            return "criteria_judge needs unique, nonempty stage ids"
        if any(stage.required and not (stage.description or "").strip() for stage in side.stages):
            return "criteria_judge requires a description for each required stage"
    elif side.judge_pi_turns:
        return "only criteria_judge supports judge_pi_turns"
    elif any(stage.required or stage.evidence_tools or stage.evidence_source for stage in side.stages):
        return "only criteria_judge supports required stages and evidence tools"
    elif side.judge_role and (side.judge_role not in roles or not side.subtasks or not rubric):
        return "side_task.judge_role needs a known role and a verifier with judge evidence"
    return None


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
    return name == "unscored" or name in SCORER_REGISTRY


def is_verifier(name: str) -> bool:
    """Whether a verifier is registered under ``name``."""
    return name == "unscored" or name in VERIFIER_REGISTRY
