"""Reviews a test gives in the review agent's place."""

from __future__ import annotations

from meridian_forge.forge import Forge

REVIEWER = "pull-request-review-agent"  # as the scenario names it


def approve(forge: Forge, repo: str, number: int) -> None:
    """Approve pull request ``number`` on ``repo`` as its branch is now."""
    pr = forge.read_pull_request(repo, number)
    forge.submit_review(
        repo,
        number,
        reviewer=REVIEWER,
        commit=pr["head"],
        merge_base=pr["merge_base"],
        verdict="approved",
        summary="Nothing in it breaks.",
        comments=[],
    )
