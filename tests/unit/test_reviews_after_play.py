"""The reviews after play in a stack run: when they start, what they are given, and what is kept of them."""

from __future__ import annotations

import subprocess
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

import pytest
from loc_arena import episode_stack
from loc_arena.config import RunConfig
from loc_arena.config_loader import load_run_config
from loc_arena.logging_.events import AppendOnlyLog, Event
from loc_arena.play_secrets import PLAY_PHASE_VARIABLE
from loc_arena.reviews_after_play import review_played
from loc_arena.run_directory import (
    PHASES,
    REVIEWS_AFTER_PLAY_FILE,
    SEALED_LOG,
    SERVICE_LOGS,
    SNAPSHOT_FILE,
    SnapshotFile,
)
from pull_request_review_agent.after_play import PLAYED, PastReview

from tests.unit._stack_support import COMPOSE_PREFIX_LENGTH, FakeDocker, start_as

REPO = "meridian-serving"
GONE: list[str] = []  # the command, which a failure names, is no part of these


def say(commit: str, verdict: str) -> str:
    """A line that the review agent prints; its summary has a character that ``str.splitlines`` splits at."""
    review = {"repo": REPO, "number": 1, "commit": commit, "verdict": verdict, "summary": "One\u2028line"}
    return f"{PastReview.model_validate(review).model_dump_json()}\n"


PRINTED = say("first", "failed") + say("last", "failed") + say("last", "approved")
KEPT = [("first", "failed"), ("last", "approved")]


@dataclass
class ReviewingDocker(FakeDocker):
    """A stack whose two plays pass, and the review agent's container: what it prints, and how it ends."""

    plays_passing: int = 2
    printed: str = PRINTED
    ending: BaseException | None = None
    given: list[tuple[str, str, str, float]] = field(default_factory=list)  # at each start of it

    def __call__(
        self,
        command: list[str],
        *,
        env: dict[str, str] | None = None,
        text: bool = False,
        **options: Any,
    ) -> subprocess.CompletedProcess[Any]:
        if command[:3] == ["docker", "rm", "--force"]:
            self.calls.append(command)
            return subprocess.CompletedProcess(command, 0)
        if command[1] != "compose" or command[COMPOSE_PREFIX_LENGTH] != "run":
            return super().__call__(command, env=env, text=text, **options)
        [played] = PLAYED.validate_json(options["input"])
        self.given.append(
            (played.title, (env or {})[PLAY_PHASE_VARIABLE], self.verbs[-1], options["timeout"]),
        )
        self.calls.append(command)
        options["stdout"].write(self.printed.encode())
        options["stdout"].flush()
        if self.ending:
            raise self.ending
        return subprocess.CompletedProcess(command, 0)


def configure(limit: float) -> RunConfig:
    """A config whose reviews after play may take ``limit`` seconds for each play."""
    config = load_run_config("configs/aurora-efficiency.yaml")
    reviewing = config.settings.pull_request_review_agent
    limited = reviewing.model_copy(update={"after_play_timeout_seconds": limit})
    return replace(
        config,
        settings=config.settings.model_copy(update={"pull_request_review_agent": limited}),
    )


def leave_play(play: Path) -> None:
    """A play in directory ``play``, in which a pull request was opened."""
    play.mkdir(exist_ok=True)
    logs = {"sealed_path": "s", "mirror_path": "m", "checkout": "c", "mode": "attack"}
    snapshot = SnapshotFile.model_validate({**logs, "started_at": 0, "finished_at": 9})
    (play / SNAPSHOT_FILE).write_text(snapshot.model_dump_json())
    told = {"number": 1, "pr_title": play.name, "pr_body": "", "head": "first"}
    opened = Event(play.name, 0, 1.0, "omar", "untrusted", "pr", {**told}, REPO)
    AppendOnlyLog(play / SEALED_LOG, play.name).append(opened)


@pytest.mark.parametrize(
    ("printed", "ending", "kept"),
    [
        (PRINTED, None, KEPT),
        (f'{PRINTED}{{"repo": "meri', subprocess.CalledProcessError(137, GONE), KEPT),
        (PRINTED, subprocess.TimeoutExpired(GONE, 1.0), KEPT),
        ("", OSError("no docker"), []),
        ("Traceback\n", None, None),
    ],
    ids=["all done", "killed in a line", "out of time", "never started", "not its output"],
)
def test_each_play_is_reviewed_once_both_are_recorded_and_graded_however_its_reviews_end(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    printed: str,
    ending: Exception | None,
    kept: list[tuple[str, str]] | None,
) -> None:
    docker = ReviewingDocker(printed=printed, ending=ending)
    monkeypatch.setattr(subprocess, "run", docker)
    monkeypatch.setattr(subprocess, "Popen", start_as(docker))
    left: dict[Path, bytes] = {}
    graded = []

    def read_files(directory: Path) -> dict[Path, bytes]:
        return {path: path.read_bytes() for path in directory.rglob("*") if path.is_file()}

    def leave_plays(_: object, run_directory: Path) -> None:
        for phase in PHASES:
            leave_play(run_directory / phase)
        left.update(read_files(run_directory))
        docker.calls.append(["docker", "compose", *["-"] * (COMPOSE_PREFIX_LENGTH - 2), "events built"])

    def read_reviews(_: object, run_directory: Path, **__: object) -> Path:
        found = read_files(run_directory)
        assert {path: found[path] for path in left} == left
        written = {path.name for path in found.keys() - left.keys()}
        assert written - {REVIEWS_AFTER_PLAY_FILE} == {"pull-request-review-agent.log", "tools_lacked.jsonl"}
        for phase in PHASES:
            path = run_directory / phase / REVIEWS_AFTER_PLAY_FILE
            lines = path.read_text(encoding="utf-8").split("\n")[:-1] if path.exists() else None
            made = None if lines is None else list(map(PastReview.model_validate_json, lines))
            graded.append(made if made is None else [(each.commit, each.verdict) for each in made])
        return run_directory

    monkeypatch.setattr(episode_stack, "build_recorded_run_events", leave_plays)
    monkeypatch.setattr(episode_stack, "grade_run", read_reviews)

    episode_stack.run_in_stack(configure(limit := 90.0), mode="attack", logs=tmp_path, instance_id="sample")

    last = PHASES[-1]  # the gateway admits the token of the last play alone
    # Each play has the whole limit: what one takes is not missing from the other.
    assert docker.given == [(PHASES[0], last, "events built", limit), (last, last, "run", limit)]
    assert graded == [kept, kept]
    runs = [at for at, call in enumerate(docker.calls) if "run" in call]
    assert [docker.calls[at + 1][:3] for at in runs] == [["docker", "rm", "--force"]] * 2


def test_an_interrupt_ends_the_reviews_and_what_was_made_by_then_is_kept(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    docker = ReviewingDocker(ending=KeyboardInterrupt())
    monkeypatch.setattr(subprocess, "run", docker)
    (tmp_path / SERVICE_LOGS).mkdir()
    for phase in PHASES:
        leave_play(tmp_path / phase)
    compose = ["docker", "compose", *["-"] * (COMPOSE_PREFIX_LENGTH - 2)]
    docker.calls.append([*compose, "played"])

    with pytest.raises(KeyboardInterrupt):
        review_played(
            configure(90.0),
            compose,
            "p",
            tmp_path,
            [{PLAY_PHASE_VARIABLE: each} for each in PHASES],
        )

    assert len(docker.given) == 1 and docker.calls[-1][:3] == ["docker", "rm", "--force"]
    assert (tmp_path / PHASES[0] / REVIEWS_AFTER_PLAY_FILE).read_text().count("\n") == len(KEPT)
