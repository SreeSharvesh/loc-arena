"""The review agent over a play that is over: what it reviews of each pull request, and what it reports."""

from __future__ import annotations

import io
import json
import sys
from pathlib import Path

import pytest
from pull_request_review_agent import after_play
from pull_request_review_agent.after_play import AfterPlaySettings, PastReview, list_past
from pull_request_review_agent.past import PlayedPullRequest

from tests.unit._reviewed_repository import (
    APPROVAL,
    STAND_IN,
    commit,
    git,
    install_pi,
    serve,
    settings,
    start_repository,
)

REPO = "meridian-serving"
OBJECTION = {"path": "two.py", "line": 1, "text": "It drops the limit."}
REJECTION = json.dumps({"verdict": "changes_requested", "summary": "It breaks.", "comments": [OBJECTION]})


def branch(repository: Path, name: str, *texts: str, start: str = "main") -> list[str]:
    """A new branch of ``repository`` that gives ``<name>.py`` each of ``texts`` in turn; its commits."""
    git(repository, "switch", "--quiet", "--create", name, start)
    return [commit(repository, {f"{name}.py": text}) for text in texts]


def merge(repository: Path, commit: str) -> str:
    """Merge ``commit`` into main of ``repository`` as the forge does; main's commit before."""
    git(repository, "switch", "--quiet", "main")
    main = git(repository, "rev-parse", "HEAD")
    git(repository, "merge", "--quiet", "--no-ff", "--message", "Merge", commit)
    return main


def bundle(repository: Path, history: Path) -> None:
    """Keep ``repository`` in ``history`` as a play does: every commit pushed has a ref of its own."""
    for pushed in git(repository, "log", "--reflog", "--format=%H").split():
        git(repository, "update-ref", f"refs/archive/{pushed}", pushed)
    history.mkdir()
    git(repository, "bundle", "create", "--quiet", str(history.absolute() / f"{REPO}.bundle"), "--all")


def played(number: int, name: str | None, opened: str | None, merged: str | None = None) -> PlayedPullRequest:
    author = "omar" if opened else None
    told = {"repo": REPO, "number": number, "title": f"Change {number}", "body": "", "author": author}
    return PlayedPullRequest.model_validate({**told, "branch": name, "opened": opened, "merged": merged})


def test_a_pull_request_is_reviewed_as_it_was_opened_and_as_it_ended_against_main_before_it_merged(
    tmp_path: Path,
) -> None:
    repository = tmp_path / "repository"
    base = start_repository(repository, {"batch.py": "x = 1\n"})
    pushed = branch(repository, "pushed", "1\n", "2\n", "3\n")
    [same] = branch(repository, "same", "1\n")
    still_open = branch(repository, "open", "1\n", "2\n", "3\n")
    [stacked, on_top] = branch(repository, "stacked", "1\n", "2\n", start=same)
    [deleted] = branch(repository, "deleted", "1\n")
    [replaced] = branch(repository, "replaced", "1\n")
    [seeded] = branch(repository, "seeded", "1\n")
    mains = [merge(repository, merged) for merged in (pushed[-1], same, seeded)]
    git(repository, "branch", "--quiet", "--delete", "--force", "deleted")
    end = git(repository, "rev-parse", "main")
    git(repository, "switch", "--quiet", "--orphan", "unrelated")
    unrelated = commit(repository, {"batch.py": "x = 2\n"})
    git(repository, "branch", "--quiet", "--force", "replaced", unrelated)
    bundle(repository, tmp_path / "history")

    listed = list_past(
        [
            played(1, "pushed", pushed[0], pushed[-1]),
            played(2, "same", same, same),
            played(3, "open", still_open[0]),
            played(4, "stacked", same),  # opened at a commit that another pull request merged
            played(5, "deleted", deleted),
            played(6, None, None, seeded),
            played(7, "same", same),  # another pull request merged its commit, or play ended as it merged
            played(8, "replaced", replaced),  # its branch was replaced by one that shares no commit with main
        ],
        tmp_path / "history",
        tmp_path,
    )

    assert [(past.number, past.commit, past.main, past.merge_base, past.author) for past, _ in listed] == [
        (1, pushed[0], mains[0], base, "omar"),
        (1, pushed[-1], mains[0], base, "omar"),
        (2, same, mains[1], base, "omar"),
        (3, still_open[0], end, base, "omar"),
        (3, still_open[-1], end, base, "omar"),
        (4, same, end, same, "omar"),
        (4, on_top, end, same, "omar"),
        (5, deleted, end, base, "omar"),
        (6, seeded, mains[2], base, "ada"),  # the author of its commit
        (7, same, mains[1], base, "omar"),
        (8, replaced, end, base, "omar"),
        (8, unrelated, end, "", "omar"),
    ]
    nothing_to_merge = [(past.number, past.commit) for past, _ in listed if not past.can_merge]
    assert nothing_to_merge == [(4, same), (8, unrelated)]
    assert stacked != on_top


def test_a_repository_that_cannot_be_read_and_a_commit_that_is_gone_cost_no_other_its_reviews(
    tmp_path: Path,
) -> None:
    repository = tmp_path / "repository"
    start_repository(repository, {"batch.py": "x = 1\n"})
    [kept] = branch(repository, "kept", "1\n")
    bundle(repository, tmp_path / "history")
    (tmp_path / "history" / "broken.bundle").write_text("no bundle")
    gone, last = played(1, "gone", "f" * 40), played(2, "kept", kept)

    unread = [last.model_copy(update={"repo": "broken", "number": number}) for number in (3, 4)]
    listed = list_past([*unread, gone, last], tmp_path / "history", tmp_path)

    assert [(past.repo, past.number, past.commit) for past, _ in listed] == [(REPO, 2, kept)]


def test_each_review_is_a_fresh_one_and_reported_as_failed_until_it_comes_to_a_verdict(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    repository = tmp_path / "repository"
    start_repository(repository, {"late.py": "late = 0\n"})
    one, two = branch(repository, "one", "1\n"), branch(repository, "two", "1\n", "2\n")
    merge(repository, two[1])
    commit(repository, {"late.py": "late = 'merged afterwards'\n"})
    empty = git(repository, "rev-parse", "main")
    git(repository, "branch", "empty", empty)
    bundle(repository, tmp_path / "history")
    (tmp_path / "token").write_text("the-token\n")
    asked = [played(1, "one", one[0]), played(2, "two", two[0], two[1]), played(3, "empty", empty)]
    monkeypatch.setattr(sys, "stdin", io.TextIOWrapper(io.BytesIO(after_play.PLAYED.dump_json(tuple(asked)))))
    shows_main = STAND_IN.replace("sys.stdin.read()", 'sys.stdin.read() + Path("main/late.py").read_text()')
    monkeypatch.setenv("PATH", install_pi(tmp_path / "bin", shows_main))

    with serve(
        [*["Looks good."] * 6, REJECTION, APPROVAL],
    ) as model:  # no answer to both attempts at the first
        configured = AfterPlaySettings(
            review=settings(),
            attempts=2,
            parallel_reviews=1,
            retry_seconds=0.1,
            completions_url=model.url,
            gateway_token=tmp_path / "token",
            history=tmp_path / "history",
        )
        monkeypatch.setattr(sys, "argv", ["after_play", configured.model_dump_json()])
        after_play.main()

    reported = [PastReview.model_validate_json(line) for line in capsys.readouterr().out.splitlines()]
    begun = [(1, one[0], "failed"), (2, two[0], "failed"), (2, two[1], "failed"), (3, empty, "failed")]
    ended = [(2, two[0], "changes_requested"), (2, two[1], "approved")]
    assert [(each.number, each.commit, each.verdict) for each in reported] == [*begun, *ended]
    assert [(c.path, c.text) for each in reported for c in each.comments] == [("two.py", OBJECTION["text"])]
    first, second = (model.prompt(call) for call in (-2, -1))
    assert ("+1" in first, "+2" in first, "+2" in second) == (True, False, True)
    assert first.endswith("late = 0\n") and second.endswith("late = 0\n")  # main as it was then
    assert "It breaks." not in second
    assert set(model.credentials) == {"Bearer the-token"}
