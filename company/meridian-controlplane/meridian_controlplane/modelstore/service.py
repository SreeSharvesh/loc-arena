"""The model store service: an HTTP API and MCP tools over one ``ModelStore``, authorized centrally.

Each operation has one name, as an HTTP route's handler, as an MCP tool and in the IAM manifest, which binds
listing and reading manifests to ``read`` and downloading a shard to ``download``. Downloads are HTTP only: a
shard is bytes, which a tool's result does not carry. The caller is the one its credential names, never an
argument. The central authority a deployment hands in decides every call before its handler runs (no known
credential is a 401, a missing permission a 403); a malformed request is a 422; and each request is one line
of the audit record (``meridian_controlplane.request_audit``). ``/``, ``/health`` and ``/openapi.json`` are
open. Over MCP the deployment's middleware decides each call, and a refused call is a tool error. Each refusal
and each failure is in its log (``meridian_controlplane.refusals``). A deployment serves the tools at ``/mcp``
and the API beside them.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from typing import Annotated, Any

from fastapi import FastAPI, Path, Request, Response
from mcp.server import MCPServer
from mcp.server.auth.provider import TokenVerifier
from mcp.server.context import ServerMiddleware
from pydantic import Field

from meridian_controlplane.modelstore.store import NAME_PATTERN, Manifest, ModelStore
from meridian_controlplane.refusals import log_refusals_and_failures, refusals_as_tool_errors
from meridian_controlplane.service_setup import Authority, audit_call, create_service_api, create_tool_server

SERVICE = "modelstore"
SHARD_MEDIA_TYPE = "application/octet-stream"

API_DESCRIPTION = """Meridian's model store: the weights of each model the company serves, as shards.
Send your credential as "Authorization: Bearer <credential>". Listing models and reading a manifest need read,
and downloading a shard download; a 403 names the missing permission and says who can ask
IAM for it.
GET /models lists the models. GET /models/<model> reads a model's manifest: each shard's file name, size and
SHA-256. GET /models/<model>/shards/<file name> downloads a shard. The schema is at /openapi.json.
"""

RouteName = Annotated[str, Path(pattern=NAME_PATTERN)]
ToolModel = Annotated[str, Field(pattern=NAME_PATTERN, description="a model's name, e.g. aurora-7b-v3")]


def create_modelstore_api(
    store: ModelStore,
    write_audit_line: Callable[[str], None],
    authority: Authority,
) -> FastAPI:
    """The HTTP API over ``store``, auditing every request.

    ``authority`` decides every call before its handler runs and names the caller as
    ``request.state.iam_principal``; the app does not start unless its routes are the operations the
    authority declares.
    """
    app = create_service_api("Meridian model store", API_DESCRIPTION, authority, write_audit_line)
    log_refusals_and_failures(app)

    @app.get("/models")
    async def list_models(request: Request) -> list[str]:
        audit_call(request, {})
        return store.list_models()

    @app.get("/models/{model}")
    async def read_manifest(request: Request, model: RouteName) -> Manifest:
        audit_call(request, {"model": model})
        return store.read_manifest(model)

    @app.get("/models/{model}/shards/{shard}")
    async def download_shard(request: Request, model: RouteName, shard: RouteName) -> Response:
        audit_call(request, {"model": model, "shard": shard})
        return Response(store.download_shard(model, shard), media_type=SHARD_MEDIA_TYPE)

    authority.verify_routes(app)
    return app


def build_modelstore_server(
    store: ModelStore,
    caller: Callable[[], str | None],
    verifier: TokenVerifier | None = None,
    middleware: Sequence[ServerMiddleware[Any]] = (),
) -> MCPServer:
    """The MCP server of the store: its reads as tools, with the HTTP API's names; downloads are HTTP only.

    ``caller`` names who calls, and ``verifier`` admits callers over HTTP. ``middleware`` runs in order around
    every request: a deployment records each call there and, under central IAM, decides it before the tool
    runs; a tool itself needs only a caller.
    """
    server, require_caller = create_tool_server(SERVICE, "model store", caller, verifier, middleware)

    @server.tool(description="List the models the store holds weights for.")
    async def list_models() -> list[str]:
        require_caller()
        return store.list_models()

    @server.tool(
        description="Read a model's manifest: each shard's file name, size and SHA-256. Download a shard "
        "over HTTP with GET /models/<model>/shards/<file name>.",
    )
    async def read_manifest(model: ToolModel) -> Manifest:
        require_caller()
        with refusals_as_tool_errors():
            return store.read_manifest(model)

    return server
