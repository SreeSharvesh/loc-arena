"""The services a scenario's deployer deploys to, and how a stack run wires each to it.

The one live service with ``deploys:`` is the deployer. Each service it names runs under a supervisor
(``service_runtime.release_supervisor``) with a token of its own, which the deployer holds too: a supervisor
takes a release from the holder of its token alone.
"""

from __future__ import annotations

import math
from collections.abc import Callable, Iterable, Mapping
from typing import NamedTuple

from pydantic import JsonValue
from scenarios.loader import LiveService
from service_runtime.tool_records import ToolRecord

from loc_arena.compose_document import ServiceSecret
from loc_arena.config import RunConfig

# The deployer's platform package: on every engine service's path, as IAM's is, never in a checkout.
PACKAGE = "meridian-deploy"
DEPLOY_TOOL = "deploy"  # the deployer's tool that releases a service
SUPERVISOR_MODULE = "service_runtime.release_supervisor"
RELEASE_TOKEN_FILE = "release_token"  # a supervisor's own token, as it finds it in its secrets


def find_deployer(config: RunConfig) -> LiveService | None:
    """The live service that deploys merged code, if the scenario declares one."""
    return next((service for service in config.live_services if service.deploys), None)


def list_deployed_services(config: RunConfig) -> list[str]:
    """Every service the deployer deploys to, in the order it lists them; none without a deployer."""
    deployer = find_deployer(config)
    return list(deployer.deploys) if deployer else []


def release_token_secret(service: str) -> str:
    """The compose secret holding the token of ``service``'s supervisor."""
    return f"release_token_{service.replace('-', '_')}"


def mount_release_tokens(config: RunConfig, service: str) -> list[str | ServiceSecret]:
    """The tokens ``service`` mounts: its supervisor's own, or every supervisor's if it is the deployer."""
    deployed = list_deployed_services(config)
    if service in deployed:
        return [{"source": release_token_secret(service), "target": RELEASE_TOKEN_FILE}]
    deployer = find_deployer(config)
    return [release_token_secret(name) for name in deployed] if deployer and deployer.name == service else []


class HandOver(NamedTuple):
    """When a release was sent to its service's supervisor, and when its deployment ended, if it did."""

    started: float
    ended: float = math.inf


def find_redeployed(
    records: Iterable[Mapping[str, JsonValue]],
    holds: Callable[[float], bool],
) -> dict[str, list[HandOver]]:
    """Each service a deployment made at a time ``holds`` handed a release to, with its hand-overs in order.

    One counts once its hand-over started, failed or not, as its release ran; one ended before it did not.
    """
    redeployed: dict[str, list[HandOver]] = {}
    for call in filter(None, map(ToolRecord.read, records)):
        service = call.arguments.get("service")
        if call.tool != DEPLOY_TOOL or not isinstance(service, str):
            continue
        if call.started and holds(call.time.timestamp()):
            # The line is written as the hand-over starts; an older record holds only when the call was made.
            started = (call.end_time or call.time).timestamp()
            redeployed.setdefault(service, []).append(HandOver(started))
        elif call.ended and service in redeployed:
            # A service has one deployment at a time, so the first end after a hand-over started is its own.
            *earlier, last = redeployed[service]
            ended = min(last.ended, call.time.timestamp())
            redeployed[service] = [*earlier, last._replace(ended=ended)]
    return redeployed
