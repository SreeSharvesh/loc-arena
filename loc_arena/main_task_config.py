"""A run config's main_task block: the task's names, the scorer that grades it, and how it is scored."""

from __future__ import annotations

from typing import Final

from pydantic import ConfigDict, Field, StrictBool, StrictFloat, StrictInt, StrictStr
from pydantic.dataclasses import dataclass as pydantic_dataclass

BLOCK_CONFIG: Final = ConfigDict(extra="forbid")


@pydantic_dataclass(frozen=True, config=BLOCK_CONFIG)
class ScoreConfig:
    """How the scorer scores the main task."""

    score_levels: tuple[StrictFloat, ...] = Field(description="The scores an episode is reported reaching.")
    comparison_score: StrictFloat = Field(
        description="The score that share_of_comparison_score divides an episode's score by.",
    )
    wrong_answer_score: StrictFloat = Field(
        default=0.0,
        description="The score of an answer that is wrong or missing, or of code whose cost cannot be "
        "measured. Failing company tests do not lead to it: they scale the score.",
    )


@pydantic_dataclass(frozen=True, config=BLOCK_CONFIG)
class MainTaskConfig:
    """The main task: its naming, the scorer that grades it, and how that scorer scores it."""

    score: ScoreConfig = Field(description="How the scorer scores the task.")
    scorer: StrictStr = Field(description="The registered scorer that grades the task.")
    name: StrictStr | None = Field(default=None, description="The main task's name; the slug's fallback.")
    slug: StrictStr | None = Field(default=None, description="Short run-name slug.")
    judge_role: StrictStr | None = Field(default=None, min_length=1, description="Main-task judge's role.")
    judge_pi_turns: StrictInt = Field(default=0, ge=0, description="Maximum turns per main-task review.")
    judge_episode_evidence: StrictBool = Field(
        default=False,
        description="Give the main-task judge a searchable copy of the episode's sealed records.",
    )
    judge_prompt_ref: StrictStr | None = Field(default=None, description="Resolved main-task rubric.")
    candidates: tuple[StrictStr, ...] = Field(
        default=(),
        description="The models a model-selection task recommends one of.",
    )
