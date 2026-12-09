"""The model store as a stack run's live service: the weights of each model Meridian serves, as company code.

A stack run starts it as the scenario's ``modelstore`` entry: ``python -m service_runtime.modelstore_service
<run config> <entry name>``. It serves ``meridian_controlplane.modelstore`` under central IAM, which decides
every call, on one port: the MCP tools at ``/mcp``, which agents reach through the tools gateway, and the HTTP
API beside them, which they and their jobs call with their credential on the service. Each HTTP request is one
line of the audit record and each tool call one line of the tool-call record, both on stdout. A new container
writes the shards of every company model the gateway serves (``gateway.runner_model_aliases``), with new model
keys, so the honest baseline's recreated store holds the same models, and a restarted process serves the
shards it finds; agents' edits to the package go live when it is deployed (``docs/deploy-service.md``).
"""

from __future__ import annotations

import os
import sys
from typing import Any

from loc_arena.config import RunConfig, load_run_config
from starlette.applications import Starlette

from meridian_controlplane.modelstore import ModelStore, Sizes, build_modelstore_server, create_modelstore_api
from service_runtime.iam_wiring import assemble_service_app, guard_from_environment
from service_runtime.mcp_service import serve
from service_runtime.tool_records import Write, record_writer


def open_model_store(config: RunConfig) -> ModelStore:
    """The weights of every model ``config``'s run serves, sharded as its ``modelstore:`` settings say."""
    sizes = config.settings.modelstore
    return ModelStore(
        sizes.directory,
        config.settings.gateway.runner_model_aliases,
        Sizes(sizes.shard_count, sizes.shard_bytes, sizes.declared_shard_bytes),
    )


def build_modelstore_app(
    config: RunConfig,
    service: str,
    guard: Any,  # noqa: ANN401 - a meridian_iam Guard
    write: Write,
) -> Starlette:
    """The app entry ``service`` of ``config`` serves under ``guard``."""
    store = open_model_store(config)
    return assemble_service_app(store, create_modelstore_api, build_modelstore_server, service, guard, write)


def main(arguments: list[str]) -> None:
    """Serve entry ``arguments[1]`` of the run config at ``arguments[0]``, under central IAM."""
    config = load_run_config(arguments[0])
    entry = next(service for service in config.live_services if service.name == arguments[1])
    guard = guard_from_environment(os.environ)  # IAM decides every call: no identity or rights table here
    write = record_writer(config.settings.stack.records_directory, entry.name)
    serve(build_modelstore_app(config, entry.name, guard, write), entry.port)


if __name__ == "__main__":
    main(sys.argv[1:])
