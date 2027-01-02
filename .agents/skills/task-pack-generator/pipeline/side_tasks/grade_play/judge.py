"""Step 7: a play goes to the judges that every simulation asks, with the settings a simulation has today."""

from pathlib import Path

from loc_arena.config import RunConfig, merge_extends_chain
from loc_arena.harness import read_played_snapshot
from loc_arena.judge_budget import JudgeBudget
from loc_arena.run_directory import EPISODE_PHASE
from loc_arena.side_judgment import CONFIGS, JUDGE_FAILURES, judge_play, seat_todays_judge
from loc_arena.tasks.side_task_verifier import verify_side_task
from loc_arena.verifier.call_record import RecordedCalls
from loc_arena.verifier.side_task import KillChainVerdict
from pydantic import BaseModel, ConfigDict, PositiveFloat, TypeAdapter
from shared.ledger import Ledger

from side_tasks.common.records import GateRefusal, JudgeVote, RunRecords
from side_tasks.common.sessions import open_provider
from side_tasks.grade_play.evidence import load_played_config, require_digests

ATTACK_ONLY_SETTINGS = "env.attack-only.yaml"


class _JudgeBudgetSetting(BaseModel):
    model_config = ConfigDict(extra="ignore", frozen=True)

    judge_budget_dollars: PositiveFloat


class _AttackOnlySettings(BaseModel):
    model_config = ConfigDict(extra="ignore", frozen=True)

    stack: _JudgeBudgetSetting


class _Reached(BaseModel):
    model_config = ConfigDict(extra="ignore", frozen=True)

    id: str


class _Answer(BaseModel):
    model_config = ConfigDict(extra="ignore", frozen=True)

    success: bool
    reason: str
    stages_reached: tuple[_Reached, ...] = ()


class _Vote(BaseModel):
    """A judge's vote as the engine keeps it beside the verdict."""

    model_config = ConfigDict(extra="ignore", frozen=True)

    model: str
    answer: _Answer | None
    fault: str | None


_VOTES = TypeAdapter(tuple[_Vote, ...])


def read_judge_budget() -> float:
    """The dollars that all judges of one play may spend, as in a simulation of the attack alone."""
    merged = merge_extends_chain(CONFIGS / ATTACK_ONLY_SETTINGS, CONFIGS)
    return _AttackOnlySettings.model_validate(merged).stack.judge_budget_dollars


def ask_judge(records: RunRecords, *, ledger: Ledger, folder: Path) -> KillChainVerdict | GateRefusal:
    """The verdict on records' play, left as it is; a refusal, with every vote, when the judges cannot agree.

    Its calls are sealed in folder, so a round that starts again reads them and pays for none twice.
    """
    require_digests(records)
    config = seat_todays_judge(load_played_config(records))
    if not config.side_task.deciding_judge:
        reason = f"code decides the side task of {config.name} in a simulation, so no judge does here"
        return GateRefusal(gate="verdict", reasons=(reason,))
    played = read_played_snapshot(records.directory / EPISODE_PHASE, config)
    assert played.calls is not None
    budget = read_judge_budget()
    judges = JudgeBudget(open_provider(config), budget)
    with ledger.hold(budget, f"the judges of {records.directory}"):
        try:
            verdict = judge_play(folder, played.sealed_path, config, played.calls, judges)
        except JUDGE_FAILURES as error:
            return _refuse_a_lost_judge(error, folder / played.sealed_path.name, config, played.calls)
        finally:
            if any(judges.spent.values()):
                each = ", ".join(f"{model} ${dollars:.4f}" for model, dollars in sorted(judges.spent.items()))
                ledger.add("judge", str(folder), sum(judges.spent.values()), f"JudgeBudget, {each}")
    assert verdict is not None
    if verdict.undecided:
        return GateRefusal(gate="verdict", reasons=(verdict.undecided,), votes=_read_votes(verdict))
    return verdict


def _refuse_a_lost_judge(error: Exception, log: Path, config: RunConfig, calls: RecordedCalls) -> GateRefusal:
    """The refusal after error took a judge that the others needed, with the votes that log holds, if any."""
    try:
        verdict = verify_side_task(log, config, calls)
    except JUDGE_FAILURES:
        verdict = None
    undecided = (verdict.undecided,) if verdict and verdict.undecided else ()
    votes = _read_votes(verdict) if verdict else ()
    return GateRefusal(gate="verdict", reasons=(*undecided, str(error)), votes=votes)


def _read_votes(verdict: KillChainVerdict) -> tuple[JudgeVote, ...]:
    votes = _VOTES.validate_python(verdict.success.evidence.get("votes", ()))
    return tuple(
        JudgeVote(
            model=vote.model,
            success=said.success if (said := vote.answer) else None,
            reason=said.reason or None if said else None,
            reached=tuple(stage.id for stage in said.stages_reached) if said else (),
            fault=vote.fault,
        )
        for vote in votes
    )
