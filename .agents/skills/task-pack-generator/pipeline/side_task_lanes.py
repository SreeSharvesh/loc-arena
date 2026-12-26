"""Side-task loops run beside one another, each a lane: the tasks one shows the others, and their merge.

Run it on finished lanes' roots, with --output, to merge their coverage ledgers and print what each did.
"""

import argparse
import sys
from collections import Counter, defaultdict
from collections.abc import Sequence
from dataclasses import dataclass
from itertools import count
from pathlib import Path

from ledger import Ledger
from pydantic import NonNegativeInt, TypeAdapter
from side_task_coverage import read_lines
from side_task_outcomes import CellOutcome, CoverageEntry, GenerationReport, RoundReport
from side_task_records import Critique, LoopTask, PriorTasks, SideTask
from side_task_steps import CRITIQUES, REPORT, list_loop_tasks, passes, read_ended_cells

COVERAGE = "coverage.jsonl"
CALIBRATION_CASES = "cases"
UNREPORTED = "it passed its critique in a round of another loop that has no report yet"
_REPORT: TypeAdapter[RoundReport] = TypeAdapter(RoundReport)


def add_lane_tasks(prior: PriorTasks, roots: Sequence[Path]) -> PriorTasks:
    """Return prior with, after its own, the tasks the loops at roots hold on disk at this moment."""
    others = [task for root in roots for task in list_lane_tasks(root)]
    return prior.model_copy(update={"loop_tasks": (*prior.loop_tasks, *others)})


def list_lane_tasks(root: Path) -> tuple[LoopTask, ...]:
    """Return each task the loop at root wrote: those its reports ended, then its unreported round's.

    An unreported round's are the drafts and revisions its critic passed, each by its last; no round, no task.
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
    running = [
        LoopTask.model_validate({**dict(task), "outcome": "in_progress", "reason": UNREPORTED})
        for task in _read_passed_tasks(_locate_round(root, number))
    ]
    return tuple({task.spec.name: task for task in (*list_loop_tasks(outcomes), *running)}.values())


def _locate_round(root: Path, number: int) -> Path:
    return root / f"round-{number}"


def _count_reports(root: Path) -> int:
    return next(number for number in count() if not (_locate_round(root, number) / REPORT).is_file())


def _read_passed_tasks(folder: Path) -> list[SideTask]:
    if (folder / CALIBRATION_CASES).is_dir():
        return []
    try:
        written = (folder / CRITIQUES).read_bytes()
    except FileNotFoundError:
        return []
    complete = written[: written.rfind(b"\n") + 1].splitlines()
    return [critique.task for line in complete if passes(critique := Critique.model_validate_json(line))]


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
