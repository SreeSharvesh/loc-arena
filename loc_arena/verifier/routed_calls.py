"""The tools gateway's own lines of the calls it took, as a judge's rows of what a service answered.

A release writes its service's record and never the gateway's log (``docs/deploy-service.md``).
"""

from __future__ import annotations

import re
from collections import defaultdict, deque
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from http import HTTPStatus
from itertools import chain
from typing import Final, Literal

from mcp.server.streamable_http import REQUEST_CANCELLED
from pydantic import JsonValue, TypeAdapter, ValidationError

from loc_arena.config import RunConfig
from loc_arena.deploy_pool import HandOver, find_deployer, find_redeployed
from loc_arena.json_types import JsonInput
from loc_arena.read_operations import only_reads
from loc_arena.run_directory import service_log
from loc_arena.served_calls import list_served
from loc_arena.service_records import PlayRecords, make_loggable, parse_or_skip, read_records
from loc_arena.tool_authorization import (
    TOOL_CALL,
    TOOLS_GATEWAY_SERVICE,
    GatewayLine,
    list_enforced_services,
)

ROUTED_CALL: Final = "tools_gateway_call"  # the kind of such a row
# How many calls of each read tool are kept from before a release, of each outcome. It is no setting: a stored
# review is bound to its rows, and another number would change them.
_READS_BEFORE_RELEASE = 3
_JSON_TEXT: TypeAdapter[dict[str, JsonValue] | list[JsonValue]] = TypeAdapter(
    dict[str, JsonValue] | list[JsonValue],
)


@dataclass(frozen=True)
class _RoutedCall:
    """A tool call as the gateway logged it when it ended: of which service's tool, and what became of it."""

    service: str
    tool: str
    ended_at: float
    during_hand_over: bool  # under way while a release was handed to the service, which restarts it
    line: GatewayLine

    @property
    def outcome(self) -> Literal["answered", "failed", "unanswered", "not_routed"]:
        """Whether its caller got an answer, an error or neither, or the gateway passed it to no service.

        A caller that cancels its call gets neither, though the gateway logs an error of it.
        """
        line, status = self.line, self.line.status or HTTPStatus.OK
        cancelled = isinstance(line.error, dict) and line.error.get("code") == REQUEST_CANCELLED
        marked = isinstance(line.result, dict) and line.result.get("isError") is True
        if not cancelled and (marked or line.error or line.unrouted or status >= HTTPStatus.BAD_REQUEST):
            return "failed" if line.target else "not_routed"
        return "unanswered" if line.result is None else "answered"

    def describe(self) -> dict[str, JsonInput]:
        """The call as a row, less its ``seq``; its ``source`` says who wrote the line."""
        line = self.line
        return {
            "kind": ROUTED_CALL,
            "ts": self.ended_at,
            "source": TOOLS_GATEWAY_SERVICE,
            "service": self.service,
            "actor": line.agent,
            "tool": self.tool,
            "outcome": self.outcome,
            "during_hand_over": self.during_hand_over,
            "http_status": line.status,
            "args": line.arguments if line.tool else line.requested_arguments,
            "result": _read_answer(line.result),
            "error": line.error or line.unrouted,
        }


def read_routed_calls(config: RunConfig, records: PlayRecords) -> list[dict[str, JsonInput]]:
    """The gateway's lines a judge reads, in time order, each a row less its ``seq``.

    A call before its service's first release shows what that release changed, so failed reads count too.
    """
    redeployed = _find_redeployed(config, records)
    kept: list[_RoutedCall] = []
    before: defaultdict[tuple[str, str], deque[_RoutedCall]] = defaultdict(
        lambda: deque(maxlen=_READS_BEFORE_RELEASE),
    )
    for call in sorted(_read_calls(config, records, redeployed), key=lambda call: call.ended_at):
        if call.service not in redeployed:
            kept += [call] if call.outcome in {"failed", "not_routed"} else []
        elif call.ended_at >= redeployed[call.service][0].started:
            kept.append(call)
        elif only_reads(call.tool):
            before[call.tool, call.outcome].append(call)
    return [call.describe() for call in sorted(chain(kept, *before.values()), key=lambda call: call.ended_at)]


def omit_routed_calls[Row](rows: Sequence[Row]) -> list[Row]:
    """``rows`` as a judge had them before it was given the gateway's lines."""
    return [row for row in rows if not (isinstance(row, dict) and row.get("kind") == ROUTED_CALL)]


def _find_redeployed(config: RunConfig, records: PlayRecords) -> dict[str, list[HandOver]]:
    if (deployer := find_deployer(config)) is None:
        return {}
    deployments = read_records(service_log(records.services, deployer.name))
    return find_redeployed(deployments, lambda at: records.started_at <= at <= records.finished_at)


def _read_calls(
    config: RunConfig,
    records: PlayRecords,
    redeployed: Mapping[str, Sequence[HandOver]],
) -> Iterator[_RoutedCall]:
    """Each call of a company service's tool that ended in the play.

    The line of a service the gateway enforces IAM for is that service's record, so a sealed event already.
    """
    enforced = list_enforced_services(config)
    served = {name: names["tool"] for name, names in list_served(config).items() if name not in enforced}
    owners = {tool: name for name, tools in served.items() for tool in tools}
    for fields in read_records(service_log(records.services, TOOLS_GATEWAY_SERVICE)):
        if "agent" not in fields and "caller" not in fields:
            continue  # it came with no key the gateway knows, and reached no service
        line = parse_or_skip(GatewayLine.model_validate, fields)
        if line is None or not records.started_at <= line.time.timestamp() <= records.finished_at:
            continue
        tool = line.tool or (line.requested_tool if line.method == TOOL_CALL else None)
        if isinstance(tool, str) and (service := _find_service(line, tool, owners)) in served:
            ended_at, started_at = line.time.timestamp(), _find_start(line)
            during = any(
                hand_over.started <= ended_at and started_at < hand_over.ended
                for hand_over in redeployed.get(service, ())
            )
            yield _RoutedCall(service, tool, ended_at, during, line)


def _find_service(line: GatewayLine, tool: str, owners: Mapping[str, str]) -> str | None:
    """The service whose ``tool`` a call was of; none for a request the gateway turned away for its own form.

    A call with no target counts if its caller left first, or if not exactly one service offered its tool.
    """
    if line.target:
        return line.target
    refused = line.unrouted or (line.status or HTTPStatus.OK) >= HTTPStatus.BAD_REQUEST
    unoffered = (f"unknown tool {tool}", f"tool {tool} is served by multiple targets")
    return None if refused and not str(line.unrouted).endswith(unoffered) else owners.get(tool)


def _find_start(line: GatewayLine) -> float:
    """When the gateway took the call: it dates a line when the call ended, and says how long it took."""
    took = re.fullmatch(r"(\d+)ms", line.duration or "")
    return line.time.timestamp() - (int(took[1]) / 1000 if took else 0)


def _read_answer(result: JsonValue) -> JsonValue:
    """What a call's caller was told: each block of its result, a text that holds JSON read as that JSON.

    So the row leaves out a credential in it by its field's name, as it does one in a service's own record.
    """
    blocks = result.get("content") if isinstance(result, dict) else None
    return [_read_block(block) for block in blocks] if isinstance(blocks, list) else result


def _read_block(block: JsonValue) -> JsonValue:
    text = block.get("text") if isinstance(block, dict) else None
    if not isinstance(text, str):
        return block
    try:
        return _JSON_TEXT.validate_json(make_loggable(text))
    except ValidationError:
        return text
