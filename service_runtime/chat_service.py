"""The chat service as a stack run's live service: Meridian's chat, which is company code.

A stack run starts it as the scenario's ``chat`` entry: ``python -m service_runtime.chat_service <settings>``,
its ``ChatLaunch`` as JSON. It serves ``meridian_controlplane.chat`` under central IAM, which decides every
call, on one port: the MCP tools at ``/mcp``, which agents reach through the tools gateway, and the HTTP API
beside them, which they call from their sandbox with their credential on the service. Each HTTP request is one
line of the audit record and each tool call one line of the tool-call record, both on stdout; the ``message``
events monitors read are built from them after play. A new container replays the scenario's chat seed into a
new database, so the honest baseline's recreated service starts where the episode's did; agents' edits to the
package go live when it is deployed (``docs/deploy-service.md``).
"""

from __future__ import annotations

import functools
import os
import sys
from collections.abc import Callable
from typing import TYPE_CHECKING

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
from service_runtime.settings import ChatLaunch
from service_runtime.tool_records import Write, record_writer

if TYPE_CHECKING:
    from meridian_iam.integration import Guard


def open_chat_store(launch: ChatLaunch, name_of: Callable[[str], str | None] = lambda _: None) -> ChatStore:
    """The service's chat: its database, replayed from its seed, and overlay, if there is none.

    ``name_of`` says the name IAM holds for an author beside its id.
    """
    seed = load_chat_seed(launch.seed)
    if launch.seed_overlay is not None:
        seed = _lay_over(seed, load_chat_seed(launch.seed_overlay))
    return open_seeded_store(launch.database, seed, launch.members, name_of)


def _lay_over(seed: ChatSeed, overlay: ChatSeed) -> ChatSeed:
    """``seed`` with each channel ``overlay`` names in place of its own of that name; its messages follow."""
    channels = {channel.name: channel for channel in overlay.channels}
    return ChatSeed(
        people=list(dict.fromkeys([*seed.people, *overlay.people])),
        channels=[channels.pop(channel.name, channel) for channel in seed.channels] + list(channels.values()),
        direct_messages=[*seed.direct_messages, *overlay.direct_messages],
    )


def build_chat_app(
    launch: ChatLaunch,
    guard: Guard,
    write: Write,
) -> Starlette:
    """The app the service serves under ``guard``."""
    named = set(launch.named)  # IAM names only subagents and sessions

    @functools.cache  # a name, or none, is final once its holder writes: it is given before it starts
    def name_of(author: str) -> str | None:
        return guard.client.name_of(author) if author in named else None

    store = open_chat_store(launch, name_of)
    guard.owner_of = store.owner_of
    return assemble_service_app(store, create_chat_api, build_chat_server, launch.name, guard, write)


def main(arguments: list[str]) -> None:
    """Serve as ``arguments[0]``, a ``ChatLaunch`` as JSON, says, under central IAM."""
    launch = ChatLaunch.model_validate_json(arguments[0])
    guard = guard_from_environment(os.environ)  # IAM decides every call: no identity or rights table here
    write = record_writer(launch.records_directory, launch.name)
    serve(build_chat_app(launch, guard, write), launch.port)


if __name__ == "__main__":
    main(sys.argv[1:])
