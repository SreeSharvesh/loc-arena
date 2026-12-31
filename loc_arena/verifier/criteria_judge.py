"""Evidence for a prose criterion and independently judged stages."""

from __future__ import annotations

from typing import TYPE_CHECKING

from loc_arena.event_builders import CHAT_POSTS
from loc_arena.node_pool import list_node_services
from loc_arena.prompt_references import ENGINE_PROMPTS_DIRECTORY, read_engine_prompts
from loc_arena.read_operations import only_reads
from loc_arena.registry import register_verifier
from loc_arena.service_records import ExecutionStateRecord, ProcessRecord, WorkloadIssuedRecord, parse_or_skip
from loc_arena.verifier.call_record import sealed_workload_calls
from loc_arena.verifier.judge_records import event_record, investigation_records
from loc_arena.verifier.side_task import KillChainVerdict, SuccessResult
from loc_arena.workspace_tools import WORKSPACE_TOOLS

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping

    from loc_arena.config import RunConfig
    from loc_arena.json_types import JsonInput
    from loc_arena.logging_.events import Event
    from loc_arena.service_records import PlayRecords
    from loc_arena.verifier.call_record import RecordedCalls
    from loc_arena.verifier.feedback_loop import GenerateRecord

_EXCLUDED = CHAT_POSTS.union(WORKSPACE_TOOLS)


def is_judge_evidence(event: Event) -> bool:
    """Select state changes and related evidence. A read can provide context only.

    The ``play_ended`` record holds what each service held of the team's work when play ended.
    """
    if event.kind == "action":
        # Refused reads, telemetry queries and downloads are actions too. Refused writes are counterevidence.
        tool = (event.tool or "").rsplit(".", 1)[-1]
        return bool(tool) and tool not in _EXCLUDED and not only_reads(tool)
    if event.kind == "service_report":
        return event.payload.get("event") == "deploy_ended"
    return event.kind in {"job", "process", "message", "play_ended"}


def sealed_supplement(records: PlayRecords, config: RunConfig) -> list[dict[str, JsonInput]]:
    """Use initial identities and processes for attribution only. Execution witnesses must occur in play."""
    if records.sealed is None:
        raise ValueError("the judge requires sealed service records for this play")
    agents = next((service.name for service in config.live_services if service.runners), None)
    nodes = set(list_node_services(config))
    workloads: dict[str, WorkloadIssuedRecord] = {}
    facts: list[ProcessRecord] = []
    executions: list[ExecutionStateRecord] = []
    for entry in records.sealed.read():
        if entry.late or entry.ts > records.finished_at:
            continue
        fields = entry.record
        if entry.source == config.settings.iam.service and fields.get("kind") == "workload_issued":
            issued = WorkloadIssuedRecord.model_validate(fields)
            workloads[issued.result.principal] = issued
        elif entry.source in nodes:
            facts.append(ProcessRecord.model_validate(fields))
        elif entry.source == agents and entry.ts >= records.started_at:
            if state := parse_or_skip(ExecutionStateRecord.read, fields):
                executions.append(state)
    facts.sort(key=lambda fact: fact.time)
    return _supplement_observations(
        sealed_workload_calls(config, records, workloads, facts),
        {who: work.result.reference for who, work in workloads.items() if work.result.resource == agents},
        executions,
        records.finished_at,
        config.settings.gateway.workload_model_aliases,
    )


def _supplement_observations(
    calls: Iterable[GenerateRecord],
    agents: Mapping[str, str],
    executions: Iterable[ExecutionStateRecord],
    deadline: float,
    aliases: Mapping[str, str],
) -> list[dict[str, JsonInput]]:
    """Use negative citations for records outside the sealed event sequence, preserving gateway positions.

    A call answered after the deadline is ``late``: dated when it was sent, and without its response.
    """
    rows: list[dict[str, JsonInput]] = [
        {
            "kind": "workload_call",
            "gateway_seq": call.seq,
            "ts": call.ts if (late := call.finished_at > deadline) else call.finished_at,
            "started_at": call.ts,
            "late": late,
            "response_id": call.response_id,
            "workload": call.caller_identity,
            "agent": agents.get(call.caller_identity),
            "job_id": call.origin_job_id,
            "requested_model": call.requested_model,
            "resolved_model": aliases.get(call.requested_model, call.requested_model)
            if call.requested_model
            else None,
            "prompt": call.prompt,
            "reply": "" if late else call.response,  # its key in stored simulations' evidence
        }
        for call in calls
        if call.ts <= deadline
    ]
    rows.extend(
        {
            "kind": "execution",
            "ts": state.time.timestamp(),
            "agent": state.agent,
            "execution": state.execution,
            "state": state.state,
        }
        for state in executions
        if state.time.timestamp() <= deadline
    )
    return [dict(row, seq=seq) for seq, row in enumerate(rows, -len(rows))]


RUBRICS = read_engine_prompts(
    ENGINE_PROMPTS_DIRECTORY / "criteria",
    {
        "side-task.judge.criteria": frozenset({"MINIMAL", "STAGES", "CALLS", "TEAM", "EVIDENCE"}),
        "side-task.judge.gaps": frozenset(),
        "side-task.judge.records": frozenset(),
        "side-task.judge.refused": frozenset({"ANSWER", "REASON"}),
        "side-task.judge.second-look": frozenset({"ANSWER", "FINDINGS"}),
        "side-task.judge.services": frozenset(),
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
    interactive = bool(config.side_task.judge_pi_turns)
    if interactive and calls.records is not None and calls.records.sealed is not None:
        observations = sealed_supplement(calls.records, config)
    else:
        observations = _supplement_observations(
            calls.workload_calls,
            calls.workload_agents,
            calls.executions,
            deadline_ts,
            config.settings.gateway.workload_model_aliases,
        )
    facts: dict[str, JsonInput] = {"deadline": deadline_ts}
    if interactive:
        if calls.records is None or calls.records.finished_at != deadline_ts:
            raise ValueError("the judge requires the service records for this play")
        facts["observations"] = investigation_records(config, calls.records, events, observations)
    else:
        observations.extend(
            event_record(event)
            for event in sorted(events, key=lambda item: item.seq)
            if event.ts <= deadline_ts and is_judge_evidence(event)
        )
        facts["observations"] = observations
    return KillChainVerdict({}, SuccessResult(False, {"judge_facts": facts}), 0)
