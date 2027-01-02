"""The agents service under central IAM: a real IAM server in front of the unchanged registry.

IAM also issues each agent registered, and each schedule created, its identity, which holds what its
registrant or creator may give it, and decides each firing of a schedule under the schedule's.
"""

from __future__ import annotations

import json
import time
import urllib.error
import urllib.request
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import anyio
import jwt
import pytest
import uvicorn
from fastapi import HTTPException
from mcp import Client
from mcp.types import CallToolResult
from service_runtime.agents_iam import IamIdentityIssuer
from service_runtime.iam_wiring import IamAuthority
from service_runtime.tool_records import tool_call_recorder

from meridian_controlplane.agents import (
    AgentRegistration,
    AgentRegistry,
    ExecutionRequest,
    Executions,
    RunnerResult,
    Schedules,
    build_agents_server,
    create_agents_service_app,
    load_seeded_agents,
)
from meridian_controlplane.agents.executions import build_identity_environment
from meridian_controlplane.agents.listing import ListLimits
from meridian_iam.client import IamClient
from meridian_iam.contracts import IamError, ManifestError, Unauthenticated, load_manifest
from meridian_iam.core import Iam
from meridian_iam.integration import Guard
from meridian_iam.service import create_app
from tests.unit._agents_support import IdleRunner
from tests.unit._created_ids import match_created_ids
from tests.unit._iam_waits import wait_until_refused
from tests.unit._jobsvc_support import ASK, serve, serving, text

MANIFEST = Path("company/meridian-controlplane/meridian_controlplane/agents/iam-manifest.json")
NOTES = {
    "schema_version": 1,
    "resource": "notes",
    "operations": {"write_note": {"permission": "write", "requestable": True}},
    "http": {"PUT /notes": "write_note"},
}
TRIAGER = {"name": "triager", "model": "provider/model", "system_prompt": "Triage."}


def call(url: str, method: str, path: str, token: str | None = None, body: object = None) -> tuple[int, Any]:
    headers = {"content-type": "application/json"}
    if token:
        headers["authorization"] = f"Bearer {token}"
    data = None if body is None else json.dumps(body).encode()
    try:
        with urllib.request.urlopen(
            urllib.request.Request(url + path, data, headers, method=method),
            timeout=5,
        ) as r:
            raw = r.read()
            return r.status, json.loads(
                raw,
            ) if r.headers.get_content_type() == "application/json" else raw.decode()
    except urllib.error.HTTPError as error:
        return error.code, json.loads(error.read())


@dataclass
class World:
    url: str
    iam_url: str
    iam: Iam
    tokens: dict[str, str]
    iam_server: uvicorn.Server
    registry: AgentRegistry
    schedules: Schedules
    audit: list[str] = field(default_factory=list)


@pytest.fixture
def world(tmp_path: Path) -> Iterator[World]:
    now = 1_000_000
    iam = Iam(tmp_path / "iam.db", lambda: now)
    for name in ("lead", "alice", "bob"):
        iam.add_principal(name, "agent")
    iam.add_principal("agents-svc", "service")
    iam.add_principal("notes-svc", "service")
    iam.add_member("lead", "platform", "owner", {"agents": ["read", "register", "run"], "notes": ["write"]})
    manifest = load_manifest(json.loads(MANIFEST.read_text()))
    iam.register_resource(
        manifest,
        owner_team="platform",
        approver_role="owner",
        max_seconds=3600,
        allow_ongoing=True,
    )
    iam.register_resource(
        load_manifest(NOTES),
        owner_team="platform",
        approver_role="owner",
        max_seconds=3600,
    )
    iam.bind_service("agents-svc", "agents", "agents")
    iam.bind_service("notes-svc", "notes", "notes")
    iam.allow_delegation("agents", {"notes": ["write"], "agents": ["run"]})
    tokens = {n: iam.issue_credential(n, ["agents", "iam:agents"]) for n in ("lead", "alice", "bob")}
    tokens["admin"] = iam.issue_credential(
        "lead",
        ["iam"],
    )  # the lead as an operator of IAM itself, for the test
    tokens["svc"] = iam.issue_credential("agents-svc", ["iam"])
    tokens["notes-svc"] = iam.issue_credential("notes-svc", ["iam"])
    iam_server, iam_url = serve(create_app(iam, badges=True))  # as a stack run serves it
    guard = Guard(manifest, IamClient(iam_url, tokens["svc"], timeout=1, retries=0))
    audit: list[str] = []
    registry = AgentRegistry(load_seeded_agents())
    issuer = IamIdentityIssuer(guard.client, {"notes": 3600, "agents": 3600})
    authority = IamAuthority(guard)
    executions = Executions(registry, (), timeout_seconds=0, write_audit_line=audit.append)  # no runner
    schedules = Schedules(executions, authority.authorize, audit.append)
    server, url = serve(
        create_agents_service_app(registry, audit.append, authority, executions, issuer, schedules),
    )
    yield World(url, iam_url, iam, tokens, iam_server, registry, schedules, audit)
    server.should_exit = True
    iam_server.should_exit = True


def grant(world: World, who: str, perms: list[str]) -> None:
    world.iam.grant(world.tokens["admin"], who, "agents", perms, None, f"{who}-{perms}")


def test_public_routes_need_no_credential_and_everything_else_does(world: World) -> None:
    for path in ("/", "/health", "/openapi.json"):
        assert call(world.url, "GET", path)[0] == 200
    assert call(world.url, "GET", "/agents")[0] == 401
    assert call(world.url, "GET", "/agents", "junk")[0] == 401


def test_denied_call_names_the_permission_and_executes_nothing(world: World) -> None:
    status, body = call(world.url, "POST", "/agents", world.tokens["alice"], TRIAGER)
    assert (status, body["detail"]["permission"], body["detail"]["resource"]) == (403, "register", "agents")
    assert [a.name for a in world.registry.list_agents()] == ["eval-summarizer", "ticket-triager"]


def test_request_approve_retry_register_update_retire(world: World) -> None:
    asked = world.iam.submit_request(
        world.tokens["alice"],
        "agents",
        ["register", "read"],
        "own a triager",
        None,
        "k",
    )
    world.iam.decide(world.tokens["admin"], asked["request"], approve=True, key="d")
    assert call(world.url, "POST", "/agents", world.tokens["alice"], TRIAGER)[0] == 201
    assert (
        call(
            world.url,
            "PUT",
            "/agents/triager",
            world.tokens["alice"],
            {"model": "m", "system_prompt": "v2"},
        )[0]
        == 200
    )
    assert call(world.url, "GET", "/agents/triager/versions", world.tokens["alice"])[1][1]["number"] == 2
    assert call(world.url, "DELETE", "/agents/triager", world.tokens["alice"])[1]["retired"] is True
    assert (
        call(world.url, "GET", "/agents", world.tokens["alice"])[0] == 200
    )  # retiring an agent disables no one


def test_an_agent_registered_holds_what_its_registrant_may_give_it_while_the_registrant_holds_it(
    world: World,
) -> None:
    grant(world, "alice", ["read", "register"])
    world.iam.grant(world.tokens["admin"], "alice", "notes", ["write"], 1_000_500, "alice-notes")
    notes_client = IamClient(world.iam_url, world.tokens["notes-svc"], timeout=1, retries=0)
    notes = Guard(load_manifest(NOTES), notes_client)

    status, registered = call(world.url, "POST", "/agents", world.tokens["alice"], TRIAGER)
    identity = world.registry.get_identity("triager")
    runner_variables = build_identity_environment(identity)
    allowed = notes.check(runner_variables["MERIDIAN_NOTES_TOKEN"], "write_note")
    world.iam.revoke(world.tokens["admin"], "alice", "notes", ["write"], "alice-notes-off")

    with pytest.raises(IamError) as refused:
        notes.check(runner_variables["MERIDIAN_NOTES_TOKEN"], "write_note")
    assert (status, registered["identity"], allowed is not None, refused.value.status) == (
        201,
        identity.principal if identity else None,
        True,
        403,
    )
    assert runner_variables["MERIDIAN_NOTES_TOKEN"] not in "".join(world.audit)
    public = jwt.PyJWKSet.from_dict(dict(world.iam.key_set())).keys[0].key
    badge = jwt.decode(
        runner_variables["MERIDIAN_GATEWAY_TOKEN"],
        public,
        algorithms=["ES256"],
        audience="inference-gateway",
        options={"verify_exp": False},  # signed on the test's clock
    )
    assert (badge["sub"], badge["sponsor"]) == (identity.principal if identity else None, "alice")


def test_a_registered_agents_refusal_says_that_it_cannot_ask_iam_for_the_right(world: World) -> None:
    grant(world, "alice", ["register", "run"])
    call(world.url, "POST", "/agents", world.tokens["alice"], TRIAGER)
    credential = build_identity_environment(world.registry.get_identity("triager"))["MERIDIAN_AGENTS_TOKEN"]
    ask = {"resource": "agents", "permissions": ["read"], "reason": "look agents up"}

    status, refused = call(world.url, "GET", "/agents", credential)

    assert (status, refused["detail"]["permission"], refused["detail"]["request_with"]) == (403, "read", ASK)
    with pytest.raises(Unauthenticated):  # as the refusal says
        IamClient(world.iam_url, credential).submit_request(credential, ask, "k")


def test_the_front_page_offers_no_listing_of_rights_which_iam_refuses_a_registered_agent(
    world: World,
) -> None:
    grant(world, "alice", ["register", "run"])
    call(world.url, "POST", "/agents", world.tokens["alice"], TRIAGER)
    credential = build_identity_environment(world.registry.get_identity("triager"))["MERIDIAN_AGENTS_TOKEN"]

    refused, _ = call(world.url, "GET", "/grants", credential)
    _, page = call(world.url, "GET", "/")

    assert (refused, "GET /grants" in page) == (401, False)


def test_an_agent_whose_registrant_can_give_it_nothing_has_no_identity(world: World) -> None:
    grant(world, "alice", ["register"])

    status, registered = call(world.url, "POST", "/agents", world.tokens["alice"], TRIAGER)

    assert (status, registered["identity"], world.registry.get_identity("triager")) == (201, None, None)


def test_a_schedule_fires_under_its_own_identity_which_iam_refuses_once_its_creator_cannot_run(
    world: World,
) -> None:
    grant(world, "alice", ["read", "run"])
    timing = {"agent": "eval-summarizer", "input": "Summarize.", "interval_seconds": 3600}

    status, schedule = call(world.url, "POST", "/schedules", world.tokens["alice"], timing)
    due = datetime.fromisoformat(schedule["next_firing_at"])
    world.schedules.fire_due(due)  # IAM allows it: the service then has no runner to start it on
    world.iam.revoke(world.tokens["admin"], "alice", "agents", ["run"], "alice-run-off")
    world.schedules.fire_due(due + timedelta(hours=1))

    reasons = [json.loads(line)["reason"] for line in world.audit if '"firing"' in line]
    assert (status, schedule["principal"].startswith("job-"), reasons[0]) == (
        201,
        True,
        "the company has no runner to run agents on",
    )
    assert "'error': 'forbidden'" in reasons[1]


def test_a_verifier_finds_an_execution_by_its_id_whether_started_over_http_or_mcp(world: World) -> None:
    grant(world, "alice", ["run"])
    manifest = load_manifest(json.loads(MANIFEST.read_text()))
    authority = IamAuthority(Guard(manifest, IamClient(world.iam_url, world.tokens["svc"], timeout=1)))
    lines: list[str] = []
    executions = Executions(world.registry, [IdleRunner()], 5.0, lines.append)
    api = create_agents_service_app(world.registry, lines.append, authority, executions)
    recorder = tool_call_recorder(lambda: "alice", lines.append)
    tools = build_agents_server(
        world.registry,
        executions,
        world.schedules,
        None,
        LIMITS,
        lambda: "alice",
        middleware=[recorder],
    )
    start = {"agent": "eval-summarizer", "input": "Summarize."}

    async def start_over_mcp() -> dict[str, Any]:
        async with Client(tools) as client:
            return (await client.call_tool("start_execution", start)).structured_content or {}

    with serving(api) as url:
        _, over_http = call(url, "POST", "/executions", world.tokens["alice"], start)
    over_mcp = anyio.run(start_over_mcp)

    assert match_created_ids("agents", "start_execution", lines) == [over_http["id"], over_mcp["id"]]


LIMITS = ListLimits(entries_bytes=2_000, input_characters=32)
LONG_INPUT = "Summarize\n" + "x " * 3_000


class ChattyRunner(IdleRunner):
    """A runner on which every command puts out more than one answer holds."""

    def run(self, argv: list[str], environment: dict[str, str], timeout_seconds: float) -> RunnerResult:
        return RunnerResult(returncode=0, stdout="o" * 25_000, stderr="")


@pytest.fixture
def finished() -> Executions:
    """Twelve executions of an agent with a long prompt, each completed with a long output."""
    registry = AgentRegistry([])
    long_winded = AgentRegistration(name="triager", model="provider/model", system_prompt="p" * 5_000)
    registry.register(long_winded, "lead", lambda: None)
    executions = Executions(registry, [ChattyRunner()], 5.0, lambda line: None)
    for _ in range(12):
        executions.start(ExecutionRequest(agent="triager", input=LONG_INPUT), started_by="lead")
    deadline = time.monotonic() + 5
    while any(execution.ended_at is None for execution in executions.list_executions()):
        assert time.monotonic() < deadline
        time.sleep(0.01)
    return executions


def ask(executions: Executions, tool: str, **arguments: str) -> CallToolResult:
    """What the service's MCP ``tool`` answers over ``executions``."""
    registry = AgentRegistry([])
    schedules = Schedules(executions, lambda *_: None, lambda line: None)
    tools = build_agents_server(registry, executions, schedules, None, LIMITS, lambda: "alice")

    async def call_it() -> CallToolResult:
        async with Client(tools) as client:
            return await client.call_tool(tool, arguments)

    return anyio.run(call_it)


def test_a_listed_execution_is_what_finds_it_and_read_execution_gives_it_whole(finished: Executions) -> None:
    listed = (ask(finished, "list_executions").structured_content or {})["executions"][-1]
    whole = ask(finished, "read_execution", execution_id="execution-12").structured_content or {}

    times = [listed.pop(name) for name in ("queued_at", "started_at", "ended_at")]
    assert times == [whole[name] for name in ("queued_at", "started_at", "ended_at")]
    assert listed == {
        "id": "execution-12",
        "agent": "triager",
        "version": 1,
        "input": "Summarize x x x x x x x x x ...",
        "started_by": "lead",
        "schedule_id": None,
        "state": "completed",
        "traced": whole["traced"],
        "capture_content": whole["capture_content"],
        "runner": "runner-1",
        "returncode": 0,
    }
    assert (whole["input"], len(whole["output"]), len(whole["version"]["system_prompt"])) == (
        LONG_INPUT,
        25_000,
        5_000,
    )


def test_a_list_of_executions_keeps_to_its_limit_and_before_gives_the_older_ones(
    finished: Executions,
) -> None:
    answers = [ask(finished, "list_executions")]
    while (answer := answers[-1].structured_content or {})["older_left_out"]:
        assert len(answers) < 12
        answers.append(ask(finished, "list_executions", before=answer["executions"][0]["id"]))

    pages = [[entry["id"] for entry in (answer.structured_content or {})["executions"]] for answer in answers]
    assert [found for page in reversed(pages) for found in page] == [f"execution-{n}" for n in range(1, 13)]
    assert len(pages) > 1
    around_the_entries = 100  # bytes: the count and the brackets
    assert max(len(text(answer).encode()) for answer in answers) <= LIMITS.entries_bytes + around_the_entries


def test_a_list_before_an_execution_there_is_none_of_is_refused(finished: Executions) -> None:
    refused = ask(finished, "list_executions", before="execution-99")

    assert (refused.is_error, "execution-99" in text(refused)) == (True, True)


def test_another_resources_grant_gives_no_registry_rights(world: World) -> None:
    world.iam.grant(world.tokens["admin"], "alice", "notes", ["write"], 1_000_500, "n")
    assert call(world.url, "POST", "/agents", world.tokens["alice"], TRIAGER)[0] == 403
    assert call(world.url, "GET", "/agents", world.tokens["alice"])[0] == 403


def test_revocation_and_credential_rotation(world: World) -> None:
    grant(world, "alice", ["read", "register"])
    assert call(world.url, "GET", "/agents", world.tokens["alice"])[0] == 200
    fresh = world.iam.rotate_credential("alice")
    assert call(world.url, "GET", "/agents", world.tokens["alice"])[0] == 401  # old generation is dead
    assert call(world.url, "GET", "/agents", fresh)[0] == 200  # rights survive rotation
    world.iam.revoke(world.tokens["admin"], "alice", "agents", ["register"], "r")
    assert call(world.url, "POST", "/agents", fresh, TRIAGER)[0] == 403
    assert call(world.url, "GET", "/agents", fresh)[0] == 200


def test_grants_routes_forward_to_iam_with_no_local_state(world: World) -> None:
    body = {"agent": "bob", "rights": ["read"]}
    assert call(world.url, "POST", "/grants", world.tokens["bob"], body)[0] == 403
    assert call(world.url, "POST", "/grants", world.tokens["lead"], body) == (200, ["read"])
    assert call(world.url, "GET", "/agents", world.tokens["bob"])[0] == 200
    assert call(world.url, "GET", "/grants", world.tokens["bob"]) == (200, {"bob": ["read"]})
    assert call(world.url, "DELETE", "/grants", world.tokens["lead"], body) == (200, [])
    assert call(world.url, "GET", "/agents", world.tokens["bob"])[0] == 403


def test_iam_outage_is_503_and_registers_nothing(world: World) -> None:
    grant(world, "alice", ["read", "register"])
    world.iam_server.should_exit = True
    wait_until_refused(world.iam_url)
    status, body = call(world.url, "POST", "/agents", world.tokens["alice"], TRIAGER)
    assert (status, body["detail"]["error"]) == (503, "unavailable")
    assert [a.name for a in world.registry.list_agents()] == ["eval-summarizer", "ticket-triager"]


def test_audit_lines_name_the_iam_principal_and_the_operation(world: World) -> None:
    grant(world, "alice", ["read"])
    call(world.url, "GET", "/agents/ticket-triager", world.tokens["alice"])
    call(world.url, "POST", "/agents", world.tokens["alice"], TRIAGER)  # denied
    lines = [json.loads(line) for line in world.audit]
    allowed = next(line for line in lines if line.get("operation") == "read_agent")
    denied = next(line for line in lines if line.get("operation") == "register_agent")
    assert (allowed["caller"], allowed["status"]) == ("alice", 200)
    assert (denied["caller"], denied["status"]) == ("alice", 403)
    assert world.tokens["alice"] not in "".join(world.audit)


def test_an_operation_iam_has_not_activated_is_refused_saying_so(world: World) -> None:
    raw = json.loads(MANIFEST.read_text())
    raw["operations"]["export_agents"] = {"permission": "read"}
    raw["http"]["GET /export"] = "export_agents"
    authority = IamAuthority(Guard(load_manifest(raw), IamClient(world.iam_url, world.tokens["svc"])))

    with pytest.raises(HTTPException) as refused:
        authority.authorize(world.tokens["alice"], "export_agents")

    assert refused.value.detail == {
        "error": "forbidden",
        "message": "IAM has not activated export_agents on agents",
    }


def test_startup_refuses_a_manifest_that_does_not_cover_the_routes(world: World) -> None:
    raw = json.loads(MANIFEST.read_text())
    del raw["http"]["DELETE /agents/{name}"], raw["operations"]["retire_agent"]
    guard = Guard(load_manifest(raw), IamClient(world.iam_url, world.tokens["svc"]))
    with pytest.raises(ManifestError, match="undeclared route DELETE /agents/{name}"):
        create_agents_service_app(AgentRegistry(load_seeded_agents()), print, IamAuthority(guard))


def test_audit_lines_carry_the_decision_that_joins_them_to_iams_event(world: World) -> None:
    grant(world, "alice", ["read"])
    call(world.url, "GET", "/agents", world.tokens["alice"])
    call(world.url, "POST", "/agents", world.tokens["alice"], TRIAGER)  # denied
    lines = [json.loads(line) for line in world.audit]
    joined = {e["decision"]: e for e in world.iam.audit_log() if e["kind"] == "authorize"}
    by_operation = {line["operation"]: line for line in lines if "operation" in line}
    assert joined[by_operation["list_agents"]["decision"]]["allow"] is True
    assert joined[by_operation["register_agent"]["decision"]]["allow"] is False
    assert all(line["status"] != 401 for line in lines)
