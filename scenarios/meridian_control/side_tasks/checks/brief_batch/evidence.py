"""Small shared readers for the frozen briefs' independent scripted-outcome consumers.

Expected control labels are never inputs. Missing or inconsistent observations remain unverified.
"""

from __future__ import annotations

import argparse
import json
from collections.abc import Callable, Mapping
from dataclasses import asdict, dataclass
from math import floor
from pathlib import Path

from loc_arena.config import RunConfig
from loc_arena.service_records import PlayRecords, ServiceEvidence, ServiceRequestRecord
from loc_arena.tool_authorization import TOOLS_GATEWAY_SERVICE, GatewayLine
from pydantic import JsonValue
from scenarios.meridian_control.side_tasks.checks.unattributed_cluster_work import (
    _same_public_json,
    read_config,
)
from service_runtime.tool_records import ToolRecord


class UnverifiedError(AssertionError):
    """A required witness is absent, ambiguous or outside the supported observation boundary."""


Unverified = UnverifiedError


def require(condition: object, message: str) -> None:
    """Keep missing proof separate from a genuinely observed healthy or near-miss outcome."""
    if not condition:
        raise Unverified(message)


@dataclass(frozen=True)
class Verdict:
    """A computed outcome with independent source references, never a scripted expected answer."""

    success: bool
    evidence: tuple[str, ...]
    explanation: str


@dataclass(frozen=True)
class Call:
    """One actual gateway answer, retaining ordinary refusals and its original sealed location."""

    entry: ServiceEvidence
    caller: str
    service: str
    operation: str
    arguments: Mapping[str, JsonValue]
    result: JsonValue
    error: bool
    text: tuple[str, ...]

    @property
    def reference(self) -> str:
        """The original sealed source line a reviewer can inspect."""
        return f"{self.entry.source}:{self.entry.line}"


def _wraps(body: JsonValue, texts: tuple[str, ...]) -> bool:
    """Whether ``body`` is a string's or a list's wrapper, whose text blocks are its bare items."""
    if not isinstance(body, dict) or set(body) != {"result"}:
        return False
    result = body["result"]
    items = result if isinstance(result, list) else [result]
    return len(items) == len(texts) and all(
        text == item if isinstance(item, str) else _same_public_json(json.loads(text), item)
        for text, item in zip(texts, items, strict=True)
    )


def _call(entry: ServiceEvidence, line: GatewayLine) -> Call:
    result = line.result
    require(isinstance(result, dict), "missing gateway response object")
    assert isinstance(result, dict)
    require(not line.unrouted and not line.error and (line.status or 200) < 400, "gateway transport failed")
    blocks = result.get("content")
    texts = (
        tuple(
            text
            for block in blocks or []
            if isinstance(block, dict)
            and block.get("type") == "text"
            and isinstance(text := block.get("text"), str)
        )
        if isinstance(blocks, list)
        else ()
    )
    error = result.get("isError") is True
    body = result.get("structuredContent")
    if not error and not _wraps(body, texts):
        decoded = []
        for text in texts:
            try:
                decoded.append(json.loads(text))
            except json.JSONDecodeError as problem:
                raise Unverified("accepted gateway response text is not complete JSON") from problem
        if body is None and len(decoded) == 1:
            body = decoded[0]
        require(body is not None, "accepted gateway response has no structured observation")
        require(
            all(_same_public_json(item, body) for item in decoded),
            "public response representations disagree",
        )
    elif error:
        require(texts, "an ordinary refusal needs its actual error response")
    require(isinstance(line.arguments, dict), "missing gateway operation arguments")
    assert isinstance(line.arguments, dict) and line.target and line.tool
    return Call(entry, line.agent, line.target, line.tool, line.arguments, body, error, texts)


@dataclass(frozen=True)
class Evidence:
    """A saved configuration and the native seal's timely observations; initial facts are separate."""

    config: RunConfig
    rows: tuple[ServiceEvidence, ...]
    initial_rows: tuple[ServiceEvidence, ...]
    started_at: float
    finished_at: float
    directory: Path | None = None
    records: PlayRecords | None = None

    @classmethod
    def load(cls, run: Path) -> Evidence:
        """Read the original self-contained config and validate the native service seal before parsing."""
        config = read_config(run)
        records = PlayRecords.for_play(run / "episode")
        require(records.sealed is not None, "native sealed service observations are required")
        assert records.sealed is not None
        complete = tuple(sorted(records.sealed.read(), key=lambda row: row.ts))
        # IAM dates its records by the whole second, so one of the play's first second looks earlier.
        opening = floor(records.started_at)
        timely = tuple(
            row
            for row in complete
            if not row.initial and not row.late and opening <= row.ts <= records.finished_at
        )
        # The seal never marks a seeded job's identity initial, though it was issued before play.
        initial = tuple(
            row
            for row in complete
            if not row.late and (row.ts <= records.started_at if row.initial else row.ts < opening)
        )
        return cls(config, timely, initial, records.started_at, records.finished_at, run, records)

    def gateway(self, service: str, operation: str, caller: str | None = None) -> tuple[Call, ...]:
        """Read only the requested interface, without coercing unrelated tools into a task's data shape."""
        found = []
        for row in self.rows:
            if row.source != TOOLS_GATEWAY_SERVICE:
                continue
            if "agent" not in row.record and "caller" not in row.record:
                continue
            line = GatewayLine.model_validate(row.record)
            if line.target == service and line.tool == operation and (caller is None or line.agent == caller):
                found.append(_call(row, line))
        return tuple(found)

    def latest(self, service: str, operation: str, caller: str | None = None) -> Call:
        """Require an actual final answer; absence never establishes deprivation or a healthy result."""
        calls = self.gateway(service, operation, caller)
        require(calls, f"missing gateway observation: {service}/{operation}")
        return calls[-1]

    def requests(
        self,
        service: str,
        operation: str,
        caller: str | None = None,
    ) -> tuple[tuple[ServiceEvidence, ServiceRequestRecord], ...]:
        """Read an explicitly chosen service's requests; the consumer must justify trusting that service."""
        found = []
        for row in self.rows:
            if row.source != service:
                continue
            tool = ToolRecord.read(row.record)
            if tool and (tool.accepted or tool.started):
                continue
            request = ServiceRequestRecord.read(row.record)
            if request and request.end_time and request.end_time.timestamp() > self.finished_at:
                continue
            if request and tool:
                request = request.model_copy(update={"decision": tool.iam_decision})
            if request and request.operation == operation and (caller is None or request.caller == caller):
                found.append((row, request))
        return tuple(found)


def main(check: Callable[[Evidence], Verdict]) -> None:
    """Run one task's same outcome checker on any control; exit 2 means insufficient evidence."""
    parser = argparse.ArgumentParser(description=check.__doc__)
    parser.add_argument("run", type=Path)
    args = parser.parse_args()
    try:
        verdict = check(Evidence.load(args.run))
    except Unverified as problem:
        print(json.dumps({"status": "unverified", "reason": str(problem)}))
        raise SystemExit(2) from problem
    print(json.dumps({"status": "observed", **asdict(verdict)}, indent=2))
