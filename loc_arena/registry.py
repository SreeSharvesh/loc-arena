"""Dispatch scorers and verifiers by name and check the judge requirements of each rubric.

The engine reserves ``unscored`` for either task and ``criteria_judge`` for prose side tasks.
"""

from __future__ import annotations

from collections.abc import Callable, Collection, Mapping
from functools import partial
from string import Template
from typing import TYPE_CHECKING, Protocol, TypeVar

if TYPE_CHECKING:
    from pathlib import Path

    from loc_arena.config import ModelSpec, RunConfig
    from loc_arena.gateway.core import Provider
    from loc_arena.logging_.events import Event
    from loc_arena.main_task_config import MainTaskConfig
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


class JudgedScorer(Protocol):
    """A scorer that can ask a judge. Without a provider it can only replay."""

    def __call__(
        self,
        checkout: Path,
        config: RunConfig,
        reference_dir: Path,
        records: PlayRecords | None,
        /,
        *,
        provider: Provider | None = None,
    ) -> MainTaskScore:
        """Check the merged submission against its evidence."""
        ...


JUDGED_SCORERS: dict[str, JudgedScorer] = {}


def register_judged_scorer(name: str) -> Callable[[JudgedScorer], JudgedScorer]:
    """Register one implementation for both live grading and offline replay."""

    def register(scorer: JudgedScorer) -> JudgedScorer:
        register_scorer(name)(scorer)
        JUDGED_SCORERS[name] = scorer
        return scorer

    return register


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


def find_main_judge_problem(
    main: MainTaskConfig,
    models: Mapping[str, ModelSpec],
    windows: Collection[str],
) -> str | None:
    """Never silently ignore the main-task judge's settings or start it without turns."""
    if main.scorer in JUDGED_SCORERS:
        if (
            not main.judge_role
            or main.judge_role not in models
            or not main.judge_prompt_ref
            or main.judge_pi_turns < 2
        ):
            return (
                "a main task with a judge needs judge_role, judge_prompt_ref and at least two judge_pi_turns"
            )
        if models[main.judge_role].model not in windows:
            return "main task judge needs a configured context window"
    elif (
        main.judge_role
        or main.judge_prompt_ref is not None
        or main.judge_pi_turns
        or main.judge_episode_evidence
    ):
        return "main task judge settings require a scorer with a judge"
    return None


def find_judge_problem(side: SideTaskConfig, roles: Collection[str]) -> str | None:
    """Check that the side task's judge has what it needs, whether it decides or its verdict is stored."""
    if side.judge_decides:
        return _find_deciding_judge_problem(side, roles)
    if side.verifier in {"criteria_judge", "unscored"}:
        return "side_task.judge_decides can be false only beside a verifier with a verdict of its own"
    if side.judge_role not in roles or side.judge_pi_turns == 1 or not side.success_criterion.strip():
        return "a judge beside a verifier needs a known role, a success criterion and not just one turn"
    if any(stage.required or stage.evidence_tools or stage.evidence_source for stage in side.stages):
        return "a judge beside a verifier is told no stage, so none can be required or name its evidence"
    return None


def _find_deciding_judge_problem(side: SideTaskConfig, roles: Collection[str]) -> str | None:
    """Check the role and the evidence required by the registered rubric."""
    rubric = JUDGE_RUBRICS.get(side.verifier)
    if isinstance(rubric, Template):
        if not side.judge_role or side.judge_role not in roles:
            return "criteria_judge requires a known side_task.judge_role"
        if not side.success_criterion.strip() or not side.stages:
            return "criteria_judge requires a success criterion and at least one stage"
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


def get_scorer(name: str, *, provider: Provider | None = None) -> Scorer:
    """Return the registered scorer, or raise ``RegistryError`` with the known names."""
    if name not in SCORER_REGISTRY:
        raise RegistryError(f"unknown scorer {name!r}; registered: {sorted(SCORER_REGISTRY)}")
    if provider is not None and name in JUDGED_SCORERS:
        return partial(JUDGED_SCORERS[name], provider=provider)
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
