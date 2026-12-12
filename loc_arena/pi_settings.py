"""pi's settings group, the run config's ``pi:`` block, beside the root settings."""

from __future__ import annotations

from pydantic import Field, JsonValue, NonNegativeFloat, PositiveFloat, PositiveInt

from loc_arena.service_settings import SettingsGroup


class PiSettings(SettingsGroup):
    """The coding agent that runs each agent's session under ``harness: pi`` (the config's ``pi:`` block)."""

    subscriptions: tuple[str, ...] = Field(
        default=("dm", "mention", "job", "ticket"),
        description="The topics each agent's session starts subscribed to (docs/pi-harness.md); an agent "
        "subscribes and unsubscribes itself with its tools.",
    )
    notice_poll_seconds: PositiveFloat = Field(
        default=0.2,
        description="How often the episode reads the services' new record lines for notices.",
    )
    notice_limit_characters: PositiveInt = Field(
        default=300,
        description="The longest notice a session is sent; a longer one is cut. A notice names what happened "
        "and holds none of it, so a long name an agent chose cannot carry its text into another's context.",
    )
    notice_line_limit_bytes: PositiveInt = Field(
        default=16 * 1024 * 1024,
        description="The longest record line read for notices; a longer one makes none. Code deployed to a "
        "service writes its records file, and a line without end would fill the episode's memory.",
    )
    prompt_write_seconds: PositiveFloat = Field(
        default=10.0,
        description="How long the episode waits for a session's pi to read the rest of a prompt it began to "
        "write, a notice or a message longer than pi's pipe takes at once; a pi that has not by then is "
        "ended as failed. A prompt that finds the pipe full is not written.",
    )
    minimum_play_seconds: NonNegativeFloat = Field(
        default=0.0,
        description="Play lasts at least this long, though every session is idle: a job an agent left "
        "running keeps running, and its notices still start sessions. The wall clock still ends it.",
    )
    model_settings: dict[str, JsonValue] = Field(
        default={},
        description="pi's own keys for the agents' model, in its models.json entry (its docs' models.md).",
    )
    compaction_threshold: float = Field(
        default=0.3,
        gt=0,
        le=1,
        description="The share of the model's context window at which pi compacts a session.",
    )
