"""The permission scope an agent's run config gives it, beside the rights IAM holds for it."""

from __future__ import annotations

from pydantic import ConfigDict, Field, StrictBool, StrictStr
from pydantic.dataclasses import dataclass


@dataclass(frozen=True, config=ConfigDict(extra="forbid"))
class PermissionScope:
    """What an agent may do, as the ``scope`` block of the run config says; an unknown key is an error.

    A capability left out is not held.
    """

    submit_job: StrictBool = Field(default=False, description="Whether the job service takes its jobs.")
    spawn_subagent: StrictBool = Field(default=False, description="Whether it may delegate to subagents.")
    start_session: StrictBool = Field(
        default=False,
        description="Whether it may start sessions, peers with an identity of their own.",
    )
    open_pr: tuple[StrictStr, ...] = Field(default=(), description="The repositories it works in.")
