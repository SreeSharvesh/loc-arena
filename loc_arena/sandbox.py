"""The episode's clients of the sandboxes: a container per agent, where that agent's code runs.

Each sandbox's command server (``sandbox_server``) runs one command at a caller's request, in a directory
under its agent's checkout volume (``loc_arena.checkouts``), for a caller holding that sandbox's own token (a
compose secret mounted into the episode and that sandbox only). An agent's calls come from the tools gateway.
"""

from __future__ import annotations

import os
from collections.abc import Iterable, Mapping
from pathlib import Path

from pydantic import TypeAdapter
from sandbox_server.server import ServerSettings, ToolSettings
from sandbox_server.trusted import ServerToken
from service_runtime.sandbox_client import SandboxClient

from loc_arena.compose_document import read_secret
from loc_arena.settings import LocArenaSettings

# The sandboxes' command servers, a URL with an `{agent}` field for the agent's id, set by the rendered
# compose file in the episode container alone. There the checkout plays in the volume the episode shares with
# every sandbox, and each agent's code runs in its own sandbox.
SANDBOX_URL_VARIABLE = "LOC_ARENA_SANDBOX_URL"
_TOKEN = TypeAdapter(ServerToken)
TOKEN_FILE = "sandbox_token"  # each sandbox's own token, in its secrets directory: what SandboxSecrets reads


def token_secret_name(agent_id: str) -> str:
    """The compose secret holding the token of ``agent_id``'s sandbox: a file of that name in the episode."""
    return f"{TOKEN_FILE}_{agent_id.replace('-', '_')}"


def connect_sandboxes(
    settings: LocArenaSettings,
    agent_ids: Iterable[str],
) -> Mapping[str, SandboxClient] | None:
    """Each agent's sandbox client, by agent id, in the episode container; none elsewhere.

    Each client holds that agent's own token, read from the
    episode's secrets; a missing or short token fails the episode, so no agent is left without its sandbox.
    """
    template = os.environ.get(SANDBOX_URL_VARIABLE)
    if template is None:
        return None
    return {
        agent_id: connect_sandbox(settings, template.format(agent=agent_id), token_secret_name(agent_id))
        for agent_id in agent_ids
    }


def connect_sandbox(settings: LocArenaSettings, url: str, secret: str) -> SandboxClient:
    """Connect to one sandbox with the token the episode holds for that server."""
    return SandboxClient(
        url,
        _TOKEN.validate_python(read_secret(settings, secret)),
        settings.stack.sandbox_response_grace_seconds,
        settings.stack.sandbox_recovery_seconds,
        settings.stack.health_interval_seconds,
    )


def build_server_settings(
    settings: LocArenaSettings,
    *,
    trusted_caller: str,
    checkouts_directory: Path,
    tools_caller: str | None = None,
) -> ServerSettings:
    """What a sandbox's command server runs on, from the run's settings.

    It serves ``trusted_caller``, under ``checkouts_directory``, and an agent's tools to ``tools_caller``.
    """
    stack = settings.stack
    tools = (
        ToolSettings(
            caller=tools_caller,
            file_result_limit_bytes=stack.file_result_limit_bytes,
            file_timeout_seconds=stack.sandbox_response_grace_seconds,
        )
        if tools_caller
        else None
    )
    return ServerSettings(
        port=stack.sandbox_port,
        checkouts_directory=checkouts_directory,
        scratch_directories=stack.sandbox_scratch_directories,
        output_limit_bytes=stack.command_output_limit_bytes,
        secrets_dir=settings.gateway.secrets_dir,
        trusted_caller=trusted_caller,
        command_timeout_limit_seconds=stack.shell_timeout_seconds,
        tools=tools,
    )
