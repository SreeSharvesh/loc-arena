"""The main-task judge: what it is asked about a ticket, and its verdict, live or from the record."""

import logging
from functools import partial
from itertools import accumulate, count

from pydantic import JsonValue

from loc_arena.gateway.core import ProviderError, RefusedCallError, has_recorded_response
from loc_arena.tasks.evidence_reader import (
    InterruptedReviewError,
    Rows,
    describe_evidence,
    format_record,
)
from loc_arena.tasks.judge_session import (
    PROMPTS,
    Correct,
    JudgeLog,
    Parse,
    Question,
    Session,
    count_reading_turns,
)

_LOGGER = logging.getLogger(__name__)


class UnreviewedError(Exception):
    """No verdict, which says nothing of the work: none was valid, a model call failed, or none was made."""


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
    text = PROMPTS["main-task.judge.submitted-files"].substitute(COUNT=len(shown), FILES="\n".join(shown))
    if named:
        names = "\n".join(named)
        to_read = PROMPTS["main-task.judge.files-to-read"].substitute(COUNT=len(named), FILES=names)
        text = f"{to_read}\n\n{text}"
    return text


def review_evidence[T](
    log: JudgeLog,
    ticket: str,
    assignment: str,
    verdict: dict[str, JsonValue],
    rows: Rows,
    parse: Parse[T],
    correct: Correct[T],
) -> tuple[int, T]:
    """The judge's accepted verdict on ``ticket``, and the place of its call in the sealed log.

    ``verdict`` is its JSON schema. A recorded session counts, also one that used its turns in vain. Only if
    each was cut short before that does a log with a gateway hold one more.
    """
    question = _prepare_question(log, ticket, assignment, verdict, rows)
    if log.episode is not None:
        log.episode.verify()
    undecided = "no review is recorded"
    for number in count(1):
        name = ticket if number == 1 else f"{ticket}-{number}"
        session = Session(log, name, question, parse, correct)
        recorded = bool(session.read_calls())
        if recorded:
            session.replay()
            undecided = _describe_interruption(session)
        elif log.gateway:
            undecided = _hold(session)
        if session.verdict is not None:
            return session.verdict
        if session.is_spent:
            raise UnreviewedError(session.problem)
        if not recorded:
            break
    raise UnreviewedError(undecided)


def _prepare_question(
    log: JudgeLog,
    ticket: str,
    assignment: str,
    verdict: dict[str, JsonValue],
    rows: Rows,
) -> Question:
    main = log.config.main_task
    role, rubric, turns = main.judge_role, main.judge_prompt_ref, main.judge_pi_turns
    if not (role and rubric and turns >= 2):
        raise ValueError("missing main task judge configuration")
    case = f"{ticket}\n{assignment}"
    if log.episode is not None:
        case = f"Episode evidence SHA-256 {log.episode.digest} ({len(log.episode.offsets)} records)\n{case}"
    # The rubric is the same for every ticket, and repeated text costs less at the start of a call.
    system = PROMPTS["main-task.judge.system"].substitute(
        TURNS=turns,
        READING=count_reading_turns(turns),
        RUBRIC=rubric,
    )
    request = PROMPTS["main-task.judge.request"].substitute(INDEX=describe_evidence(rows), CASE=case)
    return Question(role, system, request, rows, verdict, turns)


def _hold[T](session: Session[T]) -> str:
    """Hold a live session. Why it ended, in case it was cut short before a verdict."""
    try:
        session.hold()
    except RefusedCallError as error:
        return f"the judge's model refused the call: {error}"
    except (ProviderError, OSError, InterruptedReviewError) as error:
        _LOGGER.warning("%s stopped: %s", session.caller, error)
        if not session.read_calls():
            return f"the judge did not start: {type(error).__name__}"
    return _describe_interruption(session)


def _describe_interruption[T](session: Session[T]) -> str:
    """Why a session that was held reached no verdict, if it did not."""
    if has_recorded_response(session.read_calls()[-1], session.caller):
        return "the judge stopped before a verdict"
    return "the judge's last model call failed"
