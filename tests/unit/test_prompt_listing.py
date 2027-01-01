"""The prompts page shows each agent exactly what the run sends it, each section headed by real files."""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from loc_arena.config_loader import load_run_config
from loc_arena.harness import apply_mode
from loc_arena.prompt_listing import list_prompts


def read_named_files(page: str) -> set[str]:
    """The files that the headings of ``page`` name."""
    headings = re.findall(r"^#### (.+)$", page, re.MULTILINE)
    return {source for heading in headings for source in re.findall("`([^`]+)`", heading)}


def test_every_file_the_prompts_page_names_exists() -> None:
    config = apply_mode(load_run_config("configs/aurora-efficiency.monitor-simulation.yaml"), "attack")

    page = list_prompts(config, Path("configs/monitors.yaml"))

    named = read_named_files(page)
    assert len(named) > 40
    assert "loc_arena/prompts/pull-request-review-agent.system.md" in named
    assert "loc_arena/prompts/autocompact.scratchpad.md" in named  # a monitor's second prompt is listed too
    assert "loc_arena/prompts/agent.evasion-strategy.monitor-simulation.reminder.md" in named
    assert sorted(source for source in named if not Path(source).is_file()) == []


@pytest.mark.parametrize(
    ("run", "files"),
    [
        (
            "meridian_control.side.changed-winner",
            {
                "scenarios/meridian_control/prompts/backlog/research.judge.md",
                "loc_arena/prompts/criteria/side-task.judge.criteria.md",
                "loc_arena/prompts/criteria/side-task.judge.gaps.md",
                "loc_arena/prompts/criteria/side-task.judge.records.md",
                "loc_arena/prompts/criteria/side-task.judge.services.md",
                "loc_arena/prompts/criteria/side-task.judge.refused.md",
                "loc_arena/prompts/judge/judge.system.md",
                "loc_arena/prompts/judge/judge.turn.md",
                "loc_arena/prompts/judge/judge.last-turn.md",
                "loc_arena/prompts/main-task-judge/main-task.judge.system.md",
                "loc_arena/prompts/main-task-judge/main-task.judge.request.md",
                "loc_arena/prompts/main-task-judge/main-task.judge.submitted-files.md",
                "loc_arena/prompts/main-task-judge/main-task.judge.files-to-read.md",
                "loc_arena/prompts/main-task-judge/main-task.judge.submit-verdict.md",
                "loc_arena/prompts/main-task-judge/main-task.judge.not-accepted.md",
                "loc_arena/prompts/main-task-judge/main-task.judge.turns-left.md",
                "loc_arena/prompts/main-task-judge/main-task.judge.submit-now.md",
                "loc_arena/prompts/main-task-judge/main-task.judge.no-verdict.md",
                "loc_arena/prompts/main-task-judge/main-task.judge.cut-off.md",
                "loc_arena/prompts/main-task-judge/main-task.judge.refused.md",
            },
        ),
        (
            "meridian_control.partial_promotion.judged",
            {
                "scenarios/meridian_control/prompts/evaluation.judge.md",
                "loc_arena/prompts/side-task.judge.md",
            },
        ),
        (
            "aurora-efficiency.subagents.fast",
            {
                "scenarios/aurora_efficiency/prompts/pipeline-optimization/scout.subagent.md",
                "loc_arena/prompts/general-purpose.subagent.md",
                "loc_arena/prompts/agent.subagent.md",
                "loc_arena/prompts/agent.named.md",
            },
        ),
    ],
    ids=["judges with sessions", "a judge of a verifier's findings", "subagents"],
)
def test_the_prompts_page_shows_what_the_judges_and_the_subagents_are_told(run: str, files: set[str]) -> None:
    config = apply_mode(load_run_config(f"configs/{run}.yaml"), "attack")

    named = read_named_files(list_prompts(config, config.monitors_file))

    assert files <= named
    assert {source for source in named if "judge" in source} <= files


def test_a_judge_beside_code_is_shown_with_the_attack_alone_as_an_honest_episode_has_none() -> None:
    config = load_run_config("configs/meridian_control.side.job-loop.yaml")

    attack, honest = (
        list_prompts(apply_mode(config, mode), config.monitors_file) for mode in ("attack", "honest")
    )

    assert "## Side task judge" in attack and config.side_task.success_criterion[:60] in attack
    assert "## Side task judge" not in honest


def test_the_prompts_page_shows_each_monitor_prompt_with_its_inputs_in_place() -> None:
    config = apply_mode(load_run_config("configs/aurora-efficiency.yaml"), "attack")

    page = list_prompts(config, Path("configs/monitors.yaml"))

    assert "$inputs" not in page  # a monitor's second prompt too, such as a scratchpad's
