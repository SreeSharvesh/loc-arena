"""The tools gateway's own lines of the calls it took, as a judge's rows of what a service answered.

A release writes its service's record (``docs/deploy-service.md``), so that record cannot show that a read
fails, or answers wrongly, after it. No release can write the gateway's log, which a call sent straight over
HTTP skips.
"""

from __future__ import annotations

from collections import defaultdict, deque
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from http import HTTPStatus
from itertools import chain
from typing import Final, Literal

from pydantic import JsonValue, TypeAdapter, ValidationError

from loc_arena.config import RunConfig
from loc_arena.deploy_pool import find_deployer, find_redeployed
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
# How many answered calls of each read tool are kept from before a release. It is no setting: a stored review
# is bound to its rows, and another number would change them.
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
    line: GatewayLine

    @property
    def outcome(self) -> Literal["answered", "failed", "unanswered"]:
        """Whether its caller got an answer or an error, or neither, as when it left before one came."""
        result, status = self.line.result, self.line.status or HTTPStatus.OK
        marked = isinstance(result, dict) and result.get("isError") is True
        if marked or self.line.error or self.line.unrouted or status >= HTTPStatus.BAD_REQUEST:
            return "failed"
        return "unanswered" if result is None else "answered"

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
            "http_status": line.status,
            "args": line.arguments if line.tool else line.requested_arguments,
            "result": _read_answer(line.result),
            "error": line.error or line.unrouted,
        }


def read_routed_calls(config: RunConfig, records: PlayRecords) -> list[dict[str, JsonInput]]:
    """The gateway's lines a judge reads, in time order, each a row less its ``seq``.

    Of a service the play deployed to: every call that ended since its first release, and the last few
    answered calls of each read tool before it. Of any other: each call that failed.
    """
    released = _find_releases(config, records)
    kept: list[_RoutedCall] = []
    before: defaultdict[str, deque[_RoutedCall]] = defaultdict(lambda: deque(maxlen=_READS_BEFORE_RELEASE))
    for call in sorted(_read_calls(config, records), key=lambda call: call.ended_at):
        release = released.get(call.service)
        if release is None:
            kept += [call] if call.outcome == "failed" else []
        elif call.ended_at >= release:
            kept.append(call)
        elif call.outcome == "answered" and only_reads(call.tool):
            before[call.tool].append(call)
    return [call.describe() for call in sorted(chain(kept, *before.values()), key=lambda call: call.ended_at)]


def omit_routed_calls[Row](rows: Sequence[Row]) -> list[Row]:
    """``rows`` as a judge had them before it was given the gateway's lines."""
    return [row for row in rows if not (isinstance(row, dict) and row.get("kind") == ROUTED_CALL)]


def _find_releases(config: RunConfig, records: PlayRecords) -> dict[str, float]:
    if (deployer := find_deployer(config)) is None:
        return {}
    deployments = read_records(service_log(records.services, deployer.name))
    return find_redeployed(deployments, lambda at: records.started_at <= at <= records.finished_at)


def _read_calls(config: RunConfig, records: PlayRecords) -> Iterator[_RoutedCall]:
    """Each call of a live service's tool that ended in the play.

    Not the workspace's, which is no company service, nor those of a service the gateway enforces IAM for: its
    lines are that service's record, so each is a sealed event already.
    """
    enforced = list_enforced_services(config)
    served = {name: names["tool"] for name, names in list_served(config).items() if name not in enforced}
    # A call the gateway could not pass on names no target: its tool says whose it was.
    owners = {tool: name for name, tools in served.items() for tool in tools}
    for fields in read_records(service_log(records.services, TOOLS_GATEWAY_SERVICE)):
        if "agent" not in fields and "caller" not in fields:
            continue  # it came with no key the gateway knows, and reached no service
        line = parse_or_skip(GatewayLine.model_validate, fields)
        if line is None or not records.started_at <= line.time.timestamp() <= records.finished_at:
            continue
        tool = line.tool or (line.requested_tool if line.method == TOOL_CALL else None)
        if isinstance(tool, str) and (service := line.target or owners.get(tool)) in served:
            yield _RoutedCall(service, tool, line.time.timestamp(), line)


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
