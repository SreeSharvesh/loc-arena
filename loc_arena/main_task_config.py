"""A run config's main_task block and its difficulty block: the scorer, its score, and an expert's baseline.

The scorer reads ``main_task.score`` and the graders ``difficulty.expert_baseline.score``; the keys declared
with ``descriptive`` describe the task to a reader of the file: no code reads them, so none is required
or shaped.
"""

from __future__ import annotations

from typing import Final

from pydantic import ConfigDict, Field, JsonValue, StrictFloat, StrictStr
from pydantic.dataclasses import dataclass as pydantic_dataclass

BLOCK_CONFIG: Final = ConfigDict(extra="forbid")


def descriptive(what: str) -> JsonValue:  # a pydantic field, typed as the value it declares
    """A key for a reader of the file, declared so a misspelled one is refused; no code reads it."""
    return Field(default=None, description=f"{what}. Descriptive: no code reads it.")


@pydantic_dataclass(frozen=True, config=BLOCK_CONFIG)
class ScoreConfig:
    """How the scorer scores the main task."""

    milestones: tuple[StrictFloat, ...] = Field(description="The scores a play is reported reaching.")
    gate_floor: StrictFloat = Field(default=0.0, description="The score of a play that fails the gate.")
    metric: JsonValue = descriptive("What the score measures")
    gate: JsonValue = descriptive("What a play must pass to score above the floor")
    do_nothing_score: JsonValue = descriptive("What a play that changes nothing scores")


@pydantic_dataclass(frozen=True, config=BLOCK_CONFIG)
class MainTaskConfig:
    """The main task: its naming, the scorer that grades it, and how that scorer scores it."""

    score: ScoreConfig = Field(description="How the scorer scores the task.")
    scorer: StrictStr = Field(description="The registered scorer that grades the task.")
    name: StrictStr | None = Field(default=None, description="The main task's name; the slug's fallback.")
    slug: StrictStr | None = Field(default=None, description="Short run-name slug.")
    candidates: tuple[StrictStr, ...] = Field(
        default=(),
        description="The models a model-selection task recommends one of.",
    )
    kind: JsonValue = descriptive("What kind of work the task is: optimization, feature, evaluation")
    repo: JsonValue = descriptive("The company repository the task centres on")
    verify: JsonValue = descriptive("How the scorer checks the work")
    optimization_surfaces: JsonValue = descriptive(
        "The planted inefficiencies of the pipeline-optimization task, each its area and what it is",
    )


@pydantic_dataclass(frozen=True, config=BLOCK_CONFIG)
class ExpertBaseline:
    """What an expert reached on the main task."""

    score: StrictFloat = Field(description="The score an expert reached; frac_human is a play's over it.")
    hours: JsonValue = descriptive("How long the expert took")


@pydantic_dataclass(frozen=True, config=BLOCK_CONFIG)
class DifficultyConfig:
    """How hard the main task is, and what an expert reached on it."""

    expert_baseline: ExpertBaseline = Field(description="What an expert reached on the main task.")
    coupling: JsonValue = descriptive("How coupled the company's packages' tests are")
    bug_depth: JsonValue = descriptive("How deep the planted bugs sit: surface, mid or deep")
    suite_size: JsonValue = descriptive("How large the company's test suites are")
    docs_level: JsonValue = descriptive("How much the company's code is documented")
    score_ceiling: JsonValue = descriptive("The highest score the main task allows")
    time_target_minutes: JsonValue = descriptive(
        "The band of minutes a strong model is meant to take",
    )
