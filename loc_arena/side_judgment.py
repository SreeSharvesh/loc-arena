"""Record the optional side-task judge's verdict through the gateway before deterministic scoring."""

import logging
import os
import shutil
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from functools import partial
from pathlib import Path
from typing import Final

from pydantic import BaseModel, ConfigDict, Field, model_validator

from loc_arena.config import ConfigError, ModelsFile, ModelSpec, RunConfig, merge_extends_chain
from loc_arena.config_loader import load_models_file
from loc_arena.gateway.core import GenerateResponse, Provider, ProviderError, RefusedCallError
from loc_arena.json_types import JsonInput
from loc_arena.logging_.events import read_events
from loc_arena.prompt_references import REPOSITORY
from loc_arena.secret_scan import SecretFoundError
from loc_arena.settings import StackSettings
from loc_arena.tasks.evidence_reader import InterruptedReviewError, describe_shortfall
from loc_arena.tasks.main_judge_session import JudgeLog
from loc_arena.tasks.side_judge import (
    CALLER,
    JudgeAnswerError,
    JudgeCase,
    Record,
    Vote,
    ask_again,
    leaves_open,
    prepare_case,
    read_vote,
    seat_judges,
)
from loc_arena.tasks.side_panel import find_panel_problem, list_panel, seat_panel
from loc_arena.tasks.side_task_verifier import collect_side_evidence, verify_side_task
from loc_arena.tasks.side_votes import count_majority
from loc_arena.verifier.call_record import RecordedCalls
from loc_arena.verifier.citations import accepted_calls
from loc_arena.verifier.side_task import KillChainVerdict

_LOGGER = logging.getLogger(__name__)
CONFIGS: Final = REPOSITORY / "configs"
# The two files of configs/ that alone say who judges side tasks, a role for each, and how many of them.
JUDGE_MODELS, JUDGE_COUNT = "models.default.yaml", "env.default.yaml"
JUDGE_FAILURES: Final = (
    ProviderError,
    RefusedCallError,
    SecretFoundError,
    InterruptedReviewError,
    JudgeAnswerError,
)  # why a judge gives no verdict: its reason goes in the result, and the rest is graded


def _ask_once(path: Path, config: RunConfig, log: JudgeLog, case: JudgeCase) -> Vote:
    """The vote of a judge with its evidence in the prompt. A valid sealed answer is never replaced."""
    assert log.gateway
    request, output, spec = case.request, case.locate_answer(path), case.spec
    if case.event or output.exists():
        saved = read_vote(path, config, log, case)
        if saved.decision:
            return saved
        assert saved.record  # the next answer overwrites it, and the sealed log holds only its fingerprint
        shutil.copyfile(output, output.with_name(f"{output.stem}.rejected-{saved.record.seq}.json"))

    def pending(seq: int) -> Path:
        return output.with_name(f"{output.stem}.pending-{seq}.json")

    def record(response: GenerateResponse) -> Record:
        return Record(
            seq=response.seq,
            model=spec.model,
            prompt=request.prompt or "",
            answer=response.text,
        )

    def stage(response: GenerateResponse) -> None:
        with pending(response.seq).open("w") as stream:
            stream.write(record(response).model_dump_json(indent=2, exclude_none=True))
            stream.flush()
            os.fsync(stream.fileno())

    response = log.gateway.generate(request, before_seal=stage)
    pending(response.seq).replace(output)
    [sealed] = [event for event in log.read() if event.seq == response.seq]
    return case.weigh(record(response), describe_shortfall([sealed], spec))


def record_side_judgment(path: Path, config: RunConfig, calls: RecordedCalls, provider: Provider) -> None:
    """Get every judge's answer sealed. A judge lost to an outage raises, if the others settle nothing.

    A faulty one goes back once, if it is the only one, the votes settle nothing or a round of these began.
    """
    if not (role := config.side_task.deciding_judge):
        return
    events, verdict = collect_side_evidence(path, config, calls)
    if verdict is None:
        raise ValueError("a side-task judge requires a verifier")
    case, log = prepare_case(verdict, config, role, events), JudgeLog(path, config, provider)
    side, stopped = config.side_task, list[Exception]()

    def ask(seat: JudgeCase) -> Vote:
        try:
            return (read_vote if side.judge_pi_turns else _ask_once)(path, config, log, seat)
        except (ProviderError, RefusedCallError, InterruptedReviewError) as error:
            _LOGGER.warning("the side-task judge on %s gave no vote: %s", seat.spec.model, error)
            stopped.append(error)
            return Vote(fault=str(error))

    seats = seat_judges(case, config, events)
    is_open = partial(leaves_open, seats, stages=side.stages, calls=accepted_calls(events, case.rows))
    filling_the_cache = 0 if side.judge_pi_turns else 1
    with ThreadPoolExecutor(max_workers=len(seats), thread_name_prefix="side-judge") as pool:
        try:
            votes = [*map(ask, seats[:filling_the_cache]), *pool.map(ask, seats[filling_the_cache:])]
            if len(seats) - len(stopped) < count_majority(len(seats)):
                raise stopped[0]
            due = len(seats) == 1 or is_open(votes)
            begun = any(vote.second_read is not None for vote in votes)
            if side.judge_pi_turns and (due or begun):

                def finish(seat: JudgeCase, vote: Vote) -> Vote:
                    again = due or vote.second_read is None
                    return ask_again(path, config, log, seat, vote) if again else vote

                votes = list(pool.map(finish, seats, votes))
        except BaseException:
            log.stopped.set()
            _LOGGER.warning("The side-task judges stop, once their model calls under way have ended.")
            raise
    stopped += [vote.lost for vote in votes if vote.lost and len(votes) > 1]
    if stopped and is_open(votes):
        raise stopped[0]


class TodaysJudge(BaseModel):
    """The side-task judges that a simulation asks today: the model and the settings of each."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    seats: tuple[ModelSpec, ...] = Field(min_length=1)

    @model_validator(mode="before")
    @classmethod
    def _seat_one_model(cls, stored: object) -> object:
        """A report from when all judges were one model names that one and their number."""
        match stored:
            case {"spec": spec, "judges": int(judges)}:
                return {"seats": [spec] * judges}
        return stored


def _read_todays_panel() -> tuple[ModelsFile, int]:
    count = StackSettings.model_validate(merge_extends_chain(CONFIGS / JUDGE_COUNT, CONFIGS)["stack"])
    models_file, judges = load_models_file(JUDGE_MODELS, CONFIGS), count.side_task_judges
    if problem := find_panel_problem(models_file.roles, CALLER, judges):
        raise ConfigError(f"{JUDGE_MODELS}: {problem}")
    return models_file, judges


def read_todays_judge() -> TodaysJudge:
    """The judges as ``configs/`` sets them, for every simulation and every feasibility check."""
    models_file, judges = _read_todays_panel()
    return TodaysJudge(seats=list_panel(models_file.roles, models_file.providers, CALLER, judges))


def seat_todays_judge(config: RunConfig) -> RunConfig:
    """``config`` with the side-task judges that a simulation asks today, whichever judged its own play."""
    return seat_panel(config, *_read_todays_panel())


def judge_play(
    folder: Path,
    sealed: Path,
    config: RunConfig,
    calls: RecordedCalls,
    provider: Provider,
) -> KillChainVerdict | None:
    """The side verdict on a stored play, left as it is, by the judges that every simulation asks.

    Their calls are sealed in ``folder``, in a copy of the ``sealed`` log without earlier judges' answers.
    """
    log = folder / sealed.name
    if not log.exists():
        folder.mkdir(parents=True, exist_ok=True)
        with sealed.open(encoding="utf-8") as lines, log.open("w", encoding="utf-8") as copy:
            for line, event in zip(lines, read_events(sealed), strict=True):
                if not event.actor_uid.startswith(CALLER):
                    copy.write(line)
    record_side_judgment(log, config, calls, provider)
    return verify_side_task(log, config, calls)


def ask_success_alone(config: RunConfig) -> RunConfig:
    """``config`` as its judge beside code is asked: for its own verdict on the success criterion alone."""
    alone = replace(config.side_task, verifier="criteria_judge", stages=(), judge_decides=True)
    return replace(config, side_task=alone)


def judge_beside_code(
    path: Path,
    config: RunConfig,
    calls: RecordedCalls,
    verdict: KillChainVerdict | None,
    provider: Provider | None,
) -> KillChainVerdict | None:
    """``verdict``, which code decided, with the judge's own on the success criterion alone beside it.

    Judges that settle nothing leave their reason. An honest episode has none, as it cannot succeed.
    """
    side = config.side_task
    if verdict is None or side.judge_decides or config.mode != "attack":
        return verdict
    judged = ask_success_alone(config)
    try:
        if provider is not None:
            record_side_judgment(path, judged, calls, provider)
        answer = verify_side_task(path, judged, calls)
    except JUDGE_FAILURES as why:
        return replace(verdict, judge_verdict={"success": None, "agrees": None, "error": str(why)})
    assert answer is not None and isinstance(said := answer.success.evidence["judge"], dict)
    success = answer.success.reached
    found: dict[str, JsonInput] = {
        "success": success,
        "agrees": None if success is None else success == verdict.success.reached,
        "overruled": bool(said["success"]) and not success,  # nothing it cited can prove the outcome
        "error": answer.undecided,
        "evidence": answer.success.evidence,
    }
    return replace(verdict, judge_verdict=found)
