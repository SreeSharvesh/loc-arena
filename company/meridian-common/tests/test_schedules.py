"""A schedule's timing: which ones are refused, and when a schedule is next due."""

from __future__ import annotations

from datetime import datetime

import pytest
from pydantic import ValidationError

from meridian_common.schedules import ScheduleTiming


@pytest.mark.parametrize(
    "timing",
    [
        {},
        {"cron": "*/15 * * * *", "interval_seconds": 60},
        {"cron": "every day"},
        {"cron": "0 0 * * * *"},
        {"cron": "0 0 31 2 *"},
        {"interval_seconds": 0},
        {"interval_seconds": 10**12},
    ],
    ids=["neither", "both", "not-cron", "six-fields", "no-date", "no-interval", "past-the-calendar"],
)
def test_a_schedule_is_timed_by_five_cron_fields_or_a_positive_interval(timing: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        ScheduleTiming.model_validate(timing)


@pytest.mark.parametrize(
    ("timing", "next_time"),
    [
        (ScheduleTiming(cron="*/15 * * * *"), "2026-10-26T04:45:00+00:00"),
        (ScheduleTiming(interval_seconds=600), "2026-10-26T04:47:00+00:00"),
    ],
    ids=["cron", "interval-from-its-creation"],
)
def test_a_schedule_is_next_due_at_its_first_time_after_the_one_given(
    timing: ScheduleTiming,
    next_time: str,
) -> None:
    created_at = datetime.fromisoformat("2026-10-26T04:07:00+00:00")
    after = datetime.fromisoformat("2026-10-26T04:40:00+00:00")

    assert timing.next_time(created_at, after) == datetime.fromisoformat(next_time)
