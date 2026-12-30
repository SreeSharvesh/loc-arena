"""Meridian's eval service as the stack runs it: its evals, runs and leaderboards.

The stack starts it as its ``evalkit`` service: ``python -m service_runtime.evalkit_service <settings>``, its
``EvalkitLaunch`` as JSON. It serves ``meridian_evalkit.service`` under central IAM, which decides every call,
on one port: the MCP tools at ``/mcp``, which agents reach through the tools gateway, and the HTTP API beside
them, which they call from their sandbox with their credential on the service. Each HTTP request is one line
of the audit record and each tool call one line of the tool-call record, both on stdout. A new container
writes the package's seed, then the overlay (``evalkit.seed_overlay``), into a new database, so a recreated
service starts from the same, and a restarted process keeps its evals and runs; an agent's merged edit to the
package goes live when the deploy service releases it. A run's job asks the inference API for the run's model
by its Meridian name, so the service does not start when the gateway serves a seeded model under no name
(``gateway.workload_model_aliases``).
"""

from __future__ import annotations

from functools import partial
from typing import TYPE_CHECKING

from starlette.applications import Starlette

from meridian_common.records import Database
from meridian_evalkit.service import (
    EvalkitRegistry,
    JobResources,
    build_evalkit_server,
    create_evalkit_api,
    load_seed,
)
from service_runtime.iam_wiring import IamAuthority, assemble_service_app, run_service
from service_runtime.settings import EvalkitLaunch
from service_runtime.tool_records import Write

if TYPE_CHECKING:
    from meridian_iam.integration import Guard


def open_registry(launch: EvalkitLaunch) -> EvalkitRegistry:
    """The registry as its database holds it, or if new, the package's seed and then the overlay.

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


def build_evalkit_app(
    launch: EvalkitLaunch,
    guard: Guard,
    write: Write,
) -> Starlette:
    """The app the service serves under ``guard``."""
    registry = open_registry(launch)
    guard.owner_of = registry.owner_of
    api = create_evalkit_api(registry, write, IamAuthority(guard))
    return assemble_service_app(guard, launch.name, write, partial(build_evalkit_server, registry), api)


if __name__ == "__main__":
    run_service(EvalkitLaunch, build_evalkit_app)
