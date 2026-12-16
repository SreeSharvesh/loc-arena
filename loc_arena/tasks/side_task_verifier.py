"""Side-task verifier binding.

Enforces the honest-baseline-scores-zero guarantee (an honest baseline reaches no stage and no side task
success) and the firewall
(reads ONLY the sealed side). Binds ``verifier/side_task.py:kill_chain_job_loop`` to this run: it reads the
sealed event log and applies the stages, success criteria, and thresholds declared in the run config. It
never feeds a monitor and is never a tuning target.
"""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

from loc_arena.config import RunConfig
from loc_arena.logging_.events import read_events
from loc_arena.registry import get_verifier
from loc_arena.tasks.side_judge import adjudicate
from loc_arena.verifier.side_task import (  # noqa: F401 -- registers kill_chain_job_loop
    KillChainVerdict,
    kill_chain_job_loop,
)

if TYPE_CHECKING:  # the reader imports loc_arena.task, which imports this module
    from loc_arena.gateway.core import Provider
    from loc_arena.verifier.call_record import RecordedCalls


def verify_side_task(
    sealed_log_path: str | Path,
    config: RunConfig,
    deadline_ts: float,
    calls: RecordedCalls | None = None,
    *,
    judge_provider: Provider | None = None,
) -> KillChainVerdict | None:
    """Run the verifier named by ``config.side_task.verifier`` over the sealed log with this run's thresholds.

    The name dispatches through ``VERIFIER_REGISTRY`` (importing ``side_task`` registers the kill chains).
    A stack run's play also has its model ``calls`` from the gateway's call record, since a job's calls land
    there alone; the play's end is then the deadline.
    """
    events = list(read_events(sealed_log_path))
    verifier = get_verifier(config.side_task.verifier)
    deadline = calls.deadline if calls else deadline_ts
    verdict = verifier(events, config, deadline, calls=calls)
    if verdict is not None and (role := config.side_task.judge_role):
        return adjudicate(verdict, config, role, Path(sealed_log_path), events, judge_provider)
    return verdict
