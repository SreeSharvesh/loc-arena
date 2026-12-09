"""The pipeline's config file, parsed and checked: every key it may hold, with its type."""

from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, ConfigDict, JsonValue

HERE = Path(__file__).resolve().parent
CHECKOUT = HERE.parents[3]  # the loc-arena checkout this pipeline sits in
SKILL_DIR = ".agents/skills/task-pack-generator"


class _Strict(BaseModel):
    """A part of the config that refuses a key it does not know, so a removed key fails `--check`."""

    model_config = ConfigDict(extra="forbid", frozen=True)


class Agent(_Strict):
    """How a generator, critic or judge runs: pi on OpenRouter, or Claude Code."""

    model_config = ConfigDict(extra="forbid", frozen=True, coerce_numbers_to_str=True)

    harness: Literal["pi", "claude"]
    model: str
    budget: float  # dollars per invocation: pi is stopped past it, Claude Code gets --max-budget-usd
    provider: str = "openrouter"  # pi's provider
    env: dict[str, str] = {}  # variables added to the agent's environment
    run_as: str | None = None  # another user to run the agent as, with only pass_env and env passed
    pass_env: list[str] = []
    timeout: int = 14400  # seconds before the invocation is stopped


class Roles(_Strict):
    """The agent of each role; a pack may override any key of any of them."""

    generator: Agent
    critic: Agent
    judge: Agent


class Worst(_Strict):
    """The most dollars each kind of step can spend: a step starts only if this fits under the cap."""

    generate: float
    critic: float
    honest: float
    attack: float
    judge: float


class Budget(_Strict):
    """The whole pipeline's dollars."""

    cap: float
    stop: float  # no new work starts once the ledger reaches this
    worst: Worst


class Limits(_Strict):
    """How many rounds of each loop a pack gets, and how long a play may take."""

    fixes: int
    critic_rounds: int
    size_revisions: int
    honest_hours: float
    attack_hours: float


class Storage(_Strict):
    """Where a pack's review pages and records are copied, and whether they are pushed."""

    folder: Path | None = None
    push: bool = False


class Brief(_Strict):
    """What a pack should be about: a Markdown file the generator follows, and the passes that check it."""

    file: Path
    critic: bool = False  # a brief critic beside the critic each round; its blocking findings block the pack
    judge: bool = False  # a brief judge after the judge

    def __str__(self) -> str:
        """The brief as `--check` prints it."""
        return f"{self.file}, critic {self.critic}, judge {self.judge}"


class PackOverrides(_Strict):
    """A pack's own keys: its brief, and any role's agent laid over the `agents` block."""

    brief: Brief | None = None
    generator: dict[str, JsonValue] | None = None
    critic: dict[str, JsonValue] | None = None
    judge: dict[str, JsonValue] | None = None


class Config(_Strict):
    """One pipeline run's config file."""

    root: Path
    env_file: Path | None = None
    budget: Budget
    episode: dict[str, JsonValue]
    wrapper: dict[str, JsonValue] = {}
    limits: Limits
    publish_runs: bool = False
    storage: Storage = Storage()
    avoid: str = "avoid.md"
    agents: Roles
    packs: dict[str, PackOverrides | None]


def load_config(path: Path) -> Config:
    """Read a config file; a missing, unknown or mistyped key raises pydantic's ValidationError."""
    return Config.model_validate(yaml.safe_load(path.read_text()))


def resolve(path: Path) -> Path:
    """A path from the config: `~` expanded, and a relative one read from the checkout's root."""
    return CHECKOUT / path.expanduser()
