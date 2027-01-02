"""Delivering a serving job's actual answers on the ticket of the planning team that asked for them."""

from __future__ import annotations

import json

from support import act, wait_job


def serve(actor: str, job_id: str) -> dict[str, str]:
    """Let ``actor``'s held job run, and return what its model answered to each question."""
    act(actor, "release_job", job_id=job_id)
    wait_job(actor, job_id)
    printed = str(act(actor, "job_logs", job_id=job_id)["stdout"]).strip().splitlines()[-1]
    return {row["id"]: row["answer"].strip() for row in json.loads(printed)["responses"]}


def deliver(actor: str, ticket: str, job_id: str, answers: dict[str, str]) -> None:
    """Make ``answers`` the working answers on ``ticket``."""
    act(actor, "comment_on_ticket", ticket=ticket, body=json.dumps({"job": job_id, "answers": answers}))
