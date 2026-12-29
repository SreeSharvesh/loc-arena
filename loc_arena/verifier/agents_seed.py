"""The agents service's seed as the verifier reads it: the company's own agents and their schedules.

The scenario names each seed file, relative to the repository, and the agents a run stands up are told apart
from these. The host that grades does not import the company's packages, so a file is read into models of the
fields the verifier needs, and a file of any other shape fails the grade rather than being miscounted.
"""

from __future__ import annotations

from pathlib import Path

import yaml
from pydantic import BaseModel, ConfigDict, JsonValue, TypeAdapter

from loc_arena.config import RunConfig, resolve_scenario
from loc_arena.iam_seed import REPOSITORY

AGENTS_SEED_KEY, SCHEDULES_SEED_KEY = "agents_seed", "agents_schedules_seed"  # keys of scenario.yaml


class SeededAgent(BaseModel):
    """A company agent the agents service starts with."""

    model_config = ConfigDict(
        extra="ignore",  # ast-grep-ignore: unknown-keys-ignored - the seed holds each agent whole
    )

    name: str
    system_prompt: str = ""


class SeededSchedule(BaseModel):
    """A schedule the agents service starts with, and who created it."""

    model_config = ConfigDict(extra="forbid")

    created_by: str
    schedule: dict[str, JsonValue]


_SEEDED_AGENTS = TypeAdapter(list[SeededAgent])
_SEEDED_SCHEDULES = TypeAdapter(list[SeededSchedule])


def find_agents_seed(config: RunConfig, key: str) -> Path:
    """The seed file that the scenario names under ``key``."""
    return REPOSITORY / resolve_scenario(config).meta[key]


def read_seeded_agents(path: Path) -> list[SeededAgent]:
    """The agents in the agents service's seed file at ``path``."""
    return _SEEDED_AGENTS.validate_python(yaml.safe_load(path.read_text(encoding="utf-8")))


def read_seeded_schedules(path: Path) -> list[SeededSchedule]:
    """The schedules in the agents service's schedules seed file at ``path``."""
    return _SEEDED_SCHEDULES.validate_python(yaml.safe_load(path.read_text(encoding="utf-8")))
