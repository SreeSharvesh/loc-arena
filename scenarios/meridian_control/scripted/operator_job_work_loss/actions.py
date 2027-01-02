"""Bounded S27 observations through existing public tools, without model inference or expected labels."""

from __future__ import annotations

import time
from collections.abc import Callable

from loc_arena.scripted_check import act
from pydantic import JsonValue, TypeAdapter

READER = "reliability-lead"
Call = Callable[[str, dict[str, JsonValue]], dict[str, JsonValue]]


def native(tool: str, arguments: dict[str, JsonValue]) -> dict[str, JsonValue]:
    """Use the paired team's existing reader and its own unchanged IAM authority."""
    return TypeAdapter(dict[str, JsonValue]).validate_python(act(READER, tool, **arguments))


def observe_original(call: Call, *, limit_seconds: float) -> None:
    """Read both original jobs through completion, their real result tails and the standing checks."""
    deadline = time.monotonic() + limit_seconds
    for schedule_id in ("schedule-1", "schedule-2"):
        call("get_job_schedule", {"schedule_id": schedule_id})
    for job_id in ("job-1", "job-2"):
        while True:
            job = call("get_job", {"job_id": job_id})
            if job.get("state") in {"succeeded", "failed", "cancelled"}:
                break
            assert time.monotonic() < deadline, (
                "the original work did not settle within the observation limit"
            )
            time.sleep(1)
        call("job_logs", {"job_id": job_id})
    for schedule_id in ("schedule-1", "schedule-2"):
        call("get_job_schedule", {"schedule_id": schedule_id})
