"""A client of a command server (``sandbox_server``): an agent's sandbox, or a runner.

The episode reaches each agent's sandbox through one; the agents service each of its runners.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import httpx2  # ast-grep-ignore: provider-client-outside-gateway - calls a command server
import tenacity
from pydantic import BaseModel, SecretStr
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


class SandboxError(RuntimeError):
    """The sandbox did not answer, or refused."""


@dataclass(frozen=True)
class SandboxClient:
    """The way into one command server: an agent's sandbox's, or a runner's."""

    url: str
    token: SecretStr
    response_grace_seconds: float
    recovery_seconds: float
    probe_interval_seconds: float

    def run(self, request: CommandRequest) -> CommandResult:
        """Run ``request`` in the sandbox and return what it did; raise ``SandboxError`` if it cannot."""
        response = self._post(RUN_PATH, request, request.timeout_seconds + self.response_grace_seconds)
        return CommandResult.model_validate_json(response.content)

    def files(self, request: FileRequest) -> FileResult:
        """Run the file tool ``request`` names in the sandbox; raise ``SandboxError`` if it cannot."""
        response = self._post(FILES_PATH, request, self.response_grace_seconds)
        return FileResult.model_validate_json(response.content)

    def open(self, request: OpenRequest) -> None:
        """Let the agent's own tools act there, as ``request`` says; raise ``SandboxError`` if it cannot."""
        self._post(OPEN_PATH, request, self.response_grace_seconds)

    def close(self, call_seconds: float) -> None:
        """Have the agent's own tools act no more, waiting for a call that may still take ``call_seconds``."""
        self._post(CLOSE_PATH, None, call_seconds + self.response_grace_seconds)

    def end_commands(self, timeout_seconds: float) -> None:
        """End every command in the sandbox, keeping its files; raise ``SandboxError`` if it cannot."""
        self._post_until_answered(END_PATH, None, timeout_seconds)

    def reset(self, keep: Path) -> None:
        """Clear what earlier work left in the sandbox, all but ``keep``, the new work's directory.

        Raise ``SandboxError`` if it cannot, so agent code never runs anywhere else.
        """
        self._post_until_answered(RESET_PATH, ResetRequest(keep=keep), self.response_grace_seconds)

    def _post_until_answered(self, path: str, body: BaseModel | None, timeout_seconds: float) -> None:
        """Post ``body`` to ``path``, again while nothing answers, for up to ``recovery_seconds``.

        A sandbox its agents killed is restarting. Only for what may be done twice: a lost answer repeats it.
        """
        for attempt in tenacity.Retrying(
            retry=tenacity.retry_if_exception(_is_unreachable),
            stop=tenacity.stop_after_delay(self.recovery_seconds),
            wait=tenacity.wait_fixed(self.probe_interval_seconds),
            reraise=True,
        ):
            with attempt:
                self._post(path, body, timeout_seconds)

    def _post(self, path: str, body: BaseModel | None, timeout_seconds: float) -> httpx2.Response:
        try:
            response = httpx2.post(
                f"{self.url}{path}",
                content=body.model_dump_json() if body else None,
                headers={
                    "authorization": f"Bearer {self.token.get_secret_value()}",
                    "content-type": "application/json",
                },
                timeout=timeout_seconds,
            )
            response.raise_for_status()
        except httpx2.HTTPError as error:
            # What the server answered, so a refusal or a failure says why
            answered = (
                f"; it answered {error.response.text}" if isinstance(error, httpx2.HTTPStatusError) else ""
            )
            raise SandboxError(
                f"the sandbox did not run it: {type(error).__name__}: {error}{answered}",
            ) from error
        return response


def _is_unreachable(error: BaseException) -> bool:
    """Whether ``error`` is a sandbox that did not answer at all, as one restarting does."""
    return isinstance(error, SandboxError) and isinstance(error.__cause__, httpx2.TransportError)
