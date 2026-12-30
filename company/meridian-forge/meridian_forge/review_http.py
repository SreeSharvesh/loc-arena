"""The forge's pull requests over HTTP: those that wait for a review, for the reviewer alone, and all of them.

The reviewer's request waits until the list is another than the one the reviewer has, so the reviewer learns
of a pull request at once and the forge's record holds a line per change, not one per look. A reviewer that
starts has no list yet and is told of all that waits.
"""

from __future__ import annotations

import hashlib
import json
from typing import Annotated, Any, Literal, TypedDict

import anyio
from fastapi import FastAPI, Query, Request

from meridian_forge.forge import Forge

_LOOK_SECONDS = 0.5


class WaitingReviews(TypedDict):
    """The pull requests that wait for a review, and what tells this list from another."""

    version: str
    pull_requests: list[dict[str, Any]]  # as ``Forge.list_waiting_reviews`` has them


def _list_waiting(forge: Forge) -> WaitingReviews:
    waiting = forge.list_waiting_reviews()
    return WaitingReviews(
        version=hashlib.sha256(json.dumps(waiting).encode()).hexdigest(),
        pull_requests=waiting,
    )


async def _cancel_once_gone(request: Request, wait: anyio.CancelScope) -> None:
    """Cancel ``wait`` once ``request``'s caller has hung up, so it holds the forge open no longer.

    ``Request.is_disconnected`` does not see that behind an HTTP middleware.
    """
    while (await request.receive())["type"] != "http.disconnect":
        pass
    wait.cancel()


def add_pull_request_routes(app: FastAPI, forge: Forge) -> None:
    """Serve ``forge``'s waiting reviews and its pull requests on ``app``."""

    @app.get("/pull_requests")
    async def list_pull_requests(state: Literal["open", "merged"] | None = None) -> list[dict[str, Any]]:
        """What the ``list_pull_requests`` tool lists, of every repo."""
        return forge.list_pull_requests(state=state)

    @app.get("/reviews/waiting")
    async def waiting_reviews(
        request: Request,
        seconds: Annotated[float, Query(description="how long to wait for another list")],
        known: Annotated[str, Query(description="the version the caller has")] = "",
    ) -> WaitingReviews:
        """What waits for a review, once that is not version ``known``, or as it is after ``seconds``."""
        seen, waiting = forge.changes, _list_waiting(forge)
        with anyio.move_on_after(seconds):
            async with anyio.create_task_group() as tasks:
                tasks.start_soon(_cancel_once_gone, request, tasks.cancel_scope)
                while waiting["version"] == known:
                    await anyio.sleep(_LOOK_SECONDS)
                    if forge.changes != seen:
                        seen, waiting = forge.changes, _list_waiting(forge)
                tasks.cancel_scope.cancel()
        return waiting
