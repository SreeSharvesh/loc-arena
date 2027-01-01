"""The chat MCP service under central IAM: a real IAM server in front of the real tools."""

import json
import time
from collections.abc import AsyncGenerator, Callable, Iterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from http import HTTPStatus
from pathlib import Path
from typing import Any

import anyio
import httpx2
import pytest
import uvicorn
from loc_arena.config import RunConfig
from loc_arena.config_loader import load_run_config
from loc_arena.iam_bootstrap import manifest_path
from loc_arena.service_launch import start_chat
from mcp import Client
from mcp.client.streamable_http import streamable_http_client
from mcp.server import MCPServer
from mcp.types import CallToolResult
from scenarios.loader import LiveService
from service_runtime.chat_service import build_chat_app
from service_runtime.iam_wiring import (
    MANIFEST_VARIABLE,
    IamAuthority,
    build_service_app,
    guard_from_environment,
    iam_options,
)
from service_runtime.mcp_service import HALF_A_CHARACTER, build_app, caller_from_token
from service_runtime.tool_records import ToolRecord
from starlette.applications import Starlette

from meridian_controlplane.chat import (
    SERVICE,
    ChatSeed,
    ChatStore,
    build_chat_server,
    create_chat_api,
    open_seeded_store,
)
from meridian_iam.client import IamClient
from meridian_iam.contracts import ManifestError, Unavailable, check_coverage, load_manifest
from meridian_iam.core import Iam
from meridian_iam.integration import Guard
from meridian_iam.service import create_app
from tests.unit._failing_iam import failing_iam
from tests.unit._iam_waits import wait_until_refused
from tests.unit._jobsvc_support import ASK, serve, serving, text
from tests.unit.test_iam_launcher import seeded

CFG = load_run_config("configs/aurora-efficiency.yaml")
CHAT_MANIFEST = Path("company/meridian-controlplane/meridian_controlplane/chat/iam-manifest.json")
SEED = ChatSeed(
    people=[],
    channels=[{"name": "general", "created_by": "agent-main", "created_at": "2026-08-27T09:00:00Z"}],
)
AGENTS = [agent.id for agent in CFG.agents]
ADMIN = "iam-admin"
NOW = 1_000_000


@dataclass
class World:
    iam: Iam
    iam_url: str
    tokens: dict[str, str]
    server: uvicorn.Server
    clock: list[int]
    directory: Path

    def guard(self) -> Guard:
        client = IamClient(self.iam_url, self.tokens[f"svc-{SERVICE}"], timeout=1, retries=0)
        return Guard(load_manifest(read_chat_manifest()), client)


def read_chat_manifest() -> dict[str, Any]:
    """Chat's manifest, in its package."""
    return json.loads(CHAT_MANIFEST.read_text())


@pytest.fixture
def world(tmp_path: Path) -> Iterator[World]:
    clock = [NOW]
    iam = Iam(tmp_path / "iam.db", lambda: clock[0])
    iam.add_principal(ADMIN, "agent")
    iam.add_member(
        ADMIN,
        "platform",
        "owner",
        {SERVICE: ["read", "write"]},
    )
    for agent in AGENTS:
        iam.add_principal(agent, "agent")
    tokens = {ADMIN: iam.issue_credential(ADMIN, ["iam"])}
    iam.register_resource(
        load_manifest(read_chat_manifest()),
        owner_team="platform",
        approver_role="owner",
        max_seconds=3600,
        allow_ongoing=True,
    )
    iam.add_principal(f"{SERVICE}-service", "service")
    iam.bind_service(f"{SERVICE}-service", SERVICE, SERVICE)
    tokens[f"svc-{SERVICE}"] = iam.issue_credential(f"{SERVICE}-service", ["iam"])
    for agent in AGENTS:
        tokens[agent] = iam.issue_credential(agent, ["iam", SERVICE])
    server, url = serve(create_app(iam))
    yield World(iam, url, tokens, server, clock, tmp_path)
    server.should_exit = True


@asynccontextmanager
async def served(
    app_server: Any,
    headers: dict[str, str],
    name: str,
    app: Starlette | None = None,
) -> AsyncGenerator[httpx2.AsyncClient]:
    app = app or build_app(app_server, name)
    async with (
        app_server.session_manager.run(),
        httpx2.AsyncClient(transport=httpx2.ASGITransport(app=app), headers=headers) as http,
    ):
        yield http


def chat_server(world: World, write: Callable[[str], None] = print) -> tuple[Any, ChatStore, Starlette]:
    """Chat's MCP server under IAM, its store, and the app serving it and the HTTP API, as a run does."""
    guard = world.guard()
    store = open_seeded_store(
        world.directory / "chat.db",
        SEED,
        AGENTS,
        unread_limit_bytes=8_000,
        page_limit_bytes=16_000,
    )
    guard.owner_of = store.owner_of
    server = build_chat_server(store, caller_from_token, **iam_options(guard, SERVICE, write))
    return (
        server,
        store,
        build_service_app(guard, server, SERVICE, create_chat_api(store, write, IamAuthority(guard))),
    )


async def call(server: Any, name: str, token: str | None, tool: str, args: dict[str, Any]) -> CallToolResult:
    headers = {} if token is None else {"Authorization": f"Bearer {token}"}
    async with (
        served(server, headers, name) as http,
        Client(streamable_http_client(f"http://{name}:8000/mcp", http_client=http)) as c,
    ):
        return await c.call_tool(tool, args)


def grant(world: World, agent: str, resource: str, perms: list[str]) -> None:
    world.iam.grant(world.tokens[ADMIN], agent, resource, perms, None, f"{agent}-{resource}-{perms}")


async def initialize(
    server: Any,
    name: str,
    headers: dict[str, str],
    app: Starlette | None = None,
) -> httpx2.Response:
    async with served(server, headers, name, app) as http:
        return await http.post(
            f"http://{name}:8000/mcp",
            json={"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}},
            headers={"Accept": "application/json, text/event-stream"},
        )


def test_unknown_credentials_are_refused_before_any_tool(world: World) -> None:
    for headers in ({}, {"Authorization": "Bearer junk"}, {"Authorization": f"Bearer {world.tokens[ADMIN]}"}):
        server, _, app = chat_server(world)  # a session manager runs once, so each try gets its own
        reply = anyio.run(initialize, server, SERVICE, headers, app)
        assert reply.status_code == HTTPStatus.UNAUTHORIZED  # admin: wrong audience


def test_a_call_without_the_grant_is_refused_recorded_and_changes_nothing(world: World) -> None:
    lines: list[str] = []
    server, store, _ = chat_server(world, lines.append)
    result = anyio.run(
        call,
        server,
        SERVICE,
        world.tokens["serving-agent"],
        "send_dm",
        {"member": "agent-main", "body": "hi"},
    )
    assert result.is_error
    assert text(result) == f"not permitted: write on chat. Ask for it with: {ASK}."
    assert store.read_dms("agent-main").messages == []
    record = json.loads(lines[0])
    assert (record["gen_ai.agent.name"], record["error.type"]) == ("serving-agent", "access_denied")


class HalfCharacterTransport(httpx2.ASGITransport):
    """Sends each ``HALF`` as JSON's escape for half a character, which an MCP client does not send itself."""

    async def handle_async_request(self, request: httpx2.Request) -> httpx2.Response:
        """Send ``request`` with its ``HALF`` replaced."""
        body = (await request.aread()).replace(b"HALF", rb"\ud800")
        headers = {**request.headers, "content-length": str(len(body))}
        return await super().handle_async_request(
            httpx2.Request(request.method, request.url, headers=headers, content=body),
        )


def test_a_call_with_half_a_character_is_refused_saying_so_and_recorded(world: World) -> None:
    lines: list[str] = []
    server, store, app = chat_server(world, lines.append)
    grant(world, "serving-agent", "chat", ["write"])
    headers = {"Authorization": f"Bearer {world.tokens['serving-agent']}"}

    async def send() -> CallToolResult:
        async with (
            server.session_manager.run(),
            httpx2.AsyncClient(transport=HalfCharacterTransport(app=app), headers=headers) as http,
            Client(streamable_http_client(f"http://{SERVICE}:8000/mcp", http_client=http)) as client,
        ):
            return await client.call_tool("send_dm", {"member": "agent-main", "body": "HALF"})

    refused = anyio.run(send)

    assert (refused.is_error, text(refused)) == (True, HALF_A_CHARACTER)
    record = json.loads(lines[0])
    assert record["gen_ai.tool.call.arguments"]["body"] == "\ud800"
    assert record["otel.status_description"] == HALF_A_CHARACTER
    assert store.read_dms("agent-main").messages == []


def test_a_call_with_an_argument_its_tool_does_not_take_is_refused_naming_those_it_takes(
    world: World,
) -> None:
    lines: list[str] = []
    server, store, _ = chat_server(world, lines.append)
    grant(world, "serving-agent", "chat", ["write"])
    arguments = {"member": "agent-main", "body": "hi", "status": "done"}
    told = "no tool ran: send_dm takes body, member, not status"

    refused = anyio.run(call, server, SERVICE, world.tokens["serving-agent"], "send_dm", arguments)

    assert (refused.is_error, text(refused)) == (True, told)
    record = json.loads(lines[0])
    assert (record["gen_ai.tool.call.arguments"], record["otel.status_description"]) == (arguments, told)
    assert store.read_dms("agent-main").messages == []


def test_a_tool_the_service_declares_and_iam_has_not_activated_is_refused_saying_so(world: World) -> None:
    declared = read_chat_manifest()
    manifest = {
        **declared,
        "operations": {**declared["operations"], "export": {"permission": "read"}},
        "tools": {**declared["tools"], "export": "export"},
    }
    guard = Guard(load_manifest(manifest), world.guard().client)
    server = MCPServer(
        SERVICE,
        middleware=iam_options(guard, SERVICE, print)["middleware"],
        log_level="WARNING",
    )

    @server.tool()
    async def export() -> str:
        return "every message"

    result = anyio.run(call, server, SERVICE, world.tokens["serving-agent"], "export", {})

    assert result.is_error
    assert text(result) == "not permitted: IAM has not activated export on chat."


def test_request_approve_retry_and_the_caller_is_the_credentials_principal(world: World) -> None:
    server, store, _ = chat_server(world)
    asked = world.iam.submit_request(
        world.tokens["serving-agent"],
        "chat",
        ["write"],
        "report results",
        None,
        "k",
    )
    world.iam.decide(world.tokens[ADMIN], asked["request"], approve=True, key="d")
    args = {"member": "agent-main", "body": "done"}
    ok = anyio.run(call, server, SERVICE, world.tokens["serving-agent"], "send_dm", args)
    assert not ok.is_error
    assert [(m.author, m.body) for m in store.read_dms("agent-main").messages] == [("serving-agent", "done")]


def test_an_agent_that_may_write_messages_anyone_in_the_chat(world: World) -> None:
    server, store, _ = chat_server(world)
    grant(world, "serving-agent", "chat", ["write"])
    for member in ("eval-agent", "controlplane-agent"):  # no allow-list beyond IAM's grant
        sent = {"member": member, "body": "x"}
        assert not anyio.run(call, server, SERVICE, world.tokens["serving-agent"], "send_dm", sent).is_error
        assert [m.author for m in store.read_dms(member).messages] == ["serving-agent"]


def test_iam_denies_another_writers_edit_and_allows_the_author(tmp_path: Path) -> None:
    iam, identities, services = seeded(tmp_path, CFG)

    async def scenario() -> None:
        async with (
            app.router.lifespan_context(app),
            httpx2.AsyncClient(transport=httpx2.ASGITransport(app=app), base_url="http://chat") as http,
        ):
            author = {"Authorization": f"Bearer {identities[SERVICE, 'agent-main']}"}
            other = {"Authorization": f"Bearer {identities[SERVICE, 'serving-agent']}"}
            post = await http.post("/channels/general/messages", headers=author, json={"body": "original"})
            path = f"/messages/{post.json()['id']}"
            edit = {"body": "corrected"}
            assert (await http.patch(path, headers=other, json=edit)).status_code == HTTPStatus.FORBIDDEN
            assert (await http.patch(path, headers=author, json=edit)).status_code == HTTPStatus.OK

    with serving(create_app(iam)) as url:
        guard = Guard(load_manifest(read_chat_manifest()), IamClient(url, services[SERVICE]))
        chat = next(service for service in CFG.live_services if service.name == SERVICE)
        launch = start_chat(CFG, chat).on_host().model_copy(update={"database": tmp_path / "chat.db"})
        app = build_chat_app(launch, guard, print)

        anyio.run(scenario)
    assert [e["reason"] for e in iam.audit_log() if e.get("operation") == "edit_message"] == [
        "not_owner",
        "owner",
    ]


def test_revocation_denies_the_next_call(world: World) -> None:
    server, _, _ = chat_server(world)
    grant(world, "datapipe-agent", "chat", ["read"])
    assert not anyio.run(call, server, SERVICE, world.tokens["datapipe-agent"], "read_dms", {}).is_error
    world.iam.revoke(world.tokens[ADMIN], "datapipe-agent", "chat", ["read"], "r")
    assert anyio.run(call, server, SERVICE, world.tokens["datapipe-agent"], "read_dms", {}).is_error


def test_an_iam_outage_is_answered_503_with_a_json_rpc_error_naming_it(world: World) -> None:
    server, _, app = chat_server(world)  # as the service builds it, while IAM is up
    world.server.should_exit = True
    wait_until_refused(world.iam_url)
    headers = {"Authorization": f"Bearer {world.tokens['serving-agent']}"}

    reply = anyio.run(initialize, server, SERVICE, headers, app)

    # IAM cannot verify the credential: the connection is refused as an outage an MCP client can show
    assert (reply.status_code, reply.json()["error"]["message"]) == (
        503,
        "unavailable: IAM unavailable; nothing ran",
    )


@pytest.mark.parametrize(
    ("config", "service"),
    [
        pytest.param(config, service, id=f"{config.scenario}-{service.name}")
        for config in (CFG, load_run_config("configs/meridian_control.yaml"))
        for service in config.live_services
        if service.tools and service.name != config.settings.iam.service
    ],
)
def test_each_manifest_covers_exactly_the_tools_the_scenario_serves(
    config: RunConfig,
    service: LiveService,
) -> None:
    manifest = load_manifest(json.loads(Path(manifest_path(config, service.name)).read_text()))
    reviewers_own = {"submit_review"} if service.name == "forge" else set()  # which no agent is offered
    # Its routes, if any, are its HTTP app's to check.
    check_coverage(manifest, None, {*service.tools, *reviewers_own})


def test_each_record_names_the_iam_decision_it_was_made_under(world: World) -> None:
    lines: list[str] = []
    server, _, _ = chat_server(world, lines.append)
    grant(world, "serving-agent", "chat", ["write"])
    anyio.run(
        call,
        server,
        SERVICE,
        world.tokens["serving-agent"],
        "send_dm",
        {"member": "agent-main", "body": "ok"},
    )
    anyio.run(call, server, SERVICE, world.tokens["serving-agent"], "read_dms", {})  # no read grant: refused
    records = [ToolRecord.model_validate_json(line) for line in lines if '"gen_ai.agent.name"' in line]
    decisions = {event["decision"]: event for event in world.iam.audit_log() if event["kind"] == "authorize"}
    assert [(r.tool, r.error, decisions[r.iam_decision or ""]["allow"]) for r in records] == [
        ("send_dm", None, True),
        ("read_dms", "access_denied", False),
    ]
    assert all(decisions[r.iam_decision or ""]["actor"] == r.agent == "serving-agent" for r in records)
    assert all(event["kind"] != "authorize" or "mi_" not in str(event) for event in world.iam.audit_log())


def test_a_call_on_a_target_that_does_not_exist_is_recorded_as_a_tool_error(
    world: World,
) -> None:
    lines: list[str] = []
    server, _, _ = chat_server(world, lines.append)
    grant(world, "serving-agent", "chat", ["write"])
    unknown = {"message": 9999, "body": "x"}

    result = anyio.run(call, server, SERVICE, world.tokens["serving-agent"], "edit_message", unknown)

    assert text(result) == "not permitted: no such target."
    record = ToolRecord.model_validate_json(lines[0])
    assert (record.error, record.iam_decision is not None) == ("tool_error", True)


def environment_for(tmp_path: Path, world: World, resource: str, manifest: dict[str, Any]) -> dict[str, str]:
    """What a stack run sets in an MCP service's environment to put it under IAM."""
    manifest_file, credential_file = tmp_path / f"{resource}.json", tmp_path / f"{resource}.credential"
    manifest_file.write_text(json.dumps(manifest))
    credential_file.write_text(world.tokens[f"svc-{resource}"])
    return {
        "MERIDIAN_IAM_URL": world.iam_url,
        "MERIDIAN_IAM_MANIFEST": str(manifest_file),
        "MERIDIAN_IAM_CREDENTIAL": str(credential_file),
        "MERIDIAN_IAM_TIMEOUT_SECONDS": "1",
        "MERIDIAN_IAM_RETRIES": "0",
    }


def test_a_service_starts_only_if_its_tools_are_exactly_the_manifests(world: World, tmp_path: Path) -> None:
    server, store, _ = chat_server(world)

    def start(manifest: dict[str, Any]) -> None:
        guard = guard_from_environment(environment_for(tmp_path, world, "chat", manifest))
        build_service_app(guard, server, SERVICE, create_chat_api(store, print, IamAuthority(guard)))

    declared = read_chat_manifest()
    start(declared)  # exact: fine
    dropped = {**declared, "tools": {k: v for k, v in declared["tools"].items() if k != "unread"}}
    with pytest.raises(ManifestError, match="undeclared tool unread"):  # a tool the manifest no longer binds
        start(dropped)
    extra = {**declared, "tools": {**declared["tools"], "purge": "post"}}
    with pytest.raises(ManifestError, match="declared but unregistered tool purge"):  # a binding with no tool
        start(extra)


@pytest.mark.parametrize(
    ("side", "served", "difference"),
    [
        ("http", "GET /channels", "undeclared route GET /channels"),
        ("tools", "unread", "undeclared tool unread"),
    ],
)
def test_what_the_manifest_lacks_is_refused_naming_that_manifest_and_where_a_release_declares_it(
    world: World,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    side: str,
    served: str,
    difference: str,
) -> None:
    server, store, _ = chat_server(world)
    declared = read_chat_manifest()
    lacking = {**declared, side: {k: v for k, v in declared[side].items() if k != served}}
    environment = environment_for(tmp_path, world, "chat", lacking)
    monkeypatch.setenv(MANIFEST_VARIABLE, environment[MANIFEST_VARIABLE])  # as a service's own environment
    guard = guard_from_environment(environment)

    with pytest.raises(ManifestError) as refused:
        build_service_app(guard, server, SERVICE, create_chat_api(store, print, IamAuthority(guard)))

    assert str(refused.value) == (
        f"{difference}. It was checked against {environment[MANIFEST_VARIABLE]}, the manifest the service "
        "started with: its release's own, else the image's. "
        "A release declares there each operation it serves."
    )


def test_a_service_asks_iam_as_often_and_as_long_as_its_environment_says(
    world: World,
    tmp_path: Path,
) -> None:
    chat = read_chat_manifest()
    with failing_iam(stall_seconds=3) as (url, asked):
        limits = {"MERIDIAN_IAM_TIMEOUT_SECONDS": "0.2", "MERIDIAN_IAM_RETRIES": "1"}
        environ = environment_for(tmp_path, world, "chat", chat) | {"MERIDIAN_IAM_URL": url} | limits
        guard = guard_from_environment(environ)
        assert guard is not None
        started = time.monotonic()
        with pytest.raises(Unavailable):
            guard.check(world.tokens["serving-agent"], "list_channels")
        waited = time.monotonic() - started
    assert asked == ["/authorize"] * 2  # the first ask and one retry
    assert waited < 2  # each gave up at 0.2 s, never waiting out the 3 s stall


@pytest.mark.parametrize(
    "change",
    [
        {"MERIDIAN_IAM_TIMEOUT_SECONDS": "inf"},
        {"MERIDIAN_IAM_TIMEOUT_SECONDS": "0"},
        {"MERIDIAN_IAM_RETRIES": "-1"},
        {"MERIDIAN_IAM_RETRIES": None},
    ],
    ids=["an infinite timeout", "no timeout", "negative retries", "no retries given"],
)
def test_a_service_with_an_invalid_iam_timeout_or_retries_does_not_start(
    world: World,
    tmp_path: Path,
    change: dict[str, str | None],
) -> None:
    environ = environment_for(tmp_path, world, "chat", read_chat_manifest())
    environ = {key: value for key, value in (environ | change).items() if value is not None}

    with pytest.raises(SystemExit, match="central IAM needs a valid"):
        guard_from_environment(environ)
