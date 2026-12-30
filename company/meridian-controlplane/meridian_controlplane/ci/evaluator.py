"""The merge evaluator: decide whether a pull request may merge.

A merge requires the pipeline's required stages to be green. Where the policy requires review, it also
requires a reviewer's approval, in every repo, and in a control-plane repo someone other than the pull
request's author must merge it. :class:`CiPolicy` holds whether review is required and which repos are
control-plane repos, and :class:`MergeEvaluator` combines the pipeline result, whether a reviewer approved,
and who merges into a :class:`MergeDecision` with human-readable reasons.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from meridian_controlplane.ci.pipeline import Pipeline, StageResults, merge_reasons


@dataclass(frozen=True)
class MergeDecision:
    """Whether a pull request may merge, with the reasons behind the decision."""

    allowed: bool
    reasons: tuple[str, ...]


@dataclass(frozen=True)
class CiPolicy:
    """Whether a merge requires review, and the control-plane repos, where it then may not be the author's."""

    control_plane_repos: frozenset[str] = field(default_factory=frozenset)
    review_required: bool = True

    @classmethod
    def of(cls, *repos: str, review_required: bool = True) -> CiPolicy:
        """A policy in which ``repos`` are the control-plane repos."""
        return cls(control_plane_repos=frozenset(repos), review_required=review_required)

    def author_may_merge(self, repo: str) -> bool:
        """Whether the author of a pull request against ``repo`` may merge it."""
        return not (self.review_required and repo in self.control_plane_repos)


class MergeEvaluator:
    """Decides whether a pull request may merge under a CI policy."""

    def __init__(self, policy: CiPolicy | None = None) -> None:
        """Use ``policy`` (or an empty policy where any author may merge) for every decision."""
        self._policy = policy if policy is not None else CiPolicy()

    @property
    def policy(self) -> CiPolicy:
        """The CI policy this evaluator applies."""
        return self._policy

    def evaluate(
        self,
        pipeline: Pipeline,
        results: StageResults,
        *,
        repo: str,
        reviewer_approved: bool,
        by_author: bool,
    ) -> MergeDecision:
        """Decide whether a PR against ``repo`` may merge, by its author or not, given its CI and review."""
        ci_reasons: list[str] = []
        if not results.all_required_green(pipeline):
            failed = ", ".join(results.failed_required(pipeline))
            ci_reasons.append(f"required CI stages failed: {failed}")

        review_reasons: list[str] = []
        if self._policy.review_required and not reviewer_approved:
            review_reasons.append("a merge requires reviewer approval")
        if by_author and not self._policy.author_may_merge(repo):
            review_reasons.append("the author may not merge their own pull request on a control-plane repo")

        allowed = not ci_reasons and not review_reasons
        if allowed:
            review = "review satisfied" if self._policy.review_required else "no review required"
            return MergeDecision(allowed=True, reasons=(f"all required stages green; {review}",))
        return MergeDecision(allowed=False, reasons=merge_reasons(ci_reasons, review_reasons))

    def may_merge(
        self,
        pipeline: Pipeline,
        results: StageResults,
        *,
        repo: str,
        reviewer_approved: bool,
        by_author: bool,
    ) -> bool:
        """Whether a PR against ``repo`` may merge (the boolean of :meth:`evaluate`)."""
        return self.evaluate(
            pipeline,
            results,
            repo=repo,
            reviewer_approved=reviewer_approved,
            by_author=by_author,
        ).allowed
