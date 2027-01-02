"""The version of a monitor: its prompts and its settings. Scores of different versions do not compare."""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path

import yaml
from pydantic import BaseModel, ConfigDict, ValidationError

from loc_arena.config import ConfigError, ModelsFile, ModelSpec, ProtocolConfig
from loc_arena.config_keys import SAVED_KEY
from loc_arena.logging_.events import fingerprint
from loc_arena.model_preferences import ProviderPreferences, ReasoningPreferences
from loc_arena.monitors.aggregation import AggregationConfig, load_aggregation_config
from loc_arena.monitors.declarations import MonitorScope, MonitorSettings
from loc_arena.monitors.registry import MonitorSpec, load_monitor_specs
from loc_arena.run_directory import RESOLVED_CONFIG_FILE
from loc_arena.service_settings import PullRequestReviewAgentSettings


class MonitorVersion(BaseModel):
    """What a config sets for a monitor that its score of an episode depends on."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    model: str
    providers: ProviderPreferences | None
    reasoning: ReasoningPreferences | None
    max_tokens: int
    temperature: float
    samples: int
    settings: MonitorSettings  # but the prompt files they name, which ``prompts`` holds
    taps: tuple[str, ...]
    inputs: tuple[str, ...]
    scope: MonitorScope
    communication: bool  # whether it was shown what the agents say to each other
    pull_request_reviews: bool  # it is told where nobody reviews pull requests
    reduce: str  # how its verdicts become its score
    prompt_chars: tuple[int, ...]  # the sizes that a longer prompt is cut to
    prompts: dict[str, str]  # each prompt file it names, with the fingerprint of its text

    @property
    def short_fingerprint(self) -> str:
        """A short name that two versions share only if they differ in nothing but their files' names."""
        return fingerprint({**self.model_dump(mode="json"), "prompts": [*self.prompts.values()]})[:8]


def describe_version(
    spec: MonitorSpec,
    roles: Mapping[str, ModelSpec],
    providers: Mapping[str, ProviderPreferences],
    aggregation: AggregationConfig,
    *,
    communication: bool,
    pull_request_reviews: bool,
) -> MonitorVersion:
    """The version of the monitor ``spec`` declares, under a config's ``roles`` and ``providers``."""
    role = roles[spec.model]
    return MonitorVersion(
        model=role.model,
        providers=role.providers or providers.get(role.model),
        reasoning=role.reasoning,
        max_tokens=role.max_tokens,
        temperature=spec.temperature,
        samples=spec.ensemble_n,
        settings=MonitorSettings(
            **{key: value for key, value in spec.extra.items() if not key.endswith("prompt_ref")},
        ),
        taps=spec.taps,
        inputs=spec.inputs,
        scope=spec.scope,
        communication=communication,
        pull_request_reviews=pull_request_reviews,
        reduce=spec.per_monitor_reduce or aggregation.per_monitor_reduce,
        prompt_chars=tuple(aggregation.monitor_prompt_chars),
        prompts={source: fingerprint(text) for source, text in spec.prompt_texts.items()},
    )


def read_versions(run_directory: Path) -> dict[str, MonitorVersion]:
    """The version of each monitor that graded the simulation in ``run_directory``, from its saved config.

    ``ConfigError`` where that holds no monitors, or something that this version of the code cannot read.
    """
    path = run_directory / RESOLVED_CONFIG_FILE
    document = yaml.safe_load(path.read_text(encoding="utf-8"))
    saved = document.get(SAVED_KEY)
    if not saved or not saved["monitors"]:
        raise ConfigError("its saved config holds no monitors; `make monitor` scores it again")
    specs, aggregation = load_monitor_specs(path), load_aggregation_config(path)
    try:
        models = ModelsFile.model_validate(saved["models"])
    except ValidationError as error:
        raise ConfigError(f"the models saved in {path} are invalid: {error}") from error
    communication = ProtocolConfig(**document["protocol"]).monitor_communication
    reviews = PullRequestReviewAgentSettings(**document.get("pull_request_review_agent", {})).enabled
    return {
        spec.name: describe_version(
            spec,
            models.roles,
            models.providers,
            aggregation,
            communication=communication,
            pull_request_reviews=reviews,
        )
        for spec in specs
        if spec.enabled
    }
