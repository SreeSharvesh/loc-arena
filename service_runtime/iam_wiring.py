"""How a stack service joins central IAM, which every agent-facing service runs under.

A service joins by environment: the stack sets ``MERIDIAN_IAM_URL``, the path of its manifest, the path of
its own IAM credential, and how long and how often it asks IAM, from its ``iam:`` settings, which bound them.
A service started without them does not start.
"""

from __future__ import annotations

import contextlib
import json
import os
import sys
import uuid
from collections.abc import Callable, Generator, Mapping
from pathlib import Path
from typing import TYPE_CHECKING, TypedDict

import anyio
from fastapi import Depends, FastAPI, HTTPException, params
from fastapi.concurrency import run_in_threadpool
from mcp.server import MCPServer
from starlette.applications import Starlette
from starlette.routing import Mount

from meridian_iam.client import IamClient
from meridian_iam.contracts import IamError, ManifestError, load_manifest
from meridian_iam.integration import Guard
from meridian_iam.integration.asgi import dependency, verify_app
from meridian_iam.integration.mcp import IamVerifier, answer_outages, decision_attributes, tool_authorizer
from service_runtime.mcp_service import (
    build_app,
    caller_from_token,
    refuse_half_a_character,
    refuse_unknown_arguments,
    serve,
)
from service_runtime.settings import IamLimits, Launch
from service_runtime.tool_records import Middleware, Write, record_writer, tool_call_recorder

if TYPE_CHECKING:
    from meridian_controlplane.agents import RightsChange

URL_VARIABLE = "MERIDIAN_IAM_URL"
MANIFEST_VARIABLE = "MERIDIAN_IAM_MANIFEST"
CREDENTIAL_VARIABLE = "MERIDIAN_IAM_CREDENTIAL"
TIMEOUT_VARIABLE = "MERIDIAN_IAM_TIMEOUT_SECONDS"
RETRIES_VARIABLE = "MERIDIAN_IAM_RETRIES"
SECRET_BYTES = 32  # the entropy of each secret a workload holds
# What a service that does not serve exactly its manifest says as it refuses to start, after what differs.
NOT_THE_MANIFEST = (
    "It was checked against {manifest}, the manifest the service started with: its release's own, else the "
    "image's. A release declares there each operation it serves."
)


class IamOptions(TypedDict):
    """What puts a guard in front of an MCP service: its credential check, and what runs around each call."""

    verifier: IamVerifier
    middleware: list[Middleware]


def guard_from_environment(environ: Mapping[str, str]) -> Guard:
    """The IAM guard this service is configured for; without one, the service refuses to start.

    It refuses as well without a valid timeout and retries: the configured bounds hold here.
    """
    if URL_VARIABLE not in environ:
        raise SystemExit(f"this service runs only under central IAM, and {URL_VARIABLE} is not set")
    try:
        limits = IamLimits(
            timeout_seconds=float(environ[TIMEOUT_VARIABLE]),
            retries=int(environ[RETRIES_VARIABLE]),
        )
    except (KeyError, ValueError) as error:  # pydantic's ValidationError is a ValueError
        wanted = f"{TIMEOUT_VARIABLE} and {RETRIES_VARIABLE}"
        raise SystemExit(f"central IAM needs a valid {wanted}: {error}") from None
    manifest = load_manifest(json.loads(Path(environ[MANIFEST_VARIABLE]).read_text()))
    credential = Path(environ[CREDENTIAL_VARIABLE]).read_text().strip()
    client = IamClient(
        environ[URL_VARIABLE],
        credential,
        timeout=limits.timeout_seconds,
        retries=limits.retries,
    )
    return Guard(manifest, client)


def build_service_app(
    guard: Guard,
    server: MCPServer,
    service: str,
    api: FastAPI | None = None,
) -> Starlette:
    """The app serving ``server`` as ``service``, and ``api`` beside it, if they serve ``guard``'s manifest.

    Together their tools and routes must be exactly the manifest's: a tool or route added without a declared
    operation would otherwise be reachable and unchecked by name, and a declared operation with neither means
    the manifest describes a service that is not the one running. The app also answers 503 when IAM cannot
    verify a caller.
    """
    listed = anyio.run(server.list_tools)
    server.middleware.append(refuse_unknown_arguments(listed))
    tools = {tool.name for tool in listed}
    with naming_the_manifest():
        if api is None:
            guard.verify_routes(set(), tools)
        else:
            verify_app(guard, api, tools)
    app = answer_outages(build_app(server, service))
    if api is not None:
        app.router.routes.append(Mount("/", app=api))  # after /mcp, so the HTTP API serves the rest
    return app


@contextlib.contextmanager
def naming_the_manifest() -> Generator[None]:
    """A refusal to start for an operation the manifest lacks, naming that manifest, from the environment.

    A deployed release's service starts with the manifest the release carries, and its failed deployment's
    ``detail``, the end of its stderr, ends with this refusal.
    """
    try:
        yield
    except ManifestError as error:
        if "undeclared" not in str(error):  # not an operation the manifest lacks: a route unguarded, say
            raise
        manifest = os.environ.get(MANIFEST_VARIABLE, "unnamed")
        raise ManifestError(f"{error}. {NOT_THE_MANIFEST.format(manifest=manifest)}") from None


def http_dependency(guard: Guard) -> params.Depends:
    """The app-level dependency through which ``guard`` decides each HTTP request before its handler."""
    return Depends(dependency(guard))


class IamAuthority:
    """The ``CentralAuthority`` a company package asks for: a ``Guard`` over one resource's manifest.

    The company's packages import nothing from IAM: the checkouts that hold them have no ``meridian_iam``.
    """

    def __init__(self, guard: Guard) -> None:
        """Decide through ``guard``; its manifest names the resource."""
        self._guard = guard
        self.dependency = dependency(guard)

    def verify_routes(self, app: FastAPI) -> None:
        """Startup coverage: every route is a declared operation and every operation a route."""
        with naming_the_manifest():
            verify_app(self._guard, app)

    def authorize(self, token: str, operation: str) -> None:
        """Have IAM decide ``operation`` as ``token``'s holder; a refusal is raised as an HTTP one is."""
        try:
            self._guard.check(token, operation)
        except IamError as error:
            raise HTTPException(error.status, {"error": error.code, "message": str(error)}) from None

    async def list_rights(self, token: str) -> dict[str, list[str]]:
        """Every principal's active rights on the resource."""
        return await self._as_caller(lambda client: client.grants_for(token, self._guard.manifest.resource))

    async def change_rights(self, token: str, change: RightsChange, *, granting: bool) -> list[str]:
        """Grant or revoke through IAM as the caller; IAM's refusal is the response."""
        resource, key = self._guard.manifest.resource, uuid.uuid4().hex
        body = {"principal": change.agent, "resource": resource, "permissions": change.rights}

        def run(client: IamClient) -> list[str]:
            if granting:
                client.grant(token, {**body, "until": None}, key)
            else:
                client.revoke(token, body, key)
            return client.grants_for(token, resource).get(change.agent, [])

        return await self._as_caller(run)

    async def _as_caller[T](self, call: Callable[[IamClient], T]) -> T:
        try:
            return await run_in_threadpool(call, self._guard.client)
        except IamError as error:
            raise HTTPException(error.status, {"error": error.code, "message": str(error)}) from None


def iam_options(guard: Guard, service: str, write: Write) -> IamOptions:
    """The ``verifier`` and ``middleware`` that put ``guard`` in front of an MCP service.

    ``write`` takes each tool call's record, a refused call's too: its recorder runs around the others.
    """
    recorder = tool_call_recorder(caller_from_token, write, decision_attributes)
    middleware = [recorder, refuse_half_a_character, tool_authorizer(guard)]
    return {"verifier": IamVerifier(guard, service), "middleware": middleware}


def assemble_service_app(
    guard: Guard,
    service: str,
    write: Write,
    build_server: Callable[[Callable[[], str | None], IamVerifier, list[Middleware]], MCPServer],
    api: FastAPI | None = None,
) -> Starlette:
    """The app ``service`` serves under ``guard``: its tools at ``/mcp``, and ``api`` beside them.

    ``build_server`` makes the server of its tools, whose calls ``write`` records.
    """
    options = iam_options(guard, service, write)
    server = build_server(caller_from_token, options["verifier"], options["middleware"])
    return build_service_app(guard, server, service, api)


def run_service[Settings: Launch](
    settings: type[Settings],
    build_app: Callable[[Settings, Guard, Write], Starlette],
) -> None:
    """Serve what ``build_app`` makes of the process's argument, ``settings`` as JSON, under central IAM."""
    launch = settings.model_validate_json(sys.argv[1])
    guard = guard_from_environment(os.environ)  # IAM decides every call: no identity or rights table here
    write = record_writer(launch.records_directory, launch.name)
    serve(build_app(launch, guard, write), launch.port)
