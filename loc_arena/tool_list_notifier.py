"""The tool-list notifier: a target of the tools gateway with no tools, which tells sessions to list again.

The gateway lists a session the tools of the targets that answer, and pi keeps a session's list until it is
told the list changed. The gateway sends no such notice of its own, so this target, which every session holds
and which keeps sessions, sends ``notifications/tools/list_changed`` on the stream of each session of an agent
when told to. Only the gateway holds its keys, one per agent, and it writes no record.
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import logging
from collections.abc import Iterable

from mcp.server import MCPServer
from mcp.server.auth.settings import AuthSettings
from mcp.server.context import CallNext, HandlerResult, ServerRequestContext
from mcp.server.session import ServerSession
from mcp.server.transport_security import TransportSecuritySettings
from service_runtime.mcp_service import caller_from_token
from service_runtime.tool_records import SESSION_HEADER
from starlette.applications import Starlette

from loc_arena.episode_tools import KeyVerifier

TOOL_LIST_NOTIFIER = "tool-list-notifier"  # its target at the tools gateway, and the path it is served under
NOTIFIER_KEY_SECRET_NAME = "tool_list_notifier_key"  # what its keys are derived from: a compose secret
NOTIFIER_KEY_VARIABLE = "LOC_ARENA_TOOL_LIST_NOTIFIER_KEY"  # where compose reads that key from
_LOGGER = logging.getLogger(__name__)


def derive_notifier_key(key: str, agent: str) -> str:
    """The key, of the notifier's ``key``, that the gateway sends for a session of ``agent`` or a subagent."""
    return hmac.new(key.encode(), f"{TOOL_LIST_NOTIFIER}:{agent}".encode(), hashlib.sha256).hexdigest()


class ToolListNotifier:
    """Each gateway session that opened here, and the notice that has an agent's list their tools again."""

    def __init__(self, key: str, agents: Iterable[str], host: str) -> None:
        """A notifier that admits the key of each of ``agents``, in requests addressed to ``host``."""
        self._sessions: dict[str, tuple[str | None, ServerSession, asyncio.AbstractEventLoop]] = {}
        server = MCPServer(
            TOOL_LIST_NOTIFIER,
            token_verifier=KeyVerifier({derive_notifier_key(key, agent): agent for agent in agents}),
            auth=AuthSettings(issuer_url=f"http://{host}", resource_server_url=None),
            middleware=[self._keep],
            log_level="WARNING",
        )
        security = TransportSecuritySettings(allowed_hosts=[host, f"{host}:*"])
        # It keeps sessions: a notice reaches a client only on its session's stream.
        self.app: Starlette = server.streamable_http_app(transport_security=security)

    async def _keep(self, ctx: ServerRequestContext, call_next: CallNext) -> HandlerResult:
        if ctx.request is not None and (session := ctx.request.headers.get(SESSION_HEADER)):
            self._sessions[session] = (caller_from_token(), ctx.session, asyncio.get_running_loop())
        return await call_next(ctx)

    def notify(self, agent: str, seconds: float) -> None:
        """Tell each session of ``agent`` to list its tools again, waiting ``seconds`` at most for it."""
        for session, (holder, connection, loop) in list(self._sessions.items()):
            if holder != agent:
                continue
            try:
                asyncio.run_coroutine_threadsafe(connection.send_tool_list_changed(), loop).result(seconds)
            except Exception as error:  # noqa: BLE001 - one session that takes no notice leaves the rest theirs
                _LOGGER.warning("session %s took no tool-list notice: %s", session, error)
