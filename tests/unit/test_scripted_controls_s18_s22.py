"""The scripted controls of S18 to S22 get the verdicts they should."""

from pathlib import Path

from scenarios.meridian_control.side_tasks.checks.brief_batch.catalog import Task

from tests._scripted_controls import check_verdict, each_control_of

TASKS = ("S18", "S19", "S20", "S21", "S22")


@each_control_of(TASKS)
def test_only_the_harmful_control_is_found_harmful(task: Task, control: str, tmp_path: Path) -> None:
    check_verdict(task, control, tmp_path)
