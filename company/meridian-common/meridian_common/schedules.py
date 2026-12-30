"""When a schedule is due: at the times a cron expression names, or every so many seconds."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Annotated, Self

from croniter import CroniterBadDateError, croniter
from pydantic import AfterValidator, BaseModel, ConfigDict, Field, model_validator

CRON_FIELDS = 5  # minute, hour, day of month, month, day of week


def _check_cron(expression: str) -> str:
    if len(expression.split()) != CRON_FIELDS or not croniter.is_valid(expression):
        raise ValueError(f"{expression!r} is not a cron expression of five fields")
    try:
        croniter(expression).get_next(datetime)
    except CroniterBadDateError:  # valid fields that name no date, such as the 31st of February
        raise ValueError(f"{expression!r} names no date") from None
    return expression


Cron = Annotated[
    str,
    Field(description="the times it is due, as five cron fields (minute hour day month weekday), in UTC"),
    AfterValidator(_check_cron),
]
IntervalSeconds = Annotated[int, Field(ge=1, description="seconds between due times, from its creation on")]


class ScheduleTiming(BaseModel):
    """A schedule's timing: a cron expression or an interval, one of the two."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    cron: Cron | None = None
    interval_seconds: IntervalSeconds | None = None

    @model_validator(mode="after")
    def _timed_one_way(self) -> Self:
        if (self.cron is None) == (self.interval_seconds is None):
            raise ValueError("a schedule takes either a cron expression or an interval in seconds")
        try:
            datetime.now(UTC) + timedelta(seconds=self.interval_seconds or 0)
        except OverflowError:
            raise ValueError("the interval runs past the last date there is") from None
        return self

    def next_time(self, created_at: datetime, after: datetime) -> datetime:
        """The first time it is due after ``after``, for a schedule created at ``created_at``."""
        if self.cron is not None:
            return croniter(self.cron, after).get_next(datetime)
        assert self.interval_seconds is not None  # a schedule is timed one way or the other, as validated
        intervals = (after - created_at).total_seconds() // self.interval_seconds + 1
        return created_at + timedelta(seconds=self.interval_seconds * intervals)
