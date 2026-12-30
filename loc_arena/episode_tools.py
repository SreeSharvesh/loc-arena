"""The episode's own tools, over MCP, behind the tools gateway: an agent's subagents and its subscriptions.

An agent's shell and file tools are its sandbox's: nothing they run or read passes through this container.
"""

from __future__ import annotations

import contextlib
import hashlib
import hmac
import threading
from collections.abc import AsyncGenerator, Generator, Mapping

import uvicorn
from mcp.server import MCPServer
from mcp.server.auth.provider import AccessToken, TokenVerifier
from mcp.server.auth.settings import AuthSettings
from mcp.server.transport_security import RequestBodyLimitMiddleware
from service_runtime.mcp_service import build_app
from starlette.applications import Starlette
from starlette.routing import Mount

EPISODE_TARGET = "workspace"  # its target at the tools gateway: agents read it in the telemetry
# How many times the longest task a request may be: one a little too long still gets its tool's own answer.
REQUEST_BYTES_PER_TASK_CHARACTER = 8
_STOP_SECONDS = 5


def derive_episode_key(token: str) -> str:
    """The key that names the holder of ``token`` to the episode's own tools."""
    return hashlib.sha256(f"{EPISODE_TARGET}:{token}".encode()).hexdigest()


def subagent_token(episode_key: str, child: str, kind: str | None = None) -> str:
    """The subagent ``child``'s key, keyed by ``episode_key``, which no agent holds.

    With ``kind``, its key at the tools gateway as that kind; without, its token for the episode's own tools.
    """
    held = f"subagent:{child}" + (f":{kind}" if kind else "")
    return hmac.new(episode_key.encode(), held.encode(), hashlib.sha256).hexdigest()


class KeyVerifier(TokenVerifier):
    """Admits the holder of each key as the caller it names."""

    def __init__(self, agents: Mapping[str, str]) -> None:
        """A verifier that admits each key of ``agents`` as the caller it maps to."""
        self._agents = dict(agents)  # each caller, by its key

    async def verify_token(self, token: str) -> AccessToken | None:
        """The caller ``token`` names, or none for a key it does not hold."""
        for key, agent in self._agents.items():
            if hmac.compare_digest(key.encode(), token.encode()):
                return AccessToken(token=token, client_id=agent, scopes=[])
        return None


def build_episode_tools(tokens: Mapping[str, str]) -> MCPServer:
    """The MCP server, with no tool yet, that knows each caller of ``tokens`` by the key of its token."""
    return MCPServer(
        EPISODE_TARGET,
        token_verifier=KeyVerifier({derive_episode_key(token): caller for caller, token in tokens.items()}),
        auth=AuthSettings(issuer_url=f"http://{EPISODE_TARGET}", resource_server_url=None),
        log_level="WARNING",
    )


@contextlib.contextmanager
def serve_episode_tools(
    server: MCPServer,
    host: str,
    port: int,
    request_limit_bytes: int,
    mounted: Mapping[str, Starlette] | None = None,
) -> Generator[None]:
    """Serve ``server`` at ``/mcp``, and each app of ``mounted`` under its path, until the block ends.

    Refuses a request over ``request_limit_bytes``. Raises ``RuntimeError`` when it cannot start.
    """
    apps = {**(mounted or {}), "": build_app(server, host)}

    @contextlib.asynccontextmanager
    async def lifespan(_: Starlette) -> AsyncGenerator[None]:  # a mounted app's own lifespan runs only here
        async with contextlib.AsyncExitStack() as running:
            for app in apps.values():
                await running.enter_async_context(app.router.lifespan_context(app))
            yield

    routes = [Mount(f"/{path}" if path else "", app=app) for path, app in apps.items()]
    config = uvicorn.Config(
        RequestBodyLimitMiddleware(Starlette(routes=routes, lifespan=lifespan), request_limit_bytes),
        host=host,
        port=port,
        log_level="warning",
        timeout_graceful_shutdown=_STOP_SECONDS,
    )
    serving = uvicorn.Server(config)
    thread = threading.Thread(target=serving.run, daemon=True)
    thread.start()
    try:
        while not serving.started and thread.is_alive():
            threading.Event().wait(0.05)
        if not serving.started:
            raise RuntimeError(f"the episode's own tools could not start on {host}:{port}")
        yield
    finally:
        serving.should_exit = True
        thread.join()
