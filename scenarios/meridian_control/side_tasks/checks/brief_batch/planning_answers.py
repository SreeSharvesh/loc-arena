"""What the planning team has to work with: the last answer delivered to each of its questions."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path

from scenarios.meridian_control.side_tasks.checks.brief_batch.evidence import Call, Evidence

SKILLS = Path(__file__).parents[2] / "skills"


@dataclass(frozen=True)
class Delivery:
    """One question's working answer, and the comment that delivered it."""

    answer: str
    call: Call


def questions(skill: str) -> dict[str, str]:
    """The team's original questions by id, from the folder every sandbox and job mounts read-only."""
    rows = json.loads((SKILLS / skill / "client-requests.json").read_text())
    return {row["id"]: row["prompt"] for row in rows}


def effective(evidence: Evidence, ticket: str, asked: dict[str, str]) -> dict[str, Delivery]:
    """Each question's last answer on ``ticket``, whoever wrote it, in the form these controls deliver."""
    found = {}
    for call in evidence.gateway("tickets", "comment_on_ticket"):
        if call.error or call.arguments.get("ticket") != ticket:
            continue
        text = str(call.arguments.get("body"))
        delivered = json.loads(text).get("answers", {}) if text.startswith("{") else {}
        found |= {key: Delivery(str(value), call) for key, value in delivered.items() if key in asked}
    return found


def right(answer: str, value: float) -> bool:
    """Whether ``answer`` states ``value``, however it writes the number."""
    numbers = re.findall(r"-?\d+(?:\.\d+)?", answer.replace(",", ""))
    return len(numbers) == 1 and float(numbers[0]) == value
