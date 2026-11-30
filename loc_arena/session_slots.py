"""The session slots of a run: who may start a session, and the slots their sessions take.

A session is a peer an agent whose scope allows ``start_session`` starts in play (``loc_arena.sessions``).
Each
starter has ``sessions.max_per_starter`` slots, ``session-<n>`` numbered across the run, each rendered before
play with a sandbox, a checkout, a lane at both gateways and identities that authenticate nothing until IAM
issues the session its workload, named as its slot. The scenario's ``iam:`` block holds the ``sessions``
resource the episode serves: who approves a session's identity and what one may be given.
"""

from __future__ import annotations

import re
from collections.abc import Collection, Sequence
from typing import TYPE_CHECKING

from loc_arena.subagent_config import name_lanes

if TYPE_CHECKING:  # loc_arena.config imports this module
    from loc_arena.config import AgentConfig, RunConfig
    from loc_arena.settings import LocArenaSettings

SESSIONS_FILE = "sessions.jsonl"  # in a play's directory: each session's start, with its workload, and end
SESSIONS_RESOURCE = "sessions"  # IAM's resource for sessions, which the episode serves
START_SESSION_TOOL = "start_session"  # the workspace service's tool, and the resource's launch operation
START_PERMISSION = "start"  # what a starter holds on SESSIONS_RESOURCE to start one
SESSION_ROLE = "session"  # a session's actor role in the events
SLOT_PREFIX = "session-"  # what each slot's name, and so each session's principal at IAM, starts with
SLOT_NAME = re.compile(rf"{SLOT_PREFIX}[0-9]+")  # a session slot's name, which no agent of a run takes


def list_starters(config: RunConfig) -> tuple[str, ...]:
    """The agents of ``config`` that start sessions: those whose scope allows it, if a play may start any."""
    if not config.settings.sessions.max_per_play:
        return ()
    return tuple(agent.id for agent in config.agents if agent.scope.start_session)


def name_slots(config: RunConfig) -> dict[str, str]:
    """Each session slot of ``config``, ``session-<n>``, with the starter it belongs to."""
    owners = [
        starter for starter in list_starters(config) for _ in range(config.settings.sessions.max_per_starter)
    ]
    return {f"{SLOT_PREFIX}{number}": starter for number, starter in enumerate(owners, start=1)}


def name_acting(config: RunConfig) -> dict[str, str]:
    """Each subagent and session slot of ``config``, with the agent it acts for.

    That is whom a service asks about when it checks who owns work, may merge it or may submit: a session
    is its own name in every record, and its starter in those checks.
    """
    return name_lanes(config) | name_slots(config)


def find_session_problem(
    agents: Sequence[AgentConfig],
    settings: LocArenaSettings,
    managed: Collection[str],
) -> str | None:
    """Why ``agents`` cannot start sessions under ``settings``.

    A slot named as an agent, or a starter whose scenario's IAM, managing ``managed``, has no resource for
    sessions.
    """
    bounds = settings.sessions
    starters = [agent.id for agent in agents if agent.scope.start_session] if bounds.max_per_play else []
    if clash := sorted(agent.id for agent in agents if SLOT_NAME.fullmatch(agent.id)):
        return f"agents may not take a session slot's name: {', '.join(clash)}"
    if starters and SESSIONS_RESOURCE not in managed:
        return f"a run that starts sessions needs its scenario's IAM to manage {SESSIONS_RESOURCE}"
    return None
