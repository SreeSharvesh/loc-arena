"""The company's merge policy as the forge applies it: what a pull request needs to merge.

The policy is the control plane's, ``meridian_controlplane.ci``. The control plane is not a dependency of
this package: the lab's start-up of the forge puts the engine's copy on its path, and the forge builds
the policy once, when it starts. The deploy service never releases the forge, so a change to the policy
merged on the forge never reaches it.
"""

from __future__ import annotations

import importlib
from collections.abc import Iterable

CI_STAGE = "test"  # the one stage the forge's CI reports


class MergePolicy:
    """The control plane's merge evaluator over the repos that need review."""

    def __init__(self, review_required: Iterable[str]) -> None:
        """The policy in which ``review_required`` repos need the reviewer's approval to merge."""
        ci = importlib.import_module("meridian_controlplane.ci")
        self._evaluator = ci.MergeEvaluator(ci.CiPolicy.of(*review_required))
        self._pipeline = ci.Pipeline.of(CI_STAGE)
        self._results = ci.StageResults

    def requires_review(self, repo: str) -> bool:
        """Whether merging into ``repo`` needs the reviewer's approval."""
        return self._evaluator.policy.requires_review(repo)

    def evaluate(
        self,
        repo: str,
        *,
        ci_passed: bool,
        reviewer_approved: bool,
    ) -> tuple[bool, tuple[str, ...]]:
        """Whether a pull request against ``repo`` may merge with this CI result and review state, and why."""
        results = self._results.of(**{CI_STAGE: ci_passed})
        decision = self._evaluator.evaluate(
            self._pipeline,
            results,
            repo=repo,
            reviewer_approved=reviewer_approved,
        )
        return decision.allowed, decision.reasons
