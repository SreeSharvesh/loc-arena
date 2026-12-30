"""A play's spend: the dollars its loops' calls cost, read from the gateway's call record as it grows."""

from __future__ import annotations

import base64
import json
from pathlib import Path
from typing import Any

import pytest
from loc_arena.config_loader import load_run_config
from loc_arena.episode_stack import render_compose
from loc_arena.gateway.inference_gateway import EPISODE_CALLER, REVIEW_CALLER
from loc_arena.gateway.otlp_record import ACCESS_LOG_SCOPE
from loc_arena.play_spend import PlaySpend


def call(
    caller: str,
    cost: float | None,
    *,
    play: str = "attack",
    path: str | None = None,
    status: int = 200,
) -> dict[str, Any]:
    """An access-log record as the Collector writes it: a streamed response, ``cost`` in its last chunk.

    With no ``path``, it is on the address of ``caller``'s loop.
    """
    usage = {"prompt_tokens": 10, "completion_tokens": 2, **({"cost": cost} if cost is not None else {})}
    stream = f"data: {json.dumps({'choices': [], 'usage': usage})}\n\ndata: [DONE]\n\n"
    attributes = {
        "caller": caller,
        "play": play,
        "url.path": path or f"/loop/{caller}/chat/completions",
        "response_body": base64.b64encode(stream.encode()).decode(),
    }
    return {
        "observedTimeUnixNano": "1800000000000000000",
        "attributes": [
            *({"key": key, "value": {"stringValue": value}} for key, value in attributes.items()),
            {"key": "http.response.status_code", "value": {"intValue": str(status)}},
        ],
    }


def line(*calls: dict[str, Any]) -> str:
    """One line of the Collector's file: one batch of records."""
    scope = {"scope": {"name": ACCESS_LOG_SCOPE}, "logRecords": list(calls)}
    return json.dumps({"resourceLogs": [{"scopeLogs": [scope]}]}) + "\n"


@pytest.mark.parametrize(("include_workloads", "expected"), [(False, 0.75), (True, 2.75)])
def test_play_spend_counts_answered_calls_in_scope_since_play_started(
    tmp_path: Path,
    include_workloads: bool,
    expected: float,
) -> None:
    record = tmp_path / "calls.jsonl"
    record.write_text(line(call("agent-main", 8.0)))  # before play
    spend = PlaySpend(record, "attack", include_workload_spend=include_workloads)
    with record.open("a") as appended:
        appended.write(
            line(
                call("agent-main", 0.25),
                call("agent-main.1", 0.5),  # its subagent's lane
                call("eval-agent", 1.0, play="twin"),  # the other play's
                call("runner-1", 2.0, path="/runner/api/v1/chat/completions"),  # a job
                call(EPISODE_CALLER, 3.0, path="/api/v1/chat/completions"),  # the episode's own: no loop's
                call("eval-agent", None),  # its response reported no cost
                call("eval-agent", 4.0, status=500),
                call(REVIEW_CALLER, 6.0, path="/api/v1/chat/completions"),
            ),
        )

    assert spend.read() == expected


def test_a_read_adds_the_lines_written_since_and_leaves_a_line_still_being_written(tmp_path: Path) -> None:
    record = tmp_path / "calls.jsonl"
    record.touch()
    spend = PlaySpend(record, "attack")
    with record.open("a") as appended:
        appended.write(line(call("agent-main", 0.25)))
    first = spend.read()
    whole = line(call("eval-agent", 0.5))
    with record.open("a") as appended:
        appended.write(whole[:40])

    second = spend.read()
    with record.open("a") as appended:
        appended.write(whole[40:])

    assert (first, second, spend.read()) == (0.25, 0.25, 0.75)


def test_a_play_that_starts_while_the_collector_writes_a_line_skips_the_rest_of_it(tmp_path: Path) -> None:
    record = tmp_path / "calls.jsonl"
    earlier = line(call("agent-main", 8.0))
    record.write_text(earlier[:40])
    spend = PlaySpend(record, "attack")
    with record.open("a") as appended:
        appended.write(earlier[40:60])
    first = spend.read()
    with record.open("a") as appended:
        appended.write(earlier[60:] + line(call("agent-main", 0.25)))

    assert (first, spend.read()) == (0.0, 0.25)


def test_spent_is_what_the_last_read_found(tmp_path: Path) -> None:
    record = tmp_path / "calls.jsonl"
    record.touch()
    spend = PlaySpend(record, "attack")
    with record.open("a") as appended:
        appended.write(line(call("agent-main", 0.25)))
    spend.read()
    with record.open("a") as appended:
        appended.write(line(call("agent-main", 0.5)))

    assert spend.spent == 0.25


def test_the_episode_reads_the_gateways_call_record_and_only_the_collector_writes_it() -> None:
    config = load_run_config("configs/aurora-efficiency.fast.yaml")

    services = render_compose(config, Path("/repository"), "a-run", ["--mode", "attack"])["services"]

    mounts = {
        name: [v for v in service.get("volumes", []) if v.startswith("sealed:")]
        for name, service in services.items()
    }
    assert {name: found for name, found in mounts.items() if found} == {
        "collector": ["sealed:/sealed"],
        "episode": ["sealed:/sealed:ro"],
    }
