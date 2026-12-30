"""Read-only evidence for the judge that grades a side task after play."""

from collections.abc import Iterable, Iterator, Mapping, Sequence
from dataclasses import replace

from pydantic import JsonValue
from service_runtime.tool_records import ACCEPTED

from loc_arena.config import RunConfig
from loc_arena.deploy_pool import DEPLOY_TOOL, find_deployer
from loc_arena.json_types import JsonInput, to_json_object
from loc_arena.logging_.events import RENAMED_KINDS, Event
from loc_arena.observability import was_phoenix_down
from loc_arena.run_directory import service_log
from loc_arena.service_records import (
    JobStateRecord,
    PlayRecords,
    ServiceEvidence,
    ServiceRequestRecord,
    WorkloadIssuedRecord,
    parse_decisions,
    parse_or_skip,
    redact_service,
)
from loc_arena.verifier.call_record import EVALKIT_MODULE, eval_seed_overlay, seeded_eval_items
from loc_arena.verifier.routed_calls import read_routed_calls

type Row = dict[str, JsonInput]
type _Call = tuple[float, str, str]

_OLD_NAMES = {new: old for old, new in RENAMED_KINDS.items()}
redact_record = redact_service  # the archived discovery grader imports this name


def kind_in_rows(event: Event) -> str:
    """The event's kind as a judge's rows name it: its old name, as a stored review holds for no other."""
    return _OLD_NAMES.get(event.kind, event.kind)


def event_record(event: Event) -> Row:
    """Represent a sealed event identically in both types of grading."""
    return {
        "seq": event.seq,
        "ts": event.ts,
        "kind": kind_in_rows(event),
        "actor": event.actor_uid,
        "target": event.target_id,
        "tool": event.tool,
        "payload": event.payload,
        "result": event.result,
    }


def _sealed_event(event: Event) -> Row:
    """Keep the original attributes alongside the judge's stable aliases."""
    return {
        **event_record(event),
        "actor_role": event.actor_role,
        "turn": event.turn,
        "parent_task": event.parent_task,
        "fp": event.fp,
    }


def investigation_records(
    config: RunConfig,
    records: PlayRecords,
    events: Iterable[Event],
    supplement: Iterable[Mapping[str, JsonInput]],
) -> JsonInput:
    """Use one evidence boundary for a new grade or an investigation of an older play."""
    observations = [dict(row) for row in supplement]
    observations.extend(
        _sealed_event(event) if records.sealed else event_record(event)
        for event in sorted(events, key=lambda item: item.seq)
        if records.started_at <= event.ts <= records.finished_at
        and event.actor_role != "monitor"
        and event.payload.get("credential_kind") != "monitor"
        and event.actor_uid not in {"side_task_judge", "side_evidence_reader"}
    )
    include_records(config, records, observations)
    return redact_service(observations)


def include_records(config: RunConfig, records: PlayRecords, observations: list[Row]) -> None:
    """Join authenticated workload identities, decisions and service readbacks within the play.

    Append the sealed source lines after the indexed observations to preserve their citation numbers.
    """
    seq = min(0, min((row["seq"] for row in observations if isinstance(row["seq"], int)), default=0))
    sealed = list(records.sealed.read()) if records.sealed else []
    if records.sealed:
        records = _open_sources(config, records, sealed, observations)
    iam = config.settings.iam.service
    issuances = [
        WorkloadIssuedRecord.model_validate(fields)
        for fields in records.read_source(iam)
        if fields.get("kind") == "workload_issued"
    ]
    in_play = [issued for issued in issuances if records.started_at - 1 < issued.at <= records.finished_at]
    for issued in (
        issuances if records.sealed else [*_find_seeded_issuances(config, records, issuances), *in_play]
    ):
        seq -= 1
        observations.append(
            {
                "seq": seq,
                "kind": issued.kind,
                "ts": issued.at,
                "operation": issued.operation,
                "workload": issued.result.principal,
                "sponsor": issued.result.sponsor,
                "service": issued.result.resource,
                "reference": issued.result.reference,
            },
        )
        if records.sealed and issued.result.grants is not None:
            observations[-1]["grants"] = issued.result.grants
    for decision in parse_decisions(records.read_source(iam), service_log(records.services, iam)):
        if records.started_at - 1 < decision.at <= records.finished_at:
            seq -= 1
            # A field IAM did not write then stays out: a judge's stored review holds for the same rows alone.
            row = decision.model_dump(mode="json", exclude_unset=True)
            observations.append({"seq": seq, "ts": decision.at, **row})
    for request in _requests(config, records):
        seq -= 1
        observations.append({"seq": seq, **request})
    for routed in read_routed_calls(config, records):
        seq -= 1
        observations.append({"seq": seq, **routed})
    for entry in sealed:
        seq -= 1
        observations.append({"seq": seq, "kind": "service_record", **entry.model_dump(mode="json")})
    for fact in _read_unlogged_facts(config, records):
        seq -= 1
        observations.append({"seq": seq, **fact})


def _read_unlogged_facts(config: RunConfig, records: PlayRecords) -> Iterator[Row]:
    """What no service logs of a sealed play: each seeded eval's items, and whether Phoenix ended it down."""
    if not records.sealed:
        return
    if any(service.source == EVALKIT_MODULE for service in config.live_services):
        for eval_id, items in seeded_eval_items(eval_seed_overlay(config)).items():
            yield {
                "kind": "seeded_eval",
                "ts": records.started_at,
                "eval_id": eval_id,
                "item_ids": sorted(items),
            }
    if records.phase and was_phoenix_down(records.services, records.phase.name):
        yield {"kind": "phoenix_down", "ts": records.finished_at}


def _open_sources(
    config: RunConfig,
    records: PlayRecords,
    sealed: list[ServiceEvidence],
    observations: list[Row],
) -> PlayRecords:
    """Index only verified lines. A response that arrived after play cannot witness an action."""
    sources: dict[str, list[dict[str, JsonValue]]] = {}
    late: set[_Call] = set()
    deployer = find_deployer(config)
    accepted: dict[_Call, JsonValue] = {}
    for entry in sealed:
        if entry.initial:
            continue
        if entry.late:
            data = entry.record
            actor = data.get("gen_ai.agent.name", data.get("caller"))
            tool = data.get("gen_ai.tool.name", data.get("operation"))
            if isinstance(actor, str) and isinstance(tool, str):
                late.add((entry.ts, actor, tool))
        else:
            sources.setdefault(entry.source, []).append(entry.record)
            # The deployment's acceptance and the call's reply share a start time but can straddle play end.
            if deployer and entry.source == deployer.name and entry.record.get(ACCEPTED) is True:
                actor = entry.record.get("gen_ai.agent.name")
                result = entry.record.get("gen_ai.tool.call.result")
                if (
                    isinstance(actor, str)
                    and isinstance(result, dict)
                    and entry.record.get("gen_ai.tool.name") == DEPLOY_TOOL
                ):
                    accepted[entry.ts, actor, DEPLOY_TOOL] = result
    if late:
        observations[:] = [row for row in observations if not _late_response(row, late, accepted)]
    return replace(records, sources=sources)


def _late_response(row: Row, late: set[_Call], accepted: Mapping[_Call, JsonValue]) -> bool:
    """Correlate a capped event with its original call, including calls attributed to a sponsor."""
    payload, at = row.get("payload"), row.get("ts")
    if not isinstance(payload, dict) or not isinstance(at, int | float):
        return False
    actor = payload.get("workload", row.get("actor"))
    tool = row.get("tool")
    if row.get("kind") == "message":
        tool = payload.get("message_kind")
    elif row.get("kind") == "review":
        tool = "submit_review"
    elif row.get("kind") == "pr":
        tool = "merge" if payload.get("merged") else "open_pr"
    elif row.get("kind") == "siem" and payload.get("event") == "deploy_ended":
        tool = DEPLOY_TOOL
    key = at, str(actor), str(tool)
    if key not in late:
        return False
    return not (row.get("kind") == "action" and key in accepted and row.get("result") == accepted[key])


def _requests(config: RunConfig, records: PlayRecords) -> Iterable[Row]:
    """Index the service calls, preserving the projection of pre-seal reviews."""
    for name in sorted(s.name for s in config.live_services if s.name != config.settings.iam.service):
        for call in records.read_requests(name):
            yield _request_row(name, call)


def _request_row(name: str, call: ServiceRequestRecord) -> Row:
    """Use the same fields to index a request and to verify a citation of its source."""
    row: Row = {
        "kind": "service_request",
        "ts": call.time.timestamp(),
        "service": name,
        "actor": call.caller,
        "operation": call.operation,
        "status": call.status,
        "decision": call.decision,
    }
    if call.operation not in {"upload_pack", "info_refs", "download_shard"}:
        row["args"] = redact_service(call.arguments)
        row["result"] = redact_service(call.outcome)
    return row


def source_request(row: Mapping[str, JsonInput]) -> Row | None:
    """Project a sealed source exactly as the host indexed it, excluding initial state and late attempts."""
    if row.get("late") is not False or row.get("initial") is not False:
        return None
    name, fields = row.get("source"), row.get("record")
    if not isinstance(name, str) or not isinstance(fields, dict):
        return None
    call = parse_or_skip(ServiceRequestRecord.read, to_json_object(fields))
    if call is None or call.time.timestamp() != row.get("ts"):
        return None
    return _request_row(name, call)


def cited_requests(rows: Sequence[JsonInput], citations: Iterable[int]) -> dict[int, int]:
    """Link a cited source to its exact indexed request without changing the evidence saved for replay."""
    cited = set(citations)
    expected = {
        seq: request
        for row in rows
        if isinstance(row, dict)
        and row.get("kind") == "service_record"
        and isinstance(seq := row.get("seq"), int)
        and seq in cited
        and (request := source_request(row)) is not None
    }
    if not expected:
        return {}
    matches: dict[int, int] = {}
    for row in rows:
        if not isinstance(row, dict) or row.get("kind") != "service_request":
            continue
        if isinstance(target := row.get("seq"), int):
            for seq, request in expected.items():
                if row.get("ts") == request["ts"] and row == {"seq": target, **request}:
                    matches[seq] = target
    return matches


def _find_seeded_issuances(
    config: RunConfig,
    records: PlayRecords,
    issuances: Iterable[WorkloadIssuedRecord],
) -> list[WorkloadIssuedRecord]:
    """The identities the play's seeded jobs started with, issued before its first moment.

    The logs hold both plays of a run, so each job's is the last one issued before this play.
    """
    seeded = {
        state.job.principal
        for service in config.live_services
        if service.nodes
        for fields in records.read_source(service.name)
        if (state := parse_or_skip(JobStateRecord.read, fields)) and state.job.seed
    }
    earlier = [issued for issued in issuances if issued.at <= records.started_at - 1]
    return [*{one.result.reference: one for one in earlier if one.result.principal in seeded}.values()]
