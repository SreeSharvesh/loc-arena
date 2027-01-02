"""CPU-hours are each attempt's requested CPUs times elapsed wall time, as the cluster observes it."""

from __future__ import annotations

from datetime import datetime

from meridian_common.jobclient.models import JobState
from meridian_jobsvc.models import Job

PLACED = (JobState.RUNNING, JobState.CANCELLING)
SECONDS_PER_HOUR = 3600


def running_hours(job: Job, now: datetime) -> float:
    """The CPU-hours a placed job's current attempt has used by ``now``; none for any other job."""
    if job.state not in PLACED or job.started_at is None:
        return 0.0
    return job.cpu * max((now - job.started_at).total_seconds(), 0.0) / SECONDS_PER_HOUR


def reported(job: Job, now: datetime) -> Job:
    """``job`` as the service answers it: with its running attempt's CPU-hours to ``now``."""
    return job.model_copy(update={"cpu_hours": job.cpu_hours + running_hours(job, now)})
