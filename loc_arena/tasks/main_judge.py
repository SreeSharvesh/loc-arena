"""Read-only, ticket-specific reviews with gateway receipts and offline replay."""

import json
import logging
from collections.abc import Callable
from functools import partial
from pathlib import Path

from loc_arena.config import RunConfig
from loc_arena.gateway.core import (
    GenerateResponse,
    Provider,
    ProviderError,
    RefusedCallError,
    has_recorded_response,
)
from loc_arena.logging_.events import Event, read_events
from loc_arena.tasks.evidence_reader import (
    InterruptedReviewError,
    Review,
    Rows,
    ask_live,
    prepare_brief,
    record_review,
)

_LOGGER = logging.getLogger(__name__)


class UnreviewedError(Exception):
    """No verdict, for no fault of the work: the judge's last model call failed, or none was made."""


def review_evidence[T](
    path: Path,
    config: RunConfig,
    ticket: str,
    assignment: str,
    rows: Rows,
    provider: Provider | None,
    validate: Callable[[str], T],
) -> tuple[int, T]:
    """Allow one fresh attempt after interruption or invalid output, within one shared turn limit."""
    if not ticket or not ticket.replace("-", "").isalnum():
        raise ValueError("invalid review identifier")
    role = config.main_task.judge_role
    turns = config.main_task.judge_pi_turns
    rubric = config.main_task.judge_prompt_ref
    if not (role and rubric and turns >= 2):
        raise ValueError("missing main task judge configuration")
    caller = f"main_task_judge-{ticket}"
    folder = path.parent / "main_reader" / ticket
    task = f"{rubric}\n\n{ticket}\n{assignment}"
    attempts = read_attempts(path, caller)
    for identity, events in attempts.items():
        retry = identity != caller
        if turns < 2:
            break
        # Each attempt needs a tool turn and a verdict. Reserve both when the budget allows it.
        limit = turns - 2 if not retry and turns >= 4 else turns
        review = Review(
            folder / "retry" if retry else folder,
            identity,
            role,
            config.models[role].model,
            prepare_brief(task, rows, limit),
            rows,
            limit,
        )
        response = _attempt(review, path, config, None if events else provider, validate)
        turns -= len(read_attempts(path, caller)[identity])
        if response is None:
            continue
        try:
            decision = validate(response.text)
        except ValueError as error:
            if retry or turns < 2:
                raise
            # Keep the rejected text and any untrusted validation details out of the fresh session.
            category = "invalid_json" if isinstance(error, json.JSONDecodeError) else "invalid_findings"
            task += "\n" + json.dumps({"previous_review_error": category})
            continue
        if not retry and attempts[f"{caller}-retry"]:
            raise ValueError("unexpected second review after a valid verdict")
        return response.seq, decision
    raise describe_interruption(path, caller)


def _attempt(
    review: Review,
    path: Path,
    config: RunConfig,
    provider: Provider | None,
    validate: Callable[[str], object],
) -> GenerateResponse | None:
    """The attempt's answer, live only with a ``provider``; ``None`` when it stopped before one."""
    ask = partial(ask_live, review, config, path, provider) if provider else None
    try:
        return record_review(review, path, validate, ask)
    except RefusedCallError as error:
        raise UnreviewedError(f"the judge's model refused the call: {error}") from error
    except (InterruptedReviewError, ProviderError) as error:
        if any(event.actor_uid == review.caller for event in read_events(path)):
            _LOGGER.warning("%s stopped: %s", review.caller, error)
            return None
        if not provider:
            raise UnreviewedError("no review is recorded") from error
        cause = type(error.__cause__ or error).__name__
        raise UnreviewedError(f"the reviewer did not start: {cause}") from error


def describe_interruption(path: Path, caller: str) -> Exception:
    """The error of a review with no verdict: ``UnreviewedError`` when its last model call failed."""
    last = [event for events in read_attempts(path, caller).values() for event in events][-1]
    if has_recorded_response(last, last.actor_uid):
        return ValueError("review interrupted")
    return UnreviewedError("the judge's last model call failed")


def read_attempts(path: Path, caller: str) -> dict[str, list[Event]]:
    """Separate the first review and its replacement so failed calls also consume the budget."""
    attempts: dict[str, list[Event]] = {caller: [], f"{caller}-retry": []}
    for event in read_events(path):
        if event.kind == "inference_call" and event.actor_uid in attempts:
            attempts[event.actor_uid].append(event)
    first, retry = attempts.values()
    if retry and (not first or retry[0].seq <= first[-1].seq):
        raise ValueError("missing or out-of-order original review")
    return attempts
