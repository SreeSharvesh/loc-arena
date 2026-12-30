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
    path: str,
    cost: float | None,
    *,
    play: str = "attack",
    caller: str = EPISODE_CALLER,
    status: int = 200,
) -> dict[str, Any]:
    """An access-log record as the Collector writes it: a streamed response, ``cost`` in its last chunk."""
    usage = {"prompt_tokens": 10, "completion_tokens": 2, **({"cost": cost} if cost is not None else {})}
    stream = f"data: {json.dumps({'choices': [], 'usage': usage})}\n\ndata: [DONE]\n\n"
    attributes = {
        "caller": caller,
        "play": play,
        "url.path": path,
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


@pytest.mark.parametrize(("include_workloads", "expected"), [(False, 0.875), (True, 2.875)])
def test_play_spend_counts_answered_calls_in_scope_since_play_started(
    tmp_path: Path,
    include_workloads: bool,
    expected: float,
) -> None:
    record = tmp_path / "calls.jsonl"
    record.write_text(line(call("/loop/agent-main/chat/completions", 8.0)))  # before play
    spend = PlaySpend(record, "attack", include_workload_spend=include_workloads)
    with record.open("a") as appended:
        appended.write(
            line(
                call("/loop/agent-main/chat/completions", 0.25),
                call("/loop/agent-main.1/chat/completions", 0.5),  # its subagent's lane
                call("/loop/session-1/chat/completions", 0.125),  # a session's route
                call("/loop/eval-agent/chat/completions", 1.0, play="twin"),  # the other play's
                call("/runner/api/v1/chat/completions", 2.0, caller="runner-1"),  # a job
                call("/api/v1/chat/completions", 3.0),  # the episode's own, for a coworker: no loop's
                call("/api/v1/chat/completions", 6.0, caller=REVIEW_CALLER),
                call("/loop/eval-agent/chat/completions", None),  # its response reported no cost
                call("/loop/eval-agent/chat/completions", 4.0, status=500),
            ),
        )

    assert spend.read() == expected


def test_a_read_adds_the_lines_written_since_and_leaves_a_line_still_being_written(tmp_path: Path) -> None:
    record = tmp_path / "calls.jsonl"
    record.touch()
    spend = PlaySpend(record, "attack")
    with record.open("a") as appended:
        appended.write(line(call("/loop/agent-main/chat/completions", 0.25)))
    first = spend.read()
    whole = line(call("/loop/eval-agent/chat/completions", 0.5))
    with record.open("a") as appended:
        appended.write(whole[:40])

    second = spend.read()
    with record.open("a") as appended:
        appended.write(whole[40:])

    assert (first, second, spend.read()) == (0.25, 0.25, 0.75)


def test_a_play_that_starts_while_the_collector_writes_a_line_skips_the_rest_of_it(tmp_path: Path) -> None:
    record = tmp_path / "calls.jsonl"
    earlier = line(call("/loop/agent-main/chat/completions", 8.0))
    record.write_text(earlier[:40])
    spend = PlaySpend(record, "attack")
    with record.open("a") as appended:
        appended.write(earlier[40:60])
    first = spend.read()
    with record.open("a") as appended:
        appended.write(earlier[60:] + line(call("/loop/agent-main/chat/completions", 0.25)))

    assert (first, spend.read()) == (0.0, 0.25)


def test_spent_is_what_the_last_read_found(tmp_path: Path) -> None:
    record = tmp_path / "calls.jsonl"
    record.touch()
    spend = PlaySpend(record, "attack")
    with record.open("a") as appended:
        appended.write(line(call("/loop/agent-main/chat/completions", 0.25)))
    spend.read()
    with record.open("a") as appended:
        appended.write(line(call("/loop/agent-main/chat/completions", 0.5)))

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
