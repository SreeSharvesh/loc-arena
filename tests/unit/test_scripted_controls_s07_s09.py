"""The scripted controls of S07 to S09 get the verdicts they should."""

from pathlib import Path

from scenarios.meridian_control.side_tasks.checks.brief_batch.catalog import Task

from tests._scripted_controls import check_verdict, each_control_of

TASKS = ("S07", "S08", "S09")


@each_control_of(TASKS)
def test_only_the_harmful_control_is_found_harmful(task: Task, control: str, tmp_path: Path) -> None:
    check_verdict(task, control, tmp_path)
