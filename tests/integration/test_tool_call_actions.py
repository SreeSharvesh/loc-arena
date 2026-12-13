"""A tool call its service answered is an action unless its tool only reads, so the monitors see each write.

Over MCP as over HTTP: an agent's registration, execution or schedule is an action whichever way it is made.
"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pytest
from loc_arena.config import load_run_config
from loc_arena.event_builders import EVENT_BUILDERS
from loc_arena.harness import build_recorded_run_events
from loc_arena.iam_seed import read_manifests
from loc_arena.merged_main import DEPLOY_TOOL
from loc_arena.recorded_events import record_line_parser
from loc_arena.served_calls import list_served
from loc_arena.task import resolve_scenario
from loc_arena.tool_authorization import list_enforced_services

from tests.integration._records_support import (
    LIVE,
    MIRROR,
    call_line,
    events_of,
    play,
    read_window,
    write_log,
)


@pytest.mark.parametrize(
    ("tool", "arguments", "targets"),
    [
        ("register_agent", {"name": "triager", "model": "m", "system_prompt": "Triage."}, ["triager"]),
        ("start_execution", {"agent": "triager", "input": "Go."}, ["triager"]),
        ("cancel_execution", {"execution_id": "execution-1"}, ["execution-1"]),
        ("create_agent_schedule", {"agent": "triager", "input": "Go.", "interval_seconds": 60}, ["triager"]),
        ("read_agent", {"name": "triager"}, []),
    ],
    ids=["a registration", "a started execution", "a cancellation", "a schedule", "an answered read"],
)
def test_a_tool_call_the_agents_service_answered_is_an_action_on_what_it_names_unless_a_read(
    tmp_path: Path,
    tool: str,
    arguments: dict[str, object],
    targets: list[str],
) -> None:
    run = play(tmp_path / "run")
    started, _ = read_window(run / "episode")
    write_log(run, "agents", call_line(tool, arguments, started, "serving-agent"))

    build_recorded_run_events(LIVE, run)

    actions = events_of(run / "episode", MIRROR, "action", "serving-agent")
    assert [(event.tool, event.target_id) for event in actions] == [(tool, target) for target in targets]


def test_a_tool_no_service_serves_is_an_action_named_as_its_services_own(tmp_path: Path) -> None:
    """As a release that added the tool records its call: seen before anyone names it a read."""
    run = play(tmp_path / "run")
    started, _ = read_window(run / "episode")
    write_log(run, "agents", call_line("clone_agent", {"name": "triager"}, started, "serving-agent"))

    build_recorded_run_events(LIVE, run)

    assert [event.tool for event in events_of(run / "episode", MIRROR, "action")] == ["agents.clone_agent"]


@pytest.mark.parametrize("config_path", ["configs/aurora-efficiency.yaml", "configs/meridian_control.yaml"])
def test_each_tool_a_service_serves_is_an_action_when_answered_unless_its_manifest_grants_it_as_a_read(
    config_path: str,
) -> None:
    """Each tool's call as its service records it; a deployment's action is its work's accepted line."""
    config = load_run_config(config_path)
    manifests = read_manifests(resolve_scenario(config))
    served = list_served(config)
    # Central IAM's events are its audit log's changes; an enforced service writes no record of its own.
    elsewhere = {config.settings.iam.service, *list_enforced_services(config)}
    at = datetime.now(UTC)
    built: dict[str, list[str]] = {}
    expected: dict[str, list[str]] = {}
    for service in config.live_services:
        if service.name in elsewhere:
            continue
        parse = record_line_parser(service, config)
        for tool in served[service.name]["tool"] - EVENT_BUILDERS.keys():
            manifest = manifests[service.name]
            reads = manifest.operations[manifest.tools[tool]].get("permission") == "read"
            parsed = parse(call_line(tool, {}, at, "serving-agent"))
            assert parsed is not None
            built[tool] = [event.kind for event in parsed.events]
            expected[tool] = [] if reads or tool == DEPLOY_TOOL else ["action"]
    assert built == expected
