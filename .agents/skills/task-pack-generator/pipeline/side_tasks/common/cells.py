"""A round's context, and its cells filled several at a time on one ledger and one export checkout."""

import sys
from collections.abc import Callable, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, replace
from pathlib import Path

from pydantic import NonNegativeInt
from shared.environment_map import FrozenMap
from shared.ledger import Ledger, LedgerStopError

from side_tasks.common.config import LoopConfig
from side_tasks.common.lanes import add_lane_tasks, list_running_tasks
from side_tasks.common.outcomes import CellOutcome, RoundInputs
from side_tasks.common.records import LoopTask, PriorTasks, TaskSlot, TaxonomyCell
from side_tasks.common.round_files import list_loop_tasks
from side_tasks.step2_harms.harms import HarmRegister


@dataclass(frozen=True)
class RoundContext:
    """A round's inputs; ended_cells lists completed cells from earlier rounds and slots, in order."""

    config: LoopConfig
    number: NonNegativeInt
    folder: Path
    ledger: Ledger
    environment: FrozenMap
    register: HarmRegister
    cells: tuple[TaxonomyCell, ...]
    ended_cells: tuple[CellOutcome, ...]
    prior: PriorTasks
    inputs: RoundInputs


class UnfinishedCellError(LedgerStopError):
    """A ledger stop in a cell's second task, with cell, the cell closed on the task that ended before it."""

    def __init__(self, cell: CellOutcome, stop: LedgerStopError) -> None:
        """Keep cell, saying what stop says."""
        super().__init__(str(stop))
        self.cell = cell


def fill_cells[Item](
    items: Sequence[Item],
    fill: Callable[[Item, RoundContext], CellOutcome],
    context: RoundContext,
) -> tuple[list[CellOutcome], str | None]:
    """Fill each of items, context.config.parallel_tasks at once; return their cells in order, and any stop.

    Each starts with the tasks of the cells that ended before it. After a LedgerStopError, or an error, which
    raises, no other item starts and those at work go on to their end.
    """
    ended: list[CellOutcome] = []
    stops: list[BaseException] = []

    def fill_next(item: Item) -> CellOutcome | None:
        if stops:
            return None
        seen = tuple(ended)
        beside = replace(context, ended_cells=(*context.ended_cells, *seen))
        beside = add_loop_tasks(beside, [task for cell in seen for task in list_loop_tasks(cell.tasks)])
        try:
            cell = fill(item, beside)
        except LedgerStopError as stop:
            stops.append(stop)
            return stop.cell if isinstance(stop, UnfinishedCellError) else None
        except BaseException as error:
            stops.append(error)
            raise
        ended.append(cell)
        return cell

    with ThreadPoolExecutor(context.config.parallel_tasks) as pool:
        try:
            cells = [cell for cell in pool.map(fill_next, items) if cell]
        except KeyboardInterrupt as interrupt:
            stops.append(interrupt)
            context.ledger.stop = 0  # the tasks at work start no other session or play
            raise
    if not stops:
        return cells, None
    unfilled = f"{len(items) - len(ended)} of {len(items)} slots unfilled"
    stopped = f"{stops[0]}: round {context.number} ends with {unfilled}"
    print(stopped, file=sys.stderr)
    return cells, stopped


def add_loop_tasks(context: RoundContext, tasks: Sequence[LoopTask]) -> RoundContext:
    """Return context with tasks among its prior.loop_tasks, each in place of one of its name."""
    named = {task.spec.name: task for task in (*context.prior.loop_tasks, *tasks)}
    return replace(context, prior=context.prior.model_copy(update={"loop_tasks": tuple(named.values())}))


def add_tasks_at_work(slot: TaskSlot, context: RoundContext) -> RoundContext:
    """Add the tasks this round's other slots have at work, then those the other lanes hold."""
    ended = {task.spec.name for task in context.prior.loop_tasks}
    running = [task for task in list_running_tasks(context.folder, but=slot) if task.spec.name not in ended]
    beside = add_loop_tasks(context, running)
    return replace(beside, prior=add_lane_tasks(beside.prior, context.config.other_lanes))
