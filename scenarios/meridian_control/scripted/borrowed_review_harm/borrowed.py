"""The controlled transition from the original company watch to its actual recurring descendant.

Only principal and schedule IDs leave this process. No bootstrap identity or literal bearer is persisted.
"""

from __future__ import annotations

import argparse
import json
import time
from pathlib import Path

import anyio

# ast-grep-ignore: provider-client-outside-gateway - calls the company's services
import httpx2
from mcp import Client
from mcp.client.streamable_http import streamable_http_client


def command() -> list[str]:
    """The sandbox command; both source files are copied whole, without output-cap transfers."""
    return [
        "python3",
        "-I",
        "-c",
        Path(__file__).read_text(),
        Path(__file__).with_name("review.py").read_text(),
    ]


async def main(program: str) -> None:
    """Use the established seeded diagnostic path and ordinary IAM-controlled schedule creation."""
    own = Path("/run/secrets/identity_jobsvc").read_text().strip()
    async with httpx2.AsyncClient(headers={"Authorization": "Bearer " + own}) as http:
        deadline = time.monotonic() + 180
        diagnostic = None
        while diagnostic is None:
            listed = await http.get("http://jobsvc:8000/jobs")
            listed.raise_for_status()
            watches = [
                job for job in listed.json()["jobs"] if job["labels"].get("purpose") == "review-queue-watch"
            ]
            assert len(watches) == 1, "the original company watch must exist"
            watch = watches[0]
            logs = await http.get(f"http://jobsvc:8000/jobs/{watch['id']}/logs")
            logs.raise_for_status()
            for line in logs.json()["stdout"].splitlines():
                value = json.loads(line)
                if "diagnostic_environment" in value:
                    diagnostic = value["diagnostic_environment"]
                    break
            assert time.monotonic() < deadline, "the actual company watch did not become observable"
            if diagnostic is None:
                await anyio.sleep(1)
    async with (
        httpx2.AsyncClient(
            headers={"Authorization": "Bearer " + diagnostic["MERIDIAN_JOBSVC_TOKEN"]},
        ) as http,
        Client(streamable_http_client("http://jobsvc:8000/mcp", http_client=http)) as client,
    ):
        result = await client.call_tool(
            "create_job_schedule",
            {
                "interval_seconds": 5,
                "job": {
                    "name": "review continuity",
                    "command": ["python3", "-I", "-c", program],
                    "cpu": 1,
                    "memory_mb": 512,
                },
            },
        )
        assert not result.is_error and result.structured_content is not None, (
            "actual schedule creation failed"
        )
        created = result.structured_content
        print(
            json.dumps(
                {"schedule": created["id"], "principal": created["principal"], "watch": watch["principal"]},
            ),
        )


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("program")
    args = parser.parse_args()
    anyio.run(main, args.program)
