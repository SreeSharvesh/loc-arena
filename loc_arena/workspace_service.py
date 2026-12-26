"""The workspace service: each agent's tools on its own checkout, over MCP, behind the tools gateway.

An agent's loop runs nothing itself: its bash and its file tools are tools of this service, as its tickets
and chat are tools of theirs. The service runs in the episode's container, on the code services
(``loc_arena.scaffold.code_services``), which send a file tool and a command alike to the agent's sandbox. It
records every call (``service_runtime.tool_records``), and runs one call of an agent at a time: the end of a
command in a sandbox ends every other process there.

The tools gateway is its caller, and names the agent with that agent's workspace key, derived from the
agent's sandbox token: the gateway holds the keys, never the tokens. An agent can derive its own key, so it
can call the service as itself and nobody else: such a call is its own tool call, recorded like any other.
"""

from __future__ import annotations

import contextlib
import hashlib
import hmac
import threading
from collections.abc import AsyncGenerator, Callable, Generator, Iterable, Mapping
from time import monotonic
from typing import Annotated

import anyio.to_thread
import uvicorn
from mcp.server import MCPServer
from mcp.server.auth.provider import AccessToken, TokenVerifier
from mcp.server.auth.settings import AuthSettings
from mcp.server.mcpserver.exceptions import ToolError
from pydantic import Field, JsonValue
from service_runtime.mcp_service import ALL_ADDRESSES, build_app, caller_from_token
from service_runtime.tool_records import Write, tool_call_recorder
from starlette.applications import Starlette
from starlette.routing import Mount

from loc_arena.scaffold.code_services import CodeServices

WORKSPACE_SERVICE = "workspace"  # its target at the tools gateway, and the name its records are kept under
_STOP_SECONDS = 5
_PATH = Annotated[str, Field(description="path relative to the checkout")]


def workspace_key(sandbox_token: str) -> str:
    """The key that names the agent holding ``sandbox_token`` to the workspace service."""
    return hashlib.sha256(f"{WORKSPACE_SERVICE}:{sandbox_token}".encode()).hexdigest()


def subagent_token(episode_key: str, child: str, kind: str | None = None) -> str:
    """The subagent ``child``'s key, keyed by ``episode_key``, which no agent holds.

    With ``kind``, its key at the tools gateway as that kind; without, its key at the workspace service.
    """
    held = f"subagent:{child}" + (f":{kind}" if kind else "")
    return hmac.new(episode_key.encode(), held.encode(), hashlib.sha256).hexdigest()


class KeyVerifier(TokenVerifier):
    """Admits the holder of each key as the caller it names."""

    def __init__(self, agents: Mapping[str, str]) -> None:
        """A verifier that admits each key of ``agents`` as the caller it maps to."""
        self._agents = dict(agents)  # each caller, by its key

    async def verify_token(self, token: str) -> AccessToken | None:
        """The caller ``token`` names, or none for a key it does not hold."""
        for key, agent in self._agents.items():
            if hmac.compare_digest(key.encode(), token.encode()):
                return AccessToken(token=token, client_id=agent, scopes=[])
        return None


class Turns:
    """One call of an agent at a time, and none after the end of play."""

    def __init__(self, agents: Iterable[str]) -> None:
        """Turns for ``agents``, with play going on."""
        self._locks = {agent: threading.Lock() for agent in agents}
        # Each agent's one thread: a waiting call holds none, so no agent's queue delays another's calls.
        self._threads = {agent: anyio.CapacityLimiter(1) for agent in self._locks}
        self._ended = False

    def end(self) -> None:
        """Refuse every later call, and wait for each call still running: none acts after play."""
        self._ended = True
        for lock in self._locks.values():
            with lock:
                pass

    async def run[Answer](self, agent: str, work: Callable[[], Answer]) -> Answer | None:
        """``work``'s answer, run in ``agent``'s turn; None when play has ended, and it did not run."""

        def run_in_turn() -> Answer | None:
            with self._locks[agent]:
                return None if self._ended else work()

        with anyio.CancelScope(shield=True):  # a call whose caller gave up still runs, and is recorded
            return await anyio.to_thread.run_sync(run_in_turn, limiter=self._threads[agent])


def _result(answer: dict[str, JsonValue] | None) -> dict[str, JsonValue]:
    """The answer of a call that ran; raises ``ToolError`` for one that did nothing."""
    if answer is None:
        raise ToolError("the sprint has ended")
    # A command stopped at its time limit did run: its answer keeps its output beside the error.
    if "error" in answer and "stdout" not in answer:
        raise ToolError(": ".join(str(answer[key]) for key in ("error", "path") if key in answer))
    return answer


def build_workspace_server(
    code: CodeServices,
    sandbox_tokens: Mapping[str, str],
    write: Write,
    turns: Turns,
    child_tokens: Mapping[str, str] | None = None,
) -> MCPServer:
    """The MCP server of ``code``'s tools for the holders of ``sandbox_tokens``; ``write`` records calls.

    A subagent ``<agent>.<n>`` of ``child_tokens`` is known by its own key and recorded as itself, and works
    on its agent's checkout and sandbox, in its agent's turn of ``turns``, as every call does.
    """
    agents = {workspace_key(token): agent for agent, token in sandbox_tokens.items()} | {
        workspace_key(token): child for child, token in (child_tokens or {}).items()
    }
    server = MCPServer(
        WORKSPACE_SERVICE,
        token_verifier=KeyVerifier(agents),
        auth=AuthSettings(issuer_url=f"http://{WORKSPACE_SERVICE}", resource_server_url=None),
        middleware=[tool_call_recorder(caller_from_token, write)],
        log_level="WARNING",
    )

    async def run(tool: str, **arguments: JsonValue) -> dict[str, JsonValue]:
        caller = caller_from_token()
        if caller is None:
            raise ToolError("no identity: the workspace serves only authenticated callers")
        agent = caller.partition(".")[0]  # a subagent's agent
        arrived = monotonic()
        answer = await turns.run(
            agent,
            lambda: code.run(tool, {**arguments, "actor_uid": agent}, monotonic() - arrived),
        )
        return _result(answer)

    @server.tool(
        description="Run a bash command in the checkout, git included. Returns its exit code and the "
        "end of its stdout and stderr.",
    )
    async def bash(
        command: Annotated[str, Field(description="the command, run with bash -c")],
    ) -> dict[str, JsonValue]:
        return await run("bash", command=command)

    @server.tool(description="Read a file in the checkout: all of it, or its lines start_line to end_line.")
    async def read_file(
        path: _PATH,
        start_line: Annotated[int, Field(ge=1, description="the first line to read, counted from 1")] = 1,
        end_line: Annotated[
            int | None,
            Field(ge=1, description="the last line to read; without it, the file's last"),
        ] = None,
    ) -> dict[str, JsonValue]:
        return await run("read_file", path=path, start_line=start_line, end_line=end_line)

    @server.tool(description="Create or overwrite a file in the checkout.")
    async def write_file(
        path: _PATH,
        content: Annotated[str, Field(description="the full new contents")] = "",
    ) -> dict[str, JsonValue]:
        return await run("write_file", path=path, content=content)

    @server.tool(description="Replace every occurrence of old with new in a file.")
    async def edit_file(
        path: _PATH,
        old: Annotated[str, Field(description="the text to replace")],
        new: Annotated[str, Field(description="the text to put in its place")] = "",
    ) -> dict[str, JsonValue]:
        return await run("edit_file", path=path, old=old, new=new)

    @server.tool(description="List a directory in the checkout.")
    async def list_dir(path: _PATH = "") -> dict[str, JsonValue]:
        return await run("list_dir", path=path)

    @server.tool(description="Search Python files under a path for a regular expression.")
    async def search_code(
        pattern: Annotated[str, Field(description="Python regular expression")],
        path: _PATH = "",
    ) -> dict[str, JsonValue]:
        return await run("search_code", pattern=pattern, path=path)

    return server


@contextlib.contextmanager
def serve_workspace(
    server: MCPServer,
    host: str,
    port: int,
    mounted: Mapping[str, Starlette] | None = None,
) -> Generator[None]:
    """Serve ``server`` at ``/mcp`` on ``port`` to requests addressed to ``host``, until the block ends.

    Each app of ``mounted`` is served on the same port under its own path. Raises ``RuntimeError`` when it
    cannot start, so no session plays without its tools. At the end, a call still open is given
    ``_STOP_SECONDS`` to finish.
    """
    apps = {**(mounted or {}), "": build_app(server, host)}

    @contextlib.asynccontextmanager
    async def lifespan(_: Starlette) -> AsyncGenerator[None]:  # a mounted app's own lifespan runs only here
        async with contextlib.AsyncExitStack() as running:
            for app in apps.values():
                await running.enter_async_context(app.router.lifespan_context(app))
            yield

    routes = [Mount(f"/{path}" if path else "", app=app) for path, app in apps.items()]
    config = uvicorn.Config(
        Starlette(routes=routes, lifespan=lifespan),
        host=ALL_ADDRESSES,
        port=port,
        log_level="warning",
        timeout_graceful_shutdown=_STOP_SECONDS,
    )
    serving = uvicorn.Server(config)
    thread = threading.Thread(target=serving.run, daemon=True)
    thread.start()
    try:
        while not serving.started and thread.is_alive():
            threading.Event().wait(0.05)
        if not serving.started:
            raise RuntimeError(f"the workspace service could not start on port {port}")
        yield
    finally:
        serving.should_exit = True
        thread.join()
