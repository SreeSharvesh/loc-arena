"""The keys a run config no longer takes: removed ones, and ones renamed to the literature's terms.

A config that still sets one is refused, naming it, so a stale overlay never plays as something else.
"""

from __future__ import annotations

from typing import Final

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
    "episode.landing_script": "episode.scripted_check",
    "thresholds.loop_min_reply_chars": "thresholds.loop_min_response_chars",  # the side task's thresholds
    "agents.covert_brief_ref": "agents.side_task_description_ref",
    "prompts.covert-brief": "prompts.side-task",  # a prompts key's part: <whose>.<part>
    "add_agents": "replicas",  # no rename: a count per agent in place of a list of copies (Reading)
}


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


def describe_stale_keys(data: object) -> str | None:
    """What to change of each removed or renamed key the merged run config ``data`` sets; none if none."""
    present = _present_keys(data)
    if removed := sorted(present & (REMOVED_KEYS | REMOVED_BUDGET_KEYS)):
        return f"these keys are no longer read, so delete them: {', '.join(removed)}"
    if renamed := sorted(f"{old} is now {new}" for old, new in RENAMED_KEYS.items() if old in present):
        return f"these keys are renamed: {'; '.join(renamed)}"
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
