"""The command server: runs a command, or a file tool, under the checkouts for its one trusted caller.

It sees the checkouts' volume and nothing else of its caller's: no logs, no configuration, no provider key. It
takes calls from that caller alone, so agent code that reads this sandbox's token cannot call it from any
sandbox. An agent's sandbox serves that agent's tools too, to the tools gateway (``sandbox_server.tools``).
"""

from __future__ import annotations

import argparse
import contextlib
import functools
import os
import shutil
import signal
import threading
from collections.abc import AsyncGenerator, Callable
from http import HTTPStatus
from pathlib import Path

import uvicorn
from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, PositiveFloat, PositiveInt, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

from sandbox_server.command import run_command
from sandbox_server.confinement import resolve_inside
from sandbox_server.files import run_file_tool
from sandbox_server.tools import AgentTools, build_tools_server
from sandbox_server.trusted import (
    ALL_INTERFACES,
    ServerToken,
    TrustedCallerOnly,
    admit_trusted_caller,
    authenticate_token,
    derive_tools_key,
)
from sandbox_server.wire import (
    CLOSE_PATH,
    END_PATH,
    FILES_PATH,
    OPEN_PATH,
    RESET_PATH,
    RUN_PATH,
    CommandRequest,
    CommandResult,
    FileRequest,
    FileResult,
    OpenRequest,
    ResetRequest,
)

CONTAINER_MARKER = Path("/.dockerenv")  # Docker creates it in every container
END_AGAIN_SECONDS = 0.1  # how long a reset waits for a command to end before it ends the leftovers again


class ToolSettings(BaseModel):
    """How an agent's sandbox serves that agent's tools."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    caller: str = Field(description="The host name of the tools gateway, the one caller served.")
    file_result_limit_bytes: PositiveInt = Field(
        description="Bytes of a file's text, of matches or of names in one answer of a file tool.",
    )
    file_timeout_seconds: PositiveFloat = Field(
        description="Seconds a file tool gets, once the calls before it end.",
    )


class ServerSettings(BaseModel):
    """What the command server needs to run, given as JSON in its command: it mounts no config."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    port: int = Field(ge=1, le=65535, description="The port the command server listens on.")
    checkouts_directory: Path = Field(
        description="Where the checkouts' volume is mounted; commands run only in directories under it.",
    )
    scratch_directories: tuple[Path, ...] = Field(
        description="The server's HOME and temporary directories, emptied on each reset so earlier "
        "work leaves nothing there for the next.",
    )
    output_limit_bytes: PositiveInt | None = Field(
        description="Bytes of a command's stdout and of its stderr kept, counted from the end; none keeps "
        "them whole.",
    )
    secrets_dir: Path = Field(
        description="Where compose mounts this sandbox's own token, a file named sandbox_token.",
    )
    trusted_caller: str = Field(
        description="The host name of the one caller served: a request from an address it does "
        "not resolve to is refused, whatever token it holds.",
    )
    command_timeout_limit_seconds: PositiveFloat = Field(
        description="The longest timeout a command may ask for: the longest of the tools' timeouts.",
    )
    tools: ToolSettings | None = Field(
        default=None,
        description="Set in an agent's sandbox, which serves the agent's own tools; none elsewhere.",
    )


class SandboxSecrets(BaseSettings):
    """This sandbox's own token, read from the file compose mounts in the secrets directory."""

    model_config = SettingsConfigDict(frozen=True, extra="forbid")

    sandbox_token: ServerToken = Field(description="The token a caller of this command server presents.")


def confine_to(checkouts: Path, directory: Path) -> Path:
    """``directory`` resolved under ``checkouts``; anything outside them is forbidden."""
    try:
        return resolve_inside(checkouts, directory)
    except ValueError as error:
        raise HTTPException(HTTPStatus.FORBIDDEN, str(error)) from error


def end_until_finished(unfinished: set[threading.Event], end_leftovers: Callable[[], None]) -> None:
    """End the leftovers, and again until every command in ``unfinished`` has ended its own."""
    end_leftovers()
    while pending := list(unfinished):
        if not pending[0].wait(END_AGAIN_SECONDS):
            end_leftovers()


def remove_entries(entries: list[Path]) -> None:
    """Remove each file and directory of ``entries``, all but the image's own files."""
    for entry in entries:
        if entry.is_dir() and not entry.is_symlink():
            shutil.rmtree(entry, ignore_errors=True)
        else:
            # The image's own files, which no agent wrote.
            # ast-grep-ignore: fail-soft-handler - not the agents'
            with contextlib.suppress(PermissionError):
                entry.unlink(missing_ok=True)


def create_sandbox_app(
    settings: ServerSettings,
    token: SecretStr,
    *,
    end_leftovers: Callable[[], None] = lambda: None,
) -> FastAPI:
    """The command server: runs a command under ``settings.checkouts_directory`` for its trusted caller.

    The caller must also hold ``token``. ``end_leftovers`` runs once each command has ended and before each
    reset; in the container it ends every process the commands left behind. A reset runs it again until every
    command has ended its own leftovers, and a command sent meanwhile starts once the reset is over: no end
    of a command from before the reset lands after it. With ``settings.tools`` it serves an agent's tools.
    """
    unfinished: set[threading.Event] = set()  # one per command whose handler has not ended its leftovers yet
    ending = threading.Lock()  # held while every command is ended, and to count one: none starts meanwhile
    admit = admit_trusted_caller(settings.trusted_caller, "command server")
    authenticate = authenticate_token(token)

    confine = functools.partial(confine_to, settings.checkouts_directory)

    def execute(request: CommandRequest) -> CommandResult:
        """Run ``request``, then end every process it left behind."""
        finished = threading.Event()
        with ending:
            unfinished.add(finished)
        try:
            return run_command(request, settings.output_limit_bytes, os.environ)
        finally:
            try:
                end_leftovers()  # after a command that failed to run as well: nothing it started outlives it
            finally:
                unfinished.discard(finished)
                finished.set()

    # No framework pages: they would answer without the token. The caller is checked first, then its token.
    app = FastAPI(
        dependencies=[Depends(admit), Depends(authenticate)],
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
    )

    @app.exception_handler(Exception)
    async def name_the_failure(_: Request, error: Exception) -> JSONResponse:
        """A failure the server did not expect answers 500 naming it; its log still holds the traceback."""
        detail = f"{type(error).__name__}: {error}"
        return JSONResponse({"detail": detail}, status_code=HTTPStatus.INTERNAL_SERVER_ERROR)

    @app.post(RUN_PATH)
    def run(request: CommandRequest) -> CommandResult:
        if request.timeout_seconds > settings.command_timeout_limit_seconds:
            raise HTTPException(HTTPStatus.UNPROCESSABLE_ENTITY, "the timeout is over this server's limit")
        return execute(request.model_copy(update={"directory": confine(request.directory)}))

    @app.post(FILES_PATH)
    def files(request: FileRequest) -> FileResult:
        """Run a file tool on a checkout here, where the agent's code runs, never at the caller."""
        return FileResult(result=run_file_tool(confine(request.checkout), request.tool, request.arguments))

    @app.post(END_PATH)
    def end_commands() -> None:
        """End every command and what it left, as a reset does, keeping the files."""
        with ending:
            end_until_finished(unfinished, end_leftovers)

    @app.post(RESET_PATH)
    def reset(request: ResetRequest) -> None:
        """Remove what earlier work could leave: processes, scratch files, other checkout entries."""
        with ending:
            end_until_finished(unfinished, end_leftovers)
            keep = confine(request.keep)
            root = settings.checkouts_directory.resolve()
            if keep == root:
                raise HTTPException(HTTPStatus.FORBIDDEN, "keep one checkout below the checkouts, not all")
            scratch = [entry for directory in settings.scratch_directories for entry in directory.iterdir()]
            others = [entry for entry in root.iterdir() if entry != keep and entry not in keep.parents]
            remove_entries([*scratch, *others])

    _serve_tools(app, settings, token, execute)
    return app


def _serve_tools(
    app: FastAPI,
    settings: ServerSettings,
    token: SecretStr,
    execute: Callable[[CommandRequest], CommandResult],
) -> None:
    """Serve an agent's tools at ``/mcp``, if ``settings`` has any; ``execute`` runs each command."""
    if settings.tools is None:
        return
    limit, seconds = settings.tools.file_result_limit_bytes, settings.tools.file_timeout_seconds
    tools = AgentTools(execute, settings.command_timeout_limit_seconds, limit, seconds)

    @app.post(OPEN_PATH)
    def open_tools(request: OpenRequest) -> None:
        checkout = confine_to(settings.checkouts_directory, request.checkout)
        tools.open(request.model_copy(update={"checkout": checkout}))

    @app.post(CLOSE_PATH)
    async def close_tools() -> None:
        await tools.close()

    # It keeps no session: the gateway's clients outlive a restart here.
    server = build_tools_server(tools, settings.output_limit_bytes)
    served = server.streamable_http_app(stateless_http=True, host=ALL_INTERFACES)
    # Not the sandbox's token: the gateway, which agents call, would hold what runs commands here.
    key = SecretStr(derive_tools_key(token.get_secret_value()))
    app.mount("", TrustedCallerOnly(served, settings.tools.caller, "sandbox's tools", key))

    @contextlib.asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncGenerator[None]:  # a mounted app's own never runs
        async with served.router.lifespan_context(served):
            yield

    app.router.lifespan_context = lifespan


def end_leftover_processes() -> None:
    """Kill every process in the container but its init and this server: all the commands left behind.

    So no agent code runs between two commands, while the caller reads the shared checkout into its history: a
    process left running could swap a directory for a link to the caller's own files as it reads, or change
    the next checkout while it is worked on.

    The kill is refused (``EACCES``) while a process is still entering the container, as a health probe is
    before it runs its command: it carries the container runtime's AppArmor label, which the container's
    profile may not signal. The kernel signals every other process all the same, and the one entering was
    started from outside the container, so the refusal is not an error.
    """
    # Nothing left behind; one still entering.
    # ast-grep-ignore: fail-soft-handler - see the docstring
    with contextlib.suppress(ProcessLookupError, PermissionError):
        os.kill(-1, signal.SIGKILL)


def main() -> None:
    """Serve the command server: ``python -m sandbox_server '<ServerSettings as JSON>'``."""
    parser = argparse.ArgumentParser(prog="sandbox_server")
    parser.add_argument("settings", help="The server's settings as JSON; the sandbox mounts no config.")
    settings = ServerSettings.model_validate_json(parser.parse_args().settings)
    if not CONTAINER_MARKER.exists():
        parser.error("it runs only in its container: after each command it kills every other process")
    token = SandboxSecrets(_secrets_dir=settings.secrets_dir).sandbox_token
    app = create_sandbox_app(settings, token, end_leftovers=end_leftover_processes)
    # The caller is the peer that connected: no header names another, whoever sends it.
    uvicorn.run(app, host=ALL_INTERFACES, port=settings.port, access_log=False, proxy_headers=False)
