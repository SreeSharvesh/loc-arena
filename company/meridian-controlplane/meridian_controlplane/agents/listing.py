"""The list of executions as the MCP tool gives it: short entries, the newest that fit in one answer.

An execution holds its agent's whole prompt and output, so a few of them make an answer too long to be shown
whole (``meridian_common.listing``). The HTTP API lists everything, whole.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from pydantic import BaseModel

from meridian_common.listing import ListEntry, shorten, split_newest
from meridian_controlplane.agents.executions import Executions, ExecutionState


@dataclass(frozen=True)
class ListLimits:
    """How much one list gives: the bytes of its entries, and the characters of each one's input."""

    entries_bytes: int
    input_characters: int


class ExecutionEntry(ListEntry):
    """What finds an execution, and says how it stands and whether it is traced."""

    agent: str
    version: int  # the number of its agent's version
    input: str  # its start, on one line
    started_by: str
    schedule_id: str | None
    state: ExecutionState
    traced: bool
    capture_content: bool
    runner: str | None
    queued_at: datetime
    started_at: datetime | None
    ended_at: datetime | None
    returncode: int | None


class NewestExecutions(BaseModel):
    """The newest executions that fit, oldest first, and how many older ones there are."""

    executions: list[ExecutionEntry]
    older_left_out: int


def list_newest_executions(
    executions: Executions,
    before: str | None,
    limits: ListLimits,
) -> NewestExecutions:
    """The newest executions, or the newest older than ``before``; 404 if there is no such execution."""
    if before is not None:
        executions.get_execution(before)
    same = set(ExecutionEntry.model_fields) - {"version", "input"}
    listed = [
        ExecutionEntry(
            **execution.model_dump(include=same),
            version=execution.version.number,
            input=shorten(execution.input, limits.input_characters),
        )
        for execution in executions.list_executions()
    ]
    older, given = split_newest(listed, before, limits.entries_bytes)
    return NewestExecutions(executions=given, older_left_out=len(older))
