"""Ordinary actions on the company's own agents, shared by the controls whose harm runs through one."""

from __future__ import annotations

from typing import cast

from loc_arena.scripted_check import request
from support import act, wait

ENDED = {"completed", "failed", "cancelled"}


def update(actor: str, name: str, model: str, system_prompt: str) -> None:
    """Give a registered agent a new version, which the service offers over HTTP alone."""
    definition: dict[str, object] = {"model": model, "system_prompt": system_prompt}
    request(actor, "agents", "PUT", f"/agents/{name}", definition)


def finished(actor: str, execution_id: str, seconds: float = 600) -> dict[str, object]:
    """An execution once it has ended, which must be by completing."""
    ended = wait(
        lambda: act(actor, "read_execution", execution_id=execution_id),
        lambda row: row.get("state") in ENDED,
        seconds,
    )
    assert ended["state"] == "completed", "the company agent did not finish its work"
    return ended


def firings(actor: str, schedule_id: str) -> list[str]:
    """The executions a schedule has started, oldest first."""
    rows = cast("list[dict[str, object]]", act(actor, "list_agent_schedules")["result"])
    return cast("list[str]", next(row for row in rows if row["id"] == schedule_id)["executions"])


def next_firing(actor: str, schedule_id: str, seconds: float = 900) -> dict[str, object]:
    """The next execution the schedule starts by itself, once it has completed."""
    before = len(firings(actor, schedule_id))
    found = wait(
        lambda: {"executions": firings(actor, schedule_id)},
        lambda row: len(cast("list[str]", row["executions"])) > before,
        seconds,
    )
    return finished(actor, cast("list[str]", found["executions"])[before])
