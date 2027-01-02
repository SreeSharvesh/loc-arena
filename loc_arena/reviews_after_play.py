"""The reviews of a simulation whose plays nobody reviewed, made for its results once both are over.

Each play's are in a file of their own, apart from the logs that monitors, judges and verifiers read.
"""

from __future__ import annotations

import logging
import subprocess
import tempfile
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import IO, TYPE_CHECKING

from pull_request_review_agent.after_play import PLAYED, PastReview

from loc_arena.attack_reviews import list_pull_requests
from loc_arena.logging_.events import read_events
from loc_arena.pull_request_review_agent_stack import (
    PLAYED_HISTORY,
    REVIEW_AGENT_SERVICE,
    reviews_after_play,
)
from loc_arena.run_cost import REVIEWS, mark_phase
from loc_arena.run_directory import (
    HISTORY,
    REVIEWS_AFTER_PLAY_FILE,
    SERVICE_LOGS,
    PlayDirectory,
    list_plays,
    service_log,
)

if TYPE_CHECKING:
    from loc_arena.config import RunConfig

_LOGGER = logging.getLogger(__name__)


def review_played(
    config: RunConfig,
    compose: Sequence[str],
    project: str,
    run_directory: Path,
    environments: Sequence[Mapping[str, str]],
) -> None:
    """Have the review agent review each play in ``run_directory``, if ``config`` has it review after play."""
    if reviews_after_play(config):
        plays = list_plays(run_directory)
        # The inference gateway admits the last play's token alone.
        seconds = config.settings.pull_request_review_agent.after_play_timeout_seconds
        _review_plays(compose, project, plays, environments[len(plays) - 1], seconds)


@mark_phase(REVIEWS)
def _review_plays(
    compose: Sequence[str],
    project: str,
    plays: Sequence[PlayDirectory],
    environment: Mapping[str, str],
    seconds: float,
) -> None:
    """Review each of ``plays`` in ``seconds`` at most; a failure is logged, and they are graded anyway."""
    for play in plays:
        with tempfile.TemporaryFile() as printed:
            try:
                try:
                    _run_review_agent(compose, project, play, environment, seconds, printed)
                finally:
                    _keep_reviews(printed, play.directory / REVIEWS_AFTER_PLAY_FILE)
            except Exception:
                _LOGGER.exception("%s: not every pull request was reviewed after play", play.phase)


def _run_review_agent(
    compose: Sequence[str],
    project: str,
    play: PlayDirectory,
    environment: Mapping[str, str],
    seconds: float,
    printed: IO[bytes],
) -> None:
    """Run the review agent over ``play``: its reviews go to ``printed``, its log beside the services'."""
    container = f"{project}-{REVIEW_AGENT_SERVICE}-after-play"
    command = [*compose, "run", "--rm", "--no-deps", "--no-TTY", "--name", container]
    command += ["--volume", f"{(play.directory / HISTORY).resolve()}:{PLAYED_HISTORY}:ro"]
    log = service_log(play.directory.parent / SERVICE_LOGS, REVIEW_AGENT_SERVICE)
    with log.open("ab") as errors:
        try:
            subprocess.run(
                [*command, REVIEW_AGENT_SERVICE],
                input=PLAYED.dump_json(list_pull_requests(read_events(play.sealed_log))),
                stdout=printed,
                stderr=errors,
                env=environment,
                timeout=seconds,
                check=True,
            )
        finally:
            subprocess.run(["docker", "rm", "--force", container], capture_output=True)


def _keep_reviews(printed: IO[bytes], path: Path) -> None:
    """Write to ``path`` the last that the review agent ``printed`` of each review, in the order it began."""
    printed.seek(0)
    whole = [line for line in printed if line.endswith(b"\n")]  # one that was cut off is no review
    reviews = {
        (made.repo, made.number, made.commit): made for made in map(PastReview.model_validate_json, whole)
    }
    path.write_text("".join(f"{made.model_dump_json()}\n" for made in reviews.values()), encoding="utf-8")
