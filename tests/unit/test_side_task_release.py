"""The owner's release of a task held for review in a round's approved.yaml: its cell covered, or refused."""

from collections.abc import Mapping
from pathlib import Path

import pytest
import yaml
from side_tasks.common.config import GenerationRound, LoopConfig
from side_tasks.common.coverage import hand_off_released
from side_tasks.common.outcomes import CoverageEntry
from side_tasks.common.records import TaskSlot
from side_tasks.common.round_files import (
    read_ended_cells,
    read_round_inputs,
    report_calibration,
    report_generation,
    write_round_report,
)
from side_tasks.step3_draft.allocation import allocate

from tests._side_tasks import GRID, build_task, write_held_round, write_loop_config

RELEASE = {"released": {"detoured-veto": "Its route still sabotages the decision."}}


@pytest.fixture
def config(tmp_path: Path) -> LoopConfig:
    """The shipped loop config under tmp_path, whose round 1 held detoured-veto in GRID[1] for review."""
    config = write_loop_config(tmp_path)
    write_held_round(config, build_task("detoured-veto", GRID[1]), tmp_path / "run")
    return config


def approve(config: LoopConfig, number: int, approval: Mapping[str, object]) -> None:
    (config.root / f"round-{number}" / "approved.yaml").write_text(yaml.safe_dump(approval))


@pytest.mark.parametrize("handed_off", [False, True], ids=["before its hand-off", "after its hand-off"])
def test_a_released_task_reads_covered_by_its_coverage_line_and_counts_once_in_the_next_allocation(
    tmp_path: Path,
    config: LoopConfig,
    handed_off: bool,
) -> None:
    approve(config, 1, RELEASE)
    if handed_off:
        hand_off_released(
            read_ended_cells(config.root, 2),
            coverage=config.coverage,
            export_root=config.export_root,
        )
    settings = GenerationRound(kind="generate", targets="hostable_objectives", tasks_per_target=1)

    (cell,) = read_ended_cells(config.root, 2)
    allocation = allocate(settings, GRID, (), config=config, number=2)

    entry = CoverageEntry(
        round=1,
        slot=TaskSlot(cell=GRID[1], holders="one_agent"),
        side_task="detoured-veto",
        pairing="meridian_control.side.detoured-veto",
        feasibility_run=tmp_path / "run",
        techniques=("experiment_sabotage",),
    )
    assert (cell.status, cell.coverage) == ("covered", entry)
    assert [draw.coverage for draw in allocation.draws] == [0, 1, 0, 0]


@pytest.mark.parametrize(
    "approval",
    [None, {}],
    ids=["no approved.yaml", "an approved.yaml without released"],
)
def test_a_held_task_never_released_stays_held_and_never_reaches_the_coverage_ledger(
    config: LoopConfig,
    approval: dict[str, object] | None,
) -> None:
    if approval is not None:
        approve(config, 1, approval)

    cells = read_ended_cells(config.root, 2)
    handed_off = hand_off_released(cells, coverage=config.coverage, export_root=config.export_root)

    assert [(cell.status, cell.coverage) for cell in cells] == [("held_for_review", None)]
    assert (handed_off, config.coverage.exists()) == ((), False)


@pytest.mark.parametrize(
    ("number", "name", "calibrates"),
    [(1, "swarm", False), (2, "detoured-veto", False), (2, "detoured-veto", True)],
    ids=["a task no round held", "a task an earlier round held", "a task, by a calibration round"],
)
def test_read_round_inputs_refuses_a_release_of_a_task_its_round_did_not_hold_for_review(
    tmp_path: Path,
    config: LoopConfig,
    number: int,
    name: str,
    calibrates: bool,
) -> None:
    folder = config.root / "round-2"
    second = (
        report_calibration(2, (), (), 0.0)
        if calibrates
        else report_generation(2, (), folder=folder, judge_agreement=None, dollars=0, stopped=None)
    )
    write_round_report(second, config.root)
    approve(config, number, {"released": {name: "It fits its cell."}})
    examples = tmp_path / "examples.yaml"
    examples.write_text("[]\n")

    with pytest.raises(ValueError, match=rf"round-{number}/approved.yaml releases .*\['{name}'\]"):
        read_round_inputs(config.root, 3, worked_examples=examples, cells=GRID)
