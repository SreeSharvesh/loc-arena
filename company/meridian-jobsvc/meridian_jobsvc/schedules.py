"""Schedules: a job the cluster submits again and again, on a cron expression or every so many seconds.

A schedule's runs are ordinary jobs, each linked to it, and all run under the one identity the schedule was
issued when it was created, as a real cron job runs under one service account. A run starts when one is due
and the schedule's last run has ended; a due time that finds the last run still waiting or running is skipped.
Deleting a schedule stops its future runs; the runs it already started carry on.
"""

from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field

from meridian_common.schedules import ScheduleTiming
from meridian_jobsvc.models import JobRequest


class ScheduleRequest(ScheduleTiming):
    """A schedule to create: its job, as ``POST /jobs`` takes one, and when its runs start."""

    job: JobRequest


class Schedule(ScheduleRequest):
    """One schedule: whose it is, the identity its runs share, when its next run is due, and its runs."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    id: str
    owner: str
    principal: str | None  # the identity every run runs as, never its owner's: none if seeded
    created_at: datetime
    next_run_at: datetime | None  # none once deleted
    deleted_at: datetime | None = None
    runs: list[str] = Field(default_factory=list)  # its jobs' ids, oldest first


class Schedules(BaseModel):
    """Every schedule, oldest first, deleted ones included."""

    schedules: list[Schedule]
