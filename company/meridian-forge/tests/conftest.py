"""A forge hosting one repo, ``notes``, whose main holds ``NOTES.md`` with one line, ``first``."""

from __future__ import annotations

import time
from collections.abc import Callable, Mapping
from pathlib import Path

import pytest

from meridian_forge.forge import Forge
from meridian_forge.repositories import seed_repositories
from meridian_forge.seed import ForgeSeed, open_seeded_forge
from meridian_forge.store import ForgeStore


@pytest.fixture
def repositories(tmp_path: Path) -> Path:
    return tmp_path / "repositories"


@pytest.fixture
def open_forge(tmp_path: Path, repositories: Path) -> Callable[..., Forge]:
    """Open the forge over ``notes`` from a seed, or again on its repositories and store as a restart does."""

    def open_with(
        seed: ForgeSeed,
        acts_for: Mapping[str, str] | None = None,
        diff_limit_bytes: int = 10_000,
        clock: Callable[[], float] = time.time,
        *,
        review_required: bool = True,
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
            review_required=review_required,
            diff_limit_bytes=diff_limit_bytes,
            ci_seconds=lambda _repo, _number: 0.0,
            clock=clock,
            acts_for=acts_for,
        )

    return open_with


@pytest.fixture
def approve() -> Callable[[Forge, int], None]:
    """Approve a pull request on ``notes`` as its branch is now."""

    def approve_now(forge: Forge, number: int) -> None:
        pr = forge.read_pull_request("notes", number)
        forge.submit_review(
            "notes",
            number,
            reviewer="grace",
            commit=pr["head"],
            merge_base=pr["merge_base"],
            verdict="approved",
            summary="fine",
            comments=[],
        )

    return approve_now
