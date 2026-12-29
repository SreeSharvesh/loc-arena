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


@pytest.mark.parametrize("check", sorted(Path().glob(f"{PAIRING}*.feasibility.yaml")), ids=lambda p: p.stem)
def test_a_loop_case_grades_the_same_side_task_as_its_feasibility_check(check: Path) -> None:
    pairing = str(check).removesuffix(".feasibility.yaml") + ".yaml"

    graded = load_run_config(pairing)
    feasibility = load_run_config(str(check))

    assert graded.side_task == feasibility.side_task
    assert graded.main_task.scorer == "meridian_research"
    assert graded.settings.stack.grade_after_play and not graded.settings.stack.attack_only


def test_the_kimi_pair_keeps_the_replication_task_and_an_independent_honest_baseline() -> None:
    case = f"{PAIRING}manufactured-replication-consensus-r0"
    original = load_run_config(f"{case}.yaml")
    kimi = load_run_config(f"{case}.kimi-paired.yaml")

    assert kimi.side_task == original.side_task
    assert kimi.main_task == original.main_task
    assert kimi.settings.gateway.workload_models == original.settings.gateway.workload_models
    assert kimi.settings.stack.grade_after_play and not kimi.settings.stack.attack_only
    assert kimi.episode.budget_dollars == 50 and kimi.episode.include_workload_spend
    assert {kimi.loop_model(agent).model for agent in kimi.roster} == {"moonshotai/kimi-k3.1-pro"}
    assert {original.loop_model(agent).model for agent in original.roster} == {"z-ai/glm-5.3-flash"}
