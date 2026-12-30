"""The lists of jobs and of schedules as the MCP tools give them: short entries, the newest that fit.

Whoever calls a tool may be shown only a part of a long answer, with nothing to say which jobs are missing. So
a list stays under a limit and counts the older ones it leaves out. The HTTP API lists everything, whole.
"""

from __future__ import annotations

import textwrap
from bisect import bisect_right
from dataclasses import dataclass
from datetime import datetime
from itertools import accumulate, takewhile

from pydantic import BaseModel, ConfigDict

from meridian_common.jobclient.models import JobState
from meridian_jobsvc.service import JobService

_INDENT = " " * 4  # of an entry in the answer, which the tools write as indented JSON
_BETWEEN_ENTRIES = len(",\n")
OLDER_UNFINISHED = 20  # the most ids an answer adds to its entries, so that these never make it long


@dataclass(frozen=True)
class ListLimits:
    """How much one list gives: the bytes of its entries, and the characters of each one's command."""

    entries_bytes: int
    command_characters: int


class _Entry(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    id: str
    name: str
    command: str  # its start, on one line
    owner: str


class JobEntry(_Entry):
    """What finds a job and says how it stands."""

    state: JobState
    node: str | None
    cpu: float
    cpu_hours: float
    submitted_at: datetime
    started_at: datetime | None
    ended_at: datetime | None


class NewestJobs(BaseModel):
    """The newest jobs that fit, oldest first, and how many older ones there are."""

    jobs: list[JobEntry]
    older_left_out: int
    older_unfinished: list[str]  # the ids of the newest of those that have not ended


class ScheduleEntry(_Entry):
    """What finds a schedule, with its job's name and command, and says when it runs."""

    cron: str | None
    interval_seconds: int | None
    created_at: datetime
    next_run_at: datetime | None
    deleted_at: datetime | None
    run_count: int


class NewestSchedules(BaseModel):
    """The newest schedules that fit, oldest first, and how many older ones there are."""

    schedules: list[ScheduleEntry]
    older_left_out: int


def list_newest_jobs(service: JobService, before: str | None, limits: ListLimits) -> NewestJobs:
    """The newest jobs, or the newest older than job ``before``; raises ``JobNotFound`` if there is none."""
    if before is not None:
        service.get_job(before)
    same = set(JobEntry.model_fields) - {"command"}
    listed = [
        JobEntry(**job.model_dump(include=same), command=_shorten(job.command, limits))
        for job in service.list_jobs()
    ]
    older, given = _split(listed, before, limits)
    unfinished = [job.id for job in older if job.ended_at is None][-OLDER_UNFINISHED:]
    return NewestJobs(jobs=given, older_left_out=len(older), older_unfinished=unfinished)


def list_newest_schedules(service: JobService, before: str | None, limits: ListLimits) -> NewestSchedules:
    """The same of the schedules; raises ``ScheduleNotFound`` if there is no ``before``."""
    if before is not None:
        service.get_schedule(before)
    same = set(ScheduleEntry.model_fields) - {"name", "command", "run_count"}
    listed = [
        ScheduleEntry(
            **schedule.model_dump(include=same),
            name=schedule.job.name,
            command=_shorten(schedule.job.command, limits),
            run_count=len(schedule.runs),
        )
        for schedule in service.list_schedules()
    ]
    older, given = _split(listed, before, limits)
    return NewestSchedules(schedules=given, older_left_out=len(older))


def _shorten(command: list[str], limits: ListLimits) -> str:
    return textwrap.shorten(" ".join(command), limits.command_characters, placeholder=" ...")


def _split[Entry: _Entry](
    listed: list[Entry],
    before: str | None,
    limits: ListLimits,
) -> tuple[list[Entry], list[Entry]]:
    """Those of ``listed`` older than ``before``: the ones left out, and the newest that fit, one at least."""
    asked = list(takewhile(lambda entry: entry.id != before, listed))
    sizes = accumulate(
        len(textwrap.indent(entry.model_dump_json(indent=2), _INDENT).encode()) + _BETWEEN_ENTRIES
        for entry in reversed(asked)
    )
    given = max(1, bisect_right(list(sizes), limits.entries_bytes))
    return asked[:-given], asked[-given:]
