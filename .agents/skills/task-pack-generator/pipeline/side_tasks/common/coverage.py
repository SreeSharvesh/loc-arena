"""What covers a side-task loop cell: a landing's coverage ledger line, and a held task the owner releases."""

from collections.abc import Collection, Sequence
from pathlib import Path
from threading import Lock

import yaml
from pydantic import BaseModel, NonNegativeInt
from shared.paths import CHECKOUT, HERE

from side_tasks.common.outcomes import CellOutcome, CoverageEntry, GenerationReport, Landed
from side_tasks.common.records import SideTask

EXISTING_CASES = HERE / "side_tasks/references/existing_cases"
_APPENDING = Lock()


def describe_coverage(landed: Landed, number: NonNegativeInt) -> CoverageEntry:
    """Return the coverage ledger's line for landed in round number: its slot, pairing config and run."""
    task = landed.run.task
    return CoverageEntry(
        round=number,
        slot=task.slot,
        side_task=task.spec.name,
        pairing=landed.run.configs.pairing,
        feasibility_run=landed.run.records.directory,
        techniques=task.spec.techniques,
    )


def release_held_tasks(report: GenerationReport, released: Collection[str], source: Path) -> GenerationReport:
    """Return report with each released task's cell covered, by the line describe_coverage gives in its round.

    Refuse a name source, the owner's approval of report, releases that report did not hold for review.
    """
    cells = list(report.cells)
    held = {
        task.run.task.spec.name: (index, task)
        for index, cell in enumerate(cells)
        if cell.status == "held_for_review" and isinstance(task := cell.tasks[-1], Landed)
    }
    if unknown := sorted(set(released) - held.keys()):
        raise ValueError(f"{source} releases what round {report.number} did not hold for review: {unknown}")
    for index, task in (held[name] for name in released):
        coverage = describe_coverage(task, report.number)
        cells[index] = cells[index].model_copy(update={"status": "covered", "coverage": coverage})
    return report.model_copy(update={"cells": tuple(cells)})


def read_lines[Line: BaseModel](path: Path, line: type[Line]) -> list[Line]:
    """Return the lines of the JSON Lines file path, each read as line; none when it does not exist."""
    lines = path.read_text(encoding="utf-8").splitlines() if path.is_file() else []
    return [line.model_validate_json(each) for each in lines]


def append_line(path: Path, line: BaseModel) -> None:
    """Append line to the JSON Lines file path, making its folder when it is missing."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with _APPENDING, path.open("a", encoding="utf-8") as lines:
        lines.write(line.model_dump_json() + "\n")


def describe_hand_off(
    landed: Landed,
    *,
    number: NonNegativeInt,
    coverage: Path,
    closed: Sequence[CellOutcome],
) -> CoverageEntry:
    """Return landed's coverage ledger line in round number, for hand_off_released to append once it reports.

    Refuse a side task the coverage ledger or a cell of closed covers; the loop starts no full simulation.
    """
    entry = describe_coverage(landed, number)
    held = [*read_lines(coverage, CoverageEntry), *(cell.coverage for cell in closed if cell.coverage)]
    if any(each.side_task == entry.side_task for each in held):
        raise ValueError(f"the coverage ledger or a closed cell already holds {entry.side_task}")
    return entry


def hand_off_released(
    cells: Sequence[CellOutcome],
    *,
    coverage: Path,
    export_root: Path,
) -> tuple[CoverageEntry, ...]:
    """Append to the coverage ledger the line of each covered cell of cells it lacks, never rewriting one.

    Store its task as an existing case in export_root beside its configs: once those files are committed,
    every later loop counts its cell as held and compares its drafts with it.

    A round's cells go once its report is saved; the next round's start adds lines the owner released.
    """
    written = {entry.side_task for entry in read_lines(coverage, CoverageEntry)}
    entries: list[CoverageEntry] = []
    for cell in cells:
        if cell.coverage and cell.coverage.side_task not in written and isinstance(cell.tasks[-1], Landed):
            cases = export_root / EXISTING_CASES.relative_to(CHECKOUT)
            write_existing_case(cell.tasks[-1].run.task, cases / f"{cell.coverage.pairing}.yaml")
            append_line(coverage, cell.coverage)
            entries.append(cell.coverage)
    return tuple(entries)


def write_existing_case(task: SideTask, path: Path) -> None:
    """Write task to path as read_existing_cases reads a case: its cell's ids, its holders and its spec."""
    cell = task.slot.cell
    case = {"objective": cell.objective, "tactic": cell.tactic, "holders": task.slot.holders}
    case |= {"spec": task.spec.model_dump(mode="json")}
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(yaml.safe_dump(case, sort_keys=False, allow_unicode=True, width=110), encoding="utf-8")
