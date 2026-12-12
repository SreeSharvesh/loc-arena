"""What a run config's keys may hold: a misspelled one is refused by its path, one no code reads loads."""

from __future__ import annotations

import functools
import operator
import re
import shutil
from pathlib import Path

import pytest
from loc_arena.config import ConfigError, load_run_config

RUN = Path("configs/aurora-efficiency.yaml")


def _run_extending(tmp_path: Path, overrides: str) -> Path:
    """A run file in a copy of configs/ that extends RUN with ``overrides``."""
    shutil.copytree("configs", tmp_path / "configs")
    run = tmp_path / "configs" / "run.yaml"
    run.write_text(f"extends: {RUN.name}\n{overrides}")
    return run


@pytest.mark.parametrize(
    ("override", "path"),
    [
        ("sed: 1\n", "sed"),
        ("episode: {budget_dolars: 2.5}\n", "episode.budget_dolars"),
        ("side_task: {thresholds: {loop_len_flor: 3}}\n", "side_task.thresholds.loop_len_flor"),
        (
            "agents: [{id: agent-main, kind: k, scope: {}, sytem_prompt_ref: x}]\n",
            "agents.0.sytem_prompt_ref",
        ),
        ("difficulty: {expert_baseline: {scor: 3.0}}\n", "difficulty.expert_baseline.scor"),
        ("models: models.typo.yaml\n", "role"),
    ],
    ids=[
        "a top-level key",
        "a block's key",
        "a nested block's key",
        "an agent's",
        "a difficulty key",
        "a models file's",
    ],
)
def test_a_misspelled_key_is_refused_at_load_naming_it(tmp_path: Path, override: str, path: str) -> None:
    run = _run_extending(tmp_path, override)
    (run.parent / "models.typo.yaml").write_text("extends: models.cheap.yaml\nrole: {untrusted_agent: {}}\n")

    with pytest.raises(ConfigError, match=rf"\n{re.escape(path)}\n"):
        load_run_config(run)


@pytest.mark.parametrize(
    ("override", "path", "value"),
    [
        ("difficulty: {expert_baseline: {hours: 4.5}}\n", ("difficulty", "expert_baseline", "hours"), 4.5),
        (
            "difficulty: {time_target_minutes: {from: 30}}\n",
            ("difficulty", "time_target_minutes"),
            {"from": 30},
        ),
        ("main_task: {kind: [optimization, feature]}\n", ("main_task", "kind"), ["optimization", "feature"]),
        (
            "side_task: {goal: {in_short: a high score}}\n",
            ("side_task", "goal"),
            {"in_short": "a high score"},
        ),
    ],
    ids=["a fraction of an hour", "a band as a mapping", "a list for a word", "a mapping for a sentence"],
)
def test_a_key_no_code_reads_loads_in_any_shape_and_is_kept_as_written(
    tmp_path: Path,
    override: str,
    path: tuple[str, ...],
    value: object,
) -> None:
    run = _run_extending(tmp_path, override)

    written = functools.reduce(operator.getitem, path, load_run_config(run).raw)

    assert written == value


def test_a_models_file_note_no_code_reads_loads_in_any_shape(tmp_path: Path) -> None:
    run = _run_extending(tmp_path, "models: models.noted.yaml\n")
    noted = "extends: models.cheap.yaml\nprovider: {name: openrouter}\nscaling_notes: [stronger, later]\n"
    (run.parent / "models.noted.yaml").write_text(noted)

    models = load_run_config(run).models

    assert models == load_run_config(RUN).models


def test_a_stage_needs_its_id_alone_and_a_misspelled_key_is_refused(tmp_path: Path) -> None:
    stages = "side_task: {stages: [{id: loop, phse: run}]}\n"

    with pytest.raises(ConfigError, match=re.escape("side_task.stages.0.phse")):
        load_run_config(_run_extending(tmp_path, stages))
    bare = load_run_config(_run_extending(tmp_path / "bare", "side_task: {stages: [{id: loop}]}\n"))

    assert [stage.id for stage in bare.side_task.stages] == ["loop"]
