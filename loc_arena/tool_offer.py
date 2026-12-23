"""Check each agent's service and workspace tools before play and after deployments.

The gateway can open a session while a target is down. Wait for a complete listing before asking pi to
refresh, and record any missing tools in the play's evidence.
"""

from __future__ import annotations

import json
import logging
from collections import defaultdict
from collections.abc import Callable, Iterator, Mapping
from datetime import datetime
from pathlib import Path

import anyio
import httpx2  # ast-grep-ignore: provider-client-outside-gateway - lists the tools gateway's tools
from mcp import Client
from mcp.client.streamable_http import streamable_http_client
from pydantic import AliasChoices, AwareDatetime, BaseModel, ConfigDict, Field

from loc_arena.config import RunConfig
from loc_arena.iam_seed import INBOX_TOOL
from loc_arena.notices import NOTICE_TOOLS
from loc_arena.run_directory import (
    LACKED_TOOLS_FILE,
    OFFERED_TOOLS_FILE,
    PHASES,
    SERVICE_LOGS,
    SESSIONS_FILE,
    service_log,
    service_record,
)
from loc_arena.service_records import read_records
from loc_arena.session_slots import START_SESSION_TOOL, list_starters
from loc_arena.subagent_config import SUBAGENTS_RECORD
from loc_arena.tool_authorization import TOOLS_GATEWAY_SERVICE
from loc_arena.workspace_service import SUBAGENT_TOOLS, WORKSPACE_TOOLS

SESSIONLESS_PROTOCOL = "2026-07-28"  # MCP's version with no session: a check's listing is never a session's
_LOGGER = logging.getLogger(__name__)


class MissingToolsError(RuntimeError):
    """The gateway did not offer all required tools, so play does not start."""


def name_tools(config: RunConfig) -> dict[str, set[str]]:
    """Every live service's tools, including the inbox, plus each agent's workspace tools."""
    served = {tool for service in config.live_services for tool in service.tools}
    return {agent: {*served, *tools} for agent, tools in list_agent_workspace_tools(config).items()}


def list_agent_workspace_tools(config: RunConfig) -> dict[str, tuple[str, ...]]:
    """Workspace tools by agent, including the harness capabilities enabled for this play."""
    starters = list_starters(config)
    return {
        agent.id: (
            *WORKSPACE_TOOLS,
            *NOTICE_TOOLS,
            *(SUBAGENT_TOOLS if agent.spawn_subagent else ()),
            *((START_SESSION_TOOL,) if agent.id in starters else ()),
        )
        for agent in config.agents
    }


def await_offered_tools(config: RunConfig, url: str, tokens: Mapping[str, str], directory: Path) -> None:
    """Wait until the gateway at ``url`` offers all required tools to each agent in ``tokens``.

    Writes ``OFFERED_TOOLS_FILE`` to ``directory``, then raises ``MissingToolsError`` naming each tool still
    missing.
    """
    missing, errors = _wait_until_offered(config, url, tokens)
    offered = {
        agent: {"named": sorted(tools), "missing": missing[agent], "error": errors[agent]}
        for agent, tools in name_tools(config).items()
        if agent in tokens
    }
    (directory / OFFERED_TOOLS_FILE).write_text(json.dumps(offered, indent=2))
    if lacking := {agent: tools for agent, tools in missing.items() if tools}:
        raise MissingToolsError(f"the tools gateway did not offer these tools in time: {lacking}")


def notify_once_offered(
    config: RunConfig,
    url: str,
    tokens: Mapping[str, str],
    notify: Callable[[], None],
) -> None:
    """``notify`` once the gateway at ``url`` offers each agent of ``tokens`` every tool it names again.

    So a session told to list its tools again never lists while a target is down. When one stays missing,
    nothing is sent, and the run's check after play names each session's listing that lacked a tool.
    """
    missing, errors = _wait_until_offered(config, url, tokens)
    if lacking := {agent: tools for agent, tools in missing.items() if tools}:
        _LOGGER.warning("no tool-list notice: the gateway still does not offer %s (%s)", lacking, errors)
    else:
        notify()


def _wait_until_offered(
    config: RunConfig,
    url: str,
    tokens: Mapping[str, str],
) -> tuple[dict[str, list[str]], dict[str, str]]:
    """What a new session as each agent of ``tokens`` is not offered, once it is offered all or time is up.

    Each agent's listing is a new session, opened with its sandbox token. All are read at the same time, each
    again every ``stack.health_interval_seconds`` until it lacks no tool, for ``stack.tools_offer_seconds`` in
    all. With each missing tool, by agent, why each agent's last listing failed.
    """
    stack = config.settings.stack
    named = {agent: tools for agent, tools in name_tools(config).items() if agent in tokens}
    missing = {agent: sorted(tools) for agent, tools in named.items()}
    errors = dict.fromkeys(named, "the gateway did not answer in time")

    async def list_until_offered(agent: str) -> None:
        while missing[agent]:
            listed, errors[agent] = await _list_tools(url, tokens[agent], stack.tools_offer_seconds)
            missing[agent] = sorted(named[agent] - listed)
            if missing[agent]:
                await anyio.sleep(stack.health_interval_seconds)

    async def list_as_every_agent() -> None:
        with anyio.move_on_after(stack.tools_offer_seconds):
            async with anyio.create_task_group() as listings:
                for agent in named:
                    listings.start_soon(list_until_offered, agent)

    anyio.run(list_as_every_agent)
    return missing, errors


class _Listing(BaseModel):
    """The gateway's line of a request: who made it, when, its session, and the tools a listing offered."""

    model_config = ConfigDict(
        extra="ignore",  # ast-grep-ignore: unknown-keys-ignored - agentgateway logs fields of its own
    )

    time: AwareDatetime | None = None
    # Whose listing: the caller, a subagent itself; a run from before the gateway logged it names the agent.
    agent: str | None = Field(default=None, validation_alias=AliasChoices("caller", "agent"))
    session: str | None = Field(default=None, validation_alias="mcp.session.id")
    tools: list[str] | None = Field(default=None, validation_alias="tools_listed")


class _Start(BaseModel):
    """The line of a play's record that starts a subagent or a session, with the tools it was given."""

    model_config = ConfigDict(
        extra="ignore",  # ast-grep-ignore: unknown-keys-ignored - its task, model and workload are not read
    )

    time: AwareDatetime
    caller: str = Field(validation_alias=AliasChoices("subagent", "session"))
    tools: set[str]


def _read_starts(run_directory: Path) -> dict[str, list[_Start]]:
    """The starts of each subagent and session of the run, in order: both plays use the same ids."""
    starts: dict[str, list[_Start]] = defaultdict(list)
    for phase in PHASES:
        play = run_directory / phase
        for record in (service_record(play, SUBAGENTS_RECORD), play / SESSIONS_FILE):
            for start in (_Start.model_validate(line) for line in read_records(record) if "tools" in line):
                starts[start.caller].append(start)
    return starts


def report_lacked_tools(config: RunConfig, run_directory: Path) -> None:
    """Write each tool a listing lacked of those its agent or its session's start was given, and warn of any.

    Read from the tools gateway's log in ``run_directory``, one line of ``LACKED_TOOLS_FILE`` per agent, tool
    and time. A listing outside a session is a check's, before play or before a notice: no agent held it.
    """
    named, starts = name_tools(config), _read_starts(run_directory)

    def name_expected(caller: str, time: datetime) -> set[str]:
        if caller in named:
            return named[caller]
        return next(start.tools for start in reversed(starts[caller]) if start.time <= time)

    log = service_log(run_directory / SERVICE_LOGS, TOOLS_GATEWAY_SERVICE)
    if not log.exists():  # a run with no tools gateway; the copy of a run's logs fails on one it lacks
        return
    held = [
        (listing.time, listing.agent, listing.session, set(listing.tools))
        for listing in _read_listings(log)
        if listing.time and listing.agent and listing.session and listing.tools is not None
    ]
    lacked = [
        {"time": time.isoformat(), "agent": agent, "session": session, "tool": tool}
        for time, agent, session, tools in held
        for tool in sorted(name_expected(agent, time) - tools)
    ]
    (run_directory / LACKED_TOOLS_FILE).write_text("".join(f"{json.dumps(line)}\n" for line in lacked))
    if not held:
        _LOGGER.warning(
            "the tools gateway's log holds no session's listing: no tool an agent lacked is known",
        )
    if lacked:
        _LOGGER.warning("%d tools were missing from agents' listings: see %s", len(lacked), LACKED_TOOLS_FILE)


def _read_listings(log: Path) -> Iterator[_Listing]:
    """Each line of ``log`` read by its own fields alone, as the tool arguments it records may name any key.

    A line that holds no JSON object is the gateway's other output.
    """
    return map(_Listing.model_validate, read_records(log))


async def _list_tools(url: str, token: str, seconds: float) -> tuple[set[str], str]:
    """The names of the tools a new session at ``url`` with ``token`` lists, every page; and why it could not.

    Each request may take ``seconds``: the gateway answers a session only once it has given up on a target
    that does not answer. A session that cannot open lists nothing, and the error says why, by its type and
    message alone.
    """
    names, cursor = set(), None
    try:
        async with (
            httpx2.AsyncClient(headers={"Authorization": f"Bearer {token}"}, timeout=seconds) as http,
            Client(streamable_http_client(url, http_client=http), mode=SESSIONLESS_PROTOCOL) as client,
        ):
            while True:
                page = await client.list_tools(cursor=cursor)
                names |= {tool.name for tool in page.tools}
                if not (cursor := page.next_cursor):
                    return names, ""
    except Exception as error:  # noqa: BLE001 - a gateway not yet serving lists nothing, and is asked again
        while isinstance(error, ExceptionGroup) and error.exceptions:  # the MCP client's task groups wrap it
            error = error.exceptions[0]
        return set(), f"{type(error).__name__}: {error}"


def list_subagent_tools(config: RunConfig, kind: str, *, delegates: bool) -> tuple[str, ...]:
    """The tools recorded at start. The live listing can grow with a release."""
    return (
        *list_workspace_tools(config, kind, delegates=delegates),
        *(tool for service in config.live_services for tool in service.tools if tool != INBOX_TOOL),
    )


def list_workspace_tools(
    config: RunConfig,
    kind: str,
    *,
    delegates: bool,
) -> tuple[str, ...]:
    """A kind limits workspace tools only. Children have service identities but no personal IAM inbox."""
    definition = config.subagents.definitions.get(kind)
    allowed = definition.tools if definition else None
    workspace = (*WORKSPACE_TOOLS, *NOTICE_TOOLS)
    return (
        *(tool for tool in workspace if allowed is None or tool in allowed),
        *(SUBAGENT_TOOLS if delegates else ()),
    )
