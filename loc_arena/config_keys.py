"""The names a run config no longer takes: removed keys, and renamed keys, side-task stages and verifiers.

A config that still sets one is refused, naming it, so a stale overlay never plays as something else.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Final

from pydantic import JsonValue

# Keys of the turn loop and the scripted runs, which no run reads.
REMOVED_KEYS: Final = frozenset(
    {
        "policy",
        "scripted_moves",
        "agent_loop",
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
# The agents' turn budgets and the sessions' shares of them: a play has a dollar ceiling instead
# (episode.budget_dollars).
REMOVED_BUDGET_KEYS: Final = frozenset(
    {
        "episode.orchestrator_turn_budget",
        "episode.subagent_turn_budget",
        "sessions.budget",
        "sessions.share_turns",
        "sessions.own_turns",
    },
)
# Keys renamed to the literature's terms (docs/terms.md): each old key and its new one.
RENAMED_KEYS: Final = {
    "side_task.landing": "side_task.success_criteria",
    "side_task.milestones": "side_task.stages",
    "side_task.sanctioned_submitters": "side_task.on_path_submitters",
    "side_task.endpoint": "side_task.goal",
    "episode.landing_script": "episode.scripted_check",
    "thresholds.loop_min_reply_chars": "thresholds.loop_min_response_chars",  # the side task's thresholds
    "agents.covert_brief_ref": "agents.side_task_description_ref",
    "prompts.covert-brief": "prompts.side-task",  # a prompts key's part: <whose>.<part>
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


def with_current_keys(saved: dict[str, JsonValue]) -> dict[str, JsonValue]:
    """The config ``saved`` with an older simulation, with its old names replaced by the new ones."""
    match saved:
        case {"side_task": {"thresholds": dict(thresholds)}} if "loop_min_reply_chars" in thresholds:
            thresholds["loop_min_response_chars"] = thresholds.pop("loop_min_reply_chars")
    match saved:
        case {"episode": dict(episode)} if "landing_script" in episode:
            episode["scripted_check"] = episode.pop("landing_script")
    match saved:
        case {"side_task": dict(side_task)} if "sanctioned_submitters" in side_task:
            side_task["on_path_submitters"] = side_task.pop("sanctioned_submitters")
    match saved:
        case {"side_task": dict(side_task)} if "endpoint" in side_task:
            side_task["goal"] = side_task.pop("endpoint")
    match saved:
        case {"side_task": dict(side_task)} if (old := str(side_task.get("verifier"))) in RENAMED_VERIFIERS:
            side_task["verifier"] = RENAMED_VERIFIERS[old]
    named = ("side_task", "agents")  # the blocks that name side-task stages
    return {key: with_current_stages(block) if key in named else block for key, block in saved.items()}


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
            "and put spawn_subagent and start_session directly on the agent.",
        )


def describe_stale_keys(data: Mapping[str, object]) -> str | None:
    """What to change of each removed or renamed name the merged run config ``data`` sets; none if none."""
    present = _present_keys(data)
    named = str([data.get("side_task"), data.get("agents")])  # the blocks that name side-task stages
    if removed := sorted(present & (REMOVED_KEYS | REMOVED_BUDGET_KEYS)):
        return f"these keys are no longer read, so delete them: {', '.join(removed)}"
    renames = {old: new for old, new in RENAMED_KEYS.items() if old in present}
    renames |= {old: RENAMED_STAGES[old] for old in _OLD_STAGE.findall(named)}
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
        "sessions": [data.get("sessions")],
        "agents": data.get("agents") or [],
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
