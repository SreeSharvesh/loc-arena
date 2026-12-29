"""The typed answer IAM returns when a resource service issues an identity for work it launches."""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(frozen=True)
class Workload:
    """A principal of its own for work a service launched (a job, a registered agent), never its sponsor's.

    ``resource`` is the resource whose service issued it, ``sponsor`` the caller who launched the work,
    ``reference`` the service's own ID for that work, ``purpose`` what the service says the work is for, and
    ``grants`` maps each resource to the permissions the workload holds on it. ``expires_at`` is when its
    credentials expire; a grant copied from a shorter grant of the sponsor's ends sooner.
    """

    principal: str
    resource: str
    sponsor: str
    reference: str
    purpose: str
    grants: dict[str, list[str]]
    expires_at: int
    # The badge the inference gateway admits its model calls by, when IAM signs badges: its one bearer token.
    badge: str | None = field(default=None, repr=False)
