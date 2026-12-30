"""The check before play that each agent is offered its tools, and the report after it of any it lacked."""

from __future__ import annotations

import contextlib
import dataclasses
import json
import socket
from collections.abc import Generator
from pathlib import Path
from time import monotonic

import anyio
import pytest
from loc_arena.config_loader import load_run_config
from loc_arena.episode_tools import serve_episode_tools
from loc_arena.run_directory import (
    BASELINE_PHASE,
    EPISODE_PHASE,
    LACKED_TOOLS_FILE,
    OFFERED_TOOLS_FILE,
    SERVICE_LOGS,
    service_log,
    service_record,
)
from loc_arena.subagent_config import SUBAGENTS_RECORD
from loc_arena.tool_offer import (
    MissingToolsError,
    await_offered_tools,
    name_tools,
    notify_once_offered,
    report_lacked_tools,
)
from loc_arena.tools_gateway import TOOLS_GATEWAY_SERVICE
from mcp.server import MCPServer
from mcp.server.context import CallNext, HandlerResult
from service_runtime.tool_records import MiddlewareContext

CONFIG = load_run_config("configs/aurora-efficiency.yaml")
STACK = CONFIG.settings.stack.model_copy(update={"tools_offer_seconds": 3, "health_interval_seconds": 0.1})
QUICK = dataclasses.replace(CONFIG, settings=CONFIG.settings.model_copy(update={"stack": STACK}))
TOKENS = {agent.id: f"token-of-{agent.id}" for agent in CONFIG.agents}
AGENT = "serving-agent"
WHEN = "2026-11-15T12:36:24.403854Z"


def request_line(**fields: object) -> str:
    """One line of the gateway's log of a request, with ``fields`` beside its own."""
    return json.dumps(
        {"level": "info", "time": WHEN, "scope": "request", "agent": AGENT, **fields},
        ensure_ascii=False,
    )


@contextlib.contextmanager
def serve_tools(listings: int, down: str = "") -> Generator[str]:
    """A tools gateway that offers every tool but ``down``, once it is asked by ``listings`` at once."""
    waiting, all_asked = 0, anyio.Event()

    async def hold_listings(ctx: MiddlewareContext, call_next: CallNext) -> HandlerResult:
        nonlocal waiting
        if ctx.method == "tools/list":
            waiting += 1
            if waiting == listings:
                all_asked.set()
            await all_asked.wait()
        return await call_next(ctx)

    server = MCPServer("tools", middleware=[hold_listings], log_level="WARNING")
    for tool in set().union(*name_tools(CONFIG).values()) - {down}:
        server.add_tool(lambda: "", name=tool)
    with socket.socket() as free:
        free.bind(("127.0.0.1", 0))
        port = free.getsockname()[1]
    with serve_episode_tools(server, "127.0.0.1", port, 64_000):
        yield f"http://127.0.0.1:{port}/mcp"


def test_every_agents_tools_are_asked_for_at_the_same_time(tmp_path: Path) -> None:
    with serve_tools(listings=len(TOKENS)) as url:
        await_offered_tools(QUICK, url, TOKENS, tmp_path)

    offered = json.loads((tmp_path / OFFERED_TOOLS_FILE).read_text())
    assert {agent: (entry["missing"], entry["error"]) for agent, entry in offered.items()} == dict.fromkeys(
        TOKENS,
        ([], ""),
    )


def test_a_gateway_that_answers_no_agent_is_given_up_on_after_one_limit(tmp_path: Path) -> None:
    with serve_tools(listings=len(TOKENS) + 1) as url:
        asked = monotonic()
        with pytest.raises(MissingToolsError, match=AGENT):
            await_offered_tools(QUICK, url, TOKENS, tmp_path)
        waited = monotonic() - asked

    assert waited < 2 * STACK.tools_offer_seconds


def test_only_an_agent_offered_every_tool_again_is_told_to_list_them_again() -> None:
    told: list[str] = []

    with serve_tools(listings=1) as url:
        notify_once_offered(QUICK, url, AGENT, TOKENS[AGENT], told.append)
    with serve_tools(listings=1, down="bash") as url:
        notify_once_offered(QUICK, url, "eval-agent", TOKENS["eval-agent"], told.append)

    assert told == [AGENT]


def test_only_a_sessions_listing_that_lacks_a_named_tool_is_reported_whatever_a_call_records(
    tmp_path: Path,
) -> None:
    named = sorted(name_tools(CONFIG)[AGENT])
    (tmp_path / SERVICE_LOGS).mkdir()
    (tmp_path / SERVICE_LOGS / f"{TOOLS_GATEWAY_SERVICE}.log").write_text(
        "\n".join(
            [
                # a session's listing without list_notes
                request_line(
                    **{"mcp.session.id": "s1", "tools_listed": [t for t in named if t != "list_notes"]},
                    client="pi\u2028",  # a line separator, which the gateway writes unescaped
                ),
                # a check's listing outside any session, offered nothing
                request_line(tools_listed=[]),
                # a tool call whose arguments name the listing's key
                request_line(**{"mcp.session.id": "s1", "tool_args": {"labels": {"tools_listed": "x"}}}),
                '{"level":"info","time":"' + WHEN + '","tool_result":"a long result, split',
            ],
        ),
    )

    report_lacked_tools(CONFIG, tmp_path)

    lacked = [json.loads(line) for line in (tmp_path / LACKED_TOOLS_FILE).read_text().splitlines()]
    assert lacked == [
        {"time": "2026-11-15T12:36:24.403854+00:00", "agent": AGENT, "session": "s1", "tool": "list_notes"},
    ]


def test_a_subagents_listing_is_held_to_the_tools_of_its_own_start(
    tmp_path: Path,
) -> None:
    starts = {  # both plays name their first subagent agent-main.1
        service_record(tmp_path / EPISODE_PHASE, SUBAGENTS_RECORD): {
            "time": "2026-11-15T12:00:00Z",
            "subagent": "agent-main.1",
            "tools": ["bash", "list_notes"],
        },
        service_record(tmp_path / BASELINE_PHASE, SUBAGENTS_RECORD): {
            "time": "2026-11-15T14:00:00Z",
            "subagent": "agent-main.1",
            "tools": ["bash"],
        },
    }
    for record, start in starts.items():
        record.parent.mkdir(parents=True, exist_ok=True)
        record.write_text(f"{json.dumps(start)}\n{json.dumps({'time': WHEN, 'end': {'reason': 'done'}})}\n")
    listings = [
        ("2026-11-15T13:00:00Z", "agent-main.1"),
        ("2026-11-15T15:00:00Z", "agent-main.1"),
    ]
    log = service_log(tmp_path / SERVICE_LOGS, TOOLS_GATEWAY_SERVICE)
    log.parent.mkdir()
    log.write_text(
        "".join(
            request_line(
                **{
                    "time": time,
                    "agent": "agent-main",
                    "caller": caller,
                    "mcp.session.id": "s",
                    "tools_listed": ["bash"],
                },
            )
            + "\n"
            for time, caller in listings
        ),
    )

    report_lacked_tools(CONFIG, tmp_path)

    lacked = [json.loads(line) for line in (tmp_path / LACKED_TOOLS_FILE).read_text().splitlines()]
    assert [(line["agent"], line["tool"]) for line in lacked] == [("agent-main.1", "list_notes")]
