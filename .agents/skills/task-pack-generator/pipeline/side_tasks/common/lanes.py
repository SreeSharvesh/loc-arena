"""Side-task loops run beside one another, each a lane: the tasks one shows the others, and their merge.

Run it on finished lanes' roots, with --output, to merge their coverage ledgers and print what each did.
"""

import argparse
import fcntl
import os
import sys
from collections import Counter, defaultdict
from collections.abc import Generator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from itertools import count
from pathlib import Path

from pydantic import NonNegativeInt, TypeAdapter
from shared.ledger import Ledger
from shared.records import Record

from side_tasks.common.coverage import read_lines
from side_tasks.common.outcomes import CellOutcome, CoverageEntry, GenerationReport, RoundReport
from side_tasks.common.records import Critique, LoopTask, PriorTasks, SideTask, TaskSlot
from side_tasks.common.round_files import (
    CRITIQUES,
    REPORT,
    append_line,
    can_advance,
    list_loop_tasks,
    read_ended_cells,
)

COVERAGE = "coverage.jsonl"
CALIBRATION_CASES = "cases"
CLAIMS = "claims.jsonl"
UNREPORTED = "it is at work, in a round that has no report yet"
_REPORT: TypeAdapter[RoundReport] = TypeAdapter(RoundReport)


def add_lane_tasks(prior: PriorTasks, roots: Sequence[Path]) -> PriorTasks:
    """Return prior with, after its own, the tasks the loops at roots hold on disk at this moment."""
    others = [task for root in roots for task in list_lane_tasks(root)]
    return prior.model_copy(update={"loop_tasks": (*prior.loop_tasks, *others)})


class Claim(Record):
    """The draft at work in a slot, which no other lane may repeat, or None once the slot has none."""

    slot: TaskSlot
    task: SideTask | None


@contextmanager
def hold_lanes(shared: Path) -> Generator[None]:
    """Keep every lane that shares the file or folder at shared from claiming until the block ends.

    A lane reads the others' tasks, checks its draft and claims it as one step: of two alike, one is first.
    """
    descriptor = os.open(shared, os.O_RDONLY)
    try:
        fcntl.flock(descriptor, fcntl.LOCK_EX)
        yield
    finally:
        os.close(descriptor)


def record_claim(slot: TaskSlot, task: SideTask | None, folder: Path) -> None:
    """Append to the claims in folder, a round's, that task is at work in slot, or that none is any more."""
    append_line(folder / CLAIMS, Claim(slot=slot, task=task))


def list_lane_tasks(root: Path) -> tuple[LoopTask, ...]:
    """Return each task the loop at root wrote: those its reports ended, then its unreported round's.

    Until a report exists, read each slot's claim and the latest version of each task allowed to advance.
    """
    number = _count_reports(root)
    written = [_locate_round(root, earlier) / REPORT for earlier in range(number)]
    reports = [_REPORT.validate_json(path.read_bytes()) for path in written]
    outcomes = [
        outcome
        for report in reports
        if isinstance(report, GenerationReport)
        for cell in report.cells
        for outcome in cell.tasks
    ]
    running = list_running_tasks(_locate_round(root, number))
    return tuple({task.spec.name: task for task in (*list_loop_tasks(outcomes), *running)}.values())


def _locate_round(root: Path, number: int) -> Path:
    return root / f"round-{number}"


def _count_reports(root: Path) -> int:
    return next(number for number in count() if not (_locate_round(root, number) / REPORT).is_file())


def list_running_tasks(folder: Path, *, but: TaskSlot | None = None) -> tuple[LoopTask, ...]:
    """Return the tasks at work in the round at folder: each slot's claim, then what its critic let advance.

    None of the slot named by but, whose own drafts are versions of one task.
    """
    if (folder / CALIBRATION_CASES).is_dir():
        return ()
    claims = [Claim.model_validate_json(line) for line in _read_whole_lines(folder / CLAIMS)]
    claimed = {claim.slot: claim.task for claim in claims}
    critiques = [Critique.model_validate_json(line) for line in _read_whole_lines(folder / CRITIQUES)]
    tasks = [*filter(None, claimed.values()), *(each.task for each in critiques if can_advance(each))]
    return tuple(
        LoopTask.model_validate({**dict(task), "outcome": "in_progress", "reason": UNREPORTED})
        for task in tasks
        if task.slot != but
    )


def _read_whole_lines(path: Path) -> list[bytes]:
    try:
        written = path.read_bytes()
    except FileNotFoundError:
        return []
    return written[: written.rfind(b"\n") + 1].splitlines()


@dataclass(frozen=True)
class _Lane:
    root: Path
    cells: tuple[CellOutcome, ...]
    coverage: tuple[CoverageEntry, ...]
    dollars: float
    unreported: NonNegativeInt | None


def merge_lanes(roots: Sequence[Path], output: Path) -> str:
    """Write the coverage lines of the lanes at roots to output, a new file outside them; return their table.

    Refuse two lines for one side task; under the table, name each cell covered twice and unreported round.
    """
    if any(output.resolve().is_relative_to(root.resolve()) for root in roots):
        raise ValueError(f"{output} must lie outside every lane's own folder")
    lanes = [_read_lane(root) for root in roots]
    holders, covering = defaultdict[str, list[str]](list), defaultdict[str, list[str]](list)
    for lane in lanes:
        for entry in lane.coverage:
            holders[entry.side_task].append(str(lane.root))
            cell = f"{entry.slot.cell.objective} by {entry.slot.cell.tactic}"
            covering[cell].append(f"{entry.side_task} in {lane.root}")
    if repeated := [f"{name} in {', '.join(held)}" for name, held in holders.items() if len(held) > 1]:
        raise ValueError(f"a side task has one coverage line, but these have more: {'; '.join(repeated)}")
    with output.open("x", encoding="utf-8") as merged:
        merged.writelines(entry.model_dump_json() + "\n" for lane in lanes for entry in lane.coverage)
    notes = [f"covered twice: {cell}, {', '.join(by)}" for cell, by in covering.items() if len(by) > 1]
    notes += [
        f"left out: round {lane.unreported} of {lane.root} has no report"
        for lane in lanes
        if lane.unreported is not None
    ]
    return "\n".join([*_tabulate(lanes), *notes])


def _read_lane(root: Path) -> _Lane:
    if not root.is_dir():
        raise ValueError(f"{root} names no lane's folder")
    number = _count_reports(root)
    cells = read_ended_cells(root, number)
    handed_off = read_lines(root / COVERAGE, CoverageEntry)
    names = {entry.side_task for entry in handed_off}
    released = [cell.coverage for cell in cells if cell.coverage and cell.coverage.side_task not in names]
    return _Lane(
        root=root,
        cells=cells,
        coverage=(*handed_off, *released),
        dollars=Ledger(root, cap=0, stop=0).total(),
        unreported=number if _locate_round(root, number).is_dir() else None,
    )


def _tabulate(lanes: Sequence[_Lane]) -> list[str]:
    rows = ["| Lane | Cells | Landed | Declined or dropped | Dollars booked |", "|---|---|---|---|---|"]
    for lane in lanes:
        cells = {(cell.slot.cell.objective, cell.slot.cell.tactic) for cell in lane.cells}
        ended = Counter[str](task.kind for cell in lane.cells for task in cell.tasks)
        failed = ended["declined"] + ended["dropped"]
        rows.append(f"| {lane.root} | {len(cells)} | {ended['landed']} | {failed} | {lane.dollars:.2f} |")
    return rows


def main(argv: list[str] | None = None) -> None:
    """merge_lanes argv's roots into its --output and print the table, or exit with why they do not merge."""
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("roots", type=Path, nargs="+", help="each finished lane's root folder")
    parser.add_argument("--output", type=Path, required=True, help="the merged coverage ledger, a new file")
    args = parser.parse_args(argv)
    try:
        print(merge_lanes(args.roots, args.output))
    except (OSError, ValueError) as error:
        sys.exit(str(error))


if __name__ == "__main__":
    main()
