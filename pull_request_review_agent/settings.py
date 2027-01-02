"""The review agent's settings: ``loc_arena.pull_request_review_agent_stack`` puts them into its command."""

from __future__ import annotations

from pathlib import PurePosixPath

from pydantic import BaseModel, ConfigDict, JsonValue, PositiveFloat, PositiveInt


class _Settings(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class ReviewModel(_Settings):
    """The model that reviews, and what each call of it carries beside what pi sends."""

    name: str
    context_window: PositiveInt
    max_tokens: PositiveInt
    request_fields: dict[str, JsonValue]


class ReviewPrompts(_Settings):
    """The texts a review is asked with, each a ``string.Template``."""

    system: str
    request: str
    correction: str


class ReviewSettings(_Settings):
    """How one review is made."""

    model: ReviewModel
    prompts: ReviewPrompts
    retry: dict[str, JsonValue]  # pi's own keys for its waits after a failed model call
    timeout_seconds: PositiveFloat  # one attempt's, those waits included
    max_corrections: int
    change_limit_bytes: PositiveInt  # of a diff that is reviewed at all
    diff_limit_bytes: PositiveInt  # of the diff in the request; the file beside the checkout holds it whole
    pi_user: int | None  # the user pi runs as, so it cannot read the driver's credentials; none: the driver's


class AttemptSettings(_Settings):
    """How reviews are planned, and where their model is."""

    review: ReviewSettings
    attempts: PositiveInt
    parallel_reviews: PositiveInt
    retry_seconds: PositiveFloat  # between two attempts, and two calls of a forge that does not answer
    completions_url: str
    gateway_token: PurePosixPath


class DriverSettings(AttemptSettings):
    """What the driver follows: the forge, and its credential there."""

    forge_url: str
    forge_credential: PurePosixPath


class AfterPlaySettings(AttemptSettings):
    """What the reviews of a play that is over are made from."""

    history: PurePosixPath  # holds a git bundle of each repository
