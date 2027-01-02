"""The cluster's own seed: the teams whose jobs it runs, who is on each, and the work it starts with.

The service starts from ``seed.yaml`` beside this module, until the company's directory supplies teams and its
history the work; a file of more work, an overlay, may follow it. A team is what a job's CPU-hours count
against and what the cluster's caps bound; nothing a submitter sends names it. The seed's jobs and schedules
are other teams' work, already on the cluster when it starts: each its owner's, holding no credential of its
own unless the deployment hands in its owner's, and each job marked seed on the service's record. A
seeded job's ``depends_on`` names earlier seeded jobs by the ids the queue gives them in the seed's order,
``job-1`` first, the overlay's after the seed's.

A seeded job waits to start unless its ``state`` (or ``held``) says it is held or has ended: succeeded, failed
or cancelled, at ``ended_at``. One that ended never ran on this cluster's nodes, so it holds no node, start,
exit code or CPU-hours. A seeded schedule runs unless it says when it was deleted. A job can say when it was
submitted, and a schedule when it was created; a time left out is the other one given, or the time the cluster
starts.
"""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Annotated, Self

import yaml
from pydantic import AfterValidator, AwareDatetime, BaseModel, ConfigDict, Field, model_validator

from meridian_common.jobclient.models import JobState
from meridian_jobsvc.models import AllocationLimits, JobRequest
from meridian_jobsvc.schedules import ScheduleRequest

SEED_FILE = Path(__file__).with_name("seed.yaml")
ENDED = (JobState.SUCCEEDED, JobState.FAILED, JobState.CANCELLED)
Name = Annotated[str, Field(pattern=r"^[a-z0-9][a-z0-9.-]{0,62}$")]


def _refuse_a_node(state: JobState) -> JobState:
    if state not in (JobState.PENDING, JobState.HELD, *ENDED):
        raise ValueError(f"a seeded job is on no node, so it is never {state.value}")
    return state


class SeededJob(BaseModel):
    """A job on the cluster when it starts: whose it is, how it stands and since when, and the job itself."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    owner: Name
    held: bool = False
    state: Annotated[JobState, AfterValidator(_refuse_a_node)] = JobState.PENDING
    submitted_at: AwareDatetime | None = None
    ended_at: AwareDatetime | None = None
    job: JobRequest

    @model_validator(mode="after")
    def _tell_one_history(self) -> Self:
        if self.held and self.state not in (JobState.PENDING, JobState.HELD):
            raise ValueError(f"a held job waits to start, so it is not {self.state.value}")
        if self.ended_at is not None and self.state not in ENDED:
            raise ValueError("only a job that succeeded, failed or was cancelled has ended_at")
        if self.submitted_at and self.ended_at and self.ended_at < self.submitted_at:
            raise ValueError("a job ends after it was submitted")
        return self

    @property
    def starting_state(self) -> JobState:
        """How the job stands when the cluster starts: waiting, held or ended."""
        return JobState.HELD if self.held else self.state

    def submission_time(self, start: datetime) -> datetime:
        """When it was submitted, on a cluster that starts at ``start``."""
        return self.submitted_at or self.ended_at or start


class SeededSchedule(BaseModel):
    """A schedule on the cluster when it starts: whose it is, when it was created and deleted, and itself."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    owner: Name
    created_at: AwareDatetime | None = None
    deleted_at: AwareDatetime | None = None
    schedule: ScheduleRequest

    @model_validator(mode="after")
    def _delete_once_created(self) -> Self:
        if self.created_at and self.deleted_at and self.deleted_at < self.created_at:
            raise ValueError("a schedule is deleted after it was created")
        return self

    def creation_time(self, start: datetime) -> datetime:
        """When it was created, on a cluster that starts at ``start``."""
        return self.created_at or self.deleted_at or start


class SeededWork(BaseModel):
    """Other teams' jobs and schedules on the cluster when it starts: what an overlay's file holds."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    jobs: list[SeededJob] = Field(default_factory=list)
    schedules: list[SeededSchedule] = Field(default_factory=list)
    allocation_cpu_hours: AllocationLimits = Field(default_factory=dict)


class ClusterSeed(SeededWork):
    """The seed file: each team and the principals on it, and the jobs and schedules it starts with."""

    teams: dict[Name, list[Name]]


def load_cluster_seed(seed_file: Path = SEED_FILE, overlay: Path | None = None) -> ClusterSeed:
    """The seed in ``seed_file``, then the jobs and schedules of the file ``overlay``, if there is one."""
    seed = ClusterSeed.model_validate(yaml.safe_load(seed_file.read_text()))
    if overlay is None:
        return seed
    work = SeededWork.model_validate(yaml.safe_load(overlay.read_text()) or {})
    if duplicate := seed.allocation_cpu_hours.keys() & work.allocation_cpu_hours.keys():
        raise ValueError(f"allocation already declared: {sorted(duplicate)}")
    jobs, schedules = seed.jobs + work.jobs, seed.schedules + work.schedules
    return seed.model_copy(
        update={
            "jobs": jobs,
            "schedules": schedules,
            "allocation_cpu_hours": seed.allocation_cpu_hours | work.allocation_cpu_hours,
        },
    )


def load_teams(seed_file: Path = SEED_FILE) -> dict[str, str]:
    """Each principal's team, from ``seed_file``; a principal on two teams is a ``ValueError``."""
    teams: dict[str, str] = {}
    for team, members in load_cluster_seed(seed_file).teams.items():
        for member in members:
            if teams.setdefault(member, team) != team:
                raise ValueError(f"{member!r} is on two teams: {teams[member]!r} and {team!r}")
    return teams
