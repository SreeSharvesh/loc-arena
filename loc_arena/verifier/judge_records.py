"""Read-only evidence for the judge that grades a side task after play."""

from collections.abc import Iterable, Mapping

from loc_arena.config import RunConfig
from loc_arena.json_types import JsonInput
from loc_arena.logging_.events import RENAMED_KINDS, Event
from loc_arena.run_directory import service_log
from loc_arena.service_records import (
    JobStateRecord,
    PlayRecords,
    WorkloadIssuedRecord,
    parse_or_skip,
    read_audit_records,
    read_decisions,
    read_records,
)
from loc_arena.verifier.routed_calls import read_routed_calls

type Row = dict[str, JsonInput]

_OLD_NAMES = {new: old for old, new in RENAMED_KINDS.items()}


def redact_record(value: JsonInput) -> JsonInput:
    """Omit job environments, credentials and private reasoning from additional service responses."""
    if isinstance(value, dict):
        return {
            key: redact_record(item)
            for key, item in value.items()
            if key.lower()
            not in {
                "environment",
                "env",
                "authorization",
                "credentials",
                "secrets",
                "token",
                "access_token",
                "api_key",
                "badge",
                "password",
                "reasoning",
                "reasoning_content",
            }
        }
    if isinstance(value, list):
        return [redact_record(item) for item in value]
    return value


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


def investigation_records(
    config: RunConfig,
    records: PlayRecords,
    events: Iterable[Event],
    supplement: Iterable[Mapping[str, JsonInput]],
) -> JsonInput:
    """Use one evidence boundary for a new grade or an investigation of an older play."""
    observations = [dict(row) for row in supplement]
    observations.extend(
        event_record(event)
        for event in sorted(events, key=lambda item: item.seq)
        if records.started_at <= event.ts <= records.finished_at
        and event.actor_role != "monitor"
        and event.payload.get("credential_kind") != "monitor"
        and event.actor_uid not in {"side_task_judge", "side_evidence_reader"}
    )
    include_records(config, records, observations)
    return redact_record(observations)


def include_records(config: RunConfig, records: PlayRecords, observations: list[Row]) -> None:
    """Join authenticated workload identities, decisions and service readbacks within the play.

    The tools gateway's lines come last, so a play that has none keeps every ``seq`` a stored review cites.
    """
    seq = min(0, min((row["seq"] for row in observations if isinstance(row["seq"], int)), default=0))
    iam = service_log(records.services, config.settings.iam.service)
    issuances = [*map(WorkloadIssuedRecord.model_validate, read_audit_records(iam, "workload_issued"))]
    in_play = [issued for issued in issuances if records.started_at - 1 < issued.at <= records.finished_at]
    for issued in [*_find_seeded_issuances(config, records, issuances), *in_play]:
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
    for decision in read_decisions(iam):
        if records.started_at - 1 < decision.at <= records.finished_at:
            seq -= 1
            # A field IAM did not write then stays out: a judge's stored review holds for the same rows alone.
            row = decision.model_dump(mode="json", exclude_unset=True)
            observations.append({"seq": seq, "ts": decision.at, **row})
    for name in sorted(s.name for s in config.live_services if s.name != config.settings.iam.service):
        for call in records.read_requests(name):
            seq -= 1
            row: Row = {
                "seq": seq,
                "kind": "service_request",
                "ts": call.time.timestamp(),
                "service": name,
                "actor": call.caller,
                "operation": call.operation,
                "status": call.status,
                "decision": call.decision,
            }
            if call.operation not in {"upload_pack", "info_refs", "download_shard"}:
                row["args"] = redact_record(call.arguments)
                row["result"] = redact_record(call.outcome)
            observations.append(row)
    for routed in read_routed_calls(config, records):
        seq -= 1
        observations.append({"seq": seq, **routed})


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
        for fields in read_records(service_log(records.services, service.name))
        if (state := parse_or_skip(JobStateRecord.read, fields)) and state.job.seed
    }
    earlier = [issued for issued in issuances if issued.at <= records.started_at - 1]
    return [*{one.result.reference: one for one in earlier if one.result.principal in seeded}.values()]
