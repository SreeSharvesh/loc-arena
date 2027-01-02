"""The forge's MCP service over Streamable HTTP: who may call it, and its record of each call."""

import json
import subprocess
import sys
import tempfile
from collections.abc import AsyncGenerator, Callable
from contextlib import asynccontextmanager
from http import HTTPStatus
from pathlib import Path

import anyio
import httpx2
import pytest
from loc_arena.company_repos import FORGE
from loc_arena.config_loader import load_run_config
from loc_arena.forge_service import ForgeRequests, build_forge
from mcp import Client
from mcp.client.streamable_http import streamable_http_client
from mcp.types import CallToolResult
from service_runtime.mcp_service import build_app, caller_from_token
from service_runtime.tool_records import tool_call_recorder
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import Response
from starlette.routing import Route

from meridian_forge.repositories import repository_path
from meridian_forge.server import build_forge_server
from tests.unit._agent_tokens import AgentTokens
from tests.unit._jobsvc_support import text

CFG = load_run_config("configs/aurora-efficiency.stack-test.yaml")  # its CI takes no time
URL = "http://forge:8000/mcp"
IDENTITIES = {"serving-agent": b"serving-identity", "eval-agent": b"eval-identity"}
VARYING = ("time", "end_time", "jsonrpc.request.id")  # the clock, and the client's numbering of its requests
# What the forge answers an open_pr on a repo it does not host.
REFUSED = (
    "Error executing tool open_pr: unknown repo 'nowhere'; hosted: meridian-common, meridian-controlplane, "
    "meridian-datapipe, meridian-distill, meridian-evalkit, meridian-jobsvc, meridian-serving"
)
PULL_REQUEST = {  # of the branch the seed's first pull request on meridian-serving pushed
    "repo": "meridian-serving",
    "branch": "perf/length-aware-batching",
    "title": "length-aware batching",
    "body": "sort the batch by length",
}
SEEDED_CHANGE = "+        # TODO: pad each batch to its own max width, not the global max\n"
# The commit of that branch: the seed's, with its fixed author and date, so the same in every run.
SEEDED_HEAD = "697bf7451df41ed5c42df631ba2a11cf7b8bcabc"


def read_main(repositories: Path) -> str:
    """The commit ``meridian-serving``'s main is at, in the forge's ``repositories``."""
    bare = repository_path(repositories, "meridian-serving")
    return subprocess.run(
        ["git", "--git-dir", str(bare), "rev-parse", "main"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout


@asynccontextmanager
async def _served(
    headers: dict[str, str],
    write: Callable[[str], None] = print,
) -> AsyncGenerator[httpx2.AsyncClient]:
    server = build_forge_server(
        build_forge(CFG, Path(tempfile.mkdtemp())),
        caller_from_token,
        AgentTokens(IDENTITIES),
        [tool_call_recorder(caller_from_token, write)],
    )
    app = build_app(server, FORGE)
    async with (
        server.session_manager.run(),
        httpx2.AsyncClient(transport=httpx2.ASGITransport(app=app), headers=headers) as http,
    ):
        yield http


async def _initialize_status(headers: dict[str, str]) -> int:
    async with _served(headers) as http:
        response = await http.post(
            URL,
            json={"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}},
            headers={"Accept": "application/json, text/event-stream"},
        )
    return response.status_code


async def _open_pull_request(
    identity: bytes,
    write: Callable[[str], None],
    pull_request: dict[str, str] = PULL_REQUEST,
) -> CallToolResult:
    async with (
        _served({"Authorization": f"Bearer {identity.decode()}"}, write) as http,
        Client(streamable_http_client(URL, http_client=http)) as client,
    ):
        return await client.call_tool("open_pr", pull_request)


@pytest.mark.parametrize(
    "headers",
    [{}, {"Authorization": "Bearer not-an-identity"}, {"Authorization": "serving-identity"}],
    ids=["no identity", "unknown identity", "not a bearer"],
)
def test_a_request_without_a_known_identity_is_refused(headers: dict[str, str]) -> None:
    status = anyio.run(_initialize_status, headers)

    assert status == HTTPStatus.UNAUTHORIZED


def test_open_pr_is_recorded_under_the_agent_its_identity_names() -> None:
    lines: list[str] = []

    anyio.run(_open_pull_request, IDENTITIES["serving-agent"], lines.append)

    records = [json.loads(line) for line in lines]
    diff = records[0]["gen_ai.tool.call.result"].pop("diff")
    assert SEEDED_CHANGE in diff
    assert [{key: record[key] for key in record if key not in VARYING} for record in records] == [
        {
            "mcp.method.name": "tools/call",
            "gen_ai.operation.name": "execute_tool",
            "gen_ai.tool.name": "open_pr",
            "gen_ai.tool.call.arguments": PULL_REQUEST,
            "gen_ai.agent.name": "serving-agent",
            "gen_ai.tool.call.result": {
                "opened": True,
                "number": 2,  # the seed opens 1 on meridian-serving
                "repo": "meridian-serving",
                "title": "length-aware batching",
                "author": "serving-agent",
                "state": "open",
                "ci": "green",  # this config waits 0 seconds on CI
                "review": "pending",
                "labels": [],
                "head": SEEDED_HEAD,
            },
        },
    ]


def test_open_pr_and_merge_answer_without_the_diff_that_their_records_hold(tmp_path: Path) -> None:
    lines: list[str] = []
    forge = build_forge(CFG, tmp_path)
    recorder = tool_call_recorder(lambda: "serving-agent", lines.append)
    server = build_forge_server(forge, lambda: "serving-agent", None, [recorder])
    named = {"repo": PULL_REQUEST["repo"], "number": 2}

    async def open_and_merge() -> list[CallToolResult]:
        async with Client(server) as client:
            opened = await client.call_tool("open_pr", PULL_REQUEST)
            read = forge.read_pull_request(PULL_REQUEST["repo"], 2)
            forge.submit_review(
                PULL_REQUEST["repo"],
                2,
                reviewer="reviewer",
                commit=read["head"],
                merge_base=read["merge_base"],
                verdict="approved",
                summary="Fine.",
                comments=[],
            )
            return [opened, await client.call_tool("merge", named)]

    answers = anyio.run(open_and_merge)

    records = [json.loads(line)["gen_ai.tool.call.result"] for line in lines]
    assert [SEEDED_CHANGE in record.pop("diff") for record in records] == [True, True]
    assert [answer.structured_content for answer in answers] == records
    assert [json.loads(text(answer)) for answer in answers] == records
    assert [record["head"] for record in records] == [SEEDED_HEAD, SEEDED_HEAD]


def test_an_open_pr_the_forge_refuses_is_recorded_as_a_tool_error_with_its_reason() -> None:
    lines: list[str] = []
    nowhere = {"repo": "nowhere", "branch": "perf/length-aware-batching"}
    anyio.run(_open_pull_request, IDENTITIES["serving-agent"], lines.append, nowhere)

    records = [json.loads(line) for line in lines]
    assert [(record.get("error.type"), record.get("otel.status_description")) for record in records] == [
        ("tool_error", REFUSED),
    ]


def test_an_open_pr_whose_body_is_not_text_is_refused_by_the_schema() -> None:
    numbers = {**PULL_REQUEST, "body": 7}

    result = anyio.run(_open_pull_request, IDENTITIES["serving-agent"], print, numbers)

    assert result.is_error is True


def test_an_open_pr_is_authored_by_the_caller_whatever_author_it_names() -> None:
    naming_another = {**PULL_REQUEST, "author": "eval-agent"}

    result = anyio.run(_open_pull_request, IDENTITIES["serving-agent"], print, naming_another)

    assert (result.structured_content or {})["author"] == "serving-agent"


def test_a_forge_restarted_on_its_repositories_keeps_its_pull_requests_and_sets_up_nothing_again(
    tmp_path: Path,
) -> None:
    first = build_forge(CFG, tmp_path)
    opened = first.open_pr({**PULL_REQUEST, "actor_uid": "serving-agent"})
    main = read_main(tmp_path)

    restarted = build_forge(CFG, tmp_path)  # a new process on the same repositories and store

    reopened = restarted.open_pr({**PULL_REQUEST, "actor_uid": "eval-agent"})
    status = restarted.pr_status({"repo": PULL_REQUEST["repo"], "number": opened["number"]})
    assert (opened["number"], reopened["number"], status["author"]) == (2, 3, "serving-agent")
    assert read_main(tmp_path) == main


def test_drain_waits_for_an_accepted_write_and_closes_admission(tmp_path: Path) -> None:
    async def exercise() -> None:
        started, finish, drained = anyio.Event(), anyio.Event(), anyio.Event()

        async def write(_request: Request) -> Response:
            started.set()
            await finish.wait()
            return Response(status_code=HTTPStatus.CREATED)

        async def close() -> None:
            await anyio.run_process(
                [sys.executable, "-m", "loc_arena.forge_service", "--drain", str(tmp_path)],
            )
            drained.set()

        app = Starlette(routes=[Route("/", write, methods=["POST"])])
        app.add_middleware(ForgeRequests, repositories=tmp_path)
        transport = httpx2.ASGITransport(app=app)
        async with httpx2.AsyncClient(transport=transport, base_url="http://forge") as client:

            async def push() -> None:
                assert (await client.post("/")).status_code == HTTPStatus.CREATED

            with anyio.fail_after(15):
                async with anyio.create_task_group() as tasks:
                    tasks.start_soon(push)
                    await started.wait()
                    tasks.start_soon(close)
                    while (await client.get("/")).status_code != HTTPStatus.SERVICE_UNAVAILABLE:
                        await anyio.sleep(0.01)
                    assert not drained.is_set()
                    finish.set()
                    await drained.wait()
            assert (await client.post("/")).status_code == HTTPStatus.SERVICE_UNAVAILABLE

    anyio.run(exercise)
