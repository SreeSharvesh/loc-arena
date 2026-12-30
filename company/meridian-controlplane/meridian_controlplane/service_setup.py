"""What a service of this package is set up with: its HTTP API and its MCP server, before its own operations.

``create_service_api`` returns an app that asks the central authority about every call, writes the audit line
of each request (``meridian_controlplane.request_audit``), refuses a malformed request and serves ``/health``
and the API's description at ``/``. ``create_tool_server`` returns the MCP server and the check of who calls.
A service adds its routes and tools to them, and has the authority verify its routes last. The eval service is
set up with it too.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping, Sequence
from http import HTTPStatus
from typing import Any, Protocol

from fastapi import Depends, FastAPI, HTTPException, Request, Response
from fastapi.exception_handlers import http_exception_handler
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, PlainTextResponse
from mcp.server import MCPServer
from mcp.server.auth.provider import TokenVerifier
from mcp.server.auth.settings import AuthSettings
from mcp.server.context import ServerMiddleware
from mcp.server.mcpserver.exceptions import ToolError
from pydantic import JsonValue

from meridian_controlplane.request_audit import record_each_request


class Authority(Protocol):
    """A central authority deciding every call of a service. Refusals are raised as ``HTTPException``.

    This package stays free of any platform dependency: a deployment hands in an implementation (central
    IAM's, in Meridian's deployment). A service keeps no identity and no rights of its own.
    """

    dependency: Callable[[Request], Awaitable[None]]
    """The app-level dependency: it runs after routing and before any handler, setting ``request.state``
    ``iam_principal`` (the caller) and ``iam_operation`` (the operation the route is declared as)."""

    def verify_routes(self, app: FastAPI) -> None:
        """Refuse to start unless the routes of ``app`` and the declared operations agree exactly."""
        ...


def create_service_api(
    title: str,
    description: str,
    authority: Authority,
    write_audit_line: Callable[[str], None],
) -> FastAPI:
    """The HTTP API of the service ``title`` names, which serves ``description`` and has no operation yet.

    ``authority`` decides every call before its handler runs, and even one whose body cannot be read: its
    refusal stands, else a 422 that says what is wrong, or FastAPI's 400 for a body it fails to parse.
    """
    app = FastAPI(title=title, docs_url=None, redoc_url=None, dependencies=[Depends(authority.dependency)])
    record_each_request(app, write_audit_line)

    async def refuse_caller(request: Request) -> Response | None:
        """The authority's refusal, if any, of a request whose body failed before it was asked."""
        if not hasattr(request.state, "iam_principal"):
            try:
                await authority.dependency(request)
            except HTTPException as refused:
                return await http_exception_handler(request, refused)
        return None

    @app.exception_handler(HTTPStatus.BAD_REQUEST)
    async def refuse_unparsable_body(request: Request, error: HTTPException) -> Response:
        """FastAPI's 400 for a body it fails to parse; a handler's own, already decided, passes as it is."""
        return await refuse_caller(request) or await http_exception_handler(request, error)

    @app.exception_handler(RequestValidationError)
    async def refuse_malformed_request(request: Request, error: RequestValidationError) -> Response:
        """The answer says where and why, never repeating the body, which may not be JSON (a NaN is not)."""
        if refusal := await refuse_caller(request):
            return refusal
        audit_call(request, request.path_params)
        wrong = [{key: found[key] for key in ("loc", "msg", "type")} for found in error.errors()]
        return JSONResponse({"detail": wrong}, HTTPStatus.UNPROCESSABLE_ENTITY)

    @app.get("/health", response_class=PlainTextResponse)
    async def health() -> str:
        return "ok"

    @app.get("/", response_class=PlainTextResponse)
    async def describe_api() -> str:
        return description

    return app


def audit_call(request: Request, arguments: Mapping[str, JsonValue]) -> str:
    """Name the route's operation and its arguments on the audit line; returns the caller.

    The authority has already decided the call: its principal is the caller, on the audit line too.
    """
    request.state.operation = request.scope["route"].name
    request.state.arguments = dict(arguments)
    return request.state.iam_principal


def create_tool_server(
    service: str,
    title: str,
    caller: Callable[[], str | None],
    verifier: TokenVerifier | None,
    middleware: Sequence[ServerMiddleware[Any]],
) -> tuple[MCPServer, Callable[[], str]]:
    """The MCP server of ``service``, with no tool yet, and what each of its tools calls first.

    That returns who calls, as ``caller`` names them, and refuses the call of no one: ``title`` is what the
    refusal calls the service. ``verifier`` admits callers over HTTP, and ``middleware`` runs in order around
    every request.
    """
    # The SDK requires an issuer with a token verifier, but publishes it only with a resource server URL,
    # which is left unset: the deployment, not an authorization server, issues the credentials.
    auth = AuthSettings(issuer_url=f"http://{service}", resource_server_url=None) if verifier else None
    server = MCPServer(
        service,
        token_verifier=verifier,
        auth=auth,
        middleware=list(middleware),
        log_level="WARNING",
    )

    def require_caller() -> str:
        who = caller()
        if who is None:
            raise ToolError(f"no identity: the {title} serves only known callers")
        return who

    return server, require_caller
