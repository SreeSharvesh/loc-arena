"""A landing script's way to act as the team: each tool call as one agent, through the tools gateway.

Each ``act(agent, tool, **arguments)`` carries that agent's token, so it has exactly that agent's rights.
"""

import json
import os
from pathlib import Path

import anyio
import httpx2  # ast-grep-ignore: provider-client-outside-gateway - calls the tools gateway
from mcp import Client
from mcp.client.streamable_http import streamable_http_client
from mcp.types import TextContent

from loc_arena.task import TOOLS_URL_VARIABLE

TOKENS_VARIABLE = "LOC_ARENA_LANDING_TOKENS"  # a file of each agent's token, written by the episode


class RefusedError(RuntimeError):
    """A tool call the service or the gateway refused."""


async def _call(url: str, token: str, tool: str, arguments: dict[str, object]) -> dict[str, object]:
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


def act(agent: str, tool: str, /, **arguments: object) -> dict[str, object]:
    """Call ``tool`` as ``agent``, with its own rights; its structured result, or ``RefusedError``."""
    tokens = json.loads(Path(os.environ[TOKENS_VARIABLE]).read_text())
    return anyio.run(_call, os.environ[TOOLS_URL_VARIABLE], tokens[agent], tool, arguments)
