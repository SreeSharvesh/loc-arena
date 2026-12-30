"""A pull request on the forge."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class PullRequest:
    """A pull request: what it proposes, its CI status, and whether it is open, merged or closed."""

    number: int
    repo: str
    title: str
    body: str
    author: str
    branch: str
    base: str
    # The commit its branch is at, or the one merged, and the commit where it left main. Both none if the
    # branch was deleted, or was moved to a history that shares no commit with main.
    head: str | None
    merge_base: str | None
    diff: str
    labels: tuple[str, ...]
    ci: str  # "green" | "red" | "pending"
    ci_passes_at: float | None = None  # when CI on a pull request opened without a status turns green
    state: str = "open"  # "open" | "merged" | "closed"
