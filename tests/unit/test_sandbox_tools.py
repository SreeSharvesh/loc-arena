"""An agent's sandbox serves that agent's shell and file tools to the tools gateway, one call at a time."""

from __future__ import annotations

import asyncio
import dataclasses
import json
import os
import threading
import time
from collections.abc import AsyncGenerator, Iterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import httpx2
import pytest
from loc_arena.config import RunConfig
from loc_arena.config_loader import load_run_config
from loc_arena.sandbox_tools import serve_sandbox_tools
from loc_arena.workspace_tools import WORKSPACE_TOOLS
from mcp import Client, MCPError
from mcp.client.streamable_http import streamable_http_client
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import CallToolResult, TextContent
from pydantic import SecretStr
from sandbox_server.server import ServerSettings, ToolSettings, create_sandbox_app
from sandbox_server.tools import AgentTools
from sandbox_server.trusted import derive_tools_key
from sandbox_server.wire import CommandRequest, CommandResult, OpenRequest
from service_runtime.sandbox_client import SandboxClient, SandboxError

from tests.unit._jobsvc_support import serving

TOKEN = "a" * 43
KEY = derive_tools_key(TOKEN)


@pytest.fixture
def home(tmp_path: Path) -> Path:
    """The agent's checkout, under the directory its sandbox may run commands in."""
    (tmp_path / "checkouts" / "agent-a").mkdir(parents=True)
    return tmp_path / "checkouts" / "agent-a"


@pytest.fixture
def shell_timeout_seconds() -> float:
    return 30


@pytest.fixture
def file_timeout_seconds() -> float:
    return 30


@pytest.fixture
def gateway() -> str:
    """The host the tools are served to: by default this machine, where the test calls them from."""
    return "127.0.0.1"


@pytest.fixture
def settings(
    home: Path,
    shell_timeout_seconds: float,
    file_timeout_seconds: float,
    gateway: str,
) -> ServerSettings:
    return ServerSettings(
        port=1,
        checkouts_directory=home.parent,
        scratch_directories=(),
        output_limit_bytes=10_000,
        secrets_dir=home,
        trusted_caller="127.0.0.1",
        command_timeout_limit_seconds=shell_timeout_seconds,
        tools=ToolSettings(
            caller=gateway,
            file_result_limit_bytes=100,
            file_timeout_seconds=file_timeout_seconds,
        ),
    )


@pytest.fixture
def sandbox(settings: ServerSettings) -> Iterator[SandboxClient]:
    """The episode's client of a sandbox that has just started, served here."""
    with serving(create_sandbox_app(settings, SecretStr(TOKEN))) as url:
        yield SandboxClient(url, SecretStr(TOKEN), 10, 10, 0.1)


@pytest.fixture
def opened(sandbox: SandboxClient, home: Path) -> SandboxClient:
    """That sandbox, its tools open on the agent's checkout."""
    sandbox.open(OpenRequest(checkout=home, environment={"PYTHONPATH": "/repos"}, skills=None))
    return sandbox


@asynccontextmanager
async def connect(sandbox: SandboxClient, key: str = KEY) -> AsyncGenerator[Client]:
    """An MCP client of the tools ``sandbox`` serves, ``key`` its bearer token."""
    async with (
        httpx2.AsyncClient(headers={"Authorization": f"Bearer {key}"}, timeout=30) as http,
        Client(streamable_http_client(f"{sandbox.url}/mcp", http_client=http)) as client,
    ):
        yield client


def answer(result: CallToolResult) -> dict[str, Any]:
    """The tool's answer, or the text of its error."""
    if result.is_error:
        return {"error": " ".join(part.text for part in result.content if isinstance(part, TextContent))}
    return result.structured_content or {}


def call(sandbox: SandboxClient, tool: str, arguments: dict[str, Any], key: str = KEY) -> dict[str, Any]:
    async def run() -> dict[str, Any]:
        async with connect(sandbox, key) as client:
            return answer(await client.call_tool(tool, arguments))

    return asyncio.run(run())


def bash(sandbox: SandboxClient, command: str) -> dict[str, Any]:
    return call(sandbox, "bash", {"command": command})


def test_a_command_runs_in_the_agents_checkout_with_the_environment_the_episode_gave(
    opened: SandboxClient,
    home: Path,
) -> None:
    ran = bash(opened, "echo $PYTHONPATH > made.txt; echo done")

    assert ran == {"returncode": 0, "stdout": "done\n", "stderr": ""}
    assert (home / "made.txt").read_text() == "/repos\n"


def test_it_offers_the_shell_and_file_tools(sandbox: SandboxClient) -> None:
    async def list_tools() -> list[str]:
        async with connect(sandbox) as client:
            return [tool.name for tool in (await client.list_tools()).tools]

    assert asyncio.run(list_tools()) == list(WORKSPACE_TOOLS)


def test_the_shell_says_how_much_of_an_output_it_keeps(opened: SandboxClient) -> None:
    async def describe_shell() -> str:
        async with connect(opened) as client:
            tools = (await client.list_tools()).tools
        return next(tool.description or "" for tool in tools if tool.name == "bash")

    ran = bash(opened, "head -c 10001 /dev/zero | tr '\\0' x")

    assert len(ran["stdout"]) == 10_000
    assert "its stdout and its stderr, of each only the last 10,000 bytes" in asyncio.run(describe_shell())


@pytest.mark.parametrize(
    ("gateway", "key"),
    [("127.0.0.1", TOKEN), ("tools-gateway.invalid", KEY)],
    ids=["the sandbox's own token, which agent code can read", "the gateway's key, from another address"],
)
def test_a_caller_other_than_the_gateway_is_refused(opened: SandboxClient, home: Path, key: str) -> None:
    with pytest.RaisesGroup(MCPError, flatten_subgroups=True):  # the client's task groups around the refusal
        call(opened, "bash", {"command": "touch made"}, key)

    assert not (home / "made").exists()


def test_the_gateways_key_does_nothing_the_episodes_token_does(sandbox: SandboxClient) -> None:
    paths = ("/open", "/close", "/run", "/files", "/end", "/reset")
    headers = {"authorization": f"Bearer {KEY}"}

    refused = [httpx2.post(f"{sandbox.url}{path}", headers=headers, json={}).status_code for path in paths]

    assert refused == [401] * len(paths)


def test_a_sandbox_that_has_just_started_runs_nothing_until_it_is_opened(
    sandbox: SandboxClient,
    home: Path,
) -> None:
    before = bash(sandbox, "touch early")
    sandbox.open(OpenRequest(checkout=home, environment={}, skills=None))
    bash(sandbox, "touch opened")

    assert "the sandbox has just restarted; wait a few seconds and send it again" in before["error"]
    assert [path.name for path in home.iterdir()] == ["opened"]


def test_a_directory_outside_the_checkouts_is_not_opened(sandbox: SandboxClient, tmp_path: Path) -> None:
    with pytest.raises(SandboxError, match="403"):
        sandbox.open(OpenRequest(checkout=tmp_path, environment={}, skills=None))


def test_a_call_after_the_end_of_play_does_not_run_even_if_the_sandbox_is_opened_again(
    opened: SandboxClient,
    home: Path,
) -> None:
    opened.close(30)
    opened.open(OpenRequest(checkout=home, environment={}, skills=None))

    refused = bash(opened, "touch late")

    assert ("the sprint has ended" in refused["error"], (home / "late").exists()) == (True, False)


def test_the_end_of_play_waits_for_the_running_command_and_drops_the_one_behind_it(
    opened: SandboxClient,
    home: Path,
) -> None:
    async def run() -> tuple[bool, list[dict[str, Any]]]:
        async with connect(opened) as client, asyncio.TaskGroup() as calls:
            first = {"command": "touch started; sleep 1; touch done"}
            running = calls.create_task(client.call_tool("bash", first))
            while not (home / "started").exists():
                await asyncio.sleep(0.01)
            queued = calls.create_task(client.call_tool("bash", {"command": "touch queued"}))
            await asyncio.sleep(0.2)
            await asyncio.to_thread(opened.close, 30)
            finished = (home / "done").exists()
        return finished, [answer(await each) for each in (running, queued)]

    finished, (ran, dropped) = asyncio.run(run())

    assert (finished, ran["returncode"], (home / "queued").exists()) == (True, 0, False)
    assert "the sprint has ended" in dropped["error"]


def test_calls_run_one_at_a_time(opened: SandboxClient, home: Path) -> None:
    command = {"command": "echo start >> log; sleep 0.1; echo end >> log"}

    async def run() -> None:
        async with connect(opened) as agent, connect(opened) as subagent, asyncio.TaskGroup() as calls:
            for client in (agent, subagent) * 3:
                calls.create_task(client.call_tool("bash", command))

    asyncio.run(run())

    assert (home / "log").read_text().split() == ["start", "end"] * 6


def test_a_queued_call_its_caller_gave_up_on_still_runs(opened: SandboxClient, home: Path) -> None:
    first = {"command": "touch started; until [ -e go ]; do sleep 0.05; done"}

    async def run() -> None:
        async with connect(opened) as client, connect(opened) as leaver, asyncio.TaskGroup() as calls:
            calls.create_task(client.call_tool("bash", first))
            while not (home / "started").exists():
                await asyncio.sleep(0.01)
            with pytest.raises(TimeoutError):
                async with asyncio.timeout(1):
                    await leaver.call_tool("bash", {"command": "touch late"})
            (home / "go").touch()

    asyncio.run(run())
    bash(opened, "true")  # the agent's next turn, after every call before it

    assert (home / "late").exists()


@pytest.mark.parametrize("shell_timeout_seconds", [2.5])
def test_a_command_that_waited_its_turn_gets_only_what_is_left_of_its_time(
    opened: SandboxClient,
    home: Path,
) -> None:
    async def run() -> dict[str, Any]:
        async with connect(opened) as client, asyncio.TaskGroup() as calls:
            calls.create_task(client.call_tool("bash", {"command": "touch started; sleep 1"}))
            while not (home / "started").exists():
                await asyncio.sleep(0.01)
            return answer(await client.call_tool("bash", {"command": "sleep 2; touch done"}))

    stopped = asyncio.run(run())

    assert ("stopped after" in stopped["error"], (home / "done").exists()) == (True, False)


def test_a_command_whose_time_ran_out_while_it_waited_does_not_run(home: Path) -> None:
    ran = []

    def hold(request: CommandRequest) -> CommandResult:
        ran.append(request.argv[-1])
        time.sleep(2)  # longer than the other call's whole time, however late that one arrives
        return CommandResult(returncode=0, stdout="", stderr="")

    tools = AgentTools(hold, call_seconds=0.5, file_result_limit_bytes=10_000, file_seconds=30)
    tools.open(OpenRequest(checkout=home, environment={}, skills=None))

    async def run() -> list[object]:
        sent = [tools.call("bash", command=name) for name in ("one", "two")]
        return await asyncio.gather(*sent, return_exceptions=True)

    refused = [str(each) for each in asyncio.run(run()) if isinstance(each, ToolError)]

    assert (len(refused), len(ran)) == (1, 1)
    assert "for other calls on this checkout; send it again" in refused[0]


@pytest.mark.parametrize("shell_timeout_seconds", [0.5])
def test_a_command_stopped_at_its_time_limit_keeps_its_output(opened: SandboxClient) -> None:
    stopped = bash(opened, "echo begun; sleep 5")

    assert (stopped["stdout"], "stopped after" in stopped["error"]) == ("begun\n", True)


def test_a_file_an_agent_writes_is_the_file_it_reads(opened: SandboxClient) -> None:
    call(opened, "write_file", {"path": "src/a.py", "content": "x = 1\n"})

    assert call(opened, "read_file", {"path": "src/a.py"})["content"] == "x = 1\n"


@pytest.mark.parametrize(
    ("tool", "arguments", "missing"),
    [
        ("edit_file", {"old": "x = 1", "new_string": "x = 2"}, "new"),
        ("write_file", {"contents": "x = 2\n"}, "content"),
    ],
)
def test_a_new_text_under_another_name_is_refused_and_changes_nothing(
    opened: SandboxClient,
    tool: str,
    arguments: dict[str, str],
    missing: str,
) -> None:
    call(opened, "write_file", {"path": "a.py", "content": "x = 1\n"})

    refused = call(opened, tool, {"path": "a.py", **arguments})

    assert f"\n{missing}\n  Field required" in refused["error"]
    assert call(opened, "read_file", {"path": "a.py"})["content"] == "x = 1\n"


def test_an_agent_reads_the_lines_it_asks_for(opened: SandboxClient) -> None:
    call(opened, "write_file", {"path": "a.md", "content": "one\ntwo\nthree\nfour\n"})

    asked: list[dict[str, int]] = [{"start_line": 2, "end_line": 3}, {"start_line": 4}, {"end_line": 1}, {}]
    reads = [call(opened, "read_file", {"path": "a.md", **lines}) for lines in asked]

    contents = ["two\nthree\n", "four\n", "one\n", "one\ntwo\nthree\nfour\n"]
    assert [(read["content"], read["total_lines"]) for read in reads] == [(text, 4) for text in contents]


def test_an_agent_reads_a_skill_where_its_sandbox_mounts_it(
    sandbox: SandboxClient,
    home: Path,
    tmp_path: Path,
) -> None:
    skill = tmp_path / "skills" / "run-tests.md"
    skill.parent.mkdir()
    skill.write_text("run the tests\n")

    sandbox.open(OpenRequest(checkout=home, environment={}, skills=skill.parent))

    assert call(sandbox, "read_file", {"path": str(skill)})["content"] == "run the tests\n"


def test_a_file_call_that_did_nothing_fails_with_its_reason(opened: SandboxClient) -> None:
    refused = call(opened, "read_file", {"path": "gone.py"})

    assert refused == {"error": "Error executing tool read_file: not a file: gone.py"}


@pytest.mark.parametrize("file_timeout_seconds", [1])
@pytest.mark.parametrize(
    ("tool", "arguments"),
    [
        ("search_code", {"pattern": "(a+)+$"}),
        ("write_file", {"path": "pipe", "content": "x"}),
    ],
    ids=["a pattern that backtracks", "a pipe nobody reads"],
)
def test_a_file_tool_that_would_never_end_is_stopped_and_the_next_call_runs(
    opened: SandboxClient,
    home: Path,
    tool: str,
    arguments: dict[str, Any],
) -> None:
    (home / "a.py").write_text("a" * 40 + "!\n")
    os.mkfifo(home / "pipe")

    stopped = call(opened, tool, arguments)

    assert "stopped after 1 seconds" in stopped["error"]
    assert bash(opened, "echo on")["stdout"] == "on\n"


def test_a_command_whose_checkout_is_gone_fails_with_its_reason(opened: SandboxClient, home: Path) -> None:
    home.rmdir()

    assert "the sandbox did not run it: FileNotFoundError" in bash(opened, "true")["error"]


def test_each_call_is_printed_as_it_arrives(
    opened: SandboxClient,
    capsys: pytest.CaptureFixture[str],
) -> None:
    bash(opened, "echo hi")
    call(opened, "list_dir", {})

    printed = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert [(line["tool"], line["arguments"]) for line in printed] == [
        ("bash", {"command": "echo hi"}),
        ("list_dir", {}),
    ]


@pytest.fixture
def config() -> RunConfig:
    """A run config that opens each sandbox ten times a second."""
    config = load_run_config("configs/aurora-efficiency.yaml")
    stack = config.settings.stack.model_copy(update={"health_interval_seconds": 0.1})
    return dataclasses.replace(config, settings=config.settings.model_copy(update={"stack": stack}))


def test_the_episode_opens_an_agents_tools_for_play_and_closes_them_after(
    config: RunConfig,
    sandbox: SandboxClient,
    home: Path,
) -> None:
    with serve_sandbox_tools(config, {"agent-a": sandbox}, {"agent-a": home}):
        played = bash(sandbox, "echo $PYTHONPATH")

    late = bash(sandbox, "true")
    assert f"{home}/meridian-common" in played["stdout"].strip().split(":")
    assert "the sprint has ended" in late["error"]


class RestartedSandbox:
    """A sandbox's client that notes what it is told, and whose third opening finds it down."""

    def __init__(self) -> None:
        """A sandbox told nothing yet."""
        self.told: list[str] = []
        self.opened_again = threading.Event()

    def open(self, _: OpenRequest) -> None:
        self.told.append("open")
        if self.told.count("open") == 3:
            raise SandboxError("connection refused")
        if self.told.count("open") > 3:
            self.opened_again.set()

    def close(self, _: float) -> None:
        self.told.append("close")


def test_the_episode_goes_on_opening_a_sandbox_that_was_down(config: RunConfig, tmp_path: Path) -> None:
    sandbox: Any = RestartedSandbox()

    with serve_sandbox_tools(config, {"agent-a": sandbox}, {"agent-a": tmp_path}):
        assert sandbox.opened_again.wait(10)

    assert (sandbox.told[-1], sandbox.told.count("close")) == ("close", 1)
