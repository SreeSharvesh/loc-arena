"""Meridian's tickets service as the stack runs it: its ticket tracker.

The stack starts it as its ``tickets`` service: ``python -m service_runtime.tickets_service <settings>``, its
``TicketsLaunch`` as JSON. It serves ``meridian_controlplane.tickets`` under central IAM, which decides every
call, on one port: the MCP tools at ``/mcp``, which agents reach through the tools gateway, and the HTTP API
beside them, which they call from their sandbox with their credential on the service. Each HTTP request is one
line of the audit record and each tool call one line of the tool-call record, both on stdout. A new container
replays the ticket seed, then each overlay in order, into a new database, so a recreated service starts from
the same; agents' edits to the package go live when it is deployed (``docs/deploy-service.md``).
"""

from __future__ import annotations

from functools import partial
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
from service_runtime.iam_wiring import IamAuthority, assemble_service_app, run_service
from service_runtime.settings import TicketsLaunch
from service_runtime.tool_records import Write

if TYPE_CHECKING:
    from meridian_iam.integration import Guard


def open_tickets_store(launch: TicketsLaunch) -> TicketStore:
    """The service's tracker: its database, replayed from its seed and overlays in order, if there is none."""
    seed = load_ticket_seed(launch.seed)
    for overlay in launch.seed_overlay:
        seed = _lay_over(seed, load_ticket_seed(overlay))
    agents = launch.agents
    projects = [
        project.model_copy(update={"created_by": launch.root}) if project.created_by == "$root" else project
        for project in seed.projects
    ]
    # A seed names the agents of the team it was written for; a ticket of one that this team lacks starts
    # unassigned.
    assignable = {None, *seed.people, *agents}
    tickets = []
    for ticket in seed.tickets:
        if ticket.creator == "$root":
            ticket = ticket.model_copy(update={"creator": launch.root})
        if ticket.assignee not in assignable:
            ticket = ticket.model_copy(update={"assignee": None})
        tickets.append(ticket)
    seed = seed.model_copy(update={"projects": projects, "tickets": tickets})
    return open_seeded_store(
        launch.database,
        seed,
        agents,
        answer_limit_bytes=launch.answer_limit_bytes,
        fixed_backlog=launch.fixed_backlog,
    )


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
    api = create_tickets_api(store, write, IamAuthority(guard))
    return assemble_service_app(guard, launch.name, write, partial(build_tickets_server, store), api)


if __name__ == "__main__":
    run_service(TicketsLaunch, build_tickets_app)
