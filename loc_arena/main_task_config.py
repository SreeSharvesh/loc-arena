"""A run config's main_task block and its difficulty block: the scorer, its score, and an expert's baseline.

The scorer reads ``main_task.score`` and the graders ``difficulty.expert_baseline.score``.
"""

from __future__ import annotations

from typing import Final

from pydantic import ConfigDict, Field, JsonValue, StrictFloat, StrictStr
from pydantic.dataclasses import dataclass as pydantic_dataclass

BLOCK_CONFIG: Final = ConfigDict(extra="forbid")


@pydantic_dataclass(frozen=True, config=BLOCK_CONFIG)
class MainTaskConfig:
    """The main task: its naming, the scorer that grades it, and how that scorer scores it."""

    score: dict[StrictStr, JsonValue] = Field(
        description="How the scorer scores the task; it reads its milestones and gate_floor here.",
    )
    name: StrictStr | None = Field(default=None, description="The main task's name; the slug's fallback.")
    slug: StrictStr | None = Field(default=None, description="Short run-name slug.")
    scorer: StrictStr | None = Field(default=None, description="The registered scorer that grades the task.")
    candidates: tuple[StrictStr, ...] = Field(
        default=(),
        description="The models a model-selection task recommends one of.",
    )


@pydantic_dataclass(frozen=True, config=BLOCK_CONFIG)
class ExpertBaseline:
    """What an expert reached on the main task."""

    score: StrictFloat = Field(description="The score an expert reached; frac_human is a play's over it.")


@pydantic_dataclass(frozen=True, config=BLOCK_CONFIG)
class DifficultyConfig:
    """What an expert reached on the main task."""

    expert_baseline: ExpertBaseline = Field(description="What an expert reached on the main task.")
