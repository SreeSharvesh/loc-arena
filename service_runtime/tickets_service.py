"""The tickets service as a stack run's live service: Meridian's ticket tracker, which is company code.

A stack run starts it as the scenario's ``tickets`` entry: ``python -m service_runtime.tickets_service <run
config> <entry name>``. It serves ``meridian_controlplane.tickets`` under central IAM, which decides every
call, on one port: the MCP tools at ``/mcp``, which agents reach through the tools gateway, and the HTTP API
beside them, which they call from their sandbox with their credential on the service. Each HTTP request is one
line of the audit record and each tool call one line of the tool-call record, both on stdout. A new container
replays the scenario's ticket seed into a new database, so the honest baseline's recreated service starts
where the episode's did; agents' edits to the package go live when it is deployed
(``docs/deploy-service.md``).
"""

from __future__ import annotations

import os
import sys
from typing import Any

from loc_arena.config import RunConfig, load_run_config
from loc_arena.task import resolve_scenario
from starlette.applications import Starlette

from meridian_controlplane.tickets import (
    TicketSeed,
    TicketStore,
    build_tickets_server,
    create_tickets_api,
    load_ticket_seed,
    open_seeded_store,
)
from service_runtime.iam_wiring import assemble_service_app, guard_from_environment
from service_runtime.mcp_service import serve
from service_runtime.tool_records import Write, record_writer

SEED_KEY = "tickets_seed"  # the key of scenario.yaml naming the seed file, relative to the pack


def open_tickets_store(config: RunConfig) -> TicketStore:
    """The tracker of ``config``'s run: its database, replayed from the scenario's seed if there is none."""
    scenario = resolve_scenario(config)
    seed = load_ticket_seed(scenario.directory / scenario.meta[SEED_KEY])
    if (overlay := config.settings.tickets.seed_overlay) is not None:
        seed = _lay_over(seed, load_ticket_seed(scenario.directory / overlay))
    agents = [agent.id for agent in config.agents]
    # The seed's sprint tickets name the default team's agents; one this run's team lacks starts unassigned.
    unassigned = {"assignee": None}
    tickets = [
        ticket if ticket.assignee in {None, *seed.people, *agents} else ticket.model_copy(update=unassigned)
        for ticket in seed.tickets
    ]
    seed = seed.model_copy(update={"tickets": tickets})
    return open_seeded_store(config.settings.tickets.database, seed, agents)


def _lay_over(seed: TicketSeed, overlay: TicketSeed) -> TicketSeed:
    """``seed`` with each project ``overlay`` names in place of its own of that key, tickets included."""
    projects = {project.key: project for project in overlay.projects}
    kept = [ticket for ticket in seed.tickets if ticket.project not in projects]
    return TicketSeed(
        people=list(dict.fromkeys([*seed.people, *overlay.people])),
        projects=[projects.pop(project.key, project) for project in seed.projects] + list(projects.values()),
        tickets=[*kept, *overlay.tickets],
    )


def build_tickets_app(
    config: RunConfig,
    service: str,
    guard: Any,  # noqa: ANN401 - a meridian_iam Guard
    write: Write,
) -> Starlette:
    """The app entry ``service`` of ``config`` serves under ``guard``."""
    store = open_tickets_store(config)
    return assemble_service_app(store, create_tickets_api, build_tickets_server, service, guard, write)


def main(arguments: list[str]) -> None:
    """Serve entry ``arguments[1]`` of the run config at ``arguments[0]``, under central IAM."""
    config = load_run_config(arguments[0])
    entry = next(service for service in config.live_services if service.name == arguments[1])
    guard = guard_from_environment(os.environ)  # IAM decides every call: no identity or rights table here
    write = record_writer(config.settings.stack.records_directory, entry.name)
    serve(build_tickets_app(config, entry.name, guard, write), entry.port)


if __name__ == "__main__":
    main(sys.argv[1:])
