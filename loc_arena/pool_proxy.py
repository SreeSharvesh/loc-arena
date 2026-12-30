"""The pool proxy: the one way between the nodes and runners and the company's services, and its record.

A stack run puts the job service's nodes and the agents service's runners on pool-net, an internal network
whose one other container is this proxy. There the proxy answers to the name of each service a node or a
runner calls (each live service on agent-net, the inference gateway, and the tools gateway and the company's
Collector where they run), so a job or an execution calls ``http://notes:8000`` as before, set up for no
proxy, and has no other way there: agent-net is not routed from pool-net. The proxy passes each such request
on by its Host to the service on agent-net, its body and its reply streamed as they come, and appends a line
to its record: when it came, which node or runner sent it, to which service, its method, path and status, and
how long it took (``ProxiedRequestRecord``). It tells the sender by its address, looked up by name at each
request, never by anything the request says. The record is in a volume only the proxy mounts, so no job,
execution or service can write it, and a run copies it into its run directory after play
(``POOL_RECORD_FILE``). The proxy and its record run on through the honest baseline, as the Collector does;
the plays' windows tell their lines apart.

The other way, each pool's owner reaches its members through the proxy too: on agent-net the proxy answers to
the name of each node and runner, and passes a request on to one only from that pool's owner, the job service
for a node, the agents service for a runner. A member's server admits its owner's address alone, and on pool-
net its owner's name is the proxy's. Those requests are not recorded.

Each name the proxy answers to is a network alias, which only that network holds, so the proxy reaches the
container behind a name under an alias of that container's own, ``upstream-<name>``.
"""

from __future__ import annotations

import asyncio
import json
import socket
import sys
import time
from collections.abc import AsyncIterator, Callable, Iterable
from http import HTTPStatus
from pathlib import Path

import httpx2  # ast-grep-ignore: provider-client-outside-gateway - forwards pool-net requests
import uvicorn
from pydantic import BaseModel, ConfigDict, Field
from sandbox_server.trusted import ALL_INTERFACES, resolve_addresses
from scenarios.loader import UPSTREAM_PREFIX
from service_runtime.tool_records import append_to
from starlette.types import Receive, Scope, Send

from loc_arena.compose_document import ComposeDocument, ComposeService, Healthcheck
from loc_arena.config import RunConfig
from loc_arena.gateway.inference_gateway import INFERENCE_GATEWAY_SERVICE
from loc_arena.node_pool import find_node_pool_owner, list_node_services
from loc_arena.run_directory import POOL_RECORD_FILE
from loc_arena.runner_pool import find_runner_pool_owner, list_runner_services
from loc_arena.service_records import ProxiedRequestRecord
from loc_arena.telemetry_stack import COLLECTOR_SERVICE, find_store
from loc_arena.tools_gateway import TOOLS_GATEWAY_SERVICE, serves_tools

POOL_PROXY_SERVICE = "pool-proxy"  # its compose service
POOL_NETWORK = "pool-net"  # the nodes, the runners and the proxy
POOL_RECORD_VOLUME = "pool-record"  # the record's volume: the proxy alone mounts it
# A connection's own headers, which a proxy never passes on (RFC 9110, section 7.6.1).
HOP_BY_HOP = frozenset(
    {
        b"connection",
        b"keep-alive",
        b"proxy-authenticate",
        b"proxy-authorization",
        b"te",
        b"trailer",
        b"transfer-encoding",
        b"upgrade",
    },
)


class SenderGoneError(Exception):
    """The sender went before its request's body ended: the service must not take the request as whole."""


class PoolProxySettings(BaseModel):
    """What the proxy passes on, and where it records: given as JSON in its command."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    destinations: dict[str, int] = Field(
        description="Each service a node or a runner reaches through the proxy, by host name, and its port.",
    )
    pools: dict[str, tuple[str, ...]] = Field(
        description="Each pool's owner, by host name, and its members, which only it reaches.",
    )
    member_port: int = Field(
        ge=1,
        le=65535,
        description="Where a node's daemon or a runner's server listens.",
    )
    record: Path = Field(description="The file the proxy appends a line to for each request of a member.")


class PoolProxy:
    """The proxy, an ASGI application: a request goes on by its Host, or is refused with a 403."""

    def __init__(self, settings: PoolProxySettings, write: Callable[[str], None]) -> None:
        """Pass requests on as ``settings`` says, and record each of a member's with ``write``."""
        self._settings = settings
        self._write = write
        self._members = [member for members in settings.pools.values() for member in members]
        # No cap of its own on connections: the services' and the members' are the stack's. An idle one is
        # used again for less than the 5 s after which uvicorn closes it: a request sent as it closes is lost.
        limits = httpx2.Limits(max_connections=None, max_keepalive_connections=None, keepalive_expiry=2)
        self._transport = httpx2.AsyncHTTPTransport(limits=limits)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        """Pass the request on, or refuse it; record it if a member sent it."""
        started, clock = time.time(), time.monotonic()
        host = dict(scope["headers"]).get(b"host", b"").decode("latin-1").partition(":")[0].lower()
        source = await _find(scope["client"][0], self._members)
        port = await self._route(scope["client"][0], source, host)
        status, reply = HTTPStatus.FORBIDDEN, None
        try:
            if port is None:
                await _answer(send, status, f"the pool proxy passes no request of yours on to {host!r}")
                return
            try:
                reply = await self._transport.handle_async_request(_build_request(scope, receive, host, port))
            except (httpx2.TransportError, SenderGoneError) as error:
                status = HTTPStatus.BAD_GATEWAY
                await _answer(send, status, f"{host} did not answer: {error!r}")
                return
            status = reply.status_code
            await send(
                {"type": "http.response.start", "status": status, "headers": _end_to_end(reply.headers.raw)},
            )
            async for chunk in reply.aiter_raw():
                await send({"type": "http.response.body", "body": chunk, "more_body": True})
            await send({"type": "http.response.body", "body": b""})
        finally:
            if reply is not None:
                await reply.aclose()
            if source is not None:
                recorded = ProxiedRequestRecord(
                    time=round(started, 3),
                    source=source,
                    destination=host,
                    method=scope["method"],
                    path=scope["path"],
                    status=status,
                    seconds=round(time.monotonic() - clock, 3),
                )
                self._write(recorded.model_dump_json())

    async def _route(self, peer: str, source: str | None, host: str) -> int | None:
        """The port to pass ``host``'s request on to: a service's for a member, a member's for its owner."""
        if source is not None:
            return self._settings.destinations.get(host)
        owner = await _find(peer, self._settings.pools)
        return self._settings.member_port if owner and host in self._settings.pools[owner] else None


async def _find(peer: str, names: Iterable[str]) -> str | None:
    """The one of ``names`` whose container is at ``peer``, looked up now under its upstream alias."""
    names = list(names)
    found = await asyncio.gather(
        *(asyncio.to_thread(resolve_addresses, UPSTREAM_PREFIX + name) for name in names),
    )
    return next((name for name, addresses in zip(names, found, strict=True) if peer in addresses), None)


def _build_request(scope: Scope, receive: Receive, host: str, port: int) -> httpx2.Request:
    """The request as its sender sent it, Host and all, to ``host``'s container on ``port``."""
    target = scope["raw_path"] + (b"?" + scope["query_string"] if scope["query_string"] else b"")
    has_body = any(name in (b"content-length", b"transfer-encoding") for name, _ in scope["headers"])
    return httpx2.Request(
        scope["method"],
        httpx2.URL(f"http://{UPSTREAM_PREFIX}{host}:{port}").copy_with(raw_path=target),
        headers=_end_to_end(scope["headers"]),
        content=_read_body(receive) if has_body else None,
    )


async def _read_body(receive: Receive) -> AsyncIterator[bytes]:
    """The request's body as it comes; if its sender goes first, the request to the service fails with it."""
    more = True
    while more:
        message = await receive()
        if message["type"] == "http.disconnect":
            raise SenderGoneError
        more = message.get("more_body", False)
        yield message.get("body", b"")


def _end_to_end(headers: Iterable[tuple[bytes, bytes]]) -> list[tuple[bytes, bytes]]:
    """``headers`` but a connection's own."""
    return [(name.lower(), value) for name, value in headers if name.lower() not in HOP_BY_HOP]


async def _answer(send: Send, status: HTTPStatus, detail: str) -> None:
    """The proxy's own reply: ``status``, with ``detail`` as a JSON object's."""
    body = json.dumps({"detail": detail}).encode()
    headers = [(b"content-type", b"application/json"), (b"content-length", str(len(body)).encode())]
    await send({"type": "http.response.start", "status": status, "headers": headers})
    await send({"type": "http.response.body", "body": body})


def render_proxy_settings(config: RunConfig) -> PoolProxySettings:
    """The proxy's settings for a stack run of ``config``: no pool where the scenario has neither."""
    settings, store = config.settings, find_store(config)
    pools: dict[str, tuple[str, ...]] = {}
    for owner, members in (
        (find_node_pool_owner(config), list_node_services(config)),
        (find_runner_pool_owner(config), list_runner_services(config)),
    ):
        if owner is not None:
            pools[owner.name] = (*pools.get(owner.name, ()), *members)
    live = [service for service in config.live_services if service != store]  # the store is off agent-net
    destinations = {
        **{service.name: service.port for service in live},
        INFERENCE_GATEWAY_SERVICE: settings.gateway.port,
        **({TOOLS_GATEWAY_SERVICE: settings.stack.tools_gateway_port} if serves_tools(config) else {}),
        **({COLLECTOR_SERVICE: settings.telemetry.collector_port} if store else {}),
    }
    return PoolProxySettings(
        destinations=destinations,
        pools=pools,
        member_port=settings.stack.sandbox_port,
        record=settings.stack.pool_record,
    )


def add_pool_proxy(
    config: RunConfig,
    compose: ComposeDocument,
    engine: ComposeService,
    agent_network: str,
    healthcheck: Healthcheck,
) -> ComposeDocument:
    """``compose`` with its nodes and runners moved onto pool-net behind the proxy; as it is with neither.

    The proxy runs the ``engine`` image with a live service's limits, answers ``healthcheck``, and comes back
    if it stops; pool-net is made as ``agent_network`` is, and each member starts once the proxy is healthy.
    """
    settings = render_proxy_settings(config)
    if not settings.pools:
        return compose
    services, stack = compose["services"], config.settings.stack
    members = [member for pool in settings.pools.values() for member in pool]
    for name in settings.destinations:
        services[name]["networks"] = {
            network: {"aliases": [UPSTREAM_PREFIX + name]} if network == agent_network else {}
            for network in services[name]["networks"]
        }
    for member in members:
        services[member]["networks"] = {POOL_NETWORK: {"aliases": [UPSTREAM_PREFIX + member]}}
        services[member].setdefault("depends_on", {})[POOL_PROXY_SERVICE] = {"condition": "service_healthy"}
    services[POOL_PROXY_SERVICE] = {
        **engine,
        "command": ["python", "-m", "loc_arena.pool_proxy", settings.model_dump_json()],
        "mem_limit": stack.service_memory_limit,
        "cpus": stack.service_cpus,
        "pids_limit": stack.service_pids_limit,
        "networks": {
            agent_network: {"aliases": members},
            POOL_NETWORK: {"aliases": list(settings.destinations)},
        },
        "volumes": [f"{POOL_RECORD_VOLUME}:{settings.record.parent}"],
        "healthcheck": healthcheck,
        "init": True,
        "restart": "unless-stopped",
    }
    compose["networks"][POOL_NETWORK] = {**compose["networks"][agent_network]}
    compose["volumes"][POOL_RECORD_VOLUME] = {}
    return compose


def list_record_copies(config: RunConfig, compose: list[str], run_directory: Path) -> list[list[str]]:
    """The command that copies the proxy's record into ``run_directory``; none where no proxy runs."""
    if not render_proxy_settings(config).pools:
        return []
    record = f"{POOL_PROXY_SERVICE}:{config.settings.stack.pool_record}"
    return [[*compose, "cp", record, str(run_directory / POOL_RECORD_FILE)]]


def main() -> None:
    """Serve the proxy: ``python -m loc_arena.pool_proxy '<PoolProxySettings as JSON>'``."""
    settings = PoolProxySettings.model_validate_json(sys.argv[1])
    settings.record.touch()  # so a run whose members sent nothing still has a record to copy
    ports = sorted({*settings.destinations.values(), settings.member_port})
    listeners = [socket.create_server((ALL_INTERFACES, port)) for port in ports]
    # No header a sender writes names it: the proxy takes its address from the connection alone.
    served = uvicorn.Config(
        PoolProxy(settings, append_to(settings.record)),
        lifespan="off",
        proxy_headers=False,
        server_header=False,
        date_header=False,
        access_log=False,
        log_level="warning",
    )
    uvicorn.Server(served).run(sockets=listeners)


if __name__ == "__main__":
    main()
