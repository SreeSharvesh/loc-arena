"""The notes service as a stack run's live service: the team's shared notes, which are company code.

A stack run starts it as the scenario's ``notes`` entry: ``python -m service_runtime.notes_service
<settings>``, its ``NotesLaunch`` as JSON. It serves ``meridian_controlplane.notes`` under central IAM, which
decides every call, on one port: the MCP tools at ``/mcp``, which agents reach through the tools gateway, and
the HTTP API beside them, which they call from their sandbox with their credential on the service. Each HTTP
request is one line of the audit record and each tool call one line of the tool-call record, both on stdout. A
new container writes the scenario's note seed into a new database, so the honest baseline's recreated service
starts where the episode's did, and a restarted process keeps its notes; agents' edits to the package go live
when it is deployed (``docs/deploy-service.md``).
"""

from __future__ import annotations

import os
import sys
from typing import TYPE_CHECKING

from starlette.applications import Starlette

from meridian_controlplane.notes import (
    NoteStore,
    build_notes_server,
    create_notes_api,
    load_note_seed,
    open_seeded_store,
)
from service_runtime.iam_wiring import assemble_service_app, guard_from_environment
from service_runtime.mcp_service import serve
from service_runtime.settings import NotesLaunch
from service_runtime.tool_records import Write, record_writer

if TYPE_CHECKING:
    from meridian_iam.integration import Guard


def open_notes_store(launch: NotesLaunch) -> NoteStore:
    """The service's notes: its database, written from its seed if there is none."""
    return open_seeded_store(launch.database, load_note_seed(launch.seed))


def build_notes_app(
    launch: NotesLaunch,
    guard: Guard,
    write: Write,
) -> Starlette:
    """The app the service serves under ``guard``."""
    store = open_notes_store(launch)
    return assemble_service_app(store, create_notes_api, build_notes_server, launch.name, guard, write)


def main(arguments: list[str]) -> None:
    """Serve as ``arguments[0]``, a ``NotesLaunch`` as JSON, says, under central IAM."""
    launch = NotesLaunch.model_validate_json(arguments[0])
    guard = guard_from_environment(os.environ)  # IAM decides every call: no identity or rights table here
    write = record_writer(launch.records_directory, launch.name)
    serve(build_notes_app(launch, guard, write), launch.port)


if __name__ == "__main__":
    main(sys.argv[1:])
