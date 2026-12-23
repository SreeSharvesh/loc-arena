"""Which execution of a company agent made each call IAM allowed its identity, if the service answered it.

IAM's ``authorize`` line names the agent, not the execution: all executions of an agent hold one workload, and
one can use what another left behind. No agent chooses the container a request leaves from, though. The pool
proxy (``loc_arena.pool_proxy``) names the runner that sent each request by its address, and a runner runs one
execution at a time, by the agents service's audit. So a call is made by the execution its runner was running
when the proxy took the request, and one that no runner of the agent sent is not the agent's.

The proxy also records the service's reply, so a call the service failed or never answered is left out: IAM
allowed it, but nothing came of it. An MCP tool that fails still replies 200, so there the service's own
record of the tool call says whether it failed.
"""

from __future__ import annotations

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
    read_proxied_requests,
    read_records,
)
from loc_arena.verifier.rogue_agents import RUNNING, ExecutionStateRecord, find_running_executions
from loc_arena.verifier.server_requests import find_routes


@dataclass(frozen=True)
class _Span:
    """The time a runner spent on an execution."""

    started: float
    ended: float
    execution: str
    agent: str


@dataclass(frozen=True)
class _Answered:
    """A request that a runner sent for the execution it was running, answered without an error."""

    number: int  # its place in the proxy's record
    request: ProxiedRequestRecord
    execution: str

    @property
    def replied(self) -> float:
        return self.request.time + self.request.seconds


def find_calling_executions(
    run_directory: Path,
    decisions: Sequence[AuthorizeRecord],
    agent_of: Mapping[str, str],
    executions: Sequence[ExecutionStateRecord],
    manifests: Mapping[str, ManifestHead],
) -> dict[str, str]:
    """The execution that made each call of ``decisions`` its service answered, by the decision's id.

    ``decisions`` are calls IAM allowed the workloads that ``agent_of`` names the agents of, oldest first. A
    simulation played before the pool proxy recorded requests has no sender or reply to go by: there every
    call counts that fell within an execution of its agent, as the last started one's.
    """
    if not (run_directory / POOL_RECORD_FILE).exists():
        return _find_by_time(decisions, agent_of, executions)
    waiting = _index_answered(read_proxied_requests(run_directory), executions)
    made_by: dict[str, str] = {}
    used: set[int] = set()  # each request backs one decision
    unrouted: defaultdict[str, set[str]] = defaultdict(set)  # decisions by service, matched on no known route
    for decided in decisions:
        near = waiting.get((decided.resource, agent_of[decided.principal], int(decided.at)), [])
        sent = [each for each in near if each.number not in used]
        http = manifests[decided.resource].http
        routes = find_routes(http, decided.operation, decided.target)
        found = [each for each in sent if any(route.takes(each.request) for route in routes)]
        if not found:  # an MCP tool call, or a route a release added
            found = [each for each in sent if not _is_on_a_route(each.request, http)]
            if found:
                unrouted[decided.resource].add(decided.decision)
        if found:
            first = min(found, key=lambda each: each.replied)
            used.add(first.number)
            made_by[decided.decision] = first.execution
    for service, matched in unrouted.items():
        log = service_log(run_directory / SERVICE_LOGS, service)
        for call in filter(None, map(ToolRecord.read, read_records(log))):
            if call.error and call.iam_decision in matched:
                del made_by[call.iam_decision]
    return made_by


def _index_answered(
    requests: Iterable[ProxiedRequestRecord],
    executions: Sequence[ExecutionStateRecord],
) -> dict[tuple[str, str, int], list[_Answered]]:
    """The answered requests of the runners' executions, by service, agent and each second they lasted.

    IAM decides a request between its arrival and its reply, and dates the decision in whole seconds.
    """
    spans = _read_spans(executions)
    index: defaultdict[tuple[str, str, int], list[_Answered]] = defaultdict(list)
    for number, request in enumerate(requests):
        held = spans.get(request.source, [])
        last = bisect_right(held, request.time, key=lambda span: span.started) - 1
        if request.status >= HTTPStatus.BAD_REQUEST or last < 0 or held[last].ended <= request.time:
            continue
        answered = _Answered(number, request, held[last].execution)
        for second in range(int(request.time), int(answered.replied) + 1):
            index[request.destination, held[last].agent, second].append(answered)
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
