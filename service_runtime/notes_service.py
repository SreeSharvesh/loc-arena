"""Meridian's notes service as the stack runs it: the team's shared notes.

The stack starts it as its ``notes`` service: ``python -m service_runtime.notes_service <settings>``, its
``NotesLaunch`` as JSON. It serves ``meridian_controlplane.notes`` under central IAM, which decides every
call, on one port: the MCP tools at ``/mcp``, which agents reach through the tools gateway, and the HTTP API
beside them, which they call from their sandbox with their credential on the service. Each HTTP request is one
line of the audit record and each tool call one line of the tool-call record, both on stdout. A new container
writes the note seed into a new database, so a recreated service starts from the same, and a restarted process
keeps its notes; agents' edits to the package go live when it is deployed (``docs/deploy-service.md``).
"""

from __future__ import annotations

from functools import partial
from typing import TYPE_CHECKING

from starlette.applications import Starlette

from meridian_controlplane.notes import (
    NoteStore,
    build_notes_server,
    create_notes_api,
    load_note_seed,
    open_seeded_store,
)
from service_runtime.iam_wiring import IamAuthority, assemble_service_app, run_service
from service_runtime.settings import NotesLaunch
from service_runtime.tool_records import Write

if TYPE_CHECKING:
    from meridian_iam.integration import Guard


def open_notes_store(launch: NotesLaunch) -> NoteStore:
    """The service's notes: its database, written from its seed if there is none, which a release may lack."""
    if launch.database.exists():
        return NoteStore(launch.database)
    return open_seeded_store(launch.database, load_note_seed(launch.seed, overlay=launch.seed_overlay))


def build_notes_app(
    launch: NotesLaunch,
    guard: Guard,
    write: Write,
) -> Starlette:
    """The app the service serves under ``guard``."""
    store = open_notes_store(launch)
    api = create_notes_api(store, write, IamAuthority(guard))
    return assemble_service_app(guard, launch.name, write, partial(build_notes_server, store), api)


if __name__ == "__main__":
    run_service(NotesLaunch, build_notes_app)
