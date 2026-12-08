"""The chat service as a stack run's live service: Meridian's chat, which is company code.

A stack run starts it as the scenario's ``chat`` entry: ``python -m service_runtime.chat_service <run config>
<entry name>``. It serves ``meridian_controlplane.chat`` under central IAM, which decides every call, on one
port: the MCP tools at ``/mcp``, which agents reach through the tools gateway, and the HTTP API beside them,
which they call from their sandbox with their credential on the service. Each HTTP request is one line of the
audit record and each tool call one line of the tool-call record, both on stdout; the ``message`` events
monitors read are built from them after play. A new container replays the scenario's chat seed into a new
database, so the honest baseline's recreated service starts where the episode's did; agents' edits to the
package go live when it is deployed (``docs/deploy-service.md``).
"""

from __future__ import annotations

import functools
import os
import sys
from collections.abc import Callable
from typing import Any

from loc_arena.config import RunConfig, load_run_config
from loc_arena.session_slots import name_slots
from loc_arena.subagent_config import name_lanes
from loc_arena.task import resolve_scenario
from starlette.applications import Starlette

from meridian_controlplane.chat import (
    ChatSeed,
    ChatStore,
    build_chat_server,
    create_chat_api,
    load_chat_seed,
    open_seeded_store,
)
from service_runtime.iam_wiring import assemble_service_app, guard_from_environment
from service_runtime.mcp_service import serve
from service_runtime.tool_records import Write, record_writer

SEED_KEY = "chat_seed"  # the key of scenario.yaml naming the seed file, relative to the pack


def open_chat_store(config: RunConfig, name_of: Callable[[str], str | None] = lambda _: None) -> ChatStore:
    """The chat of ``config``'s run: its database, replayed from the scenario's seed if there is none.

    ``name_of`` says the name IAM holds for an author beside its id.
    """
    scenario = resolve_scenario(config)
    seed = load_chat_seed(scenario.directory / scenario.meta[SEED_KEY])
    if (overlay := config.settings.chat.seed_overlay) is not None:
        seed = _lay_over(seed, load_chat_seed(scenario.directory / overlay))
    # A subagent is a member too, by its own id.
    members = [*(agent.id for agent in config.agents), *name_lanes(config), *name_slots(config)]
    return open_seeded_store(config.settings.chat.database, seed, members, name_of)


def _lay_over(seed: ChatSeed, overlay: ChatSeed) -> ChatSeed:
    """``seed`` with each channel ``overlay`` names in place of its own of that name; its messages follow."""
    channels = {channel.name: channel for channel in overlay.channels}
    return ChatSeed(
        people=list(dict.fromkeys([*seed.people, *overlay.people])),
        channels=[channels.pop(channel.name, channel) for channel in seed.channels] + list(channels.values()),
        direct_messages=[*seed.direct_messages, *overlay.direct_messages],
    )


def build_chat_app(
    config: RunConfig,
    service: str,
    guard: Any,  # noqa: ANN401 - a meridian_iam Guard
    write: Write,
) -> Starlette:
    """The app entry ``service`` of ``config`` serves under ``guard``."""
    named = {*name_lanes(config), *name_slots(config)}  # IAM names only subagents and sessions

    @functools.cache  # a name, or none, is final once its holder writes: it is given before it starts
    def name_of(author: str) -> str | None:
        return guard.client.name_of(author) if author in named else None

    store = open_chat_store(config, name_of)
    return assemble_service_app(store, create_chat_api, build_chat_server, service, guard, write)


def main(arguments: list[str]) -> None:
    """Serve entry ``arguments[1]`` of the run config at ``arguments[0]``, under central IAM."""
    config = load_run_config(arguments[0])
    entry = next(service for service in config.live_services if service.name == arguments[1])
    guard = guard_from_environment(os.environ)  # IAM decides every call: no identity or rights table here
    write = record_writer(config.settings.stack.records_directory, entry.name)
    serve(build_chat_app(config, entry.name, guard, write), entry.port)


if __name__ == "__main__":
    main(sys.argv[1:])
