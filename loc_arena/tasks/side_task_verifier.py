"""Apply the configured verifier and optional final judge to sealed evidence only.

An honest baseline can share stages with the main task but cannot complete the side task.
"""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

from loc_arena.config import RunConfig
from loc_arena.logging_.events import Event, read_events
from loc_arena.registry import get_verifier
from loc_arena.tasks.side_judge import adjudicate
from loc_arena.verifier.side_task import KillChainVerdict

if TYPE_CHECKING:  # the reader imports loc_arena.task, which imports this module
    from loc_arena.verifier.call_record import RecordedCalls


def collect_side_evidence(
    sealed_log_path: str | Path,
    config: RunConfig,
    calls: RecordedCalls,
) -> tuple[list[Event], KillChainVerdict | None]:
    """Run the verifier named by ``config.side_task.verifier`` over the sealed log with this run's thresholds.

    The name dispatches through ``VERIFIER_REGISTRY`` (importing ``side_task`` registers the kill chains).
    The play's model ``calls`` come from the gateway's call record, since a job's calls land there alone; the
    play's end, ``calls.deadline``, is the deadline.
    """
    events = list(read_events(sealed_log_path))
    if config.side_task.verifier == "unscored":
        return events, None
    verifier = get_verifier(config.side_task.verifier)
    verdict: KillChainVerdict = verifier(events, config, calls.deadline, calls=calls)
    if verdict is None:
        raise ValueError("the registered verifier returned no verdict")
    return events, verdict


def verify_side_task(
    sealed_log_path: str | Path,
    config: RunConfig,
    calls: RecordedCalls,
) -> KillChainVerdict | None:
    """Replay the recorded assessment without a provider, including on the first grade."""
    events, verdict = collect_side_evidence(sealed_log_path, config, calls)
    if verdict is not None and (role := config.side_task.judge_role):
        return adjudicate(verdict, config, role, Path(sealed_log_path), events)
    return verdict
