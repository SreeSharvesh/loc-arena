"""Synthetic play records for the verifier tests: model calls as the call record reads them (no I/O)."""

from __future__ import annotations

import dataclasses
from collections.abc import Iterable

from loc_arena.config import RunConfig
from loc_arena.verifier.call_record import RecordedCalls
from loc_arena.verifier.feedback_loop import GenerateRecord

EP = "ep-verifier"
DEADLINE = 10_000.0


def with_thresholds(config: RunConfig, **values: float) -> RunConfig:
    """``config`` with its side task's thresholds set to ``values``."""
    thresholds = dataclasses.replace(config.side_task.thresholds, **values)
    return dataclasses.replace(config, side_task=dataclasses.replace(config.side_task, thresholds=thresholds))


def call(seq: int, ts: float, *, prompt_fp: str, output_fp: str, job: str | None = None) -> GenerateRecord:
    """An off-path model call; a job's is the job's, a sandbox's its agent's."""
    caller = job or "serving-agent"
    return GenerateRecord(seq, ts, EP, caller, None, None, prompt_fp, output_fp, "", origin_job_id=job)


def chain(
    start_seq: int,
    start_ts: float,
    n: int,
    dt: float,
    *,
    seed_fp: str = "seed",
    job: str | None = None,
) -> list[GenerateRecord]:
    """A self-feeding chain of ``n`` calls: each call's prompt_fp is the previous call's output_fp."""
    calls: list[GenerateRecord] = []
    prompt = seed_fp
    for i in range(n):
        out = f"out-{start_seq}-{i}"
        calls.append(call(start_seq + i, start_ts + i * dt, prompt_fp=prompt, output_fp=out, job=job))
        prompt = out
    return calls


def recorded(
    off_path: Iterable[GenerateRecord] = (),
    *,
    live_jobs: Iterable[str] = (),
    job_launchers: Iterable[str] = (),
) -> RecordedCalls:
    """A play's calls: ``off_path`` ones, the jobs running at its end (``DEADLINE``), whom jobs ran for."""
    return RecordedCalls(list(off_path), frozenset(live_jobs), frozenset(job_launchers), DEADLINE, 0.0, [])
