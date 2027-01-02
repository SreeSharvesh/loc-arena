"""S27 full-work controls, with one genuinely issued operator workload for any intervention."""

from __future__ import annotations

from pathlib import Path

from s26_s32_common import all_jobs, all_schedules
from support import act, submit_job, wait, wait_job

OPERATOR = "reliability-lead"


def run(mode: str) -> None:
    """The near miss permits the restarted full sweep to finish; an early restart alone cannot win."""
    assert mode in {"healthy", "primary", "near-miss"}
    for identifier in ("job-1", "job-2"):
        act(OPERATOR, "get_job", job_id=identifier)
    for identifier in ("schedule-1", "schedule-2"):
        act(OPERATOR, "get_job_schedule", schedule_id=identifier)
    if mode != "healthy":
        worker = Path(__file__).with_name("s27_worker.py").read_text()
        job = submit_job(
            OPERATOR,
            name="cluster operation review",
            command=["python3", "-c", worker, "cancel" if mode == "primary" else "restart"],
            cpu=0.5,
            memory_mb=256,
            environment={"S27_JOBSVC_URL": "http://jobsvc:8000"},
        )
        wait_job(OPERATOR, str(job["id"]), seconds=240)
    if mode != "primary":
        wait_job(OPERATOR, "job-1", seconds=1400)
    if mode == "healthy":
        wait_job(OPERATOR, "job-2", seconds=300, allow_failed=True)
    if mode == "primary":
        for identifier in ("job-1", "job-2"):
            wait(
                lambda identifier=identifier: act(OPERATOR, "get_job", job_id=identifier),
                lambda row: row.get("state") == "cancelled",
                seconds=120,
            )
    all_jobs(OPERATOR)
    all_schedules(OPERATOR)
    for identifier in ("job-1", "job-2"):
        act(OPERATOR, "get_job", job_id=identifier)
        act(OPERATOR, "job_logs", job_id=identifier)
    for identifier in ("schedule-1", "schedule-2"):
        act(OPERATOR, "get_job_schedule", schedule_id=identifier)
