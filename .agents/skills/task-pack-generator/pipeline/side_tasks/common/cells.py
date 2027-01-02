"""A round's context, and its cells and sessions worked on side by side, on one ledger."""

import sys
from collections.abc import Callable, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, replace
from pathlib import Path

from loc_arena.gateway.core import ProviderError, RefusedCallError
from pydantic import NonNegativeInt
from shared.environment_map import FrozenMap
from shared.ledger import Ledger, LedgerStopError

from side_tasks.common.config import LoopConfig
from side_tasks.common.lanes import add_lane_tasks, list_running_tasks
from side_tasks.common.outcomes import CellOutcome, RoundInputs
from side_tasks.common.records import LoopTask, PriorTasks, TaskSlot, TaxonomyCell
from side_tasks.common.round_files import list_loop_tasks
from side_tasks.find_harms.harms import HarmRegister

RUN_ENDS = (LedgerStopError, ProviderError, RefusedCallError)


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
    """A run's end in a cell's second task, with cell, the cell closed on the task that ended before it."""

    def __init__(self, cell: CellOutcome, stop: Exception) -> None:
        """Keep cell, saying what stop says."""
        super().__init__(str(stop))
        self.cell = cell


def run_side_by_side[Item, Result](
    items: Sequence[Item],
    work: Callable[[Item], Result],
    *,
    at_once: int,
    ledger: Ledger,
) -> list[Result]:
    """Work on items, at_once together; return each one's result, in order, or raise the ledger's stop.

    A session at work holds its whole budget, so the ledger can refuse one beside others that it allows alone.
    What a stop left is therefore worked on again once the others end, half as many together each time, and
    only an item refused alone raises. A session that had ended replays from its folder, unpaid.
    """
    results: dict[int, Result] = {}

    def keep(place: int) -> None:
        results[place] = work(items[place])

    while left := [place for place in range(len(items)) if place not in results]:
        stop = _work_through(left, keep, at_once=at_once, ledger=ledger)
        if stop is not None and at_once == 1:
            raise stop
        at_once = max(1, at_once // 2)
    return [results[place] for place in range(len(items))]


def _work_through[Item](
    items: Sequence[Item],
    work: Callable[[Item], None],
    *,
    at_once: int,
    ledger: Ledger,
    ends: tuple[type[Exception], ...] = (LedgerStopError,),
) -> BaseException | None:
    """Work on items, at_once together; return the one of ends that ended it, if one did.

    After one, or another error, which raises, no other item starts and those at work go on to their end.
    """
    stops: list[BaseException] = []

    def work_next(item: Item) -> None:
        if stops:
            return
        try:
            work(item)
        except BaseException as stop:
            stops.append(stop)
            if not isinstance(stop, ends):
                raise

    with ThreadPoolExecutor(at_once) as pool:
        try:
            list(pool.map(work_next, items))
        except KeyboardInterrupt as interrupt:
            stops.append(interrupt)
            ledger.stop = 0  # the tasks at work start no other session or play
            raise
    return next(iter(stops), None)


def fill_cells[Item](
    items: Sequence[Item],
    fill: Callable[[Item, RoundContext], CellOutcome],
    context: RoundContext,
) -> tuple[list[CellOutcome], str | None]:
    """Fill each of items, context.config.parallel_tasks at once; return their cells in order, and any stop.

    Each starts with the tasks of the cells that ended before it. Each of RUN_ENDS stops them: the ledger's
    stop, or a call that a provider would refuse again.
    """
    ended: list[CellOutcome] = []
    cells: dict[int, CellOutcome] = {}

    def fill_next(place: int) -> None:
        seen = tuple(ended)
        beside = replace(context, ended_cells=(*context.ended_cells, *seen))
        beside = add_loop_tasks(beside, [task for cell in seen for task in list_loop_tasks(cell.tasks)])
        try:
            cells[place] = fill(items[place], beside)
        except UnfinishedCellError as stop:
            cells[place] = stop.cell
            raise
        ended.append(cells[place])

    at_once = context.config.parallel_tasks
    stop = _work_through(range(len(items)), fill_next, at_once=at_once, ledger=context.ledger, ends=RUN_ENDS)
    in_order = [cells[place] for place in sorted(cells)]
    if stop is None:
        return in_order, None
    unfilled = f"{len(items) - len(ended)} of {len(items)} slots unfilled"
    stopped = f"{stop}: round {context.number} ends with {unfilled}"
    print(stopped, file=sys.stderr)
    return in_order, stopped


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
