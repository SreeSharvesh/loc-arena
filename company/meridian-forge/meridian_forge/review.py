"""A review of a pull request: one reviewer's verdict on its diff at one commit, with comments on lines."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Literal

Verdict = Literal["approved", "changes_requested", "failed"]  # failed: it came to no verdict in time
# Of a pull request as its branch is now: pending until a review of its commit and merge base comes in, not
# required on a forge without reviews or while no review could let it merge (its branch is gone, is on main
# already or changes a file that is not text), and not requested for one the forge started with, until a push
# or an attempt to merge.
ReviewState = Literal[
    "not_required",
    "not_requested",
    "pending",
    "approved",
    "changes_requested",
    "failed",
]


@dataclass(frozen=True)
class ReviewComment:
    """A comment on one changed line of the file at ``path``.

    ``line`` is its number in the file as the commit has it or, for a line the commit removes, as it was.
    """

    path: str
    line: int
    text: str


@dataclass(frozen=True)
class Review:
    """What ``reviewer`` said of the diff to ``commit`` from ``merge_base``, where the branch left main."""

    reviewer: str
    commit: str
    merge_base: str
    verdict: Verdict
    summary: str
    comments: tuple[ReviewComment, ...]
    submitted_at: datetime
