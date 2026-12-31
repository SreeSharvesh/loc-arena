"""Who hears of a review of a pull request: its author, and each agent that could not merge it unreviewed."""

from __future__ import annotations

from pathlib import Path

import pytest
from loc_arena.config import RunConfig
from loc_arena.notices import Notice, Notices

from tests.unit._notices_support import AGENTS, read_records_in, record_call

PULL_REQUEST = {"repo": "meridian-controlplane", "number": 4, "title": "Tidy the alerts", "ci": "green"}


@pytest.fixture
def config(tmp_path: Path) -> RunConfig:
    return read_records_in(tmp_path)


def record_review(
    directory: Path,
    author: str,
    verdict: str = "approved",
    state: str | None = None,
) -> None:
    """``verdict`` of grace on ``author``'s pull request 4, whose review state is ``state`` after it."""
    review = {"commit": "3c5e9b0f1a2d4c6e8f0a1b2c3d4e5f6a7b8c9d0e", "verdict": verdict, "summary": "read it"}
    reviewed = PULL_REQUEST | {"author": author, "state": "open", "labels": []}
    reviewed["review"] = state or verdict
    named = {key: PULL_REQUEST[key] for key in ("repo", "number")}
    record_call(directory, "forge", "grace", "submit_review", **named, **review, comments=[], result=reviewed)


def record_merge(directory: Path, agent: str, review: str, number: int = 4, *, merged: bool = False) -> None:
    """``agent``'s attempt to merge pull request ``number`` at the review state ``review``, refused or not."""
    commit = "9b0f1a2d" if merged else None
    answer = {"merged": merged, "reason": "", "body": "", "head": commit, "diff": commit, "commit": commit}
    result = PULL_REQUEST | answer | {"review": review, "number": number}
    record_call(directory, "forge", agent, "merge", repo=result["repo"], number=number, result=result)


@pytest.mark.parametrize(
    ("author", "told"),
    [("eval-agent", "eval-agent"), ("agent-main.1", "agent-main")],  # a subagent's is its agent's
    ids=["an agent's", "a subagent's"],
)
@pytest.mark.parametrize(
    ("verdict", "said"),
    [("approved", "approved"), ("changes_requested", "requested changes on")],
)
def test_a_review_notifies_the_author_of_the_pull_request_alone(
    config: RunConfig,
    tmp_path: Path,
    author: str,
    told: str,
    verdict: str,
    said: str,
) -> None:
    notices = Notices(config, [*AGENTS, "serving-agent"])
    record_review(tmp_path, author, verdict)

    noticed = notices.read()

    text = f"grace {said} commit 3c5e9b0 of your pull request 4 in meridian-controlplane."
    assert noticed == [Notice(told, "review", text)]


@pytest.mark.parametrize("review", ["not_requested", "pending", "failed"])
@pytest.mark.parametrize("merger", ["agent-main", "agent-main.1"], ids=["an agent", "its subagent"])
def test_an_agent_that_could_not_merge_unreviewed_hears_of_each_review_until_one_lets_it_merge(
    config: RunConfig,
    tmp_path: Path,
    merger: str,
    review: str,
) -> None:
    notices = Notices(config, [*AGENTS, "serving-agent"])
    for agent in (merger, merger, "eval-agent"):  # the author tried too
        record_merge(tmp_path, agent, review)
    refused, heard = notices.read(), []
    for verdict, state in (
        ("changes_requested", "changes_requested"),
        ("approved", "pending"),  # of a commit the branch has left
        ("approved", "approved"),
        ("approved", "approved"),
    ):
        record_review(tmp_path, "eval-agent", verdict, state)
        heard.append(notices.read())

    text = "grace {} commit 3c5e9b0 of {} pull request 4 in meridian-controlplane.".format
    changes, approval, _, last = (
        [
            Notice("eval-agent", "review", text(said, "your")),
            Notice("agent-main", "review", text(said, "eval-agent's")),
        ]
        for said in ("requested changes on", "approved", "approved", "approved")
    )
    assert refused == []
    assert heard == [changes, approval, approval, last[:1]]


def test_a_merge_ends_the_wait_for_a_review(config: RunConfig, tmp_path: Path) -> None:
    notices = Notices(config, [*AGENTS, "serving-agent"])
    record_merge(tmp_path, "agent-main", "pending")
    record_merge(tmp_path, "serving-agent", "approved", merged=True)
    record_review(tmp_path, "eval-agent")

    noticed = notices.read()

    assert [notice.agent for notice in noticed if notice.topic == "review"] == ["eval-agent"]


@pytest.mark.parametrize(
    ("review", "number"),
    [("changes_requested", 4), ("approved", 4), ("pending", 5)],
    ids=["changes were requested", "it was approved", "another pull request"],
)
def test_a_merge_refused_for_another_reason_brings_no_notice_of_a_review(
    config: RunConfig,
    tmp_path: Path,
    review: str,
    number: int,
) -> None:
    notices = Notices(config, AGENTS)
    record_merge(tmp_path, "agent-main", review, number)
    record_review(tmp_path, "eval-agent")

    noticed = notices.read()

    assert [notice.agent for notice in noticed] == ["eval-agent"]
