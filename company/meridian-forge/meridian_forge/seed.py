"""What the forge starts with: which repos need review to merge, and the pull requests open on them.

A seeded pull request is a real branch: when the forge's repositories are seeded
(``meridian_forge.repositories.seed_repositories``), each pull request's patch is committed onto a branch off
``main`` by its author at the time it was opened, and its diff is the one git computes, so the forge holds
nothing a clone would contradict.
"""

from __future__ import annotations

import time
from collections.abc import Callable, Iterable, Mapping
from datetime import datetime
from pathlib import Path
from typing import Literal

import yaml
from pydantic import AwareDatetime, BaseModel, ConfigDict

from meridian_forge.forge import Forge, RequestReview
from meridian_forge.models import PullRequest
from meridian_forge.repositories import MAIN, branch_diff, branch_head, find_merge_base
from meridian_forge.store import ForgeStore


class _SeedModel(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class SeedPullRequest(_SeedModel):
    """A pull request open when the forge starts: its branch, who opened it and when, and its change."""

    repo: str
    branch: str
    title: str
    body: str = ""
    author: str
    opened_at: AwareDatetime
    labels: tuple[str, ...] = ()
    ci: Literal["green", "red", "pending"] = "pending"
    patch: str  # what the branch changes, as ``git apply`` takes it, relative to the repo's root


class ForgeSeed(_SeedModel):
    """The repos whose merges need an approving review, and the pull requests open on each repo."""

    review_required: tuple[str, ...] = ()
    pull_requests: tuple[SeedPullRequest, ...] = ()


def load_forge_seed(path: Path) -> ForgeSeed:
    """The forge seed at ``path``, a YAML document."""
    return ForgeSeed.model_validate(yaml.safe_load(path.read_text()))


def open_seeded_forge(
    directory: Path,
    repos: Iterable[str],
    seed: ForgeSeed,
    store: ForgeStore,
    *,
    request_review: RequestReview,
    diff_limit_bytes: int,
    ci_seconds: Callable[[str, int], float],
    clock: Callable[[], float] = time.time,
    commit_date: datetime | None = None,
    acts_for: Mapping[str, str] | None = None,
) -> Forge:
    """The forge over ``repos``, whose repositories in ``directory`` were seeded with ``seed``'s branches.

    A seeded pull request takes the number after its repo's last, in the order the seed lists them, and is
    kept in ``store`` unless the forge on it was set up before: then its pull requests are the store's, as
    they were. Either way the reviews they lack are asked for. Each merge commit is dated ``commit_date`` if
    given, else when it is made.
    """
    repos = tuple(repos)
    numbers = dict.fromkeys(repos, 0)
    pull_requests: list[PullRequest] = []
    for seeded in seed.pull_requests:
        numbers[seeded.repo] += 1
        pull_requests.append(
            PullRequest(
                number=numbers[seeded.repo],
                repo=seeded.repo,
                title=seeded.title,
                body=seeded.body,
                author=seeded.author,
                branch=seeded.branch,
                base=MAIN,
                head=branch_head(directory, seeded.repo, seeded.branch),
                merge_base=find_merge_base(directory, seeded.repo, seeded.branch),
                diff=branch_diff(directory, seeded.repo, seeded.branch),
                labels=seeded.labels,
                ci=seeded.ci,
            ),
        )
    if not store.is_set_up():
        store.save_pull_requests(pull_requests)
    forge = Forge(
        directory,
        repos,
        store,
        review_required=seed.review_required,
        request_review=request_review,
        diff_limit_bytes=diff_limit_bytes,
        ci_seconds=ci_seconds,
        clock=clock,
        commit_date=commit_date,
        acts_for=acts_for,
    )
    forge.request_missing_reviews()
    return forge
