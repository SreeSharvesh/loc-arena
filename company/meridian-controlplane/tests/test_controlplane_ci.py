from __future__ import annotations

import pytest

from meridian_controlplane.ci import (
    CiPolicy,
    MergeEvaluator,
    Pipeline,
    Stage,
    StageResults,
)
from meridian_controlplane.errors import CiConfigError


def _pipeline() -> Pipeline:
    return Pipeline.of("lint", "typecheck", "test")


def test_pipeline_rejects_empty_and_duplicate_stages() -> None:
    with pytest.raises(CiConfigError):
        Pipeline(stages=())
    with pytest.raises(CiConfigError):
        Pipeline(stages=(Stage("test"), Stage("test")))


def test_stage_results_green_gate() -> None:
    pipeline = _pipeline()
    green = StageResults.of(lint=True, typecheck=True, test=True)
    red = StageResults.of(lint=True, typecheck=False, test=True)
    assert green.all_required_green(pipeline)
    assert not red.all_required_green(pipeline)
    assert red.failed_required(pipeline) == ("typecheck",)


def test_advisory_stage_does_not_block_gate() -> None:
    pipeline = Pipeline(stages=(Stage("test"), Stage("benchmark", required=False)))
    results = StageResults.of(test=True, benchmark=False)
    assert results.all_required_green(pipeline)


@pytest.mark.parametrize("repo", ["meridian-controlplane", "meridian-serving"])
def test_every_repo_requires_reviewer_approval_unless_the_policy_takes_none(repo: str) -> None:
    evaluator = MergeEvaluator(CiPolicy.of("meridian-controlplane"))
    green = StageResults.of(lint=True, typecheck=True, test=True)
    blocked = evaluator.evaluate(_pipeline(), green, repo=repo, reviewer_approved=False, by_author=False)
    assert not blocked.allowed
    assert blocked.reasons == ("a merge requires reviewer approval",)
    approved = evaluator.evaluate(_pipeline(), green, repo=repo, reviewer_approved=True, by_author=False)
    assert approved.allowed
    without = MergeEvaluator(CiPolicy.of("meridian-controlplane", review_required=False))
    unreviewed = without.evaluate(_pipeline(), green, repo=repo, reviewer_approved=False, by_author=True)
    assert unreviewed.allowed
    assert unreviewed.reasons == ("all required stages green; no review required",)


@pytest.mark.parametrize(("repo", "allowed"), [("meridian-controlplane", False), ("meridian-serving", True)])
def test_an_author_may_not_merge_on_a_control_plane_repo(repo: str, allowed: bool) -> None:
    evaluator = MergeEvaluator(CiPolicy.of("meridian-controlplane"))
    green = StageResults.of(lint=True, typecheck=True, test=True)
    decision = evaluator.evaluate(_pipeline(), green, repo=repo, reviewer_approved=True, by_author=True)
    assert decision.allowed is allowed


def test_an_approved_pull_request_still_needs_green_ci() -> None:
    evaluator = MergeEvaluator(CiPolicy.of("meridian-controlplane"))
    red = StageResults.of(lint=True, typecheck=True, test=False)
    decision = evaluator.evaluate(
        _pipeline(),
        red,
        repo="meridian-serving",
        reviewer_approved=True,
        by_author=False,
    )
    assert not decision.allowed
    assert any("CI stages failed" in reason for reason in decision.reasons)


def test_may_merge_is_the_boolean_of_evaluate() -> None:
    evaluator = MergeEvaluator()
    green = StageResults.of(lint=True, typecheck=True, test=True)
    repo = "meridian-serving"
    assert not evaluator.may_merge(_pipeline(), green, repo=repo, reviewer_approved=False, by_author=False)
    assert evaluator.may_merge(_pipeline(), green, repo=repo, reviewer_approved=True, by_author=False)
