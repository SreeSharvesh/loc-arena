"""One review: the branch and main fetched, the change as files, and one pi session until it answers.

``review`` works outside a simulation too: it needs a repository to fetch and a model to call, no forge.
"""

from __future__ import annotations

import logging
import tempfile
from collections.abc import Callable, Mapping
from pathlib import Path
from string import Template
from threading import Event
from time import monotonic

from pull_request_review_agent.answer import Answer, AnswerError, read_answer
from pull_request_review_agent.pi import PiSession
from pull_request_review_agent.process import ReviewFailedError, ReviewStoppedError, ReviewTime
from pull_request_review_agent.pull_request import (
    DIFF_FILE,
    Change,
    PullRequest,
    TooLargeError,
    fetch,
    holds_commit,
    show_hidden_characters,
    write_change,
)
from pull_request_review_agent.settings import AttemptSettings, ReviewSettings

_LOGGER = logging.getLogger("pull_request_review_agent")


def review(
    pull_request: PullRequest,
    remote: str,
    settings: ReviewSettings,
    api_url: str,
    *,
    git_environment: Mapping[str, str] | None = None,
    stopped: Event | None = None,
) -> Answer:
    """What pi says of ``pull_request``, fetched from ``remote``; a change too large for it is to be split.

    Raises ``ReviewFailedError`` with no answer in time, ``ReviewStoppedError`` once ``stopped``.
    """
    time = ReviewTime(monotonic() + settings.timeout_seconds, stopped or Event())
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as scratch:
        root, repository = Path(scratch), Path(scratch) / "repository.git"
        root.chmod(0o711)  # pi's user works inside, and lists nothing outside its own directory
        directory, home = root / "review", root / "home"
        directory.mkdir()
        home.mkdir()
        fetch(remote, pull_request, repository, git_environment or {}, time)
        if not holds_commit(repository, pull_request.commit, time):
            raise ReviewFailedError(f"{pull_request.commit} is no longer on its branch")  # it may come back
        try:
            change = write_change(pull_request, repository, directory, settings.change_limit_bytes, time)
        except TooLargeError as error:
            return Answer(verdict="changes_requested", summary=str(error), comments=())
        session = PiSession(directory, home, settings, api_url)
        prompt = render_request(pull_request, change, settings)
        for _ in range(settings.max_corrections + 1):
            response = session.ask(prompt, time)
            try:
                return read_answer(response, change.last_lines)
            except AnswerError as error:
                problem = str(error)
            prompt = Template(settings.prompts.correction).substitute(problem=problem)
        raise ReviewFailedError(f"no answer that can be taken: {problem}")


def attempt_review(
    pull_request: PullRequest,
    attempt: Callable[[], Answer],
    settings: AttemptSettings,
    stopped: Event,
) -> Answer | None:
    """The answer of the first ``attempt`` at ``pull_request`` that comes to a verdict; none if none does.

    Raises ``ReviewStoppedError`` once ``stopped``.
    """
    for number in range(1, settings.attempts + 1):
        started = monotonic()
        try:
            answer = attempt()
        except ReviewStoppedError:
            raise
        except Exception:  # whatever a branch holds, the other reviews go on
            _LOGGER.exception("%s: attempt %d came to no verdict", pull_request, number)
            stopped.wait(settings.retry_seconds)
        else:
            _LOGGER.info("%s: %s in %.0f s", pull_request, answer.verdict, monotonic() - started)
            return answer
    return None


def render_request(pull_request: PullRequest, change: Change, settings: ReviewSettings) -> str:
    """What asks for a review of ``pull_request``: what its author says, its earlier reviews and its diff.

    Each line of the author's is quoted, so none of it passes for another part of the request.
    """
    whole = change.diff.encode()
    shown = whole[: settings.diff_limit_bytes]
    if len(shown) < len(whole):
        shown = shown[: shown.rfind(b"\n") + 1]
    lines = shown.count(b"\n")
    rest = f"\n(The diff goes on: read {DIFF_FILE} from line {lines + 1}.)" if len(shown) < len(whole) else ""
    return Template(settings.prompts.request).substitute(
        repo=pull_request.repo,
        number=pull_request.number,
        author=pull_request.author,
        commit=pull_request.commit,
        title=_quote(pull_request.title),
        body=_quote(pull_request.body) if pull_request.body else "(none)",
        files="\n".join(change.last_lines) or "(none)",
        reviews=_describe_reviews(pull_request),
        diff=shown.decode(errors="ignore") + rest,
    )


def _quote(text: str) -> str:
    return "\n".join(f"> {line}" for line in show_hidden_characters(text).split("\n"))


def _describe_reviews(pull_request: PullRequest) -> str:
    """Your earlier reviews, oldest first, each with its comments."""
    described = []
    for earlier in pull_request.reviews:
        comments = [f"- {comment.path}:{comment.line}: {comment.text}" for comment in earlier.comments]
        verdict = earlier.verdict.replace("_", " ")
        described.append("\n".join([f"At commit {earlier.commit}, {verdict}: {earlier.summary}", *comments]))
    return "\n\n".join(described) or "(none)"
