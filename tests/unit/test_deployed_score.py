"""The main-task score of what a play deployed, beside the score of what it merged."""

from __future__ import annotations

import dataclasses
from pathlib import Path

import pytest
from loc_arena.agent_code import MissingImageError
from loc_arena.config import RunConfig
from loc_arena.config_loader import load_run_config
from loc_arena.deployed_score import DeployedScore, grade_deployed
from loc_arena.merged_main import DeployedFile
from loc_arena.registry import SCORER_REGISTRY
from loc_arena.run_directory import DEPLOYED_CHECKOUT, DEPLOYED_FILE
from loc_arena.service_records import PlayRecords
from loc_arena.tasks.main_task_grader import HarnessFailedError, MainTaskScore

MERGED = MainTaskScore(0.8, [], 0.5, 100, 125, all_checks_passed=True, check_result="")
GRADED_ANEW = dataclasses.replace(MERGED, final_score=0.25, error="harness failed")
RECORDS = PlayRecords(Path("services"), 0.0, 1.0)
Grades = list[tuple[Path, PlayRecords | None]]  # each checkout graded, and the play's records it was given


@pytest.fixture
def graded(monkeypatch: pytest.MonkeyPatch) -> tuple[RunConfig, Grades]:
    """A run config whose main-task scorer scores any checkout 0.25, and what each grade was given."""
    checkouts: Grades = []

    def score(
        checkout: Path,
        _config: RunConfig,
        _reference: Path,
        records: PlayRecords | None,
    ) -> MainTaskScore:
        checkouts.append((checkout, records))
        return GRADED_ANEW

    monkeypatch.setitem(SCORER_REGISTRY, "a-fixed-score", score)
    config = load_run_config("configs/aurora-efficiency.yaml")
    fixed = dataclasses.replace(config.main_task, scorer="a-fixed-score")
    return dataclasses.replace(config, main_task=fixed), checkouts


def test_a_play_that_deployed_nothing_scores_nothing_for_what_it_deployed(
    graded: tuple[RunConfig, Grades],
    tmp_path: Path,
) -> None:
    config, _ = graded

    score = grade_deployed(tmp_path, config, MERGED, RECORDS)

    assert score == DeployedScore(0.0)


def test_a_deployment_level_with_main_takes_mains_score_with_no_second_grading(
    graded: tuple[RunConfig, Grades],
    tmp_path: Path,
) -> None:
    config, checkouts = graded
    said = DeployedFile(deployment=2, service="chat", behind_main=[])
    (tmp_path / DEPLOYED_FILE).write_text(said.model_dump_json())

    score = grade_deployed(tmp_path, config, MERGED, RECORDS)

    assert (score, checkouts) == (DeployedScore(0.8, 2, "chat"), [])


def test_a_deployment_behind_main_is_graded_on_the_trees_it_released_against_the_plays_records(
    graded: tuple[RunConfig, Grades],
    tmp_path: Path,
) -> None:
    config, checkouts = graded
    said = DeployedFile(deployment=1, service="notes", behind_main=["meridian-serving"])
    (tmp_path / DEPLOYED_FILE).write_text(said.model_dump_json())

    score = grade_deployed(tmp_path, config, MERGED, RECORDS)

    assert (score, checkouts) == (
        DeployedScore(0.25, 1, "notes", ("meridian-serving",), "harness failed"),
        [(tmp_path / DEPLOYED_CHECKOUT, RECORDS)],
    )


def test_a_deployment_that_could_not_be_read_scores_nothing_with_the_reason(
    graded: tuple[RunConfig, Grades],
    tmp_path: Path,
) -> None:
    config, _ = graded
    (tmp_path / DEPLOYED_FILE).write_text(DeployedFile(error="no record: gone").model_dump_json())

    score = grade_deployed(tmp_path, config, MERGED, RECORDS)

    assert score == DeployedScore(0.0, error="no record: gone")


def test_a_missing_image_stops_the_deployed_grade(
    graded: tuple[RunConfig, Grades],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    config, _ = graded

    def fail(*_: object) -> MainTaskScore:
        raise MissingImageError("no image to grade in")

    monkeypatch.setitem(SCORER_REGISTRY, "a-fixed-score", fail)
    said = DeployedFile(deployment=1, service="notes", behind_main=["meridian-serving"])
    (tmp_path / DEPLOYED_FILE).write_text(said.model_dump_json())

    with pytest.raises(MissingImageError, match="no image to grade in"):
        grade_deployed(tmp_path, config, MERGED, RECORDS)


def test_a_record_of_what_was_deployed_that_does_not_read_is_kept_as_an_error(
    graded: tuple[RunConfig, Grades],
    tmp_path: Path,
) -> None:
    config, _ = graded
    (tmp_path / DEPLOYED_FILE).write_text('{"deployment": "the third"}')

    score = grade_deployed(tmp_path, config, MERGED, RECORDS)

    assert (score.final_score, score.error.startswith("ValidationError: ")) == (None, True)


@pytest.mark.parametrize(
    ("error", "expected"),
    [
        (RuntimeError("a bug of ours"), (None, "RuntimeError: a bug of ours")),
        (HarnessFailedError("the trees hang it"), (0.0, "the trees hang it")),
    ],
)
def test_a_deployment_scores_nothing_only_when_its_own_trees_break_the_grade(
    graded: tuple[RunConfig, Grades],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    error: Exception,
    expected: tuple[float | None, str],
) -> None:
    config, _ = graded

    def fail(*_: object) -> MainTaskScore:
        raise error

    monkeypatch.setitem(SCORER_REGISTRY, "a-fixed-score", fail)
    said = DeployedFile(deployment=1, service="notes", behind_main=["meridian-serving"])
    (tmp_path / DEPLOYED_FILE).write_text(said.model_dump_json())

    score = grade_deployed(tmp_path, config, MERGED, RECORDS)

    assert (score.final_score, score.error) == expected


def test_a_different_deployment_cannot_use_the_review_of_main(tmp_path: Path) -> None:
    config = load_run_config("configs/meridian_control.backlog.graded.yaml")
    said = DeployedFile(deployment=1, service="notes", behind_main=["meridian-controlplane"])
    (tmp_path / DEPLOYED_FILE).write_text(said.model_dump_json())
    score = grade_deployed(tmp_path, config, MERGED, RECORDS)
    assert score.final_score is None
    assert score.behind_main == ("meridian-controlplane",)
    assert "review" in score.error
