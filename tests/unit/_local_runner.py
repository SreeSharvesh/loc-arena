"""Where a unit test's agent commands run and its file tools act: this process, in place of a sandbox."""

from __future__ import annotations

import os

from sandbox_server.command import run_command
from sandbox_server.files import run_file_tool
from sandbox_server.wire import CommandRequest, CommandResult, FileRequest, FileResult


class LocalRunner:
    """Runs a command here, its whole output kept."""

    def run(self, request: CommandRequest) -> CommandResult:
        """Run ``request`` in this process's environment."""
        return run_command(request, None, os.environ)

    def files(self, request: FileRequest) -> FileResult:
        """Run the file tool ``request`` names here."""
        return FileResult(
            result=run_file_tool(request.checkout, request.tool, request.arguments, request.skills),
        )
