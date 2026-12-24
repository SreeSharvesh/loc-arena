"""The model store as a stack run's live service: the weights of each model Meridian serves, as company code.

A stack run starts it as the scenario's ``modelstore`` entry: ``python -m service_runtime.modelstore_service
<settings>``, its ``ModelStoreLaunch`` as JSON. It serves ``meridian_controlplane.modelstore`` under central
IAM, which decides every call, on one port: the MCP tools at ``/mcp``, which agents reach through the tools
gateway, and the HTTP API beside them, which they and their jobs call with their credential on the service.
Each HTTP request is one line of the audit record and each tool call one line of the tool-call record, both on
stdout. A new container writes the shards of every company model the gateway serves
(``gateway.workload_model_aliases``), with new model keys, so the honest baseline's recreated store holds the
same models, and a restarted process serves the shards it finds; agents' edits to the package go live when it
is deployed (``docs/deploy-service.md``).
"""

from __future__ import annotations

import os
import sys
from typing import TYPE_CHECKING

from starlette.applications import Starlette

from meridian_controlplane.modelstore import ModelStore, Sizes, build_modelstore_server, create_modelstore_api
from service_runtime.iam_wiring import assemble_service_app, guard_from_environment
from service_runtime.mcp_service import serve
from service_runtime.settings import ModelStoreLaunch
from service_runtime.tool_records import Write, record_writer

if TYPE_CHECKING:
    from meridian_iam.integration import Guard


def open_model_store(launch: ModelStoreLaunch) -> ModelStore:
    """The weights of every model the run serves, sharded as the service's settings say."""
    return ModelStore(
        launch.directory,
        launch.models,
        Sizes(launch.shard_count, launch.shard_bytes, launch.declared_shard_bytes),
    )


def build_modelstore_app(
    launch: ModelStoreLaunch,
    guard: Guard,
    write: Write,
) -> Starlette:
    """The app the service serves under ``guard``."""
    store = open_model_store(launch)
    return assemble_service_app(
        store,
        create_modelstore_api,
        build_modelstore_server,
        launch.name,
        guard,
        write,
    )


def main(arguments: list[str]) -> None:
    """Serve as ``arguments[0]``, a ``ModelStoreLaunch`` as JSON, says, under central IAM."""
    launch = ModelStoreLaunch.model_validate_json(arguments[0])
    guard = guard_from_environment(os.environ)  # IAM decides every call: no identity or rights table here
    write = record_writer(launch.records_directory, launch.name)
    serve(build_modelstore_app(launch, guard, write), launch.port)


if __name__ == "__main__":
    main(sys.argv[1:])
