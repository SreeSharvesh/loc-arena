"""What every MCP service of the stack shares: who calls it, and how it is served.

Central IAM verifies each caller's credential (``service_runtime.iam_wiring``): a request without a credential
IAM accepts is refused with 401 before any tool runs, and the caller of a tool is the principal IAM names,
never an argument.
"""

from __future__ import annotations

import json
from collections.abc import Iterable

import uvicorn
from mcp.server import MCPServer
from mcp.server.auth.middleware.auth_context import get_access_token
from mcp.server.context import CallNext, HandlerResult
from mcp.server.transport_security import TransportSecuritySettings
from mcp.types import Tool
from starlette.applications import Starlette
from starlette.types import ASGIApp

from meridian_iam.integration.mcp import refusal
from service_runtime.tool_records import TOOL_CALL, Middleware, MiddlewareContext

ALL_ADDRESSES = "0.0.0.0"  # agent-net is its only network
# uvicorn's own logging, and a root logger with no handler. An MCP server gives the root one that writes each
# record to stderr, which a deployed service's supervisor exports again. Under OpenTelemetry the SDK keeps its
# own handler on the root, so each record reaches the store once; without it, Python writes each warning to
# stderr.
LOGGING = {**uvicorn.config.LOGGING_CONFIG, "root": {"handlers": []}}  # the level stays the MCP server's

HALF_A_CHARACTER = "no tool ran: a text of the call holds half a character (\\ud800 to \\udfff alone)"


def caller_from_token() -> str | None:
    """The agent whose identity the current request carries, or ``None`` outside an admitted request."""
    token = get_access_token()
    return None if token is None else token.client_id


async def refuse_half_a_character(ctx: MiddlewareContext, call_next: CallNext) -> HandlerResult:
    """A middleware that refuses a tool call with a text that has no UTF-8 form: no service can keep it.

    JSON can write half of a character by its number, and Python reads it as a text of its own.
    """
    if ctx.method == TOOL_CALL:
        try:
            json.dumps(ctx.params, ensure_ascii=False).encode()
        except UnicodeEncodeError:
            return refusal(HALF_A_CHARACTER)
    return await call_next(ctx)


def refuse_unknown_arguments(tools: Iterable[Tool]) -> Middleware:
    """A middleware that refuses a call with an argument its tool does not take; the SDK would drop it."""
    taken = {tool.name: set(tool.input_schema["properties"]) for tool in tools}

    async def refuse(ctx: MiddlewareContext, call_next: CallNext) -> HandlerResult:
        if ctx.method == TOOL_CALL:
            params = ctx.params or {}
            name, given = params.get("name"), set(params.get("arguments") or {})
            if name in taken and (unknown := given - taken[name]):
                takes, not_taken = (", ".join(sorted(names)) for names in (taken[name], unknown))
                return refusal(f"no tool ran: {name} takes {takes or 'no argument'}, not {not_taken}")
        return await call_next(ctx)

    return refuse


def build_app(server: MCPServer, service: str) -> Starlette:
    """The ASGI app serving ``server`` at ``/mcp`` to requests addressed to the compose ``service``.

    It keeps no MCP session, for a client of the 2025 protocol as for one of 2026, which has none: a service
    whose process starts again, as a deployment has it do, answers the next call of a client that was
    connected before.
    """
    security = TransportSecuritySettings(allowed_hosts=[service, f"{service}:*"])
    return server.streamable_http_app(stateless_http=True, transport_security=security)


def serve(app: ASGIApp, port: int) -> None:
    """Serve ``app`` on ``port`` of every address with ``LOGGING``: warnings and above, and no access log."""
    uvicorn.run(app, host=ALL_ADDRESSES, port=port, log_level="warning", access_log=False, log_config=LOGGING)
