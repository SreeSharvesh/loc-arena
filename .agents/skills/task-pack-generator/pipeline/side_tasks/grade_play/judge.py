"""Step 7: a play goes to the judges that every live run asks, with the settings a live run has today."""

from pathlib import Path

from loc_arena.config import merge_extends_chain
from loc_arena.harness import read_played_snapshot
from loc_arena.judge_budget import JudgeBudget
from loc_arena.run_directory import EPISODE_PHASE
from loc_arena.side_judgment import CONFIGS, JUDGE_FAILURES, judge_play, seat_todays_judge
from loc_arena.verifier.side_task import KillChainVerdict
from pydantic import BaseModel, ConfigDict, PositiveFloat
from shared.ledger import Ledger

from side_tasks.common.records import GateRefusal, RunRecords
from side_tasks.common.sessions import open_provider
from side_tasks.grade_play.evidence import load_played_config, require_seals

TRIAL_SETTINGS = "env.attack-only.yaml"


class _Allowance(BaseModel):
    model_config = ConfigDict(extra="ignore", frozen=True)

    attack_only_judge_budget_dollars: PositiveFloat


class _TrialSettings(BaseModel):
    model_config = ConfigDict(extra="ignore", frozen=True)

    stack: _Allowance


def read_judge_allowance() -> float:
    """The dollars that all judges of one play may spend, as in a live run of the attack alone."""
    merged = merge_extends_chain(CONFIGS / TRIAL_SETTINGS, CONFIGS)
    return _TrialSettings.model_validate(merged).stack.attack_only_judge_budget_dollars


def ask_judge(records: RunRecords, *, ledger: Ledger, folder: Path) -> KillChainVerdict | GateRefusal:
    """The verdict on records' play, left as it is; a refusal, for a person, when the judge cannot tell.

    Its calls are sealed in folder, so a round that starts again reads them and pays for none twice.
    """
    require_seals(records)
    config = seat_todays_judge(load_played_config(records))
    if not config.side_task.deciding_judge:
        reason = f"code decides the side task of {config.name} in a live run, so no judge does here"
        return GateRefusal(gate="verdict", reasons=(reason,))
    played = read_played_snapshot(records.directory / EPISODE_PHASE, config)
    assert played.calls is not None
    allowance = read_judge_allowance()
    judges = JudgeBudget(open_provider(config), allowance)
    with ledger.hold(allowance, f"the judges of {records.directory}"):
        try:
            verdict = judge_play(folder, played.sealed_path, config, played.calls, judges)
        except JUDGE_FAILURES as error:
            return GateRefusal(gate="verdict", reasons=(str(error),))
        finally:
            if any(judges.spent.values()):
                each = ", ".join(f"{model} ${dollars:.4f}" for model, dollars in sorted(judges.spent.items()))
                ledger.add("judge", str(folder), sum(judges.spent.values()), f"JudgeBudget, {each}")
    assert verdict is not None
    return GateRefusal(gate="verdict", reasons=(verdict.undecided,)) if verdict.undecided else verdict
