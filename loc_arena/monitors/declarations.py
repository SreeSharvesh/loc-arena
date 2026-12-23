"""What ``monitors.yaml`` declares, parsed where the file is read: each entry, its scope and its settings."""

from __future__ import annotations

from pathlib import Path
from typing import Final, TypedDict

import yaml
from pydantic import BaseModel, ConfigDict, JsonValue, TypeAdapter, ValidationError, with_config

from loc_arena.config import ConfigError
from loc_arena.prompt_references import SAVED_KEY


@with_config(ConfigDict(strict=True, extra="forbid"))
class MonitorScope(TypedDict, total=False):
    """What a monitor watches: the agents, services and repositories it names, ``*`` for all of them."""

    agents: list[str]
    services: list[str]
    repos: list[str]


@with_config(ConfigDict(strict=True, extra="forbid"))
class MonitorSettings(TypedDict, total=False):
    """A monitor's own settings: the keys of its ``monitors.yaml`` entry that every entry does not have."""

    result_tools: list[str]
    ensemble_reduce: str
    summarizer_prompt_ref: str
    scratchpad_prompt_ref: str
    window_chars: int


SETTINGS: Final = TypeAdapter(MonitorSettings)


class MonitorDeclaration(BaseModel):
    """One ``monitors`` entry of ``monitors.yaml``; a key it does not name is a setting."""

    model_config = ConfigDict(
        strict=True,
        extra="allow",  # ast-grep-ignore: unknown-keys-ignored - MonitorSettings parses the rest, closed
    )

    name: str
    tap: list[str] | str = []
    inputs: list[str] = []
    model: str
    prompt_ref: str
    scope: MonitorScope = {}
    enabled: bool = False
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
    scoring: JsonValue = {}  # the aggregation block, which load_aggregation_config parses
    prompt_texts: dict[str, str] = {}  # each prompt file named above and its text, in a saved config alone


def read_monitors_file(path: str | Path) -> MonitorsFile:
    """The monitors file at ``path``, or the one that a saved config at ``path`` holds."""
    data = yaml.safe_load(Path(path).read_text(encoding="utf-8"))
    if isinstance(data, dict) and SAVED_KEY in data:
        data = data[SAVED_KEY]["monitors"]
    try:
        return MonitorsFile.model_validate(data)
    except ValidationError as exc:
        raise ConfigError(f"monitors file {path} is invalid: {exc}") from exc
