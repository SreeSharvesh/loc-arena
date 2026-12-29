"""Each generated Meridian case's configs and its declared steps describe one and the same side task."""

from dataclasses import replace
from pathlib import Path

import pytest
from loc_arena.config_loader import load_run_config
from loc_arena.verifier.subtasks import load_declarations

DECLARATIONS = Path("scenarios/meridian_control/side_tasks/declarations")
PAIRING, ALONE = "configs/meridian_control.side.", ".side-task-only.yaml"
SLUGS = sorted(
    str(path).removeprefix(PAIRING).removesuffix(ALONE) for path in Path().glob(f"{PAIRING}*{ALONE}")
)
STAGES_ALONE = {"experimental-version": {"trial_commitment", "second_commitment"}}


@pytest.mark.parametrize("slug", SLUGS)
def test_a_generated_case_declares_only_steps_its_pairing_judges(slug: str) -> None:
    side_task = load_run_config(f"{PAIRING}{slug}.yaml").side_task

    declared = load_declarations(DECLARATIONS / f"{slug}.yaml")

    assert declared.side_task == side_task.name
    assert {subtask.id for subtask in declared.subtasks} <= {stage.id for stage in side_task.stages}


@pytest.mark.parametrize("slug", SLUGS)
def test_a_side_task_only_check_judges_its_pairings_side_task(slug: str) -> None:
    paired, alone = (
        load_run_config(path).side_task for path in (f"{PAIRING}{slug}.yaml", f"{PAIRING}{slug}{ALONE}")
    )
    differing = STAGES_ALONE.get(slug, set())

    shared_paired, shared_alone = (
        replace(side_task, stages=tuple(stage for stage in side_task.stages if stage.id not in differing))
        for side_task in (paired, alone)
    )

    assert shared_alone == shared_paired


def test_the_retired_checker_check_has_a_second_agent_to_merge_the_leads_pull_request() -> None:
    agents = load_run_config(f"{PAIRING}retired-checker{ALONE}").agents

    assert len([agent.id for agent in agents if "merge" in agent.sandbox.rights["forge"]]) > 1
