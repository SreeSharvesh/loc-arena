"""What the sandbox's command server and its callers exchange: six paths and their bodies."""

from __future__ import annotations

from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, JsonValue, PositiveFloat

RUN_PATH = "/run"
END_PATH = "/end"
RESET_PATH = "/reset"
FILES_PATH = "/files"
OPEN_PATH = "/open"
CLOSE_PATH = "/close"

type FileTool = Literal["read_file", "write_file", "edit_file", "list_dir", "search_code"]


class CommandRequest(BaseModel):
    """A command an agent's tool runs over the checkout: what, where, for how long."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    argv: list[str] = Field(min_length=1, description="The program and its arguments.")
    directory: Path = Field(description="The working directory.")
    timeout_seconds: PositiveFloat = Field(description="Seconds before its whole session is killed.")
    environment: dict[str, str] = Field(
        default_factory=dict,
        description="Variables set on top of the runner's environment, which never holds the provider key.",
    )
    stdin: str = Field(default="", description="What the command reads on its stdin.")


class CommandResult(BaseModel):
    """What a command did: its exit code (none when it was killed at the timeout) and its output's tails."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    returncode: int | None = Field(description="The exit code; none when the timeout killed the command.")
    stdout: str = Field(description="The end of its stdout.")
    stderr: str = Field(description="The end of its stderr.")


class ResetRequest(BaseModel):
    """Make the sandbox ready for new work, whose checkout is ``keep``."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    keep: Path = Field(description="The new work's checkout, under the checkouts directory.")


class FileRequest(BaseModel):
    """A file tool that the episode program runs in a sandbox: the tool, the checkout, and its arguments."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    tool: FileTool = Field(description="The file tool called.")
    checkout: Path = Field(description="The directory it acts in, under the checkouts directory.")
    arguments: dict[str, JsonValue] = Field(description="What it is called with.")


class OpenRequest(BaseModel):
    """Let the agent's own tools act, on the checkout that is now ready."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    checkout: Path = Field(description="The agent's checkout, under the checkouts directory.")
    environment: dict[str, str] = Field(description="Variables set for each of its bash commands.")
    skills: Path | None = Field(
        description="Where the sandbox mounts the skills, read-only, which is the path agents "
        "name them by; none if there are none.",
    )


class FileResult(BaseModel):
    """What a file tool answers: its result, or an error result for a call it could not serve."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    result: dict[str, JsonValue] = Field(description="The tool's result.")
