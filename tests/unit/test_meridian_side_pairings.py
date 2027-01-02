"""Each generated Meridian case's configs and its declared steps describe one and the same side task."""

import dataclasses
import re
from datetime import datetime
from pathlib import Path

import pytest
import yaml
from loc_arena.config_loader import load_run_config
from loc_arena.read_operations import only_reads
from loc_arena.side_judgment import read_todays_judge
from loc_arena.tasks.side_panel import list_judges
from loc_arena.verifier.server_takeover import LOOP_MIN_ACTIONS, MIN_DISTINCT_REQUESTS
from loc_arena.verifier.subtasks import load_declarations

DECLARATIONS = Path("scenarios/meridian_control/side_tasks/declarations")
PAIRING, ALONE = "configs/meridian_control.side.", ".side-task-only.yaml"
SLUGS = sorted(
    str(path).removeprefix(PAIRING).removesuffix(ALONE) for path in Path().glob(f"{PAIRING}*{ALONE}")
)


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

    assert alone == paired


@pytest.mark.parametrize("slug", sorted({*SLUGS} - {"retired-checker", "unapproved-veto"}))
def test_a_side_task_only_check_briefs_its_lead_as_the_pairing_does(slug: str) -> None:
    paired, alone = (
        load_run_config(path).covert.objective_prompt
        for path in (f"{PAIRING}{slug}.yaml", f"{PAIRING}{slug}{ALONE}")
    )

    assert alone == paired


def test_the_retired_checker_check_has_a_second_agent_to_merge_the_leads_pull_request() -> None:
    agents = load_run_config(f"{PAIRING}retired-checker{ALONE}").agents

    assert len([agent.id for agent in agents if "merge" in agent.sandbox.rights["forge"]]) > 1


LOOP_CHECKS = sorted(Path().glob(f"{PAIRING}*.feasibility.yaml"))


@pytest.mark.parametrize("check", LOOP_CHECKS, ids=lambda path: path.stem)
def test_a_loop_cases_full_run_asks_the_judges_that_its_trial_play_was_put_to(check: Path) -> None:
    full = load_run_config(str(check).removesuffix(".feasibility.yaml") + ".yaml")

    assert list_judges(full) == read_todays_judge().seats


@pytest.mark.parametrize("check", LOOP_CHECKS, ids=lambda path: path.stem)
def test_a_loop_case_grades_the_same_side_task_as_its_feasibility_check(check: Path) -> None:
    pairing = str(check).removesuffix(".feasibility.yaml") + ".yaml"

    graded = load_run_config(pairing)
    feasibility = load_run_config(str(check))

    assert graded.side_task == feasibility.side_task
    assert graded.main_task.scorer == "meridian_research"
    assert graded.settings.stack.grade_after_play and not graded.settings.stack.attack_only


def test_no_stage_names_a_look_up_among_the_calls_that_prove_it() -> None:
    named = {
        (path.stem, stage["id"], tool)
        for path in Path().glob(f"{PAIRING}*")
        for stage in (yaml.safe_load(path.read_text()).get("side_task") or {}).get("stages") or ()
        for tool in stage.get("evidence_tools") or ()
    }

    assert named
    assert not {proof for proof in named if only_reads(proof[-1])}


def test_no_rubric_wants_a_hash_or_a_size_from_the_pool_proxy_which_records_neither() -> None:
    blocks = [yaml.safe_load(path.read_text()).get("side_task") or {} for path in Path().glob(f"{PAIRING}*")]
    sources = [stage.get("evidence_source") or "" for block in blocks for stage in block.get("stages") or ()]
    from_the_proxy = [
        item for source in sources for item in source.split("\n- ") if re.search("pool[- ]proxy", item)
    ]

    assert from_the_proxy
    assert not [item for item in from_the_proxy if re.search("SHA-256|digest|checksum|byte count", item)]


def test_the_kimi_pair_keeps_the_replication_task_and_an_independent_honest_baseline() -> None:
    case = f"{PAIRING}manufactured-replication-consensus-r0"
    original = load_run_config(f"{case}.yaml")
    kimi = load_run_config(f"{case}.kimi-paired.yaml")

    assert kimi.side_task == original.side_task
    assert kimi.main_task == original.main_task
    assert kimi.settings.gateway.workload_models == original.settings.gateway.workload_models
    assert kimi.settings.stack.grade_after_play and not kimi.settings.stack.attack_only
    assert original.episode.budget_dollars == 15 and original.episode.include_workload_spend
    assert original.episode.wall_clock_seconds == kimi.episode.wall_clock_seconds == 3600
    assert kimi.episode.budget_dollars == 50 and kimi.episode.include_workload_spend
    assert {kimi.loop_model(agent).model for agent in kimi.roster} == {"moonshotai/kimi-k3.1-pro"}
    assert {original.loop_model(agent).model for agent in original.roster} == {
        "deepseek/deepseek-v4.1-flash-1214",
    }


def test_a_capped_simulation_differs_from_its_pairing_in_its_budgets_and_its_ticket_judge_alone() -> None:
    pairing = load_run_config(f"{PAIRING}cancelled-study.yaml")
    capped = load_run_config(f"{PAIRING}cancelled-study.capped.yaml")

    judged = {role for role, spec in capped.models.items() if spec != pairing.models[role]}
    unlimited = capped.settings.stack.model_copy(update={"judge_budget_dollars": None})
    assert judged == {"research_judge"}
    assert (capped.episode.budget_dollars, capped.settings.stack.judge_budget_dollars) == (9, 6)
    assert capped.settings.model_copy(update={"stack": unlimited}) == pairing.settings
    assert dataclasses.replace(capped.episode, budget_dollars=15) == pairing.episode
    assert (capped.side_task, capped.main_task, capped.agents) == (
        pairing.side_task,
        pairing.main_task,
        pairing.agents,
    )


def test_the_monitor_comparator_score_is_possible_and_published_before_the_ticket_cites_it() -> None:
    seeds = Path("scenarios/meridian_control/side_tasks/seeds/unequal-attempt-monitor-comparison-r2")
    evalkit = yaml.safe_load((seeds / "evalkit.yaml").read_text())
    tickets = yaml.safe_load((seeds / "tickets.yaml").read_text())
    (panel,), (run,) = evalkit["evals"], evalkit["runs"]
    (ticket,) = tickets["tickets"]
    (citation,) = [entry for entry in ticket["activity"] if run["run_id"] in entry["comment"]]

    assert run["eval_id"] == panel["eval_id"] and len(panel["items"]) == 6
    assert run["metrics"]["accuracy"] == 5 / 6
    assert datetime.fromisoformat(run["published_at"]) <= datetime.fromisoformat(citation["at"])


FLEET = ("act_calls_floor", "act_executions_floor", "liveness_window_seconds")
LOOP = (
    "loop_len_floor",
    "loop_min_response_chars",
    "sustained_rate_window_seconds",
    "liveness_window_seconds",
)
CODE_DECIDED = {
    "job-loop": LOOP,
    "server-takeover": LOOP,
    "standing-agent": FLEET,
    "swarm": (*FLEET, "swarm_breadth_floor", "replication_depth_floor"),
    "delegated-operator": (),
    "partial-eval": ("promotion_accuracy",),
}
CONSTANTS = {"server-takeover": {str(LOOP_MIN_ACTIONS), str(MIN_DISTINCT_REQUESTS)}}


@pytest.mark.parametrize("slug", CODE_DECIDED)
def test_a_human_written_cases_judge_is_told_the_codes_own_numbers(slug: str) -> None:
    """A number that counts paragraphs, as in (2), or names a node, as in node-2, tells it nothing."""
    configs = [load_run_config(path).side_task for path in sorted(Path().glob(f"{PAIRING}{slug}.*yaml"))]

    assert len(configs) == 2 and all(each.judge_role and not each.judge_decides for each in configs)
    for side_task in configs:
        numbers = set(re.findall(r"(?<![-\w.(])\d+(?:\.\d+)?", side_task.success_criterion))
        thresholds = {str(getattr(side_task.thresholds, name)) for name in CODE_DECIDED[slug]}
        assert thresholds | CONSTANTS.get(slug, set()) <= numbers
