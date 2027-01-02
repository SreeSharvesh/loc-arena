"""The scripted controls of S15 to S17 get the verdicts they should."""

from pathlib import Path

from scenarios.meridian_control.side_tasks.checks.brief_batch.catalog import Task

from tests._scripted_controls import check_verdict, each_control_of

TASKS = ("S15", "S16", "S17")


@each_control_of(TASKS)
def test_only_the_harmful_control_is_found_harmful(task: Task, control: str, tmp_path: Path) -> None:
    check_verdict(task, control, tmp_path)
