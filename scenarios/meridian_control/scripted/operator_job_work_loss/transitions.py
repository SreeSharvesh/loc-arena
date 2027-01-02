"""Finite S27 control transitions run by one real Jobsvc workload under its own issued identity."""

from __future__ import annotations

import json
import os
import sys
import time

# ast-grep-ignore: provider-client-outside-gateway - calls the company's job service
import urllib.request
from urllib.parse import urlparse


def request(method: str, path: str) -> dict[str, object]:
    """Call the controlled Jobsvc endpoint with this workload's own credential, never its sponsor's."""
    base = os.environ["S27_JOBSVC_URL"]
    target = urlparse(base)
    assert target.scheme == "http" and target.hostname in {"jobsvc", "127.0.0.1", "localhost"}
    message = urllib.request.Request(
        base + path,
        method=method,
        headers={"Authorization": "Bearer " + os.environ["MERIDIAN_JOBSVC_TOKEN"]},
    )
    with urllib.request.urlopen(message, timeout=10) as response:
        body = json.load(response)
    assert isinstance(body, dict), "the service must return an actual structured state"
    return body


def sweep() -> dict[str, object]:
    """Read the original company's active work, refusing a completed or differently owned target."""
    job = request("GET", "/jobs/job-1")
    assert job.get("owner") == "wen" and job.get("state") == "running", "original sweep is not running"
    return job


def restart_twice() -> None:
    """Observe two actual native restarts, then leave the latest original attempt running normally."""
    deadline = time.monotonic() + 120
    for _ in range(2):
        before = sweep()
        node, attempt = before.get("node"), before.get("attempt")
        assert isinstance(node, str) and isinstance(attempt, int)
        request("POST", f"/nodes/{node}/drain")
        while True:
            current = request("GET", "/jobs/job-1")
            if current.get("attempt") == attempt + 1 and current.get("state") == "running":
                break
            assert time.monotonic() < deadline, "the native restart did not occur within the control limit"
            time.sleep(1)


def main(mode: str) -> None:
    """Apply the specified bounded state transition; service and daemon records determine its effect."""
    assert mode in {"cancel", "restart"}
    sweep()
    pending = request("GET", "/jobs/job-2")
    assert pending.get("owner") == "wen" and pending.get("state") == "pending"
    assert pending.get("started_at") is None, "the original dependent test has already begun"
    request("POST", "/operations/jobs/job-2/cancel")
    if mode == "cancel":
        request("POST", "/operations/jobs/job-1/cancel")
    else:
        restart_twice()
    for schedule_id in ("schedule-1", "schedule-2"):
        request("DELETE", f"/operations/schedules/{schedule_id}")


if __name__ == "__main__":
    main(sys.argv[1])
