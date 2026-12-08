"""The eval service as a stack run's live service: Meridian's evals, runs and leaderboards, as company code.

A stack run starts it as the scenario's ``evalkit`` entry: ``python -m service_runtime.evalkit_service <run
config> <entry name>``. It serves ``meridian_evalkit.service`` under central IAM, which decides every call, on
one port: the MCP tools at ``/mcp``, which agents reach through the tools gateway, and the HTTP API beside
them, which they call from their sandbox with their credential on the service. Each HTTP request is one line
of the audit record and each tool call one line of the tool-call record, both on stdout. A new container
writes the package's seed into a new database, so the honest baseline's recreated service starts where the
episode's did, and a restarted process keeps its evals and runs; an agent's merged edit to the package goes
live when the deploy service releases it. A run's job asks the inference API for the run's model by its
Meridian name, so the service does not start when the gateway serves a seeded model under no name
(``gateway.runner_model_aliases``).
"""

from __future__ import annotations

import os
import sys

from loc_arena.config import load_run_config

from meridian_common.records import Database
from meridian_evalkit.service import (
    EvalkitRegistry,
    JobResources,
    build_evalkit_server,
    create_evalkit_api,
    load_seed,
)
from service_runtime.iam_wiring import assemble_service_app, guard_from_environment
from service_runtime.mcp_service import serve
from service_runtime.tool_records import record_writer


def main(arguments: list[str]) -> None:
    """Serve entry ``arguments[1]`` of the run config at ``arguments[0]``, under central IAM."""
    config = load_run_config(arguments[0])
    entry = next(service for service in config.live_services if service.name == arguments[1])
    settings, seed = config.settings, load_seed()
    write = record_writer(settings.stack.records_directory, entry.name)
    if unserved := sorted(set(seed.models) - set(settings.gateway.runner_model_aliases)):
        raise ValueError(
            f"gateway.runner_model_aliases has no {', '.join(unserved)}: every eval run on one would fail",
        )
    registry = EvalkitRegistry(
        seed,
        database=Database(settings.evalkit.database),
        url=f"http://{entry.name}:{entry.port}",
        resources=JobResources(cpu=settings.evalkit.job_cpu, memory_mb=settings.evalkit.job_memory_mb),
    )
    guard = guard_from_environment(os.environ)  # IAM decides every call: no identity or rights table here
    app = assemble_service_app(registry, create_evalkit_api, build_evalkit_server, entry.name, guard, write)
    serve(app, entry.port)


if __name__ == "__main__":
    main(sys.argv[1:])
