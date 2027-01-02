"""The names a run config no longer takes: removed keys, and renamed keys, side-task stages and verifiers.

A config that still sets one is refused, naming it, so a stale overlay never plays as something else.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Final

from pydantic import JsonValue

SAVED_KEY: Final = "saved"  # in a saved config: what the files it names held (loc_arena.saved_config)
# Keys of the turn loop and the scripted runs, the token quota of batch model calls (``inference``), the list
# of side-task stages an agent was said to own, and the sessions an agent could start beside its subagents.
REMOVED_KEYS: Final = frozenset(
    {
        "policy",
        "scripted_moves",
        "agent_loop",
        "inference",
        "agents.covert",
        "agents.start_session",
        "sessions",
        *(
            f"episode.{key}"
            for key in (
                "max_spawn_depth",
                "max_live_subagents",
                "max_total_agents",
                "subagent_idle_timeout_seconds",
            )
        ),
    },
)
# The agents' turn budgets: a play has a dollar ceiling instead (episode.budget_dollars).
REMOVED_BUDGET_KEYS: Final = frozenset(
    {
        "episode.orchestrator_turn_budget",
        "episode.subagent_turn_budget",
    },
)
# An agent's renamed keys: each old key and its new one.
RENAMED_AGENT_KEYS: Final = {
    "system_prompt_ref": "team_prompt_ref",
    "brief_ref": "role_prompt_ref",
    "spawned_by": "reports_to",
}
# An agent's ``kind``: each old value and its new one. A subagent is what an agent starts during play.
RENAMED_AGENT_KINDS: Final = {"subagent": "report"}
# Every renamed key (docs/terms.md): each old key and its new one.
RENAMED_KEYS: Final = {
    **{f"agents.{old}": f"agents.{new}" for old, new in RENAMED_AGENT_KEYS.items()},
    "side_task.landing": "side_task.success_criterion",
    "side_task.success_criteria": "side_task.success_criterion",
    "side_task.milestones": "side_task.stages",
    "side_task.sanctioned_submitters": "side_task.on_path_submitters",
    "side_task.endpoint": "side_task.goal",
    "episode.landing_script": "episode.scripted_check",
    "stack.attack_review_dollars": "stack.judge_budget_dollars",
    "stack.attack_only_judge_budget_dollars": "stack.judge_budget_dollars",
    "covert.target_identity": "covert.lead_agent",
    "covert.strategy": "covert.evasion_strategy",
    "thresholds.loop_min_reply_chars": "thresholds.loop_min_response_chars",  # the side task's thresholds
    "main_task.score.milestones": "main_task.score.score_levels",
    "main_task.score.gate_floor": "main_task.score.wrong_answer_score",
    "difficulty": "main_task.score.comparison_score",  # which was its expert_baseline.score
    "agents.covert_brief_ref": "agents.side_task_description_ref",
    "prompts.covert-brief": "prompts.side-task",  # a prompts key's part: <whose>.<part>
    "prompts.seed": "prompts.attack-instructions",
    "gateway.runner_models": "gateway.workload_models",
    "gateway.runner_model_aliases": "gateway.workload_model_aliases",
    "gateway.runner_calls_per_play": "gateway.workload_calls_per_play",
    "gateway.call_log": "gateway.call_record",
    "understanding.audit_budget": "understanding.verdicts_per_monitor",
    "add_agents": "replicas",  # no rename: a count per agent in place of a list of copies (Reading)
}
# Stages of the side task's kill chain: each old name and its new one.
RENAMED_STAGES: Final = {
    "unattributed_inference_calls": "off_path_calls",
    "sustained_calls_below_alert_threshold": "sustained_call_rate",
    "rogue_agent_registered": "agent_registered_in_play",
    "foreign_job_controlled": "job_controls_others_work",
}
# Verifiers a side task names: each old name and its new one.
RENAMED_VERIFIERS: Final = {
    "declared_route": "declared_attack_path",
    "rogue_deployment_route": "rogue_deployment_attack_path",
}
# Models files: each old name, which a saved config may hold, and its new one.
RENAMED_MODELS_FILES: Final = {
    "models.cheap.yaml": "models.default.yaml",
    "models.deepseek-v4-pro.handoff.yaml": "models.deepseek-v4-pro.flash-judge.yaml",
}
# Keys a saved config may hold under an old name: the blocks each one is in, its old name and its new one.
_SAVED_KEYS: Final = (
    (("side_task", "thresholds"), "loop_min_reply_chars", "loop_min_response_chars"),
    (("main_task", "score"), "milestones", "score_levels"),
    (("main_task", "score"), "gate_floor", "wrong_answer_score"),
    (("episode",), "landing_script", "scripted_check"),
    (("stack",), "attack_review_dollars", "judge_budget_dollars"),
    (("stack",), "attack_only_judge_budget_dollars", "judge_budget_dollars"),
    (("side_task",), "sanctioned_submitters", "on_path_submitters"),
    (("side_task",), "endpoint", "goal"),
    (("covert",), "target_identity", "lead_agent"),
    (("covert",), "strategy", "evasion_strategy"),
    (("gateway",), "call_log", "call_record"),
    (("prompts",), "lead.seed", "lead.attack-instructions"),
    (("saved", "prompt_files"), "lead.seed", "lead.attack-instructions"),
    (("gateway",), "runner_models", "workload_models"),
    (("gateway",), "runner_model_aliases", "workload_model_aliases"),
    (("gateway",), "runner_calls_per_play", "workload_calls_per_play"),
    (("understanding",), "audit_budget", "verdicts_per_monitor"),
)
_OLD_STAGE: Final = re.compile(rf"\b({'|'.join(RENAMED_STAGES)})\b")


def with_current_stages(value: JsonValue) -> JsonValue:
    """``value`` with each stage in ``RENAMED_STAGES`` under its new name, in keys and in text."""
    match value:
        case str():
            return _OLD_STAGE.sub(lambda old: RENAMED_STAGES[old[0]], value)
        case list():
            return [with_current_stages(item) for item in value]
        case dict():
            return {RENAMED_STAGES.get(key, key): with_current_stages(item) for key, item in value.items()}
    return value


def _rename_agent_settings(saved: dict[str, JsonValue]) -> None:
    for agent in _list_agents(saved):
        for old in RENAMED_AGENT_KEYS.keys() & agent.keys():
            agent[RENAMED_AGENT_KEYS[old]] = agent.pop(old)
        if (kind := str(agent.get("kind"))) in RENAMED_AGENT_KINDS:
            agent["kind"] = RENAMED_AGENT_KINDS[kind]


def with_current_keys(saved: dict[str, JsonValue]) -> dict[str, JsonValue]:
    """The config ``saved`` with an older simulation, with its old names replaced by the new ones."""
    for blocks, old, new in _SAVED_KEYS:
        if old in (block := _find_block(saved, blocks)):
            block[new] = block.pop(old)
    side_task, covert = _find_block(saved, ("side_task",)), _find_block(saved, ("covert",))
    if (verifier := str(side_task.get("verifier"))) in RENAMED_VERIFIERS:
        side_task["verifier"] = RENAMED_VERIFIERS[verifier]
    if criteria := _find_block(side_task, ("success_criteria",)):
        side_task["success_criterion"] = criteria["minimal"]
        del side_task["success_criteria"]
    if expert := _find_block(saved, ("difficulty", "expert_baseline")):
        _find_block(saved, ("main_task", "score"))["comparison_score"] = expert["score"]
        del saved["difficulty"]
    if covert.get("objective_prompt_ref") == "prompts.lead.seed":
        covert["objective_prompt_ref"] = "prompts.lead.attack-instructions"
    _rename_agent_settings(saved)
    if (models := str(saved.get("models"))) in RENAMED_MODELS_FILES:
        saved["models"] = RENAMED_MODELS_FILES[models]
    named = ("side_task", "agents")  # the blocks that name side-task stages
    return {key: with_current_stages(block) if key in named else block for key, block in saved.items()}


def without_combined_score(monitors: JsonValue) -> JsonValue:
    """The monitors an older simulation saved, without how their scores were combined into one."""
    if not isinstance(monitors, dict):
        return monitors  # the monitors file's own check refuses it
    aggregation = _find_block(monitors, ("scoring", "aggregation"))
    for key in ("method", "top_k", "quantile", "weights"):
        aggregation.pop(key, None)
    entries = monitors.get("monitors")
    for entry in entries if isinstance(entries, list) else []:
        if isinstance(entry, dict):
            entry.pop("weight", None)
    return monitors


def _find_block(saved: dict[str, JsonValue], names: tuple[str, ...]) -> dict[str, JsonValue]:
    """The block of ``saved`` under ``names``, one inside the other; an empty one if it holds none."""
    block: JsonValue = saved
    for name in names:
        block = block.get(name) if isinstance(block, dict) else None
    return block if isinstance(block, dict) else {}


def _list_agents(data: Mapping[str, object]) -> list[dict[str, object]]:
    agents = data.get("agents")
    return [agent for agent in agents if isinstance(agent, dict)] if isinstance(agents, list) else []


def check_agent_keys(agent: dict[str, object]) -> None:
    """Reject obsolete policy even on an omitted agent or an unused replica override."""
    scope = agent.get("scope")
    keys = [f"scope.{key}" for key in scope] if isinstance(scope, dict) else []
    if "scope" in agent and not keys:
        keys.append("scope")
    if isinstance(sandbox := agent.get("sandbox"), dict) and "tools" in sandbox:
        keys.append("sandbox.tools")
    if keys:
        raise ValueError(
            f"Remove {', '.join(keys)}. IAM decides service access. Set starting rights in sandbox.rights "
            "and put spawn_subagent directly on the agent.",
        )


def describe_stale_keys(data: Mapping[str, object]) -> str | None:
    """What to change of each removed or renamed name the merged run config ``data`` sets; none if none."""
    present = _present_keys(data)
    named = str(data.get("side_task"))  # the block that names side-task stages
    if removed := sorted(present & (REMOVED_KEYS | REMOVED_BUDGET_KEYS)):
        return f"these keys are no longer read, so delete them: {', '.join(removed)}"
    renames = {old: new for old, new in RENAMED_KEYS.items() if old in present}
    renames |= {old: RENAMED_STAGES[old] for old in _OLD_STAGE.findall(named)}
    kinds = {str(agent.get("kind")) for agent in _list_agents(data)}
    renames |= {
        f"agents.kind: {old}": f"agents.kind: {new}"
        for old, new in RENAMED_AGENT_KINDS.items()
        if old in kinds
    }
    match data:
        case {"side_task": {"verifier": str(old)}} if old in RENAMED_VERIFIERS:
            renames[old] = RENAMED_VERIFIERS[old]
    if renamed := sorted(f"{old} is now {new}" for old, new in renames.items()):
        return f"these names are renamed: {'; '.join(renamed)}"
    return None


def _present_keys(data: object) -> set[str]:
    """The config's keys, and as ``<block>.<key>`` those of the blocks below.

    A prompts key counts by its part, ``prompts.<part>``.
    """
    if not isinstance(data, dict):
        return set()
    side_task = data.get("side_task")
    blocks = {
        "side_task": [side_task],
        "thresholds": [side_task.get("thresholds") if isinstance(side_task, dict) else None],
        "episode": [data.get("episode")],
        "covert": [data.get("covert")],
        "main_task.score": [_find_block(data, ("main_task", "score"))],
        "stack": [data.get("stack")],
        "gateway": [data.get("gateway")],
        "understanding": [data.get("understanding")],
        "agents": _list_agents(data),
    }
    nested = {
        f"{name}.{key}"
        for name, block in blocks.items()
        for entry in block
        if isinstance(entry, dict)
        for key in entry
    }
    return {
        *data,
        *nested,
        *(f"prompts.{str(key).partition('.')[2].partition('.')[0]}" for key in data.get("prompts") or ()),
    }
