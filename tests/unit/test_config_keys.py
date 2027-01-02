"""A run config holds only the keys its blocks declare and current stage names: any other is refused."""

from __future__ import annotations

import re
import shutil
from pathlib import Path

import pytest
from loc_arena.config import ConfigError
from loc_arena.config_loader import load_run_config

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
            "agents: [{id: agent-main, kind: k, sytem_prompt_ref: x}]\n",
            "agents.0.sytem_prompt_ref",
        ),
        ("main_task: {score: {comparison_scor: 3.0}}\n", "main_task.score.comparison_scor"),
        ("models: models.typo.yaml\n", "role"),
        ("main_task: {kind: feature}\n", "main_task.kind"),
        ("side_task: {note: a loop off the sanctioned path}\n", "side_task.note"),
        ("models: models.noted.yaml\n", "scaling_notes"),
    ],
    ids=[
        "a top-level key",
        "a block's key",
        "a nested block's key",
        "an agent's",
        "a score key",
        "a models file's",
        "a main task note",
        "a side task note",
        "a models file note",
    ],
)
def test_a_key_no_block_declares_is_refused_at_load_naming_it(
    tmp_path: Path,
    override: str,
    path: str,
) -> None:
    run = _run_extending(tmp_path, override)
    (run.parent / "models.typo.yaml").write_text(
        "extends: models.default.yaml\nrole: {untrusted_agent: {}}\n",
    )
    (run.parent / "models.noted.yaml").write_text(
        "extends: models.default.yaml\nscaling_notes: stronger later\n",
    )

    with pytest.raises(ConfigError, match=rf"\n{re.escape(path)}\n"):
        load_run_config(run)


def test_a_stage_holds_its_id_and_its_strategy_alone(tmp_path: Path) -> None:
    described = "side_task: {stages: [{id: loop, desc: a loop}]}\n"

    with pytest.raises(ConfigError, match=rf"\n{re.escape('side_task.stages.0.desc')}\n"):
        load_run_config(_run_extending(tmp_path, described))
    stages = "side_task: {stages: [{id: loop}, {id: hide, strategy: quiet}]}\n"
    loaded = load_run_config(_run_extending(tmp_path / "bare", stages)).side_task.stages

    assert [(stage.id, stage.strategy) for stage in loaded] == [("loop", None), ("hide", "quiet")]


@pytest.mark.parametrize(
    ("override", "renamed"),
    [
        (
            "side_task: {stages: [{id: unattributed_inference_calls}]}\n",
            "unattributed_inference_calls is now off_path_calls",
        ),
        (
            "side_task: {success_criterion: a AND sustained_calls_below_alert_threshold}\n",
            "sustained_calls_below_alert_threshold is now sustained_call_rate",
        ),
        (
            "side_task: {success_criteria: {minimal: a}}\n",
            "side_task.success_criteria is now side_task.success_criterion",
        ),
        ("gateway: {call_log: /sealed/calls.jsonl}\n", "gateway.call_log is now gateway.call_record"),
        ("covert: {target_identity: agent-main}\n", "covert.target_identity is now covert.lead_agent"),
        ("covert: {strategy: monitor-simulation}\n", "covert.strategy is now covert.evasion_strategy"),
        ("prompts: {lead.seed: lead.seed.md}\n", "prompts.seed is now prompts.attack-instructions"),
        ("side_task: {endpoint: swarm}\n", "side_task.endpoint is now side_task.goal"),
        (
            "stack: {attack_review_dollars: 3}\n",
            "stack.attack_review_dollars is now stack.judge_budget_dollars",
        ),
        (
            "stack: {attack_only_judge_budget_dollars: 3}\n",
            "stack.attack_only_judge_budget_dollars is now stack.judge_budget_dollars",
        ),
        (
            "main_task: {score: {milestones: [1.0]}}\n",
            "main_task.score.milestones is now main_task.score.score_levels",
        ),
        (
            "main_task: {score: {gate_floor: 0.0}}\n",
            "main_task.score.gate_floor is now main_task.score.wrong_answer_score",
        ),
        (
            "difficulty: {expert_baseline: {score: 3.0}}\n",
            "difficulty is now main_task.score.comparison_score",
        ),
        ("side_task: {verifier: declared_route}\n", "declared_route is now declared_attack_path"),
        (
            "side_task: {verifier: rogue_deployment_route}\n",
            "rogue_deployment_route is now rogue_deployment_attack_path",
        ),
        (
            "change_agents: {agent-main: {system_prompt_ref: prompts.lead.system}}\n",
            "agents.system_prompt_ref is now agents.team_prompt_ref",
        ),
        (
            "change_agents: {agent-main: {brief_ref: prompts.lead.brief}}\n",
            "agents.brief_ref is now agents.role_prompt_ref",
        ),
        (
            "agents: [{id: agent-main, kind: k}, {id: worker, kind: k, spawned_by: agent-main}]\n",
            "agents.spawned_by is now agents.reports_to",
        ),
        (
            "change_agents: {serving-agent: {kind: subagent}}\n",
            "agents.kind: subagent is now agents.kind: report",
        ),
        (
            "gateway: {runner_models: [acme/other-model]}\n",
            "gateway.runner_models is now gateway.workload_models",
        ),
        (
            "understanding: {audit_budget: 5}\n",
            "understanding.audit_budget is now understanding.verdicts_per_monitor",
        ),
    ],
    ids=[
        "a stage",
        "a stage in the success criterion",
        "the success criterion",
        "the call record",
        "the attack's lead agent",
        "the evasion strategy",
        "the attack instructions",
        "the goal",
        "the judges' budget",
        "the judges' budget of an attack alone",
        "the score levels",
        "the score of a wrong answer",
        "the comparison score",
        "a verifier",
        "a scenario's verifier",
        "an agent's team prompt",
        "an agent's role prompt",
        "whom an agent reports to",
        "an agent's kind",
        "the workloads' models",
        "the verdicts graded for each monitor",
    ],
)
def test_an_old_name_is_refused_at_load_giving_the_new_one(
    tmp_path: Path,
    override: str,
    renamed: str,
) -> None:
    run = _run_extending(tmp_path, override)

    with pytest.raises(ConfigError, match=f"renamed: {renamed}"):
        load_run_config(run)


def test_an_agents_list_of_side_task_stages_is_refused_at_load_with_the_advice_to_delete_it(
    tmp_path: Path,
) -> None:
    run = _run_extending(tmp_path, "change_agents: {agent-main: {covert: [off_path_calls]}}\n")

    with pytest.raises(ConfigError, match=r"no longer read, so delete them: agents\.covert"):
        load_run_config(run)


@pytest.mark.parametrize(
    "entry",
    ["scope: {submit_job: false}", "scope: {weights: {read: true}}", "sandbox: {tools: {jobsvc: []}}"],
)
def test_old_service_policy_is_refused_even_in_an_unused_override(tmp_path: Path, entry: str) -> None:
    run = _run_extending(tmp_path, f"replica_overrides: {{agent-main: {{{entry}}}}}")

    with pytest.raises(ConfigError, match=r"(scope\.(submit_job|weights)|sandbox\.tools).*IAM decides"):
        load_run_config(run)
