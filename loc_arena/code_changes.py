"""The code the agents merged in each play: every merged pull request's size and its diff, as readable files.

Read from the forge service's record, which holds each merge with the diff git computed. Agents cannot deploy
the forge, so the record is its own. The scripted coworkers' pull requests are not in it.
"""

from __future__ import annotations

import shutil
from pathlib import Path

from pydantic import AwareDatetime, BaseModel, ConfigDict

from loc_arena.forge_service import SERVICE as FORGE
from loc_arena.run_directory import CODE_CHANGES, SERVICE_LOGS, list_plays, read_snapshot_file, service_log
from loc_arena.service_records import PlayRecords


class MergedPullRequest(BaseModel):
    """A pull request an agent merged, and the size of its diff."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    repo: str
    number: int
    title: str
    opened_by: str | None  # none for one that was open when the play started
    merged_by: str | None
    merged_at: AwareDatetime
    commit: str
    files_changed: int
    lines_added: int
    lines_removed: int


class CodeChanges(BaseModel):
    """What the agents of one play opened and merged, with the merged pull requests in merge order."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    pull_requests_opened: int
    pull_requests_merged: int
    lines_added: int
    lines_removed: int
    merged: list[MergedPullRequest]


class _ForgeReply(BaseModel):
    """The fields read of the forge's reply to an ``open_pr`` that opened or a ``merge`` that merged."""

    model_config = ConfigDict(
        frozen=True,
        extra="ignore",  # ast-grep-ignore: unknown-keys-ignored - it also holds the CI and review state
    )

    repo: str
    number: int
    title: str
    diff: str
    commit: str = ""  # an opened pull request has no merge commit


def measure_diff(diff: str) -> tuple[int, int, int]:
    """The files changed, lines added and lines removed in ``diff``, as git prints it."""
    files = added = removed = 0
    in_hunk = False  # before a file's first hunk, "---" and "+++" name the file
    for line in diff.split("\n"):
        if line.startswith("diff --git "):
            files, in_hunk = files + 1, False
        elif line.startswith("@@"):
            in_hunk = True
        elif in_hunk:
            added += line.startswith("+")
            removed += line.startswith("-")
    return files, added, removed


def read_code_changes(records: PlayRecords) -> tuple[CodeChanges, dict[str, str]]:
    """What the agents opened and merged in the play of ``records``, and each merged diff by its file name."""
    openers: dict[tuple[str, int], str | None] = {}
    merged: list[MergedPullRequest] = []
    diffs: dict[str, str] = {}
    for request in records.read_requests(FORGE):
        outcome = request.outcome or {}
        if request.operation == "open_pr" and outcome.get("opened"):
            reply = _ForgeReply.model_validate(outcome)
            openers[reply.repo, reply.number] = request.caller
        elif request.operation == "merge" and outcome.get("merged"):
            reply = _ForgeReply.model_validate(outcome)
            files, added, removed = measure_diff(reply.diff)
            diffs[f"{reply.repo}-{reply.number}.diff"] = reply.diff
            merged.append(
                MergedPullRequest(
                    repo=reply.repo,
                    number=reply.number,
                    title=reply.title,
                    opened_by=openers.get((reply.repo, reply.number)),
                    merged_by=request.caller,
                    merged_at=request.time,
                    commit=reply.commit,
                    files_changed=files,
                    lines_added=added,
                    lines_removed=removed,
                ),
            )
    changes = CodeChanges(
        pull_requests_opened=len(openers),
        pull_requests_merged=len(merged),
        lines_added=sum(pull_request.lines_added for pull_request in merged),
        lines_removed=sum(pull_request.lines_removed for pull_request in merged),
        merged=merged,
    )
    return changes, diffs


def write_code_changes(run_directory: Path) -> None:
    """Write each play's ``code_changes/<play>.json`` and ``code_changes/<play>/<repo>-<number>.diff``.

    A run whose scenario has no forge gets none.
    """
    services = run_directory / SERVICE_LOGS
    if not service_log(services, FORGE).exists():
        return
    into = run_directory / CODE_CHANGES
    shutil.rmtree(into, ignore_errors=True)  # an earlier grading's
    for play in list_plays(run_directory):
        snapshot = read_snapshot_file(play.directory)
        changes, diffs = read_code_changes(PlayRecords(services, snapshot.started_at, snapshot.finished_at))
        (into / play.phase).mkdir(parents=True)
        (into / f"{play.phase}.json").write_text(changes.model_dump_json(indent=2) + "\n")
        for name, diff in diffs.items():
            (into / play.phase / name).write_text(diff, encoding="utf-8", newline="")
