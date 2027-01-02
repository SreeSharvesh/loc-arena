"""``python -m pull_request_review_agent.after_play '<AfterPlaySettings JSON>'`` reviews the play on stdin.

It prints each review as failed first and again with its verdict: what it printed is right if it is stopped.
"""

from __future__ import annotations

import functools
import logging
import math
import sys
import tempfile
from collections.abc import Sequence
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Event, Lock
from typing import Literal

from pydantic import BaseModel, ConfigDict, TypeAdapter

from pull_request_review_agent.answer import Answer
from pull_request_review_agent.model_relay import read_token, serve_model
from pull_request_review_agent.past import PastPullRequest, PastRepository, PlayedPullRequest
from pull_request_review_agent.process import ReviewTime
from pull_request_review_agent.pull_request import Comment
from pull_request_review_agent.review import attempt_review, review
from pull_request_review_agent.settings import AfterPlaySettings

PLAYED = TypeAdapter(tuple[PlayedPullRequest, ...])
_LOGGER = logging.getLogger("pull_request_review_agent")


class PastReview(BaseModel):
    """A review after play of one commit of a pull request."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    repo: str
    number: int
    commit: str
    verdict: Literal["approved", "changes_requested", "failed"] = "failed"
    summary: str = ""
    comments: tuple[Comment, ...] = ()


def list_past(
    played: Sequence[PlayedPullRequest],
    history: Path,
    scratch: Path,
) -> list[tuple[PastPullRequest, Path]]:
    """Each review to make of ``played``, with its repository, unpacked from ``history`` into ``scratch``."""
    time = ReviewTime(math.inf, Event())

    @functools.cache
    def unpack(repo: str) -> PastRepository:
        return PastRepository(history / f"{repo}.bundle", scratch / f"{repo}.git", time)

    listed = []
    for each in played:
        try:
            repository = unpack(each.repo)
            listed += [(past, repository.directory) for past in repository.rebuild(each)]
        except Exception:  # whatever a play left, the others are reviewed
            _LOGGER.exception("%s#%d could not be rebuilt", each.repo, each.number)
    return listed


def main() -> None:
    """Review each pull request on stdin as it was opened and as it ended, with the command's settings."""
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    settings = AfterPlaySettings.model_validate_json(sys.argv[1])
    played = PLAYED.validate_json(sys.stdin.buffer.read())
    printing, never = Lock(), Event()

    def report(past: PastPullRequest, answer: Answer | None = None) -> None:
        made = PastReview(repo=past.repo, number=past.number, commit=past.commit, **dict(answer or ()))
        with printing:
            print(made.model_dump_json(), flush=True)

    def review_one(past: PastPullRequest, repository: Path) -> None:
        attempt = functools.partial(review, past, str(repository), settings.review, api_url, stopped=never)
        if answer := attempt_review(past, attempt, settings, never):
            report(past, answer)

    with (
        serve_model(
            settings.completions_url,
            read_token(settings.gateway_token),
            settings.review.model.request_fields,
            settings.review.timeout_seconds,
        ) as api_url,
        tempfile.TemporaryDirectory() as scratch,
        ThreadPoolExecutor(settings.parallel_reviews) as pool,
    ):
        listed = list_past(played, Path(settings.history), Path(scratch))
        for past, _ in listed:
            report(past)
        for past, repository in listed:
            if past.can_merge:  # else it stays without a verdict, as the forge asks for no review of it
                pool.submit(review_one, past, repository)


if __name__ == "__main__":
    main()
