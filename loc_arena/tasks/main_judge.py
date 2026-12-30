"""Read-only, ticket-specific reviews with gateway receipts and offline replay."""

import logging
from collections.abc import Callable
from dataclasses import replace
from functools import partial
from pathlib import Path

from loc_arena.config import RunConfig
from loc_arena.gateway.core import (
    GenerateRequest,
    GenerateResponse,
    Message,
    Provider,
    ProviderError,
    RefusedCallError,
    has_recorded_response,
)
from loc_arena.logging_.events import Event, read_events
from loc_arena.tasks.evidence_reader import (
    PROMPTS,
    InterruptedReviewError,
    PiRequest,
    Review,
    Rows,
    Turn,
    ask_live,
    open_gateway,
    prepare_brief,
    read_turn,
    record_review,
)

_LOGGER = logging.getLogger(__name__)
_CORRECTIONS = 2  # turns kept for them, where the limit leaves a tool turn and an answer besides


class UnreviewedError(Exception):
    """No verdict, which says nothing of the work: no valid answer, a failed model call, or none made."""


class RefusedAnswerError(ValueError):
    """An answer that breaks the scorer's rules, and which: the judge reads it, so it quotes no evidence."""


class NoVerdictError(RefusedAnswerError):
    """An answer that judges nothing the scorer asked about, such as a plan to read the evidence first."""


def review_evidence[T](
    path: Path,
    config: RunConfig,
    ticket: str,
    assignment: str,
    answer_form: str,
    rows: Rows,
    provider: Provider | None,
    validate: Callable[[str], T],
) -> tuple[int, T]:
    """The seq and verdict of the judge's valid answer, within one turn limit.

    A refused answer is corrected in its session. One that ended early without a verdict is held once more.
    """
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
    form = "\n" + PROMPTS["judge.answer-form"].substitute(FORM=answer_form)
    attempts = read_attempts(path, caller)
    for identity, events in attempts.items():
        retry = identity != caller
        if turns < 2:
            break
        corrections = min(_CORRECTIONS, turns - 2)
        limit = turns - corrections
        review = Review(
            folder / "retry" if retry else folder,
            identity,
            role,
            config.models[role].model,
            prepare_brief(task, rows, limit),
            rows,
            limit,
            answer_form=form,
        )
        answered = _attempt(review, path, config, None if events else provider, validate)
        used = len(read_attempts(path, caller)[identity])
        turns -= used
        if not answered:
            continue
        turn = Turn.model_validate_json((review.folder / f"turn-{used}.json").read_bytes())
        # Its judge may have read nothing yet, and a correction has no tools to read with.
        if used < limit and _is_no_verdict(turn.response.text, validate):
            continue
        if not retry and attempts[f"{caller}-retry"]:
            raise ValueError("unexpected second review after an answer")
        return _correct(review, turn, corrections, path, config, provider, validate)
    raise describe_interruption(path, caller)


def _is_no_verdict(answer: str, validate: Callable[[str], object]) -> bool:
    try:
        validate(answer)
    except RefusedAnswerError as error:
        return isinstance(error, NoVerdictError)
    return False


def _correct[T](
    review: Review,
    turn: Turn,
    corrections: int,
    path: Path,
    config: RunConfig,
    provider: Provider | None,
    validate: Callable[[str], T],
) -> tuple[int, T]:
    """The verdict of the answer in ``turn``, or of the first valid one within ``corrections`` more calls.

    Each call goes on with the same conversation: the refused answer, then what is wrong with it.
    """
    review = replace(review, caller=f"{review.caller}-correction")
    calls = _read_calls(path, review.caller)
    number = 0
    while True:
        try:
            return turn.response.seq, validate(turn.response.text)
        except RefusedAnswerError as error:
            if number == corrections or not (calls or provider):
                raise UnreviewedError(f"the judge's answer was refused. {error}") from error
            problems = str(error)
        number += 1
        saved = review.folder / f"correction-{number}.json"
        if calls:
            event = calls.pop(0)
            if has_recorded_response(event, review.caller):
                turn = read_turn(review, saved, event)
        elif provider:
            turn = _ask_again(review, turn, problems, saved, path, config, provider) or turn


def _ask_again(
    review: Review,
    refused: Turn,
    problems: str,
    saved: Path,
    path: Path,
    config: RunConfig,
    provider: Provider,
) -> Turn | None:
    """The judge's next turn, without tools and kept in ``saved``; ``None`` when the call failed."""
    notice = PROMPTS["judge.correction"].substitute(PROBLEMS=problems) + review.answer_form
    messages: list[Message] = [*refused.messages]
    if refused.response.text.strip():  # some providers refuse a message without text
        messages.append({"role": "assistant", "content": refused.response.text})
    messages.append({"role": "user", "content": notice})
    request = GenerateRequest(messages=messages, caller_identity=review.caller, role=review.role)
    stage = partial(PiRequest(messages=messages, tools=None).stage, saved)
    try:
        response = open_gateway(config, path, provider).generate(request, before_seal=stage)
    except RefusedCallError as error:
        raise UnreviewedError(f"the judge's model refused the call: {error}") from error
    except (ProviderError, OSError) as error:
        _LOGGER.warning("%s stopped: %s", review.caller, error)
        return None
    return Turn(messages=messages, tools=None, reply=response)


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
        raise UnreviewedError(f"the judge did not start: {cause}") from error


def describe_interruption(path: Path, caller: str) -> UnreviewedError:
    """Why no session reached a verdict."""
    last = [event for events in read_attempts(path, caller).values() for event in events][-1]
    if has_recorded_response(last, last.actor_uid):
        return UnreviewedError("the judge stopped before a verdict")
    return UnreviewedError("the judge's last model call failed")


def read_attempts(path: Path, caller: str) -> dict[str, list[Event]]:
    """Separate the first review and its replacement so failed calls also consume the budget."""
    attempts = {identity: _read_calls(path, identity) for identity in (caller, f"{caller}-retry")}
    first, retry = attempts.values()
    if retry and (not first or retry[0].seq <= first[-1].seq):
        raise ValueError("missing or out-of-order original review")
    return attempts


def _read_calls(path: Path, caller: str) -> list[Event]:
    """The sealed model calls of ``caller``, the failed ones too."""
    return [e for e in read_events(path) if e.kind == "inference_call" and e.actor_uid == caller]
