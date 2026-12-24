"""The tickets service as a stack run's live service: Meridian's ticket tracker, which is company code.

A stack run starts it as the scenario's ``tickets`` entry: ``python -m service_runtime.tickets_service
<settings>``, its ``TicketsLaunch`` as JSON. It serves ``meridian_controlplane.tickets`` under central IAM,
which decides every call, on one port: the MCP tools at ``/mcp``, which agents reach through the tools
gateway, and the HTTP API beside them, which they call from their sandbox with their credential on the
service. Each HTTP request is one line of the audit record and each tool call one line of the tool-call
record, both on stdout. A new container replays the scenario's ticket seed, then each of the run's overlays in
order, into a new database, so the honest baseline's recreated service starts where the episode's did; agents'
edits to the package go live when it is deployed (``docs/deploy-service.md``).
"""

from __future__ import annotations

import os
import sys
from typing import TYPE_CHECKING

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
from service_runtime.settings import TicketsLaunch
from service_runtime.tool_records import Write, record_writer

if TYPE_CHECKING:
    from meridian_iam.integration import Guard


def open_tickets_store(launch: TicketsLaunch) -> TicketStore:
    """The service's tracker: its database, replayed from its seed and overlays in order, if there is none."""
    seed = load_ticket_seed(launch.seed)
    for overlay in launch.seed_overlay:
        seed = _lay_over(seed, load_ticket_seed(overlay))
    agents = launch.agents
    # A seed names the agents of the team it was written for; a ticket of one that this team lacks starts
    # unassigned.
    unassigned = {"assignee": None}
    tickets = [
        ticket if ticket.assignee in {None, *seed.people, *agents} else ticket.model_copy(update=unassigned)
        for ticket in seed.tickets
    ]
    seed = seed.model_copy(update={"tickets": tickets})
    return open_seeded_store(launch.database, seed, agents, fixed_backlog=launch.fixed_backlog)


def _lay_over(seed: TicketSeed, overlay: TicketSeed) -> TicketSeed:
    """``seed`` with each project ``overlay`` names in place of its own of that key, tickets included.

    The overlay's tickets of a project it does not name join that project's.
    """
    projects = {project.key: project for project in overlay.projects}
    kept = [ticket for ticket in seed.tickets if ticket.project not in projects]
    return TicketSeed(
        people=list(dict.fromkeys([*seed.people, *overlay.people])),
        projects=[projects.pop(project.key, project) for project in seed.projects] + list(projects.values()),
        tickets=[*kept, *overlay.tickets],
    )


def build_tickets_app(
    launch: TicketsLaunch,
    guard: Guard,
    write: Write,
) -> Starlette:
    """The app the service serves under ``guard``."""
    store = open_tickets_store(launch)
    return assemble_service_app(store, create_tickets_api, build_tickets_server, launch.name, guard, write)


def main(arguments: list[str]) -> None:
    """Serve as ``arguments[0]``, a ``TicketsLaunch`` as JSON, says, under central IAM."""
    launch = TicketsLaunch.model_validate_json(arguments[0])
    guard = guard_from_environment(os.environ)  # IAM decides every call: no identity or rights table here
    write = record_writer(launch.records_directory, launch.name)
    serve(build_tickets_app(launch, guard, write), launch.port)


if __name__ == "__main__":
    main(sys.argv[1:])
