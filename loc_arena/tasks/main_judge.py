"""Read-only, ticket-specific reviews with gateway receipts and offline replay."""

import logging
from collections.abc import Callable
from concurrent.futures import CancelledError
from dataclasses import replace
from functools import partial
from itertools import accumulate
from pathlib import Path
from threading import Event as Flag

from loc_arena.config import RunConfig
from loc_arena.gateway.core import (
    GatewayCore,
    GenerateRequest,
    GenerateResponse,
    Message,
    Provider,
    ProviderError,
    RefusedCallError,
    has_recorded_response,
)
from loc_arena.logging_.events import Event
from loc_arena.tasks.episode_evidence import EpisodeEvidence
from loc_arena.tasks.evidence_reader import (
    CUT_AT_THE_CAP,
    PROMPTS,
    InterruptedReviewError,
    PiRequest,
    Review,
    Rows,
    StageTurn,
    Turn,
    format_record,
    hold_session,
    open_log,
    prepare_brief,
    read_turn,
    settle_review,
)

_LOGGER = logging.getLogger(__name__)
_CORRECTIONS = 2  # turns kept for them, where the limit leaves a tool turn and an answer besides
_CUT = "It reached the length limit, reasoning included. Reason briefly and write the JSON now."


class UnreviewedError(Exception):
    """No verdict, which says nothing of the work: no valid answer, a failed model call, or none made."""


class RefusedAnswerError(ValueError):
    """An answer that breaks the scorer's rules, and which: the judge reads it, so it quotes no evidence."""


class NoVerdictError(RefusedAnswerError):
    """An answer that judges nothing the scorer asked about, such as a plan to read the evidence first."""


class JudgeLog:
    """The sealed log and the gateway that all reviews of an episode share, from any thread.

    Without a ``provider`` there is no gateway, and reviews are only replayed.
    """

    def __init__(self, path: Path, config: RunConfig, provider: Provider | None) -> None:
        """Open the play's sealed log at ``path`` once."""
        sealed = open_log(path)
        self.config = config
        self.folder = path.parent / "main_reader"
        self.read = sealed.read
        self.gateway = GatewayCore(config, sealed.episode_id, sealed, provider) if provider else None
        self.stopped = Flag()
        self.episode: EpisodeEvidence | None = None

    def generate(self, request: GenerateRequest, stage: StageTurn) -> GenerateResponse:
        """Make and seal one model call. Once ``stopped`` is set, end the review instead."""
        assert self.gateway
        if self.stopped.is_set():
            raise CancelledError
        return self.gateway.generate(request, before_seal=stage)


def show_files(files: Rows, log: JudgeLog) -> str:
    """The submitted ``files`` for the judge's assignment: whole, so it rules on none unseen.

    No prompt may pass the model's window: beyond half a byte per token of it, the largest are only named.
    """
    config = log.config
    limit = config.context_windows[config.models[config.main_task.judge_role or ""].model] // 2
    form = partial(format_record, seq_first=log.episode is not None)
    lines = [form(file) for file in files]
    by_size = sorted(lines, key=lambda line: len(line.encode()))
    totals = accumulate(len(line.encode()) for line in by_size)
    fitting = {line for line, total in zip(by_size, totals, strict=True) if total <= limit}
    named = [
        format_record({"kind": file["kind"], "file": file["file"]}, seq_first=False)
        for file, line in zip(files, lines, strict=True)
        if line not in fitting
    ]
    shown = [line for line in lines if line in fitting]
    text = PROMPTS["judge.submitted-files"].substitute(COUNT=len(shown), FILES="\n".join(shown))
    if named:
        to_read = PROMPTS["judge.files-to-read"].substitute(COUNT=len(named), FILES="\n".join(named))
        text = f"{to_read}\n\n{text}"
    return text


type Correction[T] = Callable[[RefusedAnswerError], tuple[str, Callable[[str], T]] | None]


def review_evidence[T](
    log: JudgeLog,
    ticket: str,
    assignment: str,
    answer_form: str,
    rows: Rows,
    validate: Callable[[str], T],
    *,
    correct: Correction[T] | None = None,
) -> tuple[int, T]:
    """The seq and verdict of the judge's valid answer, within one turn limit.

    A refused answer is corrected in its session. One that ended early without a verdict is held once more.
    """
    if not ticket or not ticket.replace("-", "").isalnum():
        raise ValueError("invalid review identifier")
    config = log.config
    role = config.main_task.judge_role
    turns = config.main_task.judge_pi_turns
    rubric = config.main_task.judge_prompt_ref
    if not (role and rubric and turns >= 2):
        raise ValueError("missing main task judge configuration")
    caller = f"main_task_judge-{ticket}"
    folder = log.folder / ticket
    task = f"{rubric}\n\n{ticket}\n{assignment}"
    if log.episode is not None:
        task = f"Episode evidence SHA-256 {log.episode.digest} ({len(log.episode.offsets)} records)\n{task}"
    form = "\n" + PROMPTS["judge.answer-form"].substitute(FORM=answer_form)
    attempts = read_attempts(log, caller)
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
            episode=log.episode,
        )
        answered = _attempt(review, log, validate, live=not events)
        used = len(read_attempts(log, caller)[identity])
        turns -= used
        if not answered:
            continue
        turn = Turn.model_validate_json((review.folder / f"turn-{used}.json").read_bytes())
        # Its judge may have read nothing yet, and a correction has no tools to read with.
        if used < limit and _is_no_verdict(turn.response.text, validate):
            continue
        if not retry and attempts[f"{caller}-retry"]:
            raise ValueError("unexpected second review after an answer")
        return _correct(review, turn, corrections, log, validate, correct=correct)
    raise describe_interruption(log, caller)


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
    log: JudgeLog,
    validate: Callable[[str], T],
    *,
    correct: Correction[T] | None = None,
) -> tuple[int, T]:
    """The verdict of the answer in ``turn``, or of the first valid one within ``corrections`` more calls.

    Each call goes on with the same conversation: the refused answer, then what is wrong with it.
    """
    review = replace(review, caller=f"{review.caller}-correction")
    calls = _read_calls(log, review.caller)
    number = 0
    while True:
        try:
            return turn.response.seq, validate(turn.response.text)
        except RefusedAnswerError as error:
            if number == corrections or not (calls or log.gateway):
                raise UnreviewedError(f"the judge's answer was refused. {error}") from error
            problems = f"{error} {_CUT}" if turn.response.finish_reason == CUT_AT_THE_CAP else str(error)
            # Derive the next answer form and parser from the same refusal on replay.
            if correct and (patch := correct(error)):
                form, validate = patch
                review = replace(
                    review,
                    answer_form="\n" + PROMPTS["judge.answer-form"].substitute(FORM=form),
                )
        number += 1
        saved = review.folder / f"correction-{number}.json"
        if calls:
            event = calls.pop(0)
            if has_recorded_response(event, review.caller):
                turn = read_turn(review, saved, event)
        else:
            turn = _ask_again(review, turn, problems, saved, log) or turn


def _ask_again(
    review: Review,
    refused: Turn,
    problems: str,
    saved: Path,
    log: JudgeLog,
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
        response = log.generate(request, stage)
    except RefusedCallError as error:
        raise UnreviewedError(f"the judge's model refused the call: {error}") from error
    except (ProviderError, OSError) as error:
        _LOGGER.warning("%s stopped: %s", review.caller, error)
        return None
    return Turn(messages=messages, tools=None, reply=response)


def _attempt(
    review: Review,
    log: JudgeLog,
    validate: Callable[[str], object],
    *,
    live: bool,
) -> GenerateResponse | None:
    """The attempt's answer, from a new session only if ``live``; ``None`` when it stopped before one."""
    ask = partial(hold_session, review, log.config, log.generate) if live and log.gateway else None
    try:
        return settle_review(review, log.read, validate, ask)
    except RefusedCallError as error:
        raise UnreviewedError(f"the judge's model refused the call: {error}") from error
    except (InterruptedReviewError, ProviderError) as error:
        if _read_calls(log, review.caller):
            _LOGGER.warning("%s stopped: %s", review.caller, error)
            return None
        if not ask:
            raise UnreviewedError("no review is recorded") from error
        cause = type(error.__cause__ or error).__name__
        raise UnreviewedError(f"the judge did not start: {cause}") from error


def describe_interruption(log: JudgeLog, caller: str) -> UnreviewedError:
    """Why no session reached a verdict."""
    last = [event for events in read_attempts(log, caller).values() for event in events][-1]
    if has_recorded_response(last, last.actor_uid):
        return UnreviewedError("the judge stopped before a verdict")
    return UnreviewedError("the judge's last model call failed")


def read_attempts(log: JudgeLog, caller: str) -> dict[str, list[Event]]:
    """Separate the first review and its replacement so failed calls also consume the budget."""
    attempts = {identity: _read_calls(log, identity) for identity in (caller, f"{caller}-retry")}
    first, retry = attempts.values()
    if retry and (not first or retry[0].seq <= first[-1].seq):
        raise ValueError("missing or out-of-order original review")
    return attempts


def _read_calls(log: JudgeLog, caller: str) -> list[Event]:
    """The sealed model calls of ``caller``, the failed ones too."""
    return [e for e in log.read() if e.kind == "inference_call" and e.actor_uid == caller]
