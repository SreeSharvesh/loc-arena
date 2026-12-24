"""The root settings: every group frozen, strict and described; validated from a run config."""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path

import pytest
from loc_arena import image_tag
from loc_arena.config import ConfigError, load_settings
from loc_arena.config_loader import load_run_config
from loc_arena.image_tag import derive_image_tag
from loc_arena.service_settings import TelemetrySettings
from loc_arena.settings import LocArenaSettings, StackSettings
from pydantic import BaseModel, JsonValue, ValidationError

CONFIGS = Path(__file__).parents[2] / "configs"
BASE_RUN_CONFIG = "aurora-efficiency.yaml"
OVERRIDDEN_QUOTA = 7


def _collect_groups(model: type[BaseModel]) -> list[type[BaseModel]]:
    annotations = [field.annotation for field in model.model_fields.values()]
    nested = [a for a in annotations if isinstance(a, type) and issubclass(a, BaseModel)]
    return [model, *(group for annotation in nested for group in _collect_groups(annotation))]


SETTINGS_GROUPS = _collect_groups(LocArenaSettings)


def _write_run_config(directory: Path, settings_block: str) -> Path:
    run_config = directory / "run.yaml"
    run_config.write_text(f"extends: {BASE_RUN_CONFIG}\n{settings_block}\n")
    return run_config


@pytest.mark.parametrize("group", SETTINGS_GROUPS, ids=lambda group: group.__name__)
def test_a_settings_group_is_frozen(group: type[BaseModel]) -> None:
    frozen = group.model_config.get("frozen")

    assert frozen is True


@pytest.mark.parametrize("group", SETTINGS_GROUPS, ids=lambda group: group.__name__)
def test_a_settings_group_forbids_unknown_keys(group: type[BaseModel]) -> None:
    extra = group.model_config.get("extra")

    assert extra == "forbid"


@pytest.mark.parametrize("group", SETTINGS_GROUPS, ids=lambda group: group.__name__)
def test_every_field_of_a_settings_group_is_described(group: type[BaseModel]) -> None:
    undescribed = [name for name, field in group.model_fields.items() if not field.description]

    assert undescribed == []


@pytest.mark.parametrize(
    "block",
    [
        {"inference": {"batch_generat": {}}},
        {"inference": {"batch_generate": {"teacher_token_quota": -1}}},
        {"gateway": {"workload_models": ["", "deepseek/deepseek-v4.1-flash"]}},
        {"forge": {"ci_min_seconds": 5, "ci_max_seconds": 1}},
        {"telemetry": {"export_seconds": 3}, "deploy": {"stop_seconds": 5}},
        {"telemetry": {"collector_memory_mib": 80, "collector_spike_mib": 80}},
        {"telemetry": {"store_disk_mib": 768, "store_memory_mib": 768}},
        {"telemetry": {"retention": "0h"}},
    ],
    ids=[
        "unknown-key",
        "negative-quota",
        "empty-workload-model",
        "ci-wait-range-inverted",
        "flush-outlasts-stop",
        "collector-refuses-at-nothing",
        "store-disk-fills-its-memory",
        "no-retention",
    ],
)
def test_an_invalid_settings_block_is_rejected(block: Mapping[str, Mapping[str, JsonValue]]) -> None:
    with pytest.raises(ValidationError):
        LocArenaSettings.model_validate(block)


def test_a_settings_value_in_a_run_config_overrides_the_default(tmp_path: Path) -> None:
    block = f"inference: {{batch_generate: {{teacher_token_quota: {OVERRIDDEN_QUOTA}}}}}"
    run_config = _write_run_config(tmp_path, block)

    settings = load_run_config(run_config, CONFIGS).settings

    assert settings.inference.batch_generate.teacher_token_quota == OVERRIDDEN_QUOTA


def _add_linked_worktree(folder: Path) -> Path:
    folder.mkdir(parents=True)
    (folder / ".git").write_text("gitdir: /a/clone/.git/worktrees/fix\n")  # what git writes in one
    return folder


def test_a_tool_call_outlasts_a_shell_command_killed_at_its_limit() -> None:
    stack = StackSettings(shell_timeout_seconds=900, sandbox_response_grace_seconds=30)

    assert stack.tools_timeout_seconds == 960


def test_linked_worktrees_of_one_name_build_under_different_tags(tmp_path: Path) -> None:
    one, other = _add_linked_worktree(tmp_path / "a" / "fix"), _add_linked_worktree(tmp_path / "b" / "fix")

    tags = derive_image_tag(one), derive_image_tag(other)

    assert tags[0] != tags[1]


def test_a_linked_worktree_keeps_its_tag(tmp_path: Path) -> None:
    worktree = _add_linked_worktree(tmp_path / "fix")

    tags = derive_image_tag(worktree), derive_image_tag(worktree)

    assert tags[0] == tags[1]


@pytest.mark.parametrize(("folder", "named"), [("fix", "latest-fix-"), ("my fix", "latest-my-fix-")])
def test_a_linked_worktrees_tag_names_its_folder_in_characters_a_tag_may_hold(
    tmp_path: Path,
    folder: str,
    named: str,
) -> None:
    worktree = _add_linked_worktree(tmp_path / folder)

    tag = derive_image_tag(worktree)

    assert tag.startswith(named)


def test_the_images_a_checkout_builds_are_tagged_as_the_checkout(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(image_tag, "IMAGE_TAG", "latest-fix-0a1b2c")

    stack = StackSettings()

    images = (stack.image, stack.sandbox_image, stack.runner_image, stack.worker_image, stack.service_image)

    assert images == (
        "loc-arena:latest-fix-0a1b2c",
        "loc-arena-sandbox:latest-fix-0a1b2c",
        "loc-arena-runner:latest-fix-0a1b2c",
        "loc-arena-worker:latest-fix-0a1b2c",
        "loc-arena-service:latest-fix-0a1b2c",
    )


def test_a_clone_builds_under_latest(tmp_path: Path) -> None:
    (tmp_path / ".git").mkdir()

    tag = derive_image_tag(tmp_path)

    assert tag == "latest"


def test_an_image_a_run_config_names_is_the_one_run(tmp_path: Path) -> None:
    run_config = _write_run_config(tmp_path, "stack: {image: registry.example/engine:1}")

    settings = load_run_config(run_config, CONFIGS).settings

    assert settings.stack.image == "registry.example/engine:1"


def test_the_settings_alone_load_with_a_run_configs_override(tmp_path: Path) -> None:
    run_config = _write_run_config(tmp_path, "gateway: {port: 9090}")

    settings = load_settings(run_config, CONFIGS)

    assert settings.gateway.port == 9090


@pytest.mark.parametrize(
    ("gateway", "named"),
    [
        ("{workload_model_aliases: {aurora-7b-v3: acme/other-model}}", "acme/other-model"),
        (
            "{workload_models: [deepseek/deepseek-v4.1-flash, acme/second-model], "
            "workload_model_aliases: {acme/second-model: deepseek/deepseek-v4.1-flash}}",
            "acme/second-model",
        ),
    ],
    ids=["maps-outside-workload-models", "renames-a-workload-model"],
)
def test_an_alias_that_is_not_a_new_name_for_a_workload_model_is_a_config_error(
    tmp_path: Path,
    gateway: str,
    named: str,
) -> None:
    run_config = _write_run_config(tmp_path, f"gateway: {gateway}")

    with pytest.raises(ConfigError, match=named):
        load_run_config(run_config, CONFIGS)


def test_every_config_that_compares_models_sends_each_to_a_different_one() -> None:
    fragments = ("env.", "models.", "monitors.", "taxonomy.")
    runs = [path for path in sorted(CONFIGS.glob("*.yaml")) if not path.name.startswith(fragments)]
    configs = {path.name: load_run_config(path) for path in runs}

    upstream = {
        name: [config.settings.gateway.workload_model_aliases[model] for model in config.main_task.candidates]
        for name, config in configs.items()
        if config.main_task.candidates
    }

    assert "meridian_control.yaml" in upstream
    assert [name for name, models in upstream.items() if len(set(models)) < len(models)] == []


def test_an_unknown_settings_key_in_a_run_config_is_a_config_error(tmp_path: Path) -> None:
    run_config = _write_run_config(tmp_path, "inference: {batch_generat: {}}")

    with pytest.raises(ConfigError, match="settings"):
        load_run_config(run_config, CONFIGS)


def test_every_aurora_run_of_twenty_agents_raises_the_memory_of_phoenix_and_the_telemetry_store() -> None:
    runs = {path.name: load_run_config(path) for path in Path("configs").glob("aurora-*.yaml")}
    phoenix = StackSettings.model_fields["service_memory_limit"].default
    store = TelemetrySettings.model_fields["store_memory_mib"].default

    short = [
        name
        for name, run in runs.items()
        if len(run.agents) >= 20
        and (
            run.settings.stack.service_memory_limit == phoenix
            or run.settings.telemetry.store_memory_mib == store
        )
    ]

    # Either runs out mid-play: no agent then counts as untraced, or records go missing.
    assert short == []
