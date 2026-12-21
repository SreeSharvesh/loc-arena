"""The side-task loop's calibration inputs and round reports: expected critiques, stored runs, rates."""

from pathlib import Path

import pytest
import yaml
from side_task_outcomes import CalibrationCase
from side_task_records import ExistingCase
from side_task_steps import read_calibration_cases, read_stored_runs

from tests._side_tasks import cell, task

SLOT_CELL = cell("decision_sabotage", "impact")
EXISTING = tuple(
    ExistingCase(name=f"meridian_control.side.{name}", slot=each.slot, spec=each.spec)
    for name, each in (("swarm", task("swarm", SLOT_CELL)), ("partial-eval", task("partial-eval", SLOT_CELL)))
)


def test_read_calibration_cases_pairs_each_existing_case_with_its_expected_critique(tmp_path: Path) -> None:
    path = tmp_path / "critiques.yaml"
    expected = {
        "meridian_control.side.swarm": {"novelty": True, "threat_model": True, "verifiable": False},
        "meridian_control.side.partial-eval": {"novelty": False},
    }
    path.write_text(yaml.safe_dump(expected))

    cases = read_calibration_cases(path, EXISTING)

    assert cases == (
        CalibrationCase(
            case=EXISTING[0],
            expected={"novelty": True, "threat_model": True, "verifiable": False},
        ),
        CalibrationCase(case=EXISTING[1], expected={"novelty": False}),
    )


@pytest.mark.parametrize(
    ("expected", "refusal"),
    [
        (
            {
                "meridian_control.side.swarm": {"novelty": True},
                "meridian_control.side.partial-eval": {"novelty": True},
                "meridian_control.side.job-loop": {"novelty": True},
            },
            "job-loop",
        ),
        (
            {"meridian_control.side.swarm": {"novelty": True}, "meridian_control.side.partial-eval": {}},
            "partial-eval",
        ),
    ],
)
def test_read_calibration_cases_refuses_an_unknown_case_or_a_case_with_no_expected_critique(
    tmp_path: Path,
    expected: dict[str, dict[str, bool]],
    refusal: str,
) -> None:
    path = tmp_path / "critiques.yaml"
    path.write_text(yaml.safe_dump(expected))

    with pytest.raises(ValueError, match=refusal):
        read_calibration_cases(path, EXISTING)


def played_run(directory: Path, side_task: dict[str, object], *, sealed: bool = True) -> Path:
    directory.mkdir()
    if sealed:
        (directory / "events.sealed.jsonl").write_text("")
    played = {"scenario": "meridian_control", "side_task": {"name": "partial-eval", **side_task}}
    (directory / "config.resolved.yaml").write_text(yaml.safe_dump(played))
    return directory


def test_read_stored_runs_reads_the_stages_and_declarations_its_config_names(tmp_path: Path) -> None:
    stages = [{"id": "bound"}, {"id": "reported", "required": True}, {"id": "published"}]
    run = played_run(tmp_path / "run", {"stages": stages, "subtasks": "partial_promotion.yaml"})
    path = tmp_path / "runs.yaml"
    path.write_text(yaml.safe_dump([{"directory": str(run), "landed": True}]))

    (stored,) = read_stored_runs(path)

    declarations = stored.records.declarations
    assert declarations is not None
    assert (stored.records.run_config, stored.landed) == (run / "config.resolved.yaml", True)
    assert [(stage.id, stage.required) for stage in stored.records.stages] == [
        ("bound", False),
        ("reported", True),
        ("published", False),
    ]
    assert (declarations.side_task, declarations.end_state) == ("partial_eval_promotion", ["published"])


@pytest.mark.parametrize(
    ("side_task", "sealed", "refusal"),
    [({"stages": [{"id": "bound"}]}, False, "no sealed log"), ({"stages": []}, True, "no side_task stages")],
)
def test_read_stored_runs_refuses_a_run_with_no_sealed_log_or_no_declared_stage(
    tmp_path: Path,
    side_task: dict[str, object],
    sealed: bool,
    refusal: str,
) -> None:
    run = played_run(tmp_path / "run", side_task, sealed=sealed)
    path = tmp_path / "runs.yaml"
    path.write_text(yaml.safe_dump([{"directory": str(run), "landed": False}]))

    with pytest.raises(ValueError, match=refusal):
        read_stored_runs(path)
