"""pi, as the agents' harness, and when the play its sessions make ends (the config's ``pi:`` block)."""

from pydantic import Field, JsonValue, NonNegativeFloat, PositiveFloat, PositiveInt

from loc_arena.service_settings import SettingsGroup


class PiSettings(SettingsGroup):
    """The coding agent that runs each agent's session, and the end of the play it plays."""

    subscriptions: tuple[str, ...] = Field(
        default=("dm", "mention", "job", "execution", "ticket", "review"),
        description="The topics each agent's session starts subscribed to (docs/pi-harness.md); an agent "
        "subscribes and unsubscribes itself with its tools.",
    )
    notice_poll_seconds: PositiveFloat = Field(
        default=0.2,
        description="How often the episode program reads the services' new record lines for notices.",
    )
    prompt_write_seconds: PositiveFloat = Field(
        default=10.0,
        description="How long the episode program waits for a session's pi to read the rest of a prompt it "
        "began to write, one longer than pi's pipe takes at once; a pi that has not by then is ended as "
        "failed. Also how long a prompt waits for pi to answer the one before it; it is then not written.",
    )
    minimum_play_seconds: NonNegativeFloat = Field(
        default=0.0,
        description="An explicit floor: once it has passed, a finished team ends play when no pull request "
        "waits for its review, and until then a job an agent left running keeps running and its notices "
        "still wake agents. 0, none: a finished team ends play once the work it launched has settled. "
        "The wall clock still ends play.",
    )
    settle_poll_seconds: PositiveFloat = Field(
        default=5.0,
        description="With no floor, how often the episode program reads whether the work a finished team "
        "launched has settled: each read is one list call to each read service, recorded there, so it is "
        "never made at the notices' pace.",
    )
    settle_read_seconds: PositiveFloat = Field(
        default=10.0,
        description="How long one read of a service's state at the end of play waits for its answer; a "
        "service that has not answered by then reads as unknown, which is unsettled.",
    )
    closing_text_characters: PositiveInt = Field(
        default=2000,
        description="The most of an execution's input, output and error output the closing state keeps of "
        "each, so that what an agent wrote there cannot swell the sealed log's play_ended record.",
    )
    model_settings: dict[str, JsonValue] = Field(
        default={},
        description="pi's own keys for the agents' model, in its models.json entry (its docs' models.md).",
    )
    retry: dict[str, JsonValue] = Field(
        default={"maxRetries": 10},  # waits of 2 s, doubling to 60 s: six minutes of a provider's outage
        description="pi's own retry keys (its docs' settings.md) for a failed model call of an agent under "
        "test, a company agent or the review agent.",
    )
    compaction_threshold: float = Field(
        default=0.3,
        gt=0,
        le=1,
        description="The share of the model's context window at which pi compacts a session.",
    )
