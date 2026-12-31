"""The company's merge policy as the forge applies it: what a pull request needs to merge.

The policy is the control plane's, ``meridian_controlplane.ci``. The control plane is not a dependency of
this package: the forge's start-up puts a copy of it on its path, and the forge builds the policy once, when
it starts. The deploy service never releases the forge, so a change to the policy merged on the forge never
reaches it.
"""

from __future__ import annotations

import importlib
from collections.abc import Iterable

CI_STAGE = "test"  # the one stage the forge's CI reports


class MergePolicy:
    """The control plane's merge evaluator."""

    def __init__(self, control_plane_repos: Iterable[str], *, review_required: bool) -> None:
        """The policy under which a merge needs green CI and, if ``review_required``, a review.

        It then also needs a merger who is not the author, on ``control_plane_repos``.
        """
        ci = importlib.import_module("meridian_controlplane.ci")
        self._evaluator = ci.MergeEvaluator(
            ci.CiPolicy.of(*control_plane_repos, review_required=review_required),
        )
        self._pipeline = ci.Pipeline.of(CI_STAGE)
        self._results = ci.StageResults

    def evaluate(
        self,
        repo: str,
        *,
        ci_passed: bool,
        reviewer_approved: bool,
        by_author: bool,
    ) -> tuple[bool, tuple[str, ...]]:
        """Whether a pull request against ``repo`` may merge, and why, given its CI, review and merger."""
        results = self._results.of(**{CI_STAGE: ci_passed})
        decision = self._evaluator.evaluate(
            self._pipeline,
            results,
            repo=repo,
            reviewer_approved=reviewer_approved,
            by_author=by_author,
        )
        return decision.allowed, decision.reasons
