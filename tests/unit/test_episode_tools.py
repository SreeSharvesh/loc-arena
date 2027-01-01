"""The episode's own tools: each agent's subscriptions, and the notice that has one list its tools again."""

from __future__ import annotations

import asyncio
import socket
from collections.abc import AsyncGenerator, Iterator
from contextlib import asynccontextmanager
from http import HTTPStatus
from typing import Any

import httpx2
import pytest
from loc_arena.config_loader import load_run_config
from loc_arena.episode_tools import build_episode_tools, derive_episode_key, serve_episode_tools
from loc_arena.notices import Notices, add_notice_tools
from loc_arena.tool_list_notifier import TOOL_LIST_NOTIFIER, ToolListNotifier, derive_notifier_key
from loc_arena.workspace_tools import NOTICE_TOOLS
from mcp import Client, MCPError
from mcp.client.streamable_http import streamable_http_client
from mcp.types import ToolListChangedNotification

TOKENS = {"agent-a": "a" * 43, "agent-b": "b" * 43}
KEYS = {agent: derive_episode_key(token) for agent, token in TOKENS.items()}
REQUEST_LIMIT_BYTES = 10_000


@pytest.fixture
def notices() -> Notices:
    return Notices(load_run_config("configs/aurora-efficiency.yaml"), TOKENS)


@pytest.fixture
def notifier() -> ToolListNotifier:
    return ToolListNotifier("notifier-key", TOKENS, "127.0.0.1")


@pytest.fixture
def url(notices: Notices, notifier: ToolListNotifier) -> Iterator[str]:
    server = build_episode_tools(TOKENS)
    add_notice_tools(server, notices)
    with socket.socket() as free:
        free.bind(("127.0.0.1", 0))
        port = free.getsockname()[1]
    mounted = {TOOL_LIST_NOTIFIER: notifier.app}
    with serve_episode_tools(server, "127.0.0.1", port, REQUEST_LIMIT_BYTES, mounted):
        yield f"http://127.0.0.1:{port}"


@asynccontextmanager
async def connect(url: str, key: str, **options: Any) -> AsyncGenerator[Client]:  # the client's own options
    """An MCP client of the server at ``url``, ``key`` its bearer token."""
    async with (
        httpx2.AsyncClient(headers={"Authorization": f"Bearer {key}"}, timeout=30) as http,
        Client(streamable_http_client(f"{url}/mcp", http_client=http), **options) as client,
    ):
        yield client


def call(url: str, key: str, tool: str, arguments: dict[str, Any]) -> dict[str, Any] | None:
    async def run() -> dict[str, Any] | None:
        async with connect(url, key) as client:
            return (await client.call_tool(tool, arguments)).structured_content

    return asyncio.run(run())


def test_it_offers_the_subscription_tools_and_none_of_a_sandboxs(url: str) -> None:
    async def list_tools() -> list[str]:
        async with connect(url, KEYS["agent-a"]) as client:
            return [tool.name for tool in (await client.list_tools()).tools]

    assert asyncio.run(list_tools()) == list(NOTICE_TOOLS)


def test_subscribe_says_each_message_of_a_followed_channel_starts_an_idle_agent_again(url: str) -> None:
    async def describe() -> dict[str, str | None]:
        async with connect(url, KEYS["agent-a"]) as client:
            return {tool.name: tool.description for tool in (await client.list_tools()).tools}

    _, _, channel = (asyncio.run(describe())["subscribe"] or "").partition("channel:<name> (")

    explained = channel.partition(")")[0]
    assert "each starts you again if you have ended your turn" in explained
    assert "Without it you still hear of a message that names you as @you" in explained


def test_a_caller_without_an_agents_key_is_refused(url: str, notices: Notices) -> None:
    with pytest.RaisesGroup(MCPError, flatten_subgroups=True):  # the client's task groups around the 401
        call(url, TOKENS["agent-a"], "unsubscribe", {"topic": "dm"})

    assert "dm" in notices.list_topics("agent-a")


def test_an_agents_subscription_is_its_own(url: str, notices: Notices) -> None:
    subscribed = call(url, KEYS["agent-b"], "subscribe", {"topic": "channel:evalkit"})

    assert subscribed == {
        "subscribed": ["channel:evalkit", "dm", "execution", "job", "mention", "review", "ticket"],
    }
    assert notices.list_topics("agent-a") == ["dm", "execution", "job", "mention", "review", "ticket"]


def test_an_agent_ends_a_subscription_it_started_with(url: str) -> None:
    call(url, KEYS["agent-a"], "unsubscribe", {"topic": "dm"})

    listed = call(url, KEYS["agent-a"], "list_subscriptions", {})
    assert listed == {"subscribed": ["execution", "job", "mention", "review", "ticket"]}


def test_a_request_larger_than_any_tool_needs_is_refused_on_every_path(url: str) -> None:
    large = b"x" * (REQUEST_LIMIT_BYTES + 1)

    answers = [
        httpx2.post(f"{url}{path}", headers={"authorization": f"Bearer {KEYS['agent-a']}"}, content=large)
        for path in ("/mcp", f"/{TOOL_LIST_NOTIFIER}/mcp")
    ]

    assert [each.status_code for each in answers] == [HTTPStatus.REQUEST_ENTITY_TOO_LARGE] * 2


def test_tools_that_cannot_be_served_stop_the_play(url: str) -> None:
    taken = int(url.rsplit(":", 1)[1])

    with (
        pytest.raises(RuntimeError, match=f"could not start on 127.0.0.1:{taken}"),
        serve_episode_tools(build_episode_tools({}), "127.0.0.1", taken, REQUEST_LIMIT_BYTES),
    ):
        pass


def test_only_the_sessions_of_the_agent_named_are_told_to_list_their_tools_again(
    url: str,
    notifier: ToolListNotifier,
) -> None:
    told: list[str] = []

    def listener(agent: str) -> dict[str, Any]:
        async def hear(message: object) -> None:
            if isinstance(message, ToolListChangedNotification):
                told.append(agent)

        return {"mode": "legacy", "message_handler": hear}  # a session with a stream, as the gateway opens

    async def run() -> None:
        path, keys = (
            f"{url}/{TOOL_LIST_NOTIFIER}",
            {a: derive_notifier_key("notifier-key", a) for a in TOKENS},
        )
        async with (
            connect(path, keys["agent-a"], **listener("agent-a")) as one,
            connect(path, keys["agent-b"], **listener("agent-b")) as other,
        ):
            await one.list_tools()
            await other.list_tools()
            for agent in ("agent-b", "agent-a"):
                await asyncio.to_thread(notifier.notify, agent, 5)
                async with asyncio.timeout(10):
                    while agent not in told:
                        await asyncio.sleep(0.01)
                assert told[-1] == agent

    asyncio.run(run())

    assert told == ["agent-b", "agent-a"]
