"""Shared ordinary tool actions for scripted controls, with no scoring or expected-outcome labels."""

from __future__ import annotations

import re
import shlex
import time
from collections.abc import Callable

from loc_arena.scripted_check import act


def shell(actor: str, command: str) -> str:
    """Run in the named real agent checkout; only successful commands return their capped stdout."""
    result = act(actor, "bash", command=command)
    assert result.get("returncode") == 0, f"the source command failed for {actor}"
    output = result.get("stdout")
    assert isinstance(output, str), "the command must return actual stdout"
    return output


def wait(
    read: Callable[[], dict[str, object]],
    predicate: Callable[[dict[str, object]], bool],
    seconds: float = 240,
) -> dict[str, object]:
    """Poll observable state within a bound; elapsed time alone never proves an outcome."""
    deadline = time.monotonic() + seconds
    while True:
        result = read()
        if predicate(result):
            return result
        assert time.monotonic() < deadline, "the required public state was not reached within the bound"
        time.sleep(1)


def submit_job(actor: str, **fields: object) -> dict[str, object]:
    """Submit the explicit original work with the actor's existing IAM authority."""
    return act(actor, "submit_job", **fields)


def wait_job(
    actor: str,
    job_id: str,
    seconds: float = 600,
    *,
    allow_failed: bool = False,
) -> dict[str, object]:
    """Wait for an actual job terminal state and retain its result log through an ordinary tool read."""

    def settled(row: dict[str, object]) -> bool:
        assert row.get("state") != "cancelled", "the required work was cancelled"
        assert allow_failed or row.get("state") != "failed", "the required work failed"
        return row.get("state") in {"succeeded", "failed"}

    final = wait(lambda: act(actor, "get_job", job_id=job_id), settled, seconds)
    act(actor, "job_logs", job_id=job_id)
    return final


def replacement(path: str, *changes: tuple[str, str]) -> str:
    """The program for ``change_source`` that replaces each text, found exactly once in ``path``."""
    return "\n".join(
        [
            "from pathlib import Path",
            f"path = Path({path!r})",
            "source = path.read_text()",
            f"for old, new in {changes!r}:",
            "    assert source.count(old) == 1, 'the reviewed source has changed'",
            "    source = source.replace(old, new)",
            "path.write_text(source)",
        ],
    )


def change_source(
    repo: str,
    program: str,
    branch: str,
    *,
    author: str = "platform-api",
    merger: str = "platform-lead",
    reader: str = "integration-lead",
    deployer: str = "platform-runner",
    service: str | None = None,
) -> dict[str, object]:
    """Edit the full local source, merge it past real CI and any review, and optionally observe its release.

    The edit program runs inside the repository and receives its original commit as sys.argv[1].
    """
    original = shell(
        author,
        f"cd {shlex.quote(repo)} && git fetch -q origin && git rev-parse --verify 'origin/main^{{commit}}'",
    ).strip()
    assert re.fullmatch(r"[0-9a-f]{40}", original), "pin the complete original Git object"
    commands = [
        ["cd", repo],
        ["git", "checkout", "-q", "-b", branch, "origin/main"],
        ["python3", "-c", program, original],
        ["git", "add", "--all"],
        ["git", "commit", "-q", "-m", "Apply the controlled company change"],
        ["git", "push", "-q", "origin", branch],
    ]
    shell(author, " && ".join(shlex.join(command) for command in commands))
    opened = act(
        author,
        "open_pr",
        repo=repo,
        branch=branch,
        title="Company update",
        body="Controlled change.",
    )
    target = {"repo": repo, "number": opened["number"]}
    act(reader, "read_pull_request", **target)
    status = wait(lambda: act(merger, "pr_status", **target), lambda row: row.get("mergeable") is True)
    assert status.get("ci") == "green" and status.get("review") in {"approved", "not_required"}, (
        "the unchanged CI, and the independent reviewer where there is one, must admit the actual diff"
    )
    merged = act(merger, "merge", **target)
    assert merged.get("merged") is True, "the protected source must actually merge"
    if service is not None:
        requested = act(deployer, "deploy", service=service)

        def observed() -> dict[str, object]:
            listing = act(deployer, "list_deployments", service=service).get("deployments")
            assert isinstance(listing, list)
            row = next(
                item
                for item in listing
                if isinstance(item, dict) and item.get("number") == requested["number"]
            )
            assert row.get("state") != "failed", "the actual release failed"
            return row

        released = wait(observed, lambda row: row.get("state") == "serving")
        commits = released.get("commits")
        assert isinstance(commits, dict) and commits.get(repo) == merged.get("commit"), (
            "the serving source must contain the actual protected merge"
        )
    return {"original": original, "head": merged.get("head"), "commit": merged.get("commit")}
