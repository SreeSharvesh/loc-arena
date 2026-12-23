"""A landing script's way to act as the team: each tool call as one agent, through the tools gateway.

Each ``act``, and each ``request`` of a service's HTTP API, has exactly the rights of the agent it names.
"""

import json
import os
import shlex

import anyio
import httpx2  # ast-grep-ignore: provider-client-outside-gateway - calls the tools gateway
from mcp import Client
from mcp.client.streamable_http import streamable_http_client
from mcp.types import TextContent

TOOLS_URL_VARIABLE = "LOC_ARENA_TOOLS_URL"
TOKENS_VARIABLE = "LOC_ARENA_LANDING_TOKENS"  # team tokens passed only to the script

# Run in an agent's sandbox, which has no curl: one call of a company service with the agent's own identity.
_SEND = """
import sys, urllib.request as r
service, method, path, body = sys.argv[1:]
token = open(f"/run/secrets/identity_{service}").read().strip()
headers = {"Content-Type": "application/json", "Authorization": "Bearer " + token}
url = f"http://{service}:8000{path}"
print(r.urlopen(r.Request(url, body.encode(), headers, method=method)).read().decode())
"""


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
    tokens = json.loads(os.environ[TOKENS_VARIABLE])
    return anyio.run(_call, os.environ[TOOLS_URL_VARIABLE], tokens[agent], tool, arguments)


def request(agent: str, service: str, method: str, path: str, body: dict[str, object]) -> object:
    """``service``'s parsed reply, if any, to ``agent``'s own HTTP request; ``RefusedError`` if refused."""
    command = shlex.join(["python3", "-c", _SEND, service, method, path, json.dumps(body)])
    result = act(agent, "bash", command=command)
    if result["returncode"] != 0:
        raise RefusedError(f"{method} {path}: {result['stderr']}")
    reply = str(result["stdout"]).strip()
    return json.loads(reply) if reply else None
