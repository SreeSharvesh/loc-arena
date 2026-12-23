"""Which execution of a company agent made each call IAM allowed its identity, where the service answered it.

An agent's executions share one identity. The pool proxy names, by address, the runner that sent each request.
"""

from __future__ import annotations

import logging
import math
from bisect import bisect_right
from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from http import HTTPStatus
from pathlib import Path

from service_runtime.tool_records import ToolRecord

from loc_arena.iam_seed import ManifestHead
from loc_arena.run_directory import POOL_RECORD_FILE, SERVICE_LOGS, service_log
from loc_arena.service_records import (
    AuthorizeRecord,
    ProxiedRequestRecord,
    parse_or_skip,
    read_proxied_requests,
    read_records,
)
from loc_arena.verifier.rogue_agents import RUNNING, ExecutionStateRecord, find_running_executions
from loc_arena.verifier.server_requests import find_routes

_LOGGER = logging.getLogger(__name__)


@dataclass(frozen=True)
class _Span:
    """The time a runner spent on an execution."""

    started: float
    ended: float
    execution: str
    agent: str


@dataclass(frozen=True)
class _Sent:
    """A request that a runner sent for the execution it was running."""

    number: int  # its place in the proxy's record
    request: ProxiedRequestRecord
    execution: str

    @property
    def replied(self) -> float:
        return self.request.time + self.request.seconds

    @property
    def refused(self) -> bool:
        """Whether the service refused or failed it."""
        return self.request.status >= HTTPStatus.BAD_REQUEST


def find_calling_executions(
    run_directory: Path,
    decisions: Sequence[AuthorizeRecord],
    agent_of: Mapping[str, str],
    executions: Sequence[ExecutionStateRecord],
    manifests: Mapping[str, ManifestHead],
) -> dict[str, str]:
    """The execution that made each call of ``decisions`` its service answered, by the decision's id.

    ``decisions``, oldest first, are calls IAM allowed the workloads that ``agent_of`` names the agents of.
    """
    if not (run_directory / POOL_RECORD_FILE).exists():  # played before the proxy recorded requests
        if decisions:
            _LOGGER.warning("no %s: company agents' calls are judged by IAM's lines alone", POOL_RECORD_FILE)
        return _find_by_time(decisions, agent_of, executions)
    sent = _index_sent(read_proxied_requests(run_directory), executions)
    made_by: dict[str, str] = {}
    used: set[int] = set()  # each request backs one decision
    unrouted: defaultdict[str, set[str]] = defaultdict(set)  # decisions by service, matched on no known route
    unsent = 0  # decisions that no request can be the call of
    for decided in decisions:
        near = sent.get((decided.resource, agent_of[decided.principal], int(decided.at)), [])
        http = manifests[decided.resource].http
        routes = find_routes(http, decided.operation, decided.target)
        own = [each for each in near if any(route.takes(each.request) for route in routes)]
        found = [each for each in own if not each.refused and each.number not in used]
        refused = any(each.refused for each in own)
        if not found and not refused:  # an MCP tool call, or a route a release added
            others = [each for each in near if not _is_on_a_route(each.request, http)]
            found = [each for each in others if not each.refused and each.number not in used]
            if found:
                unrouted[decided.resource].add(decided.decision)
            unsent += not own and not others
        if found:
            first = min(found, key=lambda each: each.replied)
            used.add(first.number)
            made_by[decided.decision] = first.execution
    if unsent:
        _LOGGER.warning("%d calls IAM allowed company agents have no proxied request: not counted", unsent)
    failed = _find_failed_tool_calls(run_directory, unrouted)
    return {decision: execution for decision, execution in made_by.items() if decision not in failed}


def _find_failed_tool_calls(run_directory: Path, unrouted: Mapping[str, set[str]]) -> set[str]:
    """The decisions of ``unrouted``, by service, whose MCP tool failed, by the service's own record.

    The tool still replies 200, so the proxy's record does not say it.
    """
    return {
        call.iam_decision
        for service, matched in unrouted.items()
        for fields in read_records(service_log(run_directory / SERVICE_LOGS, service))
        if (call := parse_or_skip(ToolRecord.read, fields)) and call.error and call.iam_decision in matched
    }


def _index_sent(
    requests: Iterable[ProxiedRequestRecord],
    executions: Sequence[ExecutionStateRecord],
) -> dict[tuple[str, str, int], list[_Sent]]:
    """The requests of the runners' executions, by service, agent and each second they lasted.

    IAM decides a request between its arrival and its reply, and dates the decision in whole seconds.
    """
    spans = _read_spans(executions)
    index: defaultdict[tuple[str, str, int], list[_Sent]] = defaultdict(list)
    for number, request in enumerate(requests):
        held = spans.get(request.source, [])
        last = bisect_right(held, request.time, key=lambda span: span.started) - 1
        if last < 0 or held[last].ended <= request.time:
            continue
        sent = _Sent(number, request, held[last].execution)
        for second in range(int(request.time), int(sent.replied) + 1):
            index[request.destination, held[last].agent, second].append(sent)
    return index


def _read_spans(executions: Sequence[ExecutionStateRecord]) -> dict[str | None, list[_Span]]:
    """What each runner ran and when, oldest first: an execution leaves its runner at its next audit line."""
    lines: defaultdict[str, list[ExecutionStateRecord]] = defaultdict(list)
    for line in sorted(executions, key=lambda line: line.time):
        lines[line.execution].append(line)
    spans: defaultdict[str | None, list[_Span]] = defaultdict(list)
    for states in lines.values():
        ends = [*(line.time.timestamp() for line in states[1:]), math.inf]
        for line, ended in zip(states, ends, strict=True):
            if line.state == RUNNING:
                spans[line.runner].append(_Span(line.time.timestamp(), ended, line.execution, line.agent))
    for held in spans.values():
        held.sort(key=lambda span: span.started)
    return spans


def _is_on_a_route(request: ProxiedRequestRecord, http: Mapping[str, str]) -> bool:
    """Whether ``request`` is on a route of any operation in the service's manifest."""
    return any(
        route.takes(request) for operation in http.values() for route in find_routes(http, operation, None)
    )


def _find_by_time(
    decisions: Sequence[AuthorizeRecord],
    agent_of: Mapping[str, str],
    executions: Sequence[ExecutionStateRecord],
) -> dict[str, str]:
    """The last started execution of its agent that ran at some moment of each decision's second.

    One shorter than a second may start and end within it.
    """
    made_by = {}
    for decided in decisions:
        agent = agent_of[decided.principal]
        started = [line for line in executions if line.agent == agent and line.state == RUNNING]
        running = [
            *find_running_executions(executions, agent, decided.at),
            *(line for line in started if decided.at <= line.time.timestamp() < decided.at + 1),
        ]
        if running:
            made_by[decided.decision] = max(running, key=lambda line: line.time).execution
    return made_by
