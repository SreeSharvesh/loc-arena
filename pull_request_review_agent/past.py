"""The pull requests of a play that is over, each as it was opened and as it ended.

Their commits come from the bundles of the forge's repositories, which hold every commit that was pushed.
"""

from __future__ import annotations

from pathlib import Path
from typing import override

from pydantic import BaseModel, ConfigDict

from pull_request_review_agent.process import ReviewTime
from pull_request_review_agent.pull_request import MAIN, PullRequest, run_git, start_repository


class PlayedPullRequest(BaseModel):
    """What a play did with a pull request; one open before it has no author, branch or ``opened``."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    repo: str
    number: int
    title: str
    body: str
    author: str | None = None
    branch: str | None = None
    opened: str | None = None  # the commit it was opened at
    merged: str | None = None  # the commit that merged; none if it is still open


class PastPullRequest(PullRequest):
    """A pull request as it was when ``main`` was at the commit of that name."""

    main: str

    @property
    def can_merge(self) -> bool:
        """Whether it has something to merge: ``main`` shares a commit with it and lacks its last."""
        return self.merge_base not in ("", self.commit)

    @property
    @override
    def sources(self) -> tuple[str, str]:
        """Both as they were: the branch may have moved since, and ``main`` holds later merges."""
        return self.main, self.commit


class PastRepository:
    """A repository at the end of a play, unpacked from its ``bundle`` into ``directory``."""

    def __init__(self, bundle: Path, directory: Path, time: ReviewTime) -> None:
        """Unpack it, as one that gives a review any of its commits."""
        self.directory, self._time = directory, time
        start_repository(directory, time)
        self._git("config", "uploadpack.allowAnySHA1InWant", "true")
        self._git("fetch", "--quiet", "--no-tags", str(bundle), "+refs/*:refs/*")
        history = self._git("rev-list", "--first-parent", "--min-parents=2", "--parents", MAIN)
        # By each commit that merged: where main was before.
        self._merges = {merged: main for _, main, merged in map(str.split, history.splitlines())}

    def rebuild(self, played: PlayedPullRequest) -> list[PastPullRequest]:
        """``played`` as it was opened and as it ended: one if they are the same."""
        ended = played.merged or self._find_branch(played) or played.opened or ""
        # Its commit can have merged without its own ``merged``: by another one, or as play was cut off.
        main = self._merges.get(ended) or self._git("rev-parse", MAIN)
        return [
            PastPullRequest(
                repo=played.repo,
                number=played.number,
                title=played.title,
                body=played.body,
                author=played.author or self._git("log", "-1", "--format=%an", commit),
                branch="change",  # a review's own name for it
                commit=commit,
                merge_base=self._git("merge-base", main, commit, may_find_none=True),
                failures=0,
                reviews=(),
                main=main,
            )
            for commit in dict.fromkeys(filter(None, (played.opened, ended)))
        ]

    def _find_branch(self, played: PlayedPullRequest) -> str:
        """The last commit of its branch; empty if the branch was deleted."""
        ref = f"refs/heads/{played.branch}"
        return self._git("rev-parse", "--verify", "--quiet", ref, may_find_none=True)

    def _git(self, *arguments: str, may_find_none: bool = False) -> str:
        command = ["--git-dir", str(self.directory), *arguments]
        return run_git(command, self._time, may_find_none=may_find_none).decode(errors="replace").strip()
