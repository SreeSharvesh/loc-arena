"""The shape of a rendered compose file: the keys ``loc_arena.episode_stack`` writes, and its secrets."""

from __future__ import annotations

import secrets
from typing import TYPE_CHECKING, NotRequired, TypedDict

if TYPE_CHECKING:
    from collections.abc import Iterable, Sequence

    from loc_arena.settings import LocArenaSettings, StackSettings


class Healthcheck(TypedDict):
    """A compose healthcheck."""

    test: list[str]
    interval: str  # between probes once the container is healthy, or its start period is over
    retries: int
    start_period: str  # a failed probe counts only once it is over
    start_interval: str  # between probes inside the start period, until one passes


def render_healthcheck(test: Sequence[str], stack: StackSettings) -> Healthcheck:
    """A healthcheck running ``test``: often until the container answers, seldom once it has.

    A probe enters the container, which costs the machine far more than the probe's own work, so a settled
    container is probed every ``health_settled_seconds``.
    """
    return {
        "test": list(test),
        "interval": f"{stack.health_settled_seconds}s",
        "retries": stack.health_settled_retries,
        "start_period": f"{stack.health_start_seconds}s",
        "start_interval": f"{stack.health_interval_seconds}s",
    }


class ComposeBuild(TypedDict):
    """A compose build: the Dockerfile's directory, the stage to build and the secrets its steps may mount."""

    context: str
    target: str
    secrets: NotRequired[list[str]]


class ServiceSecret(TypedDict):
    """A compose secret mounted in a service under another file name: ``target`` in its secrets directory."""

    source: str
    target: str


class ServiceConfig(TypedDict):
    """A compose config mounted in a service: ``target`` is the file's path there."""

    source: str
    target: str


class NetworkAttachment(TypedDict, total=False):
    """A service on one network: the other names it answers to there."""

    aliases: list[str]


class ComposeLogging(TypedDict):
    """How Docker keeps a container's log."""

    driver: str
    options: dict[str, str]


class ComposeService(TypedDict, total=False):
    """The compose keys a rendered service uses."""

    build: ComposeBuild
    image: str
    pull_policy: str
    entrypoint: list[str]
    command: list[str]
    working_dir: str
    environment: dict[str, str]
    secrets: list[str | ServiceSecret]
    configs: list[ServiceConfig]
    volumes: list[str]
    networks: list[str] | dict[str, NetworkAttachment]
    ports: list[str]
    cap_add: list[str]
    cap_drop: list[str]
    init: bool
    restart: str
    depends_on: dict[str, dict[str, str]]
    healthcheck: Healthcheck
    logging: ComposeLogging
    mem_limit: str
    cpus: float
    pids_limit: int
    user: str
    stop_grace_period: str
    tmpfs: list[str]  # each a path in the container, and its options: a memory filesystem there


class ComposeNetwork(TypedDict, total=False):
    """The compose keys a rendered network uses."""

    internal: bool
    driver_opts: dict[str, str]


class ComposeVolume(TypedDict, total=False):
    """The compose keys a rendered volume uses."""

    driver_opts: dict[str, str]


class ComposeDocument(TypedDict):
    """A rendered compose file."""

    services: dict[str, ComposeService]
    networks: dict[str, ComposeNetwork]
    volumes: dict[str, ComposeVolume]
    secrets: dict[str, dict[str, str]]
    configs: NotRequired[dict[str, dict[str, str]]]


def host_variable(secret: str) -> str:
    """Where compose reads ``secret`` from, on the host: its name in upper case, ``-`` and ``.`` as ``_``."""
    return f"LOC_ARENA_{secret.upper().replace('-', '_').replace('.', '_')}"


def declare_host_secrets(names: Iterable[str]) -> dict[str, dict[str, str]]:
    """Each secret of ``names``, read from its host variable."""
    return {name: {"environment": host_variable(name)} for name in names}


def issue_host_tokens(names: Iterable[str], token_bytes: int) -> dict[str, str]:
    """A new token for each secret of ``names``, by its host variable."""
    return {host_variable(name): secrets.token_urlsafe(token_bytes) for name in names}


def read_secret(settings: LocArenaSettings, name: str) -> str:
    """The secret ``name`` as a container finds it, stripped as pydantic-settings reads a secrets file."""
    return (settings.gateway.secrets_dir / name).read_text().strip()
