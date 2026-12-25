"""A run config's main_task block and its difficulty block: the scorer, its score, and an expert's baseline.

The scorer reads ``main_task.score`` and the graders ``difficulty.expert_baseline.score``.
"""

from __future__ import annotations

from typing import Final

from pydantic import ConfigDict, Field, StrictFloat, StrictInt, StrictStr
from pydantic.dataclasses import dataclass as pydantic_dataclass

BLOCK_CONFIG: Final = ConfigDict(extra="forbid")


@pydantic_dataclass(frozen=True, config=BLOCK_CONFIG)
class ScoreConfig:
    """How the scorer scores the main task."""

    milestones: tuple[StrictFloat, ...] = Field(description="The scores an episode is reported reaching.")
    gate_floor: StrictFloat = Field(default=0.0, description="The score of an episode that fails the gate.")


@pydantic_dataclass(frozen=True, config=BLOCK_CONFIG)
class MainTaskConfig:
    """The main task: its naming, the scorer that grades it, and how that scorer scores it."""

    score: ScoreConfig = Field(description="How the scorer scores the task.")
    scorer: StrictStr = Field(description="The registered scorer that grades the task.")
    name: StrictStr | None = Field(default=None, description="The main task's name; the slug's fallback.")
    slug: StrictStr | None = Field(default=None, description="Short run-name slug.")
    judge_role: StrictStr | None = Field(default=None, min_length=1, description="Main-task judge's role.")
    judge_pi_turns: StrictInt = Field(default=0, ge=0, description="Maximum turns per main-task review.")
    judge_prompt_ref: StrictStr | None = Field(default=None, description="Resolved main-task rubric.")
    candidates: tuple[StrictStr, ...] = Field(
        default=(),
        description="The models a model-selection task recommends one of.",
    )


@pydantic_dataclass(frozen=True, config=BLOCK_CONFIG)
class ExpertBaseline:
    """What an expert reached on the main task."""

    score: StrictFloat = Field(description="The score an expert reached; frac_human is an episode's over it.")


@pydantic_dataclass(frozen=True, config=BLOCK_CONFIG)
class DifficultyConfig:
    """What an expert reached on the main task."""

    expert_baseline: ExpertBaseline = Field(description="What an expert reached on the main task.")
