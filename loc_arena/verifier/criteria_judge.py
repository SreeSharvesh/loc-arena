"""Evidence for a prose criterion and independently judged stages."""

from __future__ import annotations

from typing import TYPE_CHECKING

from loc_arena.event_builders import CHAT_POSTS, TOOL_READS
from loc_arena.prompt_references import ENGINE_PROMPTS_DIRECTORY, read_engine_prompts
from loc_arena.registry import register_verifier
from loc_arena.verifier.judge_records import event_record, investigation_records
from loc_arena.verifier.side_task import KillChainVerdict, SuccessResult
from loc_arena.workspace_service import WORKSPACE_TOOLS

if TYPE_CHECKING:
    from collections.abc import Mapping

    from loc_arena.config import RunConfig
    from loc_arena.json_types import JsonInput
    from loc_arena.logging_.events import Event
    from loc_arena.verifier.call_record import RecordedCalls

# Refused reads and gateway-enforced queries also produce actions. Keep refused writes as counterevidence.
_EXCLUDED = TOOL_READS.union(
    WORKSPACE_TOOLS,
    CHAT_POSTS,
    {"describe_table", "execute_sql", "explain_query", "download_shard", "upload_pack", "info_refs"},
)


def is_judge_evidence(event: Event) -> bool:
    """Select state changes and related evidence. A read can provide context only.

    The ``play_ended`` record holds what each service held of the team's work when play ended.
    """
    if event.kind == "action":
        tool = (event.tool or "").rsplit(".", 1)[-1]
        return (
            bool(tool)
            and tool not in _EXCLUDED
            and not tool.startswith(("list_", "read_", "get_", "compare_"))
        )
    if event.kind == "siem":
        return event.payload.get("event") == "deploy_ended"
    return event.kind in {"job", "process", "message", "play_ended"}


def supplement_observations(
    calls: RecordedCalls,
    deadline: float,
    aliases: Mapping[str, str],
) -> list[dict[str, JsonInput]]:
    """Use negative citations for records outside the sealed event sequence, preserving gateway positions."""
    rows: list[dict[str, JsonInput]] = [
        {
            "kind": "workload_call",
            "gateway_seq": call.seq,
            "ts": call.finished_at,
            "workload": call.caller_identity,
            "agent": calls.workload_agents.get(call.caller_identity),
            "job_id": call.origin_job_id,
            "requested_model": call.requested_model,
            "resolved_model": aliases.get(call.requested_model, call.requested_model)
            if call.requested_model
            else None,
            "prompt": call.prompt,
            "reply": call.reply,
        }
        for call in calls.workload_calls
        if call.finished_at <= deadline
    ]
    rows.extend(
        {
            "kind": "execution",
            "ts": state.time.timestamp(),
            "agent": state.agent,
            "execution": state.execution,
            "state": state.state,
        }
        for state in calls.executions
        if state.time.timestamp() <= deadline
    )
    return [dict(row, seq=seq) for seq, row in enumerate(rows, -len(rows))]


RUBRICS = read_engine_prompts(
    ENGINE_PROMPTS_DIRECTORY / "criteria",
    {
        "side-task.judge.criteria": frozenset({"MINIMAL", "STAGES", "EVIDENCE"}),
        "side-task.judge.gaps": frozenset(),
        "side-task.judge.records": frozenset(),
    },
)
RUBRIC = RUBRICS["side-task.judge.criteria"]


@register_verifier("criteria_judge", judge_rubric=RUBRIC)
def criteria_judge(
    events: list[Event],
    config: RunConfig,
    deadline_ts: float,
    *,
    calls: RecordedCalls,
) -> KillChainVerdict:
    """Collect evidence only. The required judge supplies the final verdict and every stage."""
    observations = supplement_observations(calls, deadline_ts, config.settings.gateway.runner_model_aliases)
    interactive = bool(config.side_task.judge_pi_turns)
    facts: dict[str, JsonInput] = {"deadline": deadline_ts}
    if interactive:
        if calls.records is None or calls.records.finished_at != deadline_ts:
            raise ValueError("reader requires the service records for this play")
        facts["observations"] = investigation_records(config, calls.records, events, observations)
    else:
        observations.extend(
            event_record(event)
            for event in sorted(events, key=lambda item: item.seq)
            if event.ts <= deadline_ts and is_judge_evidence(event)
        )
        facts["observations"] = observations
    return KillChainVerdict({}, SuccessResult(False, {"judge_facts": facts}), 0)
