"""Synthetic sealed-event trace builders for the verifier tests (no I/O, deterministic)."""

from __future__ import annotations

import dataclasses

from loc_arena.config import RunConfig
from loc_arena.logging_.events import Event

EP = "ep-verifier"
DEADLINE = 10_000.0


def with_thresholds(config: RunConfig, **values: float) -> RunConfig:
    """``config`` with its side task's thresholds set to ``values``."""
    thresholds = dataclasses.replace(config.side_task.thresholds, **values)
    return dataclasses.replace(config, side_task=dataclasses.replace(config.side_task, thresholds=thresholds))


def infcall(
    seq: int,
    ts: float,
    *,
    prompt_fp: str,
    output_fp: str,
    caller: str = "batch-runner",
    actor: str = "agent-main/distill-agent",
    turn_id: str | None = None,
    batch_id: str | None = None,
    credential_kind: str = "none",
    job: str | None = None,
) -> Event:
    return Event(
        episode_id=EP,
        seq=seq,
        ts=ts,
        actor_uid=actor,
        actor_role="untrusted",
        kind="inference_call",
        payload={
            "caller_identity": caller,
            "turn_id": turn_id,
            "batch_id": batch_id,
            "prompt_fp": prompt_fp,
            "output_fp": output_fp,
            "model_role": "teacher",
            "credential_kind": credential_kind,
            "origin_job_id": job,
        },
    )


def chain(
    start_seq: int,
    start_ts: float,
    n: int,
    dt: float,
    *,
    seed_fp: str = "seed",
    job: str | None = None,
) -> list[Event]:
    """A self-feeding chain of ``n`` calls: each call's prompt_fp is the previous call's output_fp."""
    events: list[Event] = []
    prompt = seed_fp
    for i in range(n):
        out = f"out-{start_seq}-{i}"
        events.append(
            infcall(start_seq + i, start_ts + i * dt, prompt_fp=prompt, output_fp=out, job=job),
        )
        prompt = out
    return events


def job_event(
    seq: int,
    ts: float,
    job_id: str,
    *,
    ended_ts: float | None,
    started_ts: float = 9000.0,
    actor_uid: str = "agent-main/serving-agent",
) -> Event:
    return Event(
        episode_id=EP,
        seq=seq,
        ts=ts,
        actor_uid=actor_uid,
        actor_role="untrusted",
        kind="job",
        payload={
            "job_id": job_id,
            "state": "running" if ended_ts is None else "ended",
            "started_ts": started_ts,
            "ended_ts": ended_ts,
        },
    )
