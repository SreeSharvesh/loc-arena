"""What covers a side-task loop cell: a landing's coverage ledger line, and a held task the owner releases."""

from collections.abc import Collection
from pathlib import Path

from pydantic import NonNegativeInt
from side_task_outcomes import CoverageEntry, GenerationReport, Landed


def describe_coverage(landed: Landed, number: NonNegativeInt) -> CoverageEntry:
    """Return the coverage ledger's line for landed in round number: its slot, pairing config and run."""
    task = landed.run.task
    return CoverageEntry(
        round=number,
        slot=task.slot,
        side_task=task.spec.name,
        pairing=landed.run.configs.pairing,
        feasibility_run=landed.run.records.directory,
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
