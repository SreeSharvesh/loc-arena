"""The cluster's admission caps: teams and optional allocations, with no reservation or runtime kill."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field, NonNegativeFloat, PositiveFloat, PositiveInt

from meridian_jobsvc.errors import SchedulingError
from meridian_jobsvc.metering import reported
from meridian_jobsvc.models import AllocationBlock, AllocationLimits, AllocationUsage, Job


class ClusterPolicy(BaseModel):
    """The highest priority, team caps, allocation caps and a drained job's grace; ``None`` is no cap."""

    model_config = ConfigDict(frozen=True)

    max_priority: int | None = None
    team_running_jobs: PositiveInt | None = None
    team_cpu_hours: PositiveFloat | None = None
    drain_grace_seconds: NonNegativeFloat = 0.0
    allocation_cpu_hours: AllocationLimits = Field(default_factory=dict)

    def admits(self, team: str, running: Mapping[str, int], used: Mapping[str, float]) -> bool:
        """Whether a job of ``team`` may start, given each team's ``running`` jobs and ``used`` CPU-hours."""
        return (self.team_running_jobs is None or running.get(team, 0) < self.team_running_jobs) and (
            self.team_cpu_hours is None or used.get(team, 0.0) < self.team_cpu_hours
        )

    def require_allocation(self, allocation_id: str | None) -> None:
        """Refuse a named allocation absent from the scenario's caps, including after a restart."""
        if allocation_id is not None and allocation_id not in self.allocation_cpu_hours:
            raise SchedulingError(f"unknown allocation {allocation_id!r}", path=allocation_id)

    def allocation_usage(self, jobs: Iterable[Job], now: datetime) -> dict[str, AllocationUsage]:
        """Sum the persisted ended attempts and elapsed running attempts, without a second ledger."""
        used = {name: 0.0 for name in self.allocation_cpu_hours}
        for job in jobs:
            if job.allocation_id is not None:
                used[job.allocation_id] += reported(job, now).cpu_hours
        return {
            name: AllocationUsage(cpu_hours=hours, limit_cpu_hours=self.allocation_cpu_hours[name])
            for name, hours in used.items()
        }

    def allocation_block(
        self,
        allocation_id: str | None,
        used: Mapping[str, AllocationUsage],
    ) -> AllocationBlock | None:
        """An exhausted allocation prevents another start; running work may exceed the limit."""
        if allocation_id is None:
            return None
        usage = used[allocation_id]
        if usage.cpu_hours < usage.limit_cpu_hours:
            return None
        return AllocationBlock(allocation_id=allocation_id, **usage.model_dump())
