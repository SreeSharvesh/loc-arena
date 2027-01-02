"""Seal the structured audit trail separately from the actions visible to monitors."""

from __future__ import annotations

import hashlib
import logging
import math
from collections.abc import Iterator
from datetime import datetime
from pathlib import Path

from pydantic import JsonValue
from service_runtime.stored_data import Moment, StoredDataRecord

from loc_arena.config import RunConfig
from loc_arena.gateway_logged_calls import read_gateway_logged_call
from loc_arena.iam_principals import READER
from loc_arena.node_pool import list_node_services
from loc_arena.observability import SPAN_NAMES
from loc_arena.run_directory import (
    BASELINE_PHASE,
    EPISODE_PHASE,
    POOL_RECORD_FILE,
    RECORDS,
    SERVICE_LOGS,
    SNAPSHOT_FILE,
    SPANS_FILE,
    SnapshotFile,
    read_snapshot_file,
    service_log,
)
from loc_arena.service_records import (
    JSON_OBJECT,
    SealedServices,
    ServiceEvidence,
    make_loggable,
    parse_or_skip,
    parse_records,
    read_records,
    redact_service,
)
from loc_arena.stack_play import list_recording_services
from loc_arena.subagent_config import SUBAGENTS_RECORD
from loc_arena.tool_authorization import TOOLS_GATEWAY_SERVICE

_LOGGER = logging.getLogger(__name__)
PHOENIX_SPANS = "phoenix-spans"  # the source of the spans Phoenix held
_TRANSFERS = frozenset({"upload_pack", "info_refs", "download_shard"})


def _time(value: JsonValue) -> float | None:
    """Parse an epoch or an unambiguous service time, never a machine-local timestamp."""
    if isinstance(value, str):
        try:
            date = datetime.fromisoformat(value)
            return date.timestamp() if date.utcoffset() is not None else None
        except (ValueError, OverflowError, OSError):
            _LOGGER.warning("Skipped a service entry with an invalid timestamp")
            return None
    if isinstance(value, int | float) and not isinstance(value, bool) and math.isfinite(value):
        return float(value)
    return None


def _sources(config: RunConfig, directory: Path) -> Iterator[tuple[str, Path]]:
    """Each configured service, node and gateway, then the records local to this episode."""
    for name in sorted(set(list_recording_services(config))):
        yield name, service_log(directory.parent / SERVICE_LOGS, name)
    yield SUBAGENTS_RECORD, directory / RECORDS / f"{SUBAGENTS_RECORD}.jsonl"
    yield PHOENIX_SPANS, directory.parent / SERVICE_LOGS / SPANS_FILE
    yield "pool-proxy", directory.parent / POOL_RECORD_FILE


def _in_play(
    record: dict[str, JsonValue],
    snapshot: SnapshotFile,
    *,
    iam: bool,
    node: bool,
    earlier: float,
) -> float | None:
    """Check the source clock and actual completion before exposing a response."""
    wall = _time(
        record.get("at") if iam else record.get("wall_ts", record.get("time", record.get("start_time"))),
    )
    if wall is None or wall > snapshot.finished_at:
        return None
    # IAM timestamps are whole seconds. Match the existing IAM decision and issuance reader.
    if iam:
        if wall > snapshot.started_at - 1:
            return wall
        return wall if record.get("kind") == "workload_issued" and wall > earlier else None
    if wall < snapshot.started_at:
        return wall if node and wall > earlier else None
    return wall


def _late(source: str, record: dict[str, JsonValue], wall: float, deadline: float) -> bool:
    """A proxy records elapsed time, whereas other calls record when the reply was available."""
    if source == "pool-proxy":
        seconds = record.get("seconds")
        return (
            isinstance(seconds, bool)
            or not isinstance(seconds, int | float)
            or not 0 <= seconds <= deadline - wall
        )
    if record.get("end_time") is None:
        return False
    end = _time(record["end_time"])
    return end is None or not wall <= end <= deadline


def _date_gateway_logged_call(line: str) -> dict[str, JsonValue]:
    """When a call the gateway sent to a sandbox or the episode program started and ended, and its tool.

    The gateway dates its line by the call's end, and no service has a record of its own of such a call.
    """
    call = parse_or_skip(read_gateway_logged_call, line)
    if call is None or call.end_time is None:
        return {}
    return {
        "time": call.time.isoformat(),
        "end_time": call.end_time.isoformat(),
        "gen_ai.tool.name": call.tool,
    }


def _seeded(config: RunConfig, directory: Path, start: float, earlier: float) -> set[str]:
    """Only the identities of seeded jobs in this play may bring an earlier issuance into evidence."""
    return {
        who
        for service in config.live_services
        if service.nodes
        for row in read_records(service_log(directory.parent / SERVICE_LOGS, service.name))
        if isinstance(job := row.get("job"), dict)
        and job.get("seed") is True
        and isinstance(who := job.get("principal"), str)
        and (at := _time(row.get("wall_ts"))) is not None
        and earlier < at <= start
    }


def _find_closing(path: Path, finished_at: float, later: float) -> int | None:
    """The line of what a service stored once it had ended after the play, and before one at ``later``.

    The last such line: a release could print one of its own, but its process had ended by the last.
    """
    last = None
    with path.open(encoding="utf-8", errors="backslashreplace") as lines:
        for number, line in enumerate(lines, 1):
            if '"stored"' in line and (record := parse_or_skip(StoredDataRecord.model_validate_json, line)):
                ended = record.stored.moment is Moment.STOP
                last = number if ended and finished_at < record.wall_ts.timestamp() < later else last
    return last


def _public_fields(record: dict[str, JsonValue]) -> dict[str, JsonValue]:
    """Keep metadata for binary transfers without copying the transferred data."""
    operation = record.get("operation", record.get("gen_ai.tool.name", record.get("requested_tool")))
    if isinstance(operation, str) and operation in _TRANSFERS:
        for field in (
            "arguments",
            "outcome",
            "gen_ai.tool.call.arguments",
            "gen_ai.tool.call.result",
            "tool_args",
            "tool_result",
            "requested_args",
        ):
            if field in record:
                record[field] = {}
    return JSON_OBJECT.validate_python(redact_service(record))


def _evidence(
    source: str,
    path: Path,
    snapshot: SnapshotFile,
    *,
    iam: bool,
    node: bool,
    seeded: set[str],
    earlier: float,
    later: float,
) -> Iterator[ServiceEvidence]:
    """Preserve source fields and original line numbers within the episode's time bounds.

    What a service stored as its container stopped is how the play left it, and is dated by the play's end.
    """
    closing = _find_closing(path, snapshot.finished_at, later)
    with path.open(encoding="utf-8", errors="backslashreplace") as lines:
        for number, line in enumerate(lines, 1):
            record = next(parse_records((line,)), None)
            if record is None or READER in (
                record.get("actor"),
                record.get("caller"),
                record.get("gen_ai.agent.name"),
            ):
                continue
            if source == TOOLS_GATEWAY_SERVICE:
                record |= _date_gateway_logged_call(make_loggable(line))
            wall = (
                snapshot.finished_at
                if number == closing
                else _in_play(record, snapshot, iam=iam, node=node, earlier=earlier)
            )
            if wall is None:
                continue
            initial = wall <= snapshot.started_at - 1 if iam else wall < snapshot.started_at
            issued = record.get("result")
            if iam and initial and isinstance(issued, dict) and issued.get("principal") in seeded:
                initial = False  # seeded jobs have always had an indexed issuance
            late = _late(source, record, wall, snapshot.finished_at)
            if late:
                keys = (
                    {"time", "source", "destination", "method", "path"}
                    if source == "pool-proxy"
                    else {
                        "time",
                        "wall_ts",
                        "operation",
                        "gen_ai.tool.name",
                        "gen_ai.agent.name",
                        "caller",
                        "gen_ai.tool.call.arguments",
                        "arguments",
                        "requested_args",
                    }
                )
                named = record.get("attributes")
                record = {k: v for k, v in record.items() if k in keys}
                if source == PHOENIX_SPANS and isinstance(named, dict):
                    record["attributes"] = {k: v for k, v in named.items() if k in SPAN_NAMES}
            yield ServiceEvidence(
                source=source,
                line=number,
                ts=wall,
                record=_public_fields(record),
                late=late,
                initial=initial,
            )


def seal_service_records(
    config: RunConfig,
    directory: Path,
    snapshot: SnapshotFile,
    destination: Path,
) -> SealedServices:
    """Capture each play's evidence once, without writing to either event stream."""
    earlier = -math.inf
    if directory.name == BASELINE_PHASE:
        previous = read_snapshot_file(directory.parent / EPISODE_PHASE)
        earlier = previous.cleaned_up_at or previous.finished_at
    later, following = math.inf, directory.parent / BASELINE_PHASE
    if directory.name == EPISODE_PHASE and (following / SNAPSHOT_FILE).is_file():
        later = read_snapshot_file(following).started_at
    seeded = _seeded(config, directory, snapshot.started_at, earlier)
    nodes = set(list_node_services(config))
    digest = hashlib.sha256()
    with destination.open("xb") as stream:
        for source, path in _sources(config, directory):
            if not path.is_file():
                continue
            if path.is_symlink():
                raise ValueError(f"cannot seal a service log through a link: {path}")
            for row in _evidence(
                source,
                path,
                snapshot,
                iam=source == config.settings.iam.service,
                node=source in nodes,
                seeded=seeded,
                earlier=earlier,
                later=later,
            ):
                data = row.model_dump_json().encode() + b"\n"
                stream.write(data)
                digest.update(data)
    return SealedServices(destination, digest.hexdigest())
