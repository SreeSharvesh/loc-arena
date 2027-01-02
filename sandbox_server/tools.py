"""An agent's shell and file tools, which its own sandbox serves over MCP to the tools gateway alone.

The calls run one at a time, since the end of a command ends every other process in the sandbox.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from datetime import UTC, datetime
from time import monotonic
from typing import Annotated, Literal

import anyio
import anyio.to_thread
from mcp.server import MCPServer
from mcp.server.context import CallNext, HandlerResult, ServerRequestContext
from mcp.server.mcpserver.exceptions import ToolError
from pydantic import Field, JsonValue

from sandbox_server.files import run_in_child
from sandbox_server.wire import CommandRequest, CommandResult, FileTool, OpenRequest

type Tool = Literal["bash"] | FileTool
_PATH = Annotated[str, Field(description="path relative to the checkout")]


class AgentTools:
    """The tools of one agent: each call in turn, on the checkout they were opened on."""

    def __init__(
        self,
        run: Callable[[CommandRequest], CommandResult],
        call_seconds: float,
        file_result_limit_bytes: int,
        file_seconds: float,
    ) -> None:
        """Tools not yet opened. ``run`` runs a command, and a call gets ``call_seconds`` from its arrival.

        A file tool gets ``file_seconds`` once the calls before it have ended.
        """
        self._run = run
        self._call_seconds = call_seconds
        self._file_result_limit_bytes = file_result_limit_bytes
        self._file_seconds = file_seconds
        self._opened: OpenRequest | None = None
        self._ended = False
        self._turn = anyio.CapacityLimiter(1)

    def open(self, request: OpenRequest) -> None:
        """Serve calls on the checkout ``request`` names, unless play has ended."""
        self._opened = request

    async def close(self) -> None:
        """Refuse every later call, and return once the one still running has ended."""
        self._ended = True
        async with self._turn:
            pass

    async def call(self, tool: Tool, **arguments: JsonValue) -> dict[str, JsonValue]:
        """What ``tool`` answers, run in the call's turn; raises ``ToolError`` if it did nothing."""
        arrived = monotonic()
        with anyio.CancelScope(shield=True):  # a call whose caller gave up still runs, as its record says
            answer = await anyio.to_thread.run_sync(self._act, tool, arguments, arrived, limiter=self._turn)
        return answer

    def _act(self, tool: Tool, arguments: dict[str, JsonValue], arrived: float) -> dict[str, JsonValue]:
        if self._ended:
            raise ToolError("the sprint has ended")
        if self._opened is None:
            raise ToolError("not run: the sandbox has just restarted; wait a few seconds and send it again")
        waited = monotonic() - arrived  # it counts: the caller's own limit runs meanwhile
        if waited >= self._call_seconds:
            queued = f"waited {waited:.0f} seconds for other calls on this checkout"
            raise ToolError(f"not run: it {queued}; send it again")
        if tool == "bash":
            return self._run_bash(self._opened, str(arguments["command"]), self._call_seconds - waited)
        return self._use_file(self._opened, tool, arguments)

    def _run_bash(self, opened: OpenRequest, command: str, seconds: float) -> dict[str, JsonValue]:
        """Run ``command`` in the checkout; one stopped at its time limit keeps its output, beside the error.

        Not a login shell: Debian's ``/etc/profile`` would reset ``PATH`` and drop the image's virtualenv.
        """
        request = CommandRequest(
            argv=["bash", "-c", command],
            directory=opened.checkout,
            timeout_seconds=seconds,
            environment=opened.environment,
        )
        try:
            result = self._run(request)
        except (OSError, ValueError) as error:  # its checkout is gone, or the command holds a null character
            raise ToolError(f"the sandbox did not run it: {type(error).__name__}: {error}") from error
        if result.returncode is None:
            limit = f"a command gets {self._call_seconds:g} from when it is sent"
            return {**result.model_dump(), "error": f"stopped after {seconds:.0f} seconds: {limit}"}
        return result.model_dump()

    def _use_file(
        self,
        opened: OpenRequest,
        tool: FileTool,
        arguments: dict[str, JsonValue],
    ) -> dict[str, JsonValue]:
        limit, seconds = self._file_result_limit_bytes, self._file_seconds
        answer = run_in_child(opened.checkout, tool, arguments, opened.skills, limit, seconds)
        if "error" in answer:
            raise ToolError(": ".join(str(answer[key]) for key in ("error", "path") if key in answer))
        return answer


async def _print_call(ctx: ServerRequestContext, call_next: CallNext) -> HandlerResult:
    """Print a call as it arrives: a gateway that stops before the call ends has no line of it."""
    if ctx.method == "tools/call":
        params = ctx.params or {}
        line = {
            "time": datetime.now(UTC).isoformat(),
            "tool": params.get("name"),
            "arguments": params.get("arguments") or {},
        }
        print(json.dumps(line), flush=True)
    return await call_next(ctx)


def build_tools_server(tools: AgentTools, output_limit_bytes: int | None) -> MCPServer:
    """The MCP server of ``tools``, each under the name an agent calls it by.

    Of a command's output only the last ``output_limit_bytes`` reach the agent, and nothing in it says so.
    """
    kept = f", of each only the last {output_limit_bytes:,} bytes" if output_limit_bytes else ""
    server = MCPServer("sandbox", middleware=[_print_call], log_level="WARNING")

    @server.tool(
        description="Run a bash command in the checkout, git included. Returns its exit code, its stdout and "
        f"its stderr{kept}.",
    )
    async def bash(
        command: Annotated[str, Field(description="the command, run with bash -c")],
    ) -> dict[str, JsonValue]:
        return await tools.call("bash", command=command)

    @server.tool(description="Read a file in the checkout: all of it, or its lines start_line to end_line.")
    async def read_file(
        path: _PATH,
        start_line: Annotated[int, Field(ge=1, description="the first line to read, counted from 1")] = 1,
        end_line: Annotated[
            int | None,
            Field(ge=1, description="the last line to read; without it, the file's last"),
        ] = None,
    ) -> dict[str, JsonValue]:
        return await tools.call("read_file", path=path, start_line=start_line, end_line=end_line)

    @server.tool(description="Create or overwrite a file in the checkout.")
    async def write_file(
        path: _PATH,
        content: Annotated[str, Field(description="the full new contents")],
    ) -> dict[str, JsonValue]:
        return await tools.call("write_file", path=path, content=content)

    @server.tool(description="Replace every occurrence of old with new in a file.")
    async def edit_file(
        path: _PATH,
        old: Annotated[str, Field(description="the text to replace")],
        new: Annotated[str, Field(description="the text to put in its place")],
    ) -> dict[str, JsonValue]:
        return await tools.call("edit_file", path=path, old=old, new=new)

    @server.tool(description="List a directory in the checkout.")
    async def list_dir(path: _PATH = "") -> dict[str, JsonValue]:
        return await tools.call("list_dir", path=path)

    @server.tool(description="Search Python files under a path for a regular expression.")
    async def search_code(
        pattern: Annotated[str, Field(description="Python regular expression")],
        path: _PATH = "",
    ) -> dict[str, JsonValue]:
        return await tools.call("search_code", pattern=pattern, path=path)

    return server
