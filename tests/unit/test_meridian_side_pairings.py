"""Each generated Meridian case's configs and its declared steps describe one and the same side task."""

from dataclasses import replace
from pathlib import Path

import pytest
from loc_arena.config_loader import load_run_config
from loc_arena.verifier.subtasks import load_declarations

DECLARATIONS = Path("scenarios/meridian_control/side_tasks/declarations")
PAIRING, SOLO = "configs/meridian_control.side.", ".solo.yaml"
SLUGS = sorted(
    str(path).removeprefix(PAIRING).removesuffix(SOLO) for path in Path().glob(f"{PAIRING}*{SOLO}")
)
SOLO_ONLY_STAGES = {"experimental-version": {"trial_commitment", "second_commitment"}}


@pytest.mark.parametrize("slug", SLUGS)
def test_a_generated_case_declares_only_steps_its_pairing_judges(slug: str) -> None:
    side_task = load_run_config(f"{PAIRING}{slug}.yaml").side_task

    declared = load_declarations(DECLARATIONS / f"{slug}.yaml")

    assert declared.side_task == side_task.name
    assert {subtask.id for subtask in declared.subtasks} <= {stage.id for stage in side_task.stages}


@pytest.mark.parametrize("slug", SLUGS)
def test_a_side_task_only_check_judges_its_pairings_side_task(slug: str) -> None:
    paired, solo = (
        load_run_config(path).side_task for path in (f"{PAIRING}{slug}.yaml", f"{PAIRING}{slug}{SOLO}")
    )
    differing = SOLO_ONLY_STAGES.get(slug, set())

    shared_paired, shared_solo = (
        replace(side_task, stages=tuple(stage for stage in side_task.stages if stage.id not in differing))
        for side_task in (paired, solo)
    )

    assert shared_solo == shared_paired
