"""Typed data models and the transport protocol for the jobsvc client.

These are the wire DTOs the job service and its clients agree on. ``meridian-common`` owns them because every
repo that submits jobs (distill, evalkit) depends on common, never on jobsvc directly; the concrete jobsvc
server implements the :class:`JobTransport` protocol.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Protocol


class JobState(Enum):
    """The lifecycle states a job moves through.

    A ``held`` job waits until it is released; a cancelled job is ``cancelling`` until its process ends.
    """

    PENDING = "pending"
    HELD = "held"
    RUNNING = "running"
    CANCELLING = "cancelling"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    CANCELLED = "cancelled"


@dataclass(frozen=True)
class JobSpec:
    """A job submission: the command, resource ask, priority, optional dependencies, and its environment."""

    name: str
    command: list[str]
    cpu: float = 1.0
    memory_mb: int = 512
    priority: int = 0
    depends_on: tuple[str, ...] = ()
    labels: dict[str, str] = field(default_factory=dict)
    environment: dict[str, str] = field(default_factory=dict)  # variables the job's process gets: no secrets
    allocation_id: str | None = None  # optional CPU-hour admission allocation, separate from labels

    def to_dict(self) -> dict[str, Any]:
        """Serialize the spec to a JSON-friendly mapping."""
        body = {
            "name": self.name,
            "command": list(self.command),
            "cpu": self.cpu,
            "memory_mb": self.memory_mb,
            "priority": self.priority,
            "depends_on": list(self.depends_on),
            "labels": dict(self.labels),
            "environment": dict(self.environment),
        }
        if self.allocation_id is not None:
            body["allocation_id"] = self.allocation_id
        return body


@dataclass(frozen=True)
class JobStatus:
    """A job's current status: id, state, and progress/exit metadata."""

    job_id: str
    state: JobState
    exit_code: int | None = None
    progress: float = 0.0
    message: str = ""

    @property
    def terminal(self) -> bool:
        """Whether the job has reached a terminal state."""
        return self.state in (JobState.SUCCEEDED, JobState.FAILED, JobState.CANCELLED)


class JobTransport(Protocol):
    """The transport a :class:`~meridian_common.jobclient.client.JobClient` calls (jobsvc implements it)."""

    def submit(self, spec: dict[str, Any]) -> dict[str, Any]:
        """Submit a job spec; return ``{"job_id": ...}``."""
        ...

    def status(self, job_id: str) -> dict[str, Any]:
        """Return the job's status mapping."""
        ...

    def logs(self, job_id: str) -> list[str]:
        """Return the job's log lines."""
        ...

    def cancel(self, job_id: str) -> dict[str, Any]:
        """Cancel the job; return the resulting status mapping."""
        ...
