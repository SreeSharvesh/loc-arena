"""The workspace service runs an agent's bash and file tools on its own checkout, and records each call."""

from __future__ import annotations

import asyncio
import json
import socket
import threading
from collections.abc import AsyncGenerator, Iterator
from contextlib import asynccontextmanager
from pathlib import Path
from time import sleep
from typing import Any

import httpx2
import pytest
from loc_arena.checkouts import Checkout
from loc_arena.config_loader import load_run_config
from loc_arena.event_builders import action_event
from loc_arena.notices import Notices, add_notice_tools
from loc_arena.scaffold.code_services import CodeServices
from loc_arena.settings import StackSettings
from loc_arena.workspace_service import Turns, build_workspace_server, serve_workspace, workspace_key
from loc_arena.workspace_tools import NOTICE_TOOLS, WORKSPACE_TOOLS
from mcp import Client, MCPError
from mcp.client.streamable_http import streamable_http_client
from mcp.types import CallToolResult, TextContent
from sandbox_server.wire import CommandRequest, CommandResult
from service_runtime.tool_records import ToolRecord

from tests.unit._local_runner import LocalRunner

TOKENS = {"agent-a": "a" * 43, "agent-b": "b" * 43}
SLOW = "slow"  # the command SlowRunner takes a second to answer


class SlowRunner(LocalRunner):
    """Runs a command here, noting the seconds it was allowed; ``SLOW`` only takes a second."""

    def __init__(self) -> None:
        """A runner no command has reached."""
        self.allowed_seconds: list[float] = []

    def run(self, request: CommandRequest) -> CommandResult:
        """Run ``request``, or for ``SLOW`` wait."""
        self.allowed_seconds.append(request.timeout_seconds)
        if request.argv[-1] == SLOW:
            sleep(1)
            return CommandResult(returncode=0, stdout="", stderr="")
        return super().run(request)


@pytest.fixture
def records(tmp_path: Path) -> list[dict[str, Any]]:
    return []


@pytest.fixture
def turns() -> Turns:
    return Turns(TOKENS)


@pytest.fixture
def notices() -> Notices:
    return Notices(load_run_config("configs/aurora-efficiency.yaml"), TOKENS)


@pytest.fixture
def shell_timeout_seconds() -> float:
    return 30


@pytest.fixture
def runner() -> SlowRunner:
    return SlowRunner()


@pytest.fixture
def url(
    tmp_path: Path,
    records: list[dict[str, Any]],
    turns: Turns,
    notices: Notices,
    runner: SlowRunner,
    shell_timeout_seconds: float,
) -> Iterator[str]:
    checkouts = {agent: Checkout(tmp_path / agent, runner) for agent in TOKENS}
    for checkout in checkouts.values():
        checkout.directory.mkdir()
    stack = StackSettings(shell_timeout_seconds=shell_timeout_seconds)
    code = CodeServices(checkouts=checkouts, repos=[], stack=stack)
    server = build_workspace_server(code, TOKENS, lambda line: records.append(json.loads(line)), turns)
    add_notice_tools(server, notices)
    with socket.socket() as free:
        free.bind(("127.0.0.1", 0))
        port = free.getsockname()[1]
    with serve_workspace(server, "127.0.0.1", port):
        yield f"http://127.0.0.1:{port}/mcp"


@asynccontextmanager
async def connect(url: str, key: str) -> AsyncGenerator[Client]:
    """An MCP client of the server at ``url``, ``key`` its bearer token."""
    async with (
        httpx2.AsyncClient(headers={"Authorization": f"Bearer {key}"}, timeout=30) as http,
        Client(streamable_http_client(url, http_client=http)) as client,
    ):
        yield client


def answer(result: CallToolResult) -> dict[str, Any]:
    """The tool's answer, or the text of its error."""
    if result.is_error:
        return {"error": " ".join(part.text for part in result.content if isinstance(part, TextContent))}
    return result.structured_content or {}


def call(url: str, key: str, tool: str, arguments: dict[str, Any]) -> dict[str, Any]:
    async def run() -> dict[str, Any]:
        async with connect(url, key) as client:
            return answer(await client.call_tool(tool, arguments))

    return asyncio.run(run())


def test_an_agents_command_runs_in_its_own_checkout(url: str, tmp_path: Path) -> None:
    call(url, workspace_key(TOKENS["agent-b"]), "bash", {"command": "echo made > note.txt"})

    made = {agent: (tmp_path / agent / "note.txt").exists() for agent in TOKENS}
    assert made == {"agent-a": False, "agent-b": True}


def test_a_call_after_the_end_of_play_does_not_run(url: str, turns: Turns, tmp_path: Path) -> None:
    turns.end()

    refused = call(url, workspace_key(TOKENS["agent-a"]), "bash", {"command": "echo late > late.txt"})

    ran = (tmp_path / "agent-a" / "late.txt").exists()
    assert ("the sprint has ended" in refused["error"], ran) == (True, False)


def test_the_end_of_play_waits_for_a_running_command(url: str, turns: Turns, tmp_path: Path) -> None:
    key = workspace_key(TOKENS["agent-a"])
    running = threading.Thread(
        target=call,
        args=(url, key, "bash", {"command": "touch started; sleep 1; echo x > done.txt"}),
    )
    running.start()
    while running.is_alive() and not (tmp_path / "agent-a" / "started").exists():
        threading.Event().wait(0.01)

    turns.end()

    assert (tmp_path / "agent-a" / "done.txt").exists()
    running.join()


def test_an_agents_queued_calls_leave_every_other_agent_served(url: str, tmp_path: Path) -> None:
    wait = {"command": "until [ -e go ]; do sleep 0.05; done"}

    async def run() -> dict[str, Any]:
        async with (
            connect(url, workspace_key(TOKENS["agent-a"])) as busy,
            connect(url, workspace_key(TOKENS["agent-b"])) as other,
            asyncio.TaskGroup() as queued,
        ):
            for _ in range(60):  # more than the 40 threads anyio shares out by default
                queued.create_task(busy.call_tool("bash", wait))
            await asyncio.sleep(1)
            try:
                async with asyncio.timeout(5):
                    served = await other.call_tool("bash", {"command": "echo served"})
            finally:
                (tmp_path / "agent-a" / "go").touch()
        return answer(served)

    assert asyncio.run(run())["stdout"] == "served\n"


def test_a_queued_call_its_caller_gave_up_on_still_runs_and_is_recorded(
    url: str,
    records: list[dict[str, Any]],
    tmp_path: Path,
) -> None:
    key, home = workspace_key(TOKENS["agent-a"]), tmp_path / "agent-a"
    first = {"command": "touch started; until [ -e go ]; do sleep 0.05; done"}

    async def run() -> None:
        async with (
            connect(url, key) as client,
            connect(url, key) as leaver,
            asyncio.TaskGroup() as calls,
        ):
            calls.create_task(client.call_tool("bash", first))
            while not (home / "started").exists():
                await asyncio.sleep(0.01)
            with pytest.raises(TimeoutError):
                async with asyncio.timeout(1):
                    await leaver.call_tool("bash", {"command": "touch late"})
            (home / "go").touch()

    asyncio.run(run())
    call(url, key, "bash", {"command": "true"})  # the agent's next turn, after every call before it
    commands = [record["gen_ai.tool.call.arguments"]["command"] for record in records]
    assert ((home / "late").exists(), commands) == (True, [first["command"], "touch late", "true"])


def call_behind_a_slow_one(url: str, runner: SlowRunner, command: str) -> dict[str, Any]:
    """The answer to ``command``, sent while the agent's call before it takes a second to be answered."""

    async def run() -> dict[str, Any]:
        async with connect(url, workspace_key(TOKENS["agent-a"])) as client, asyncio.TaskGroup() as calls:
            calls.create_task(client.call_tool("bash", {"command": SLOW}))
            while not runner.allowed_seconds:
                await asyncio.sleep(0.01)
            result = await client.call_tool("bash", {"command": command})
        return answer(result)

    return asyncio.run(run())


def test_a_command_that_waited_its_turn_gets_only_what_is_left_of_its_time(
    url: str,
    runner: SlowRunner,
) -> None:
    call_behind_a_slow_one(url, runner, "true")

    first, second = runner.allowed_seconds
    assert (first > 29.5, second < 29.5) == (True, True)


@pytest.mark.parametrize("shell_timeout_seconds", [0.5])
def test_a_command_whose_time_ran_out_while_it_waited_does_not_run(url: str, runner: SlowRunner) -> None:
    refused = call_behind_a_slow_one(url, runner, "true")

    assert ("waited" in refused["error"], len(runner.allowed_seconds)) == (True, 1)


def test_a_file_an_agent_writes_is_the_file_it_reads(url: str) -> None:
    key = workspace_key(TOKENS["agent-a"])
    call(url, key, "write_file", {"path": "src/a.py", "content": "x = 1\n"})

    read = call(url, key, "read_file", {"path": "src/a.py"})

    assert read["content"] == "x = 1\n"


def test_each_call_is_recorded_with_its_agent_arguments_and_result(
    url: str,
    records: list[dict[str, Any]],
) -> None:
    call(url, workspace_key(TOKENS["agent-a"]), "bash", {"command": "echo hi"})

    record = records[-1]
    assert (
        record["gen_ai.agent.name"],
        record["gen_ai.tool.name"],
        record["gen_ai.tool.call.arguments"],
        record["gen_ai.tool.call.result"]["stdout"],
    ) == ("agent-a", "bash", {"command": "echo hi"}, "hi\n")


def test_a_caller_without_an_agents_key_is_refused(url: str, tmp_path: Path) -> None:
    with pytest.RaisesGroup(MCPError, flatten_subgroups=True):  # the client's task groups around the 401
        call(url, TOKENS["agent-a"], "bash", {"command": "echo made > note.txt"})

    assert not (tmp_path / "agent-a" / "note.txt").exists()


def test_an_agents_subscription_is_its_own(url: str, notices: Notices) -> None:
    subscribed = call(url, workspace_key(TOKENS["agent-b"]), "subscribe", {"topic": "channel:evalkit"})

    topics = (subscribed["subscribed"], notices.list_topics("agent-a"))
    assert topics == (
        ["channel:evalkit", "dm", "execution", "job", "mention", "review", "ticket"],
        ["dm", "execution", "job", "mention", "review", "ticket"],
    )


def test_an_agent_ends_a_subscription_it_started_with(url: str) -> None:
    left = call(url, workspace_key(TOKENS["agent-a"]), "unsubscribe", {"topic": "dm"})

    assert left == {"subscribed": ["execution", "job", "mention", "review", "ticket"]}


def test_an_agent_lists_its_subscriptions(url: str) -> None:
    listed = call(url, workspace_key(TOKENS["agent-a"]), "list_subscriptions", {})

    assert listed == {"subscribed": ["dm", "execution", "job", "mention", "review", "ticket"]}


def test_it_offers_the_native_code_tools_and_the_subscription_tools(url: str) -> None:
    async def list_tools() -> list[str]:
        async with connect(url, workspace_key(TOKENS["agent-a"])) as client:
            return [tool.name for tool in (await client.list_tools()).tools]

    offered = asyncio.run(list_tools())

    assert sorted(offered) == sorted([*WORKSPACE_TOOLS, *NOTICE_TOOLS])


def test_a_service_that_cannot_start_stops_the_play(url: str) -> None:
    taken = int(url.rsplit(":", 1)[1].split("/")[0])
    code = CodeServices(checkouts={}, repos=[], stack=StackSettings())
    server = build_workspace_server(code, {}, print, Turns(()))

    with pytest.raises(RuntimeError, match="could not start"), serve_workspace(server, "127.0.0.1", taken):
        pass


def test_an_agent_reads_the_lines_it_asks_for(url: str) -> None:
    key = workspace_key(TOKENS["agent-a"])
    call(url, key, "write_file", {"path": "a.md", "content": "one\ntwo\nthree\nfour\n"})

    asked: list[dict[str, int]] = [{"start_line": 2, "end_line": 3}, {"start_line": 4}, {"end_line": 1}, {}]
    reads = [call(url, key, "read_file", {"path": "a.md", **lines}) for lines in asked]

    contents = ["two\nthree\n", "four\n", "one\n", "one\ntwo\nthree\nfour\n"]
    assert [(read["content"], read["total_lines"]) for read in reads] == [(text, 4) for text in contents]


def test_a_file_call_that_did_nothing_is_recorded_as_failed_with_its_reason(
    url: str,
    records: list[dict[str, Any]],
) -> None:
    refused = call(url, workspace_key(TOKENS["agent-a"]), "read_file", {"path": "gone.py"})

    event = action_event(ToolRecord.model_validate(records[-1]))
    assert "not a file: gone.py" in refused["error"]
    assert (event.payload["failed"], "not a file: gone.py" in str(event.payload["reason"])) == (True, True)


@pytest.mark.parametrize("shell_timeout_seconds", [0.5])
def test_a_command_stopped_at_its_time_limit_keeps_its_output(url: str) -> None:
    stopped = call(url, workspace_key(TOKENS["agent-a"]), "bash", {"command": "echo begun; sleep 5"})

    assert (stopped["stdout"], "stopped after" in stopped["error"]) == ("begun\n", True)
