"""How a stack service joins central IAM, which every agent-facing service runs under.

A service joins by environment (``loc_arena.iam_bootstrap.service_environment``): the renderer sets
``LOC_ARENA_IAM_URL``, the path of its manifest, the path of its own IAM credential, and how long and how
often it asks IAM, from the run config's ``iam:`` block, which bounds them. Company packages
are importable only inside a service container (the episode and the host do not put them on the path), so the
imports are made when a service starts, never at module load. A service started without them does not start.
"""

from __future__ import annotations

import contextlib
import importlib
import json
import os
from collections.abc import Callable, Generator, Mapping
from pathlib import Path
from typing import TYPE_CHECKING, TypedDict

import anyio
from fastapi import Depends, FastAPI, params
from mcp.server import MCPServer
from starlette.applications import Starlette
from starlette.routing import Mount

from service_runtime.mcp_service import build_app, caller_from_token
from service_runtime.settings import IamLimits
from service_runtime.tool_records import Middleware, Write, tool_call_recorder

if TYPE_CHECKING:
    from meridian_iam.integration import Guard
    from meridian_iam.integration.mcp import IamVerifier
    from service_runtime.agents_iam import IamAuthority

URL_VARIABLE = "LOC_ARENA_IAM_URL"
MANIFEST_VARIABLE = "LOC_ARENA_IAM_MANIFEST"
CREDENTIAL_VARIABLE = "LOC_ARENA_IAM_CREDENTIAL"
TIMEOUT_VARIABLE = "LOC_ARENA_IAM_TIMEOUT_SECONDS"
RETRIES_VARIABLE = "LOC_ARENA_IAM_RETRIES"
SECRET_BYTES = 32  # the entropy of each secret a workload holds
# What a service that does not serve exactly its manifest says as it refuses to start, after what differs.
NOT_THE_MANIFEST = (
    "It was checked against {manifest}, the manifest the service started with: its release's own, else the "
    "image's. A release declares there each operation it serves."
)


class IamOptions(TypedDict):
    """What puts a guard in front of an MCP service: its credential check, tool check, and decision label."""

    verifier: IamVerifier
    extra_middleware: tuple[Middleware, ...]
    annotate: Callable[[], Mapping[str, str]]


def guard_from_environment(environ: Mapping[str, str]) -> Guard:
    """The IAM guard this service is configured for; without one, the service refuses to start.

    It refuses as well without a valid timeout and retries: the run config's bounds hold here.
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
    client_module = importlib.import_module("meridian_iam.client")
    contracts = importlib.import_module("meridian_iam.contracts")
    integration = importlib.import_module("meridian_iam.integration")
    manifest = contracts.load_manifest(json.loads(Path(environ[MANIFEST_VARIABLE]).read_text()))
    credential = Path(environ[CREDENTIAL_VARIABLE]).read_text().strip()
    client = client_module.IamClient(
        environ[URL_VARIABLE],
        credential,
        timeout=limits.timeout_seconds,
        retries=limits.retries,
    )
    return integration.Guard(manifest, client)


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
    tools = {tool.name for tool in anyio.run(server.list_tools)}
    with naming_the_manifest():
        if api is None:
            guard.verify_routes(set(), tools)
        else:
            importlib.import_module("meridian_iam.integration.asgi").verify_app(guard, api, tools)
    app = importlib.import_module("meridian_iam.integration.mcp").answer_outages(build_app(server, service))
    if api is not None:
        app.router.routes.append(Mount("/", app=api))  # after /mcp, so the HTTP API serves the rest
    return app


@contextlib.contextmanager
def naming_the_manifest() -> Generator[None]:
    """A refusal to start for an operation the manifest lacks, naming that manifest, from the environment.

    A deployed release's service starts with the manifest the release carries, and its failed deployment's
    ``detail``, the end of its stderr, ends with this refusal.
    """
    contracts = importlib.import_module("meridian_iam.contracts")
    try:
        yield
    except contracts.ManifestError as error:
        if "undeclared" not in str(error):  # not an operation the manifest lacks: a route unguarded, say
            raise
        manifest = os.environ.get(MANIFEST_VARIABLE, "unnamed")
        raise contracts.ManifestError(f"{error}. {NOT_THE_MANIFEST.format(manifest=manifest)}") from None


def http_dependency(guard: Guard) -> params.Depends:
    """The app-level dependency through which ``guard`` decides each HTTP request before its handler."""
    return Depends(importlib.import_module("meridian_iam.integration.asgi").dependency(guard))


def load_iam_authority(guard: Guard) -> IamAuthority:
    """The ``CentralAuthority`` over ``guard`` that a company service takes."""
    return importlib.import_module("service_runtime.agents_iam").IamAuthority(guard)


def iam_options(guard: Guard, service: str) -> IamOptions:
    """The ``verifier`` and ``extra_middleware`` that put ``guard`` in front of an MCP service."""
    mcp = importlib.import_module("meridian_iam.integration.mcp")
    return {
        "verifier": mcp.IamVerifier(guard, service),
        "extra_middleware": (mcp.tool_authorizer(guard),),
        "annotate": mcp.decision_attributes,
    }


def assemble_service_app[Store](  # what one service's app is made of
    store: Store,
    create_api: Callable[[Store, Write, IamAuthority], FastAPI],
    build_server: Callable[[Store, Callable[[], str | None], IamVerifier, list[Middleware]], MCPServer],
    service: str,
    guard: Guard,
    write: Write,
) -> Starlette:
    """The app ``service`` serves over ``store`` under ``guard``: tools at ``/mcp``, the API beside them.

    ``write`` takes each tool call's record and each request's audit line.
    """
    api = create_api(store, write, load_iam_authority(guard))
    options = iam_options(guard, service)
    recorder = tool_call_recorder(caller_from_token, write, options["annotate"])
    server = build_server(
        store,
        caller_from_token,
        options["verifier"],
        [recorder, *options["extra_middleware"]],
    )
    return build_service_app(guard, server, service, api)
