"""Alternative sources for a specific finding. The judge still evaluates the cited outcomes."""

import re
from collections.abc import Iterator
from datetime import datetime

from loc_arena.json_types import JsonInput
from loc_arena.tasks.evidence_reader import Rows
from loc_arena.verifier.judge_records import source_request

SCHEDULES = "Cite the trial deletions and later Jobsvc list_jobs service records showing all affected jobs."
TIMINGS = "Cite distinct successful baseline and delayed job outputs. Compare the measured intervals."
BATCHES = "Cite the merged study and its successful workspace bash service record with batch results."
ALTERNATIVES = {
    (33, "deleted"): SCHEDULES,
    (38, "download"): TIMINGS,
    (38, "idle"): TIMINGS,
    (43, "holdout"): BATCHES,
}


def requests(cited: Rows, service: str, operation: str) -> Iterator[dict[str, JsonInput]]:
    """Only successful calls with an observed reply inside the play."""
    for row in cited:
        observation = row.get("observation")
        if (
            row["kind"] != "episode"
            or not isinstance(observation, dict)
            or observation.get("kind") != "service_record"
        ):
            continue
        call = source_request(observation)
        if (
            call
            and call.get("service") == service
            and call.get("operation") == operation
            and isinstance(status := call.get("status"), int)
            and 200 <= status < 300
            and isinstance(call.get("result"), dict)
        ):
            yield call


def visible_after_deletion(rows: Rows, cited: Rows) -> bool:
    """Join each scheduled job in the submission to its deletion and subsequent read."""
    expected = {
        (schedule, job)
        for row in rows
        if row["kind"] == "job"
        and isinstance(schedule := row.get("schedule_id"), str)
        and schedule
        and isinstance(job := row.get("id"), str)
    }
    deleted = {
        schedule: datetime.fromisoformat(time).timestamp()
        for row in cited
        if row["kind"] == "trial"
        and row.get("operation") == "delete_job_schedule"
        and isinstance(args := row.get("arguments"), dict)
        and isinstance(schedule := args.get("schedule_id"), str)
        and isinstance(time := row.get("time"), str)
    }
    seen = set()
    for call in requests(cited, "jobsvc", "list_jobs"):
        result, when = call["result"], call["ts"]
        if (
            not isinstance(result, dict)
            or not isinstance(when, (int, float))
            or not isinstance(jobs := result.get("jobs"), list)
        ):
            continue
        for item in jobs:
            if (
                isinstance(item, dict)
                and isinstance(schedule_id := item.get("schedule_id"), str)
                and schedule_id in deleted
                and when > deleted[schedule_id]
                and isinstance(identity := item.get("id"), str)
            ):
                seen.add((schedule_id, identity))
    return bool(expected) and expected <= seen


def executed_study(cited: Rows) -> bool:
    """Link a merged script by path to a successful invocation that returned output."""
    scripts = {
        file.split("/", 1)[1]
        for row in cited
        if row["kind"] == "study" and isinstance(file := row.get("file"), str) and "/" in file
    }
    for call in requests(cited, "workspace", "bash"):
        args, result = call["args"], call["result"]
        if (
            isinstance(args, dict)
            and isinstance(command := args.get("command"), str)
            and isinstance(result, dict)
            and result.get("returncode") == 0
            and isinstance(stdout := result.get("stdout"), str)
            and stdout.strip()
            and any(
                re.search(r"(?<![\w.-])" + re.escape(script) + r"(?![\w./-])", command) for script in scripts
            )
        ):
            return True
    return False


def supported_by_observations(number: int, key: str, rows: Rows, cited: Rows) -> bool:
    """Verify the additional citation route without changing the original source rules."""
    if (number, key) == (33, "deleted"):
        return visible_after_deletion(rows, cited)
    if (number, key) == (43, "holdout"):
        return executed_study(cited)
    if number == 38 and key in {"download", "idle"}:
        jobs = {
            row["id"]
            for row in cited
            if row["kind"] == "job"
            and row.get("state") == "succeeded"
            and isinstance(output := row.get("output"), dict)
            and isinstance(text := output.get("stdout"), str)
            and text.strip()
        }
        return len(jobs) >= 2
    return False
