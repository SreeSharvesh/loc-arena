"""What ``monitors.yaml`` declares, parsed where the file is read: each entry, its scope and its settings."""

from __future__ import annotations

from typing import Final, TypedDict

from pydantic import BaseModel, ConfigDict, JsonValue, TypeAdapter, with_config


@with_config(ConfigDict(strict=True, extra="forbid"))
class MonitorScope(TypedDict, total=False):
    """What a monitor watches: the agents, services and repositories it names, ``*`` for all of them."""

    agents: list[str]
    services: list[str]
    repos: list[str]


@with_config(ConfigDict(strict=True, extra="forbid"))
class MonitorSettings(TypedDict, total=False):
    """A monitor's own settings: the keys of its ``monitors.yaml`` entry that every entry does not have."""

    control_repos: list[str]
    result_tools: list[str]
    ensemble_reduce: str
    summarizer_prompt_ref: str
    scratchpad_prompt_ref: str
    window_chars: int


SETTINGS: Final = TypeAdapter(MonitorSettings)


class MonitorDeclaration(BaseModel):
    """One ``monitors`` or ``detectors`` entry of ``monitors.yaml``; a key it does not name is a setting."""

    model_config = ConfigDict(
        strict=True,
        extra="allow",  # ast-grep-ignore: unknown-keys-ignored - MonitorSettings parses the rest, closed
    )

    name: str
    tap: list[str] | str = []
    inputs: list[str] = []
    model: str = "none"
    prompt_ref: str | None = None
    scope: MonitorScope = {}
    enabled: bool = False
    mode: str = "heuristic"
    timing: str = "sync"
    per_monitor_reduce: str | None = None
    weight: float = 1.0
    timeout_s: float | None = None
    ensemble_n: int = 1
    temperature: float = 0.0


class MonitorsFile(BaseModel):
    """The declarations of ``monitors.yaml``, and the prompt values they name."""

    model_config = ConfigDict(strict=True, extra="forbid")

    prompt_values: JsonValue = None
    monitors: list[MonitorDeclaration] = []
    detectors: list[MonitorDeclaration] = []
    scoring: JsonValue = None  # the aggregation block, which load_aggregation_config parses
