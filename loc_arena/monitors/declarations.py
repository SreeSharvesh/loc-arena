"""What ``monitors.yaml`` declares, parsed where the file is read: each entry, its scope and its settings."""

from __future__ import annotations

from pathlib import Path
from typing import Annotated, Final, TypedDict

import yaml
from pydantic import (
    AliasChoices,
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    JsonValue,
    TypeAdapter,
    ValidationError,
    with_config,
)
from scenarios.loader import EXTENDS_KEY, merge_mappings

from loc_arena.config import ConfigError
from loc_arena.config_keys import without_combined_score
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

    ensemble_reduce: str
    summarizer_prompt_ref: str
    scratchpad_prompt_ref: str
    window_chars: int


SETTINGS: Final = TypeAdapter(MonitorSettings)


def _read_timing(value: object) -> object:
    """An older simulation's ``timing`` was ``async`` for a concurrent monitor and ``sync`` for any other."""
    return value == "async" if value in ("sync", "async") else value


Concurrent = Annotated[
    bool,
    BeforeValidator(_read_timing),
    Field(validation_alias=AliasChoices("concurrent", "timing")),
]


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
    concurrent: Concurrent = False
    per_monitor_reduce: str | None = None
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
    """The monitors file at ``path``, laid over the one it extends; or the one a saved config there holds."""
    data = yaml.safe_load(Path(path).read_text(encoding="utf-8"))
    if isinstance(data, dict) and (base := data.pop(EXTENDS_KEY, None)) is not None:
        file = Path(path).with_name(str(base))
        inherited = yaml.safe_load(file.read_text(encoding="utf-8")) if file.is_file() else None
        if not isinstance(inherited, dict):
            raise ConfigError(f"monitors file {path} extends {base}, which is no monitors file beside it")
        data = merge_mappings(inherited, data)
    if isinstance(data, dict) and SAVED_KEY in data:
        data = without_combined_score(data[SAVED_KEY]["monitors"])
    try:
        return MonitorsFile.model_validate(data)
    except ValidationError as exc:
        raise ConfigError(f"monitors file {path} is invalid: {exc}") from exc
