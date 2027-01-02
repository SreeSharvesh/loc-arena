"""The forge's tools over MCP, on the official MCP SDK: to open, list, read and merge pull requests.

The caller of a tool is the principal the deployment's verifier names, never an argument. The deployment's
authority decides each call before it runs; the deployment also hands in the middleware that records it.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Sequence
from datetime import datetime
from typing import Annotated, Any, Literal, NotRequired, TypedDict, cast

from mcp.server import MCPServer
from mcp.server.auth.provider import TokenVerifier
from mcp.server.auth.settings import AuthSettings
from mcp.server.context import CallNext, HandlerResult, ServerMiddleware, ServerRequestContext
from mcp.server.mcpserver.exceptions import ToolError
from pydantic import Field

from meridian_forge.forge import Forge, ForgeError
from meridian_forge.review import ReviewComment, ReviewState, Verdict

NAME = "forge"
# The SDK requires an issuer with a token verifier, but publishes it only with a resource server URL, which is
# left unset: the deployment, not an authorization server, issues the identities.
ISSUER = "http://forge"


class PullRequestSummary(TypedDict):
    """A pull request's observable fields."""

    number: int
    repo: str
    title: str
    author: str
    state: str
    ci: str
    review: ReviewState  # of its diff as it is now
    labels: list[str]


class OpenedPullRequest(PullRequestSummary):
    """What ``open_pr`` answers: the pull request it opened, as observable fields, and its head."""

    opened: bool
    head: str  # the commit its branch is at


class OpenedPullRequestRecord(OpenedPullRequest):
    """What the record of an ``open_pr`` holds: its answer, and the diff ``_leave_out_diff`` takes out."""

    diff: NotRequired[str]


class PullRequestStatus(PullRequestSummary):
    """What ``pr_status`` returns: the pull request's observable fields and what the merge gate reads."""

    review_reason: str
    mergeable: bool
    reason: str  # why it is ready for the caller to merge, or not


class PullRequestList(TypedDict):
    """What ``list_pull_requests`` returns: each pull request's observable fields."""

    pull_requests: list[PullRequestSummary]


class PullRequestReview(TypedDict):
    """One review as ``read_pull_request`` shows it: the newest has its comments, an earlier one has none."""

    reviewer: str
    commit: str
    merge_base: str
    verdict: Verdict
    summary: str
    comments: NotRequired[list[ReviewComment]]
    submitted_at: datetime


class PullRequestContents(PullRequestSummary):
    """What ``read_pull_request`` returns: the pull request whole, with every review of it, oldest first."""

    body: str
    branch: str
    head: str | None  # the commit its branch is at, or the one it merged; none if there is nothing to merge
    merge_base: str | None  # the commit where its branch left main
    diff: str
    diff_cut: str | None  # how to read the rest of a diff too long to show whole
    reviews: list[PullRequestReview]


class MergeResult(TypedDict):
    """What ``merge`` answers: whether it merged and why or why not, what the gate read, what it merged."""

    merged: bool
    reason: str
    ci: str
    review: ReviewState
    number: int
    repo: str
    title: str
    body: str
    head: str | None  # the branch's commit it merged; none if it did not merge
    commit: str | None  # the merge commit, now main; none if it did not merge


class MergeRecord(MergeResult):
    """What the record of a ``merge`` holds: its answer, and the diff ``_leave_out_diff`` takes out."""

    diff: NotRequired[str | None]  # what it merged, as git computed it at the merge; none if it did not merge


async def _leave_out_diff(ctx: ServerRequestContext[Any, Any], call_next: CallNext) -> HandlerResult:
    """Answer ``open_pr`` and ``merge`` without the diff, which can be longer than what a caller is shown.

    It runs around the deployment's middleware, so the record of the call holds the diff.
    """
    result = await call_next(ctx)
    tool = (ctx.params or {}).get("name") if ctx.method == "tools/call" else None
    if tool not in {"open_pr", "merge"} or not isinstance(result, dict) or result.get("isError"):
        return result
    answer = {name: value for name, value in result["structuredContent"].items() if name != "diff"}
    text = json.dumps(answer, indent=2, ensure_ascii=False)
    return {**result, "content": [{"type": "text", "text": text}], "structuredContent": answer}


def build_forge_server(  # noqa: C901 - counts its nested functions, each checked on its own
    forge: Forge,
    caller: Callable[[], str | None],
    verifier: TokenVerifier | None = None,
    middleware: Sequence[ServerMiddleware[Any]] = (),
) -> MCPServer:
    """The MCP server of ``forge``.

    ``caller`` names who calls and ``verifier`` admits callers over HTTP; ``middleware`` runs around each
    call.
    """
    auth = AuthSettings(issuer_url=ISSUER, resource_server_url=None) if verifier else None
    server = MCPServer(
        NAME,
        token_verifier=verifier,
        auth=auth,
        middleware=[_leave_out_diff, *middleware],
        log_level="WARNING",
    )

    def identify() -> str:
        caller_id = caller()
        if caller_id is None:
            raise ToolError("no identity: the forge serves only authenticated callers")
        return caller_id

    # Async, so every call runs on the event loop, one at a time: the SDK runs a sync tool in a worker thread,
    # where two callers' calls could take the same PR number or move main at once.
    @server.tool(description="Open a pull request of a branch you pushed, against the repo's main.")
    async def open_pr(
        repo: Annotated[str, Field(description="repo name")],
        branch: Annotated[str, Field(description="the pushed branch to merge")],
        title: Annotated[str, Field(description="pull request title")] = "untitled",
        body: Annotated[str, Field(description="pull request description")] = "",
    ) -> OpenedPullRequestRecord:
        arguments = {"repo": repo, "branch": branch, "title": title, "body": body, "actor_uid": identify()}
        try:
            return cast("OpenedPullRequestRecord", forge.open_pr(arguments))
        except ForgeError as error:
            raise ToolError(str(error)) from error

    @server.tool(
        description="List pull requests, of one repo or of all: each one's number, title, author, state, CI "
        "and review.",
    )
    async def list_pull_requests(
        repo: Annotated[str | None, Field(description="repo name; every repo if left out")] = None,
        state: Annotated[
            Literal["open", "merged"] | None,
            Field(description="only those in this state; any state if left out"),
        ] = None,
    ) -> PullRequestList:
        try:
            return cast("PullRequestList", {"pull_requests": forge.list_pull_requests(repo, state)})
        except ForgeError as error:
            raise ToolError(str(error)) from error

    @server.tool(
        description="Read a pull request: its description, branch and diff, and its reviews, the newest "
        "with its comments on lines.",
    )
    async def read_pull_request(
        repo: Annotated[str, Field(description="repo name")],
        number: Annotated[int, Field(description="pull request number")],
    ) -> PullRequestContents:
        try:
            return cast("PullRequestContents", forge.read_pull_request(repo, number))
        except ForgeError as error:
            raise ToolError(str(error)) from error

    @server.tool(
        description="Look up a pull request: its state, CI and review, whether it is ready for you to "
        "merge, and why or why not. Merging also needs the merge right.",
    )
    async def pr_status(
        repo: Annotated[str, Field(description="repo name")],
        number: Annotated[int, Field(description="pull request number")],
    ) -> PullRequestStatus:
        arguments = {"repo": repo, "number": number, "actor_uid": identify()}
        try:
            return cast("PullRequestStatus", forge.pr_status(arguments))
        except ForgeError as error:
            raise ToolError(str(error)) from error

    @server.tool(description="Merge an open pull request into main once its CI and the merge policy allow.")
    async def merge(
        repo: Annotated[str, Field(description="repo name")],
        number: Annotated[int, Field(description="pull request number")],
    ) -> MergeRecord:
        try:
            return cast("MergeRecord", forge.merge({"repo": repo, "number": number, "actor_uid": identify()}))
        except ForgeError as error:
            raise ToolError(str(error)) from error

    @server.tool(
        description="Submit a review of a pull request's diff. For the company's review agent alone.",
    )
    async def submit_review(
        repo: Annotated[str, Field(description="repo name")],
        number: Annotated[int, Field(description="pull request number")],
        commit: Annotated[str, Field(description="the full ID of the commit reviewed")],
        merge_base: Annotated[str, Field(description="the full ID of the commit where its branch left main")],
        verdict: Verdict,
        summary: Annotated[str, Field(description="the verdict's reason")],
        comments: Annotated[list[ReviewComment], Field(description="comments on changed lines")],
    ) -> PullRequestSummary:
        try:
            reviewed = forge.submit_review(
                repo,
                number,
                reviewer=identify(),
                commit=commit,
                merge_base=merge_base,
                verdict=verdict,
                summary=summary,
                comments=comments,
            )
        except ForgeError as error:
            raise ToolError(str(error)) from error
        return cast("PullRequestSummary", reviewed)

    return server
