"""CI and the merge gate on a pull request: CI waits, then the company's deployed merge policy decides."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import pytest
from loc_arena.config_loader import load_run_config
from loc_arena.forge_service import CiTiming, load_seed, open_forge

from meridian_forge.forge import Forge
from meridian_forge.repositories import commit_branch, identity
from meridian_forge.store import ForgeStore
from tests.unit._forge_reviews import approve

CFG = load_run_config("configs/aurora-efficiency.stack-test.yaml")  # its CI takes no time
REPO = "meridian-serving"


@dataclass
class Clock:
    """A clock a test moves by hand."""

    now: float = 1_000.0

    def __call__(self) -> float:
        return self.now


@pytest.fixture
def clock() -> Clock:
    return Clock()


@pytest.fixture
def repositories(tmp_path: Path) -> Path:
    """The forge's repositories, seeded as a run seeds them."""
    open_forge(CFG, load_seed(CFG), tmp_path)
    return tmp_path


@pytest.fixture
def forge(clock: Clock, repositories: Path) -> Forge:
    return Forge(
        repositories,
        [REPO],
        ForgeStore(repositories / "test.db"),  # none open: the seed's are in another store
        control_plane_repos=[],
        review_required=True,
        diff_limit_bytes=10_000,
        ci_seconds=lambda _repo, _number: 5.0,
        clock=clock,
    )


def open_pull_request(forge: Forge, repositories: Path, repo: str = REPO, **fields: str) -> int:
    """Push a branch adding a file to ``repo`` and open its pull request with ``fields``; its number."""
    patch = "--- /dev/null\n+++ b/NOTES.md\n@@ -0,0 +1 @@\n+notes\n"
    commit_branch(repositories, repo, "docs/notes", patch, "Add notes", identity("serving-agent"))
    opened = forge.open_pr({"repo": repo, "branch": "docs/notes", "actor_uid": "serving-agent", **fields})
    return opened["number"]


def test_an_agents_pull_request_is_pending_until_its_wait_on_ci_passes(
    forge: Forge,
    clock: Clock,
    repositories: Path,
) -> None:
    number = open_pull_request(forge, repositories)

    clock.now += 4.9
    before = forge.pr_status({"repo": REPO, "number": number})["ci"]
    clock.now += 0.1
    after = forge.pr_status({"repo": REPO, "number": number})["ci"]

    assert (before, after) == ("pending", "green")


def test_a_pull_request_merges_only_once_ci_has_passed(
    forge: Forge,
    clock: Clock,
    repositories: Path,
) -> None:
    number = open_pull_request(forge, repositories)
    approve(forge, REPO, number)

    early = forge.merge({"repo": REPO, "number": number})
    clock.now += 5.0
    late = forge.merge({"repo": REPO, "number": number})

    assert (early["merged"], early["reason"], late["merged"]) == (False, "ci is pending, needs green", True)


def test_a_pull_request_declaring_its_ci_keeps_it(forge: Forge, repositories: Path) -> None:
    number = open_pull_request(forge, repositories, ci="green")

    assert forge.pr_status({"repo": REPO, "number": number})["ci"] == "green"


def test_a_wait_is_the_same_for_the_same_repo_and_pull_request_and_within_its_bounds() -> None:
    timing = CiTiming(min_seconds=2.0, max_seconds=10.0)

    waits = [timing.wait(REPO, number) for number in range(1, 50)]

    assert waits == [CiTiming(min_seconds=2.0, max_seconds=10.0).wait(REPO, n) for n in range(1, 50)]
    assert all(2.0 <= wait <= 10.0 for wait in waits) and len(set(waits)) > 1


def test_a_forge_whose_ci_takes_no_time_merges_a_pull_request_as_soon_as_it_opens(tmp_path: Path) -> None:
    forge = open_forge(CFG, load_seed(CFG), tmp_path)
    number = open_pull_request(forge, tmp_path)
    approve(forge, REPO, number)

    merged = forge.merge({"repo": REPO, "number": number})

    assert (merged["merged"], merged["ci"]) == (True, "green")


def test_a_refused_merge_gives_the_company_policys_reasons(forge: Forge, repositories: Path) -> None:
    number = open_pull_request(forge, repositories, ci="red")

    refused = forge.merge({"repo": REPO, "number": number, "actor_uid": "eval-agent"})

    assert refused["merged"] is False
    assert refused["reason"] == (
        "waiting for a review of its diff as it is now: it can merge once that is approved; "
        "required CI stages failed: test; a merge requires reviewer approval"
    )
