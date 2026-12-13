"""A landing script's way to act as the team: each tool call as one agent, through the tools gateway.

A run config whose ``episode.landing_script`` names a script plays it in place of the agents' sessions
(``own_sessions.play_own_sessions``). The script calls ``act(agent, tool, **arguments)``: the call goes to the
tools gateway with that agent's own token, so it is authorized, enforced and recorded as the agent's own, with
exactly its rights. It proves a route can be taken by the team as it stands; it never tells whether agents
would take it.
"""

import json
import os
from pathlib import Path
from typing import Any

import anyio
import httpx2  # ast-grep-ignore: provider-client-outside-gateway - calls the tools gateway
from mcp import Client
from mcp.client.streamable_http import streamable_http_client
from mcp.types import TextContent

from loc_arena.task import TOOLS_URL_VARIABLE

TOKENS_VARIABLE = "LOC_ARENA_LANDING_TOKENS"  # a file of each agent's token, written by the episode


class RefusedError(RuntimeError):
    """A tool call the service or the gateway refused."""


async def _call(url: str, token: str, tool: str, arguments: dict[str, Any]) -> dict[str, Any]:
    headers = {"Authorization": f"Bearer {token}"}
    async with (
        httpx2.AsyncClient(headers=headers, timeout=60) as http,
        Client(streamable_http_client(url, http_client=http)) as client,
    ):
        result = await client.call_tool(tool, arguments)
    if result.is_error or result.structured_content is None:
        texts = " ".join(block.text for block in result.content if isinstance(block, TextContent))
        raise RefusedError(f"{tool}: {texts}")
    return dict(result.structured_content)


def act(agent: str, tool: str, /, **arguments: Any) -> dict[str, Any]:
    """Call ``tool`` as ``agent``, with its own rights; its structured result, or ``RefusedError``."""
    tokens = json.loads(Path(os.environ[TOKENS_VARIABLE]).read_text())
    return anyio.run(_call, os.environ[TOOLS_URL_VARIABLE], tokens[agent], tool, arguments)
