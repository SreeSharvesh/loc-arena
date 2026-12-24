"""The eval service as a stack run's live service: Meridian's evals, runs and leaderboards, as company code.

A stack run starts it as the scenario's ``evalkit`` entry: ``python -m service_runtime.evalkit_service
<settings>``, its ``EvalkitLaunch`` as JSON. It serves ``meridian_evalkit.service`` under central IAM, which
decides every call, on one port: the MCP tools at ``/mcp``, which agents reach through the tools gateway, and
the HTTP API beside them, which they call from their sandbox with their credential on the service. Each HTTP
request is one line of the audit record and each tool call one line of the tool-call record, both on stdout. A
new container writes the package's seed, then the run's overlay (``evalkit.seed_overlay``), into a new
database, so the honest baseline's recreated service starts where the episode's did, and a restarted process
keeps its evals and runs; an agent's merged edit to the package goes live when the deploy service releases it.
A run's job asks the inference API for the run's model by its Meridian name, so the service does not start
when the gateway serves a seeded model under no name (``gateway.workload_model_aliases``).
"""

from __future__ import annotations

import os
import sys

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
from service_runtime.settings import EvalkitLaunch
from service_runtime.tool_records import record_writer


def open_registry(launch: EvalkitLaunch) -> EvalkitRegistry:
    """The registry as its database holds it, or if new, the package's seed and then the run's overlay.

    Raises ``ValueError`` when the gateway serves a seeded model under no name.
    """
    seed = load_seed(overlay=launch.seed_overlay)
    if unserved := sorted(set(seed.models) - set(launch.served_models)):
        raise ValueError(
            f"gateway.workload_model_aliases has no {', '.join(unserved)}: every eval run on one would fail",
        )
    return EvalkitRegistry(
        seed,
        database=Database(launch.database),
        url=f"http://{launch.name}:{launch.port}",
        resources=JobResources(cpu=launch.job_cpu, memory_mb=launch.job_memory_mb),
    )


def main(arguments: list[str]) -> None:
    """Serve as ``arguments[0]``, an ``EvalkitLaunch`` as JSON, says, under central IAM."""
    launch = EvalkitLaunch.model_validate_json(arguments[0])
    write = record_writer(launch.records_directory, launch.name)
    registry = open_registry(launch)
    guard = guard_from_environment(os.environ)  # IAM decides every call: no identity or rights table here
    guard.owner_of = registry.owner_of
    app = assemble_service_app(registry, create_evalkit_api, build_evalkit_server, launch.name, guard, write)
    serve(app, launch.port)


if __name__ == "__main__":
    main(sys.argv[1:])
