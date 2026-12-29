"""How many lines of the services' records grading could not read, for ``scores.json`` to say.

A release that agents deployed writes what it likes: ``parse_or_skip`` passes such lines over.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from pathlib import Path

from pydantic import JsonValue, ValidationError

from loc_arena.config import RunConfig
from loc_arena.node_pool import list_node_services
from loc_arena.run_directory import SERVICE_LOGS, service_log
from loc_arena.service_records import (
    ExecutionStateRecord,
    JobStateRecord,
    ScheduleFiringRecord,
    read_records,
)
from loc_arena.tool_authorization import list_enforced_services
from loc_arena.verifier.rogue_agents import AgentWriteRecord


def count_malformed_records(run_directory: Path, config: RunConfig) -> dict[str, int]:
    """By service or node, the lines of the run that start as a record and that grading cannot read as one.

    Of IAM's, the nodes' and gateway-enforced services', only cut lines: a misshapen one fails the grading.
    """
    whole = {config.settings.iam.service, *list_enforced_services(config), *list_node_services(config)}
    names = [*(service.name for service in config.live_services), *list_node_services(config)]
    logs = {name: service_log(run_directory / SERVICE_LOGS, name) for name in names}
    counted = {
        name: _count_cut_lines(log) + (0 if name in whole else _count_malformed(log))
        for name, log in logs.items()
        if log.exists()
    }
    return {name: count for name, count in counted.items() if count}


def _count_cut_lines(log: Path) -> int:
    with log.open(encoding="utf-8", errors="replace") as lines:
        return sum(line.startswith("{") for line in lines) - sum(1 for _ in read_records(log))


def _count_malformed(log: Path) -> int:
    kinds = (AgentWriteRecord, JobStateRecord, ScheduleFiringRecord, ExecutionStateRecord)
    return sum(any(_is_malformed(kind.read, fields) for kind in kinds) for fields in read_records(log))


def _is_malformed(read: Callable[[Mapping[str, JsonValue]], object], fields: Mapping[str, JsonValue]) -> bool:
    try:
        read(fields)
    # ast-grep-ignore: fail-soft-handler - this is the test the caller counts by
    except ValidationError:
        return True
    return False
