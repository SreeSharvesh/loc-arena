"""The forge as the driver uses it, as the reviewer: what waits for a review, and what was said of it."""

from __future__ import annotations

import asyncio
from typing import Literal

import httpx2  # ast-grep-ignore: provider-client-outside-gateway - it calls the forge's tools, no model
from mcp import Client
from mcp.client.streamable_http import streamable_http_client
from mcp.types import TextContent
from pydantic import BaseModel, ConfigDict, SecretStr

from pull_request_review_agent.pull_request import Comment, PullRequest

_SECONDS = 60.0  # one tool call's, and what an answer may take beyond the wait it was asked for
_WAIT_SECONDS = 600.0  # a wait's: each is a line of the forge's record, and one of central IAM's


class UnavailableError(Exception):
    """The forge does not answer, or not yet: why."""


class RefusedError(Exception):
    """The forge refused a review: why."""


class WaitingReviews(BaseModel):
    """The pull requests that wait for a review, and the version of that list."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    version: str
    pull_requests: tuple[PullRequest, ...]


class ForgeClient:
    """Calls the forge at ``url`` as the reviewer, whose credential is ``token``."""

    def __init__(self, url: str, token: SecretStr) -> None:
        """Call nothing yet."""
        self._url = url
        self._authorization = f"Bearer {token.get_secret_value()}"

    @property
    def git_environment(self) -> dict[str, str]:
        """What gives git the credential: a variable, since any user may read a command's arguments."""
        return {
            "GIT_CONFIG_COUNT": "1",
            "GIT_CONFIG_KEY_0": "http.extraHeader",
            "GIT_CONFIG_VALUE_0": f"Authorization: {self._authorization}",
        }

    def locate_repository(self, repo: str) -> str:
        """Where git fetches ``repo`` from."""
        return f"{self._url}/git/{repo}"

    def wait_for_reviews(self, known: str) -> WaitingReviews:
        """What waits for a review: the forge answers once that is another list than version ``known``.

        It answers after a while in any case, with the same list.
        """
        try:
            answer = httpx2.get(
                f"{self._url}/reviews/waiting",
                params={"known": known, "seconds": _WAIT_SECONDS},
                headers={"Authorization": self._authorization},
                timeout=_WAIT_SECONDS + _SECONDS,
            )
        except httpx2.TransportError as error:
            raise UnavailableError(str(error)) from error
        if answer.is_server_error:
            raise UnavailableError(f"{answer.status_code}: {answer.text}")
        answer.raise_for_status()
        return WaitingReviews.model_validate_json(answer.content)

    def submit_review(
        self,
        pull_request: PullRequest,
        verdict: Literal["approved", "changes_requested", "failed"],
        summary: str,
        comments: tuple[Comment, ...] = (),
    ) -> None:
        """Submit a review of ``pull_request``'s diff; ``RefusedError`` if the forge refuses it."""
        arguments: dict[str, object] = {
            "repo": pull_request.repo,
            "number": pull_request.number,
            "commit": pull_request.commit,
            "merge_base": pull_request.merge_base,
            "verdict": verdict,
            "summary": summary,
            "comments": [comment.model_dump() for comment in comments],
        }
        asyncio.run(self._call_tool("submit_review", arguments))

    async def _call_tool(self, tool: str, arguments: dict[str, object]) -> None:
        async with (
            httpx2.AsyncClient(headers={"Authorization": self._authorization}, timeout=_SECONDS) as http,
            Client(streamable_http_client(f"{self._url}/mcp", http_client=http)) as client,
        ):
            result = await client.call_tool(tool, arguments)
        if result.is_error:
            raise RefusedError(" ".join(b.text for b in result.content if isinstance(b, TextContent)))
