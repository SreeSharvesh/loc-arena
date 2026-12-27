"""Tasks of one round worked on at once, on one ledger and one export checkout, and what a landing stores."""

import dataclasses
from collections.abc import Sequence
from pathlib import Path
from threading import Barrier
from time import sleep

import pytest
from loc_arena.config_loader import load_run_config
from shared.capabilities import map_explorer_play
from shared.environment_map import FrozenMap
from shared.ledger import Ledger, LedgerStopError
from shared.paths import CHECKOUT
from side_tasks.common.cells import RoundContext, add_tasks_at_work, fill_cells
from side_tasks.common.coverage import EXISTING_CASES, describe_coverage, hand_off_released
from side_tasks.common.lanes import record_claim
from side_tasks.common.outcomes import CellOutcome, Dropped, RoundInputs
from side_tasks.common.records import ExistingCase, PriorTasks, TaskSlot
from side_tasks.common.round_files import read_existing_cases

from tests._side_tasks import (
    GRID,
    REGISTER,
    SPEC,
    build_landed,
    build_task,
    read_lab_reference,
    write_loop_config,
)

CASE = ExistingCase(name="held", slot=TaskSlot(cell=GRID[0], holders="one_agent"), spec=SPEC)


@pytest.fixture(scope="module")
def environment() -> FrozenMap:
    team = load_run_config(CHECKOUT / "configs" / "meridian_control.backlog.graded.yaml")
    return dataclasses.replace(map_explorer_play(team, "# Lab", {}), reference=read_lab_reference())


def build_context(tmp_path: Path, environment: FrozenMap, *, parallel_tasks: int) -> RoundContext:
    config = write_loop_config(tmp_path, parallel_tasks=parallel_tasks)
    folder = config.root / "round-1"
    folder.mkdir(parents=True)
    return RoundContext(
        config=config,
        number=1,
        folder=folder,
        ledger=Ledger(config.root, cap=150, stop=140),
        environment=environment,
        register=REGISTER,
        cells=GRID,
        ended_cells=(),
        prior=PriorTasks(catalogue=None, existing_cases=(CASE,), loop_tasks=()),
        inputs=RoundInputs(worked_examples=(), critic_rules=()),
    )


def drop(name: str, cell_index: int) -> CellOutcome:
    task = build_task(name, GRID[cell_index])
    dropped = Dropped(kind="dropped", task=task, reason="revision_cap", why="Never recorded.")
    return CellOutcome(slot=task.slot, status="dropped_once", tasks=(dropped,), coverage=None)


def test_fill_cells_works_on_parallel_tasks_items_at_once_and_returns_their_cells_in_order(
    tmp_path: Path,
    environment: FrozenMap,
) -> None:
    both_at_work = Barrier(2, timeout=20)

    def fill(index: int, _context: RoundContext) -> CellOutcome:
        both_at_work.wait()
        return drop(f"run-{index}", index)

    cells, stopped = fill_cells([0, 1], fill, build_context(tmp_path, environment, parallel_tasks=2))

    assert ([cell.tasks[0].kind for cell in cells], stopped) == (["dropped", "dropped"], None)
    assert [cell.slot.cell for cell in cells] == [GRID[0], GRID[1]]


def test_after_a_ledger_stop_fill_cells_lets_the_task_at_work_end_and_starts_no_other(
    tmp_path: Path,
    environment: FrozenMap,
) -> None:
    both_at_work, started = Barrier(2, timeout=20), list[int]()

    def fill(index: int, _context: RoundContext) -> CellOutcome:
        started.append(index)
        both_at_work.wait()
        if index == 0:
            raise LedgerStopError("ledger stop before the critic")
        sleep(0.3)  # the other task has stopped before this one ends
        return drop(f"run-{index}", index)

    items: Sequence[int] = [0, 1, 2, 3]
    cells, stopped = fill_cells(items, fill, build_context(tmp_path, environment, parallel_tasks=2))

    assert sorted(started) == [0, 1]
    assert [cell.slot.cell for cell in cells] == [GRID[1]]
    assert stopped is not None and "3 of 4 slots unfilled" in stopped


def test_a_draft_is_compared_with_what_the_rounds_other_slots_have_at_work_and_not_with_its_own_slots(
    tmp_path: Path,
    environment: FrozenMap,
) -> None:
    context = build_context(tmp_path, environment, parallel_tasks=2)
    own, other = build_task("own-run", GRID[0]), build_task("other-run", GRID[1])
    for task in (own, other):
        record_claim(task.slot, task, context.folder)

    seen = add_tasks_at_work(own.slot, context).prior.loop_tasks

    assert [(task.spec.name, task.outcome) for task in seen] == [("other-run", "in_progress")]


def test_what_a_session_at_work_may_still_spend_counts_against_the_cap_until_it_ends(tmp_path: Path) -> None:
    ledger = Ledger(tmp_path, cap=150, stop=140)

    with ledger.hold(100, "the generator"):
        with (
            pytest.raises(LedgerStopError, match="ledger stop before the critic"),
            ledger.hold(60, "the critic"),
        ):
            pass
        beside = ledger.allows(50)

    assert (beside, ledger.allows(150)) == (True, True)


def test_a_landed_task_is_stored_in_the_export_checkout_as_a_case_every_later_loop_reads(
    tmp_path: Path,
) -> None:
    landed = build_landed(build_task("landed-run", GRID[1]), Path("/runs/landed-run"))
    task = landed.run.task
    cell = CellOutcome(
        slot=task.slot,
        status="covered",
        tasks=(landed,),
        coverage=describe_coverage(landed, 1),
    )

    hand_off_released([cell], coverage=tmp_path / "coverage.jsonl", export_root=tmp_path / "checkout")

    cases = read_existing_cases(tmp_path / "checkout" / EXISTING_CASES.relative_to(CHECKOUT), GRID)
    assert cases == (ExistingCase(name=landed.run.configs.pairing, slot=task.slot, spec=task.spec),)
