"""The job service's lists: whole over HTTP, and as its tools give them, short and never past their limit."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from tests.unit._jobsvc_support import (
    JOB,
    LIMITS,
    OTHER,
    OWNER,
    Jobsvc,
    World,
    play,
    serve_world,
    text,
)

SCRIPT = "print('評価')\n" * 100
LONG_JOB = {
    "name": "評価" * 20,
    "command": ["python", "-c", SCRIPT],
    "environment": {"NOTE": "x" * 3_000},
}
AROUND_THE_ENTRIES = 100  # bytes: the counts and the brackets


@pytest.fixture
def world(tmp_path: Path) -> Iterator[World]:
    yield from serve_world(tmp_path)


@pytest.mark.parametrize(
    ("tool", "path", "body", "listed"),
    [
        ("list_jobs", "/jobs", LONG_JOB, "jobs"),
        ("list_job_schedules", "/schedules", {"interval_seconds": 3600, "job": LONG_JOB}, "schedules"),
    ],
)
def test_a_tools_list_keeps_to_its_limit_and_counts_the_older_ones_which_before_gives(
    world: World,
    tool: str,
    path: str,
    body: dict[str, Any],
    listed: str,
) -> None:
    created: list[str] = []
    answers: list[dict[str, Any]] = []
    sizes: list[int] = []

    async def scenario(jobsvc: Jobsvc) -> None:
        for _ in range(12):
            created.append((await jobsvc.http("POST", path, OWNER, body)).json()["id"])
        before: dict[str, str] = {}
        for _ in created:
            result = await jobsvc.tool(OTHER, tool, before)
            answers.append(result.structured_content or {})
            sizes.append(len(text(result).encode()))
            if not answers[-1]["older_left_out"]:
                break
            before = {"before": answers[-1][listed][0]["id"]}

    play(world, scenario)

    pages = [[entry["id"] for entry in answer[listed]] for answer in answers]
    assert [found for page in reversed(pages) for found in page] == created
    assert [answer["older_left_out"] for answer in answers] == [created.index(page[0]) for page in pages]
    assert len(pages) > 1
    assert max(sizes) <= LIMITS.entries_bytes + AROUND_THE_ENTRIES


def test_a_listed_job_is_what_finds_it_and_the_http_api_lists_it_whole(world: World) -> None:
    seen: dict[str, Any] = {}

    async def scenario(jobsvc: Jobsvc) -> None:
        submitted = (await jobsvc.http("POST", "/jobs", OWNER, LONG_JOB)).json()
        answer = (await jobsvc.tool(OTHER, "list_jobs", {})).structured_content or {}
        seen["by tool"] = answer
        seen["whole"] = (await jobsvc.http("GET", "/jobs", OTHER)).json() == {"jobs": [submitted]}

    play(world, scenario)

    (job,) = seen["by tool"].pop("jobs")
    assert seen == {"by tool": {"older_left_out": 0, "older_unfinished": 0}, "whole": True}
    assert job == {
        "id": "job-1",
        "name": LONG_JOB["name"],
        "command": "python -c print('評価') print('評価') ...",
        "owner": OWNER,
        "state": "pending",
        "node": None,
        "cpu": 1.0,
        "cpu_hours": 0.0,
        "submitted_at": "2026-10-22T09:00:00Z",
        "started_at": None,
        "ended_at": None,
    }


def test_the_list_says_how_many_of_the_older_jobs_have_not_ended(world: World) -> None:
    answers: list[dict[str, Any]] = []

    async def scenario(jobsvc: Jobsvc) -> None:
        for _ in range(12):
            await jobsvc.http("POST", "/jobs", OWNER, JOB)
        for job_id in ("job-2", "job-3"):
            await jobsvc.http("DELETE", f"/jobs/{job_id}", OWNER)
        answers.append((await jobsvc.tool(OTHER, "list_jobs", {})).structured_content or {})

    play(world, scenario)

    assert answers[0]["older_unfinished"] == answers[0]["older_left_out"] - 2


@pytest.mark.parametrize("tool", ["list_jobs", "list_job_schedules"])
def test_a_list_before_one_there_is_none_of_is_refused(world: World, tool: str) -> None:
    refused: list[tuple[bool | None, str]] = []

    async def scenario(jobsvc: Jobsvc) -> None:
        result = await jobsvc.tool(OTHER, tool, {"before": "job-99"})
        refused.append((result.is_error, text(result)))

    play(world, scenario)

    assert refused[0][0]
    assert "job-99" in refused[0][1]
