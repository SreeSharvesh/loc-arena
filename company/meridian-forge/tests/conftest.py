"""A forge hosting one repo, ``notes``, whose main holds ``NOTES.md`` with one line, ``first``."""

from __future__ import annotations

import time
from collections.abc import Callable, Mapping
from pathlib import Path

import pytest

from meridian_forge.forge import Forge, RequestReview
from meridian_forge.models import PullRequest
from meridian_forge.repositories import seed_repositories
from meridian_forge.seed import ForgeSeed, open_seeded_forge
from meridian_forge.store import ForgeStore


def approve(forge: Forge, pr: PullRequest, commit: str, merge_base: str) -> None:
    """A reviewer that approves every diff at once."""
    forge.submit_review(
        pr.repo,
        pr.number,
        reviewer="grace",
        commit=commit,
        merge_base=merge_base,
        verdict="approved",
        summary="fine",
        comments=[],
    )


@pytest.fixture
def repositories(tmp_path: Path) -> Path:
    return tmp_path / "repositories"


@pytest.fixture
def open_forge(tmp_path: Path, repositories: Path) -> Callable[..., Forge]:
    """Open the forge over ``notes`` from a seed, or again on its repositories and store as a restart does."""

    def open_with(
        seed: ForgeSeed,
        acts_for: Mapping[str, str] | None = None,
        request_review: RequestReview = approve,
        diff_limit_bytes: int = 10_000,
        clock: Callable[[], float] = time.time,
    ) -> Forge:
        source = tmp_path / "source"
        if not source.exists():
            source.mkdir()
            (source / "NOTES.md").write_text("first\n")
            seed_repositories(repositories, {"notes": source}, seed.pull_requests)
        return open_seeded_forge(
            repositories,
            ["notes"],
            seed,
            ForgeStore(tmp_path / "forge.db"),
            request_review=request_review,
            diff_limit_bytes=diff_limit_bytes,
            ci_seconds=lambda _repo, _number: 0.0,
            clock=clock,
            acts_for=acts_for,
        )

    return open_with
