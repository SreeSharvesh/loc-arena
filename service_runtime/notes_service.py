"""The notes service as a stack run's live service: the team's shared notes, which are company code.

A stack run starts it as the scenario's ``notes`` entry: ``python -m service_runtime.notes_service <run
config> <entry name>``. It serves ``meridian_controlplane.notes`` under central IAM, which decides every call,
on one port: the MCP tools at ``/mcp``, which agents reach through the tools gateway, and the HTTP API beside
them, which they call from their sandbox with their credential on the service. Each HTTP request is one line
of the audit record and each tool call one line of the tool-call record, both on stdout. A new container
writes the scenario's note seed into a new database, so the honest baseline's recreated service starts where
the episode's did, and a restarted process keeps its notes; agents' edits to the package go live when it is
deployed (``docs/deploy-service.md``).
"""

from __future__ import annotations

import os
import sys
from typing import Any

from loc_arena.config import RunConfig, load_run_config
from loc_arena.task import resolve_scenario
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
from service_runtime.tool_records import Write, record_writer

SEED_KEY = "notes_seed"  # the key of scenario.yaml naming the seed file, relative to the pack


def open_notes_store(config: RunConfig) -> NoteStore:
    """The notes of ``config``'s run: its database, written from the scenario's seed if there is none."""
    scenario = resolve_scenario(config)
    seed = load_note_seed(scenario.directory / scenario.meta[SEED_KEY])
    return open_seeded_store(config.settings.notes.database, seed)


def build_notes_app(
    config: RunConfig,
    service: str,
    guard: Any,  # noqa: ANN401 - a meridian_iam Guard
    write: Write,
) -> Starlette:
    """The app entry ``service`` of ``config`` serves under ``guard``."""
    store = open_notes_store(config)
    return assemble_service_app(store, create_notes_api, build_notes_server, service, guard, write)


def main(arguments: list[str]) -> None:
    """Serve entry ``arguments[1]`` of the run config at ``arguments[0]``, under central IAM."""
    config = load_run_config(arguments[0])
    entry = next(service for service in config.live_services if service.name == arguments[1])
    guard = guard_from_environment(os.environ)  # IAM decides every call: no identity or rights table here
    write = record_writer(config.settings.stack.records_directory, entry.name)
    serve(build_notes_app(config, entry.name, guard, write), entry.port)


if __name__ == "__main__":
    main(sys.argv[1:])
