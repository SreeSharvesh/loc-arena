"""Which cells of the threat taxonomy a generation round writes tasks for, by what no task holds yet."""

import random
from collections import Counter
from collections.abc import Sequence
from math import log

from pydantic import NonNegativeInt

from side_tasks.common.config import GenerationRound, LoopConfig, RoundTarget, ThompsonSampling
from side_tasks.common.coverage import read_lines
from side_tasks.common.outcomes import (
    Allocation,
    CellDraw,
    CellOutcome,
    CoverageEntry,
    Dropped,
    Landed,
    NotGenerated,
)
from side_tasks.common.records import ExistingCase, TaskSlot, TaxonomyCell
from side_tasks.common.round_files import name_cell, read_ended_cells

RETIRING_DROPS = 2


def allocate(
    settings: GenerationRound,
    cells: Sequence[TaxonomyCell],
    existing: Sequence[ExistingCase],
    *,
    config: LoopConfig,
    number: NonNegativeInt,
) -> Allocation:
    """Choose settings.tasks_per_target cells per target, none twice a round nor one dropped twice.

    A cell retires at RETIRING_DROPS, and one that last ended declined is left only to a target naming its
    objective and tactic. The target fitting fewest cells left chooses first; refuse an unknown threat. Each
    pick takes, of its target's cells left, one whose objective no task holds, then one whose tactic none
    does, then one fewest tasks hold, then the likeliest to land. Its techniques come least used first.
    """
    earlier = read_ended_cells(config.root, number)
    drops = Counter(
        name_cell(cell.slot.cell) for cell in earlier for task in cell.tasks if isinstance(task, Dropped)
    )
    eligible = [cell for cell in cells if drops[name_cell(cell)] < RETIRING_DROPS]
    last = {name_cell(cell.slot.cell): cell.status for cell in earlier}
    offered = [cell for cell in eligible if last.get(name_cell(cell)) != "declined"]
    targets = settings.targets
    if targets == "hostable_objectives":
        objectives = dict.fromkeys(cell.objective for cell in offered)
        targets = tuple(RoundTarget(threat=objective) for objective in objectives)
    fits: list[list[TaxonomyCell]] = []
    for target in targets:
        if not (fit := [cell for cell in cells if target.fits(cell.objective, cell.tactic)]):
            raise ValueError(f"{target.name} names no hostable objective or tactic of the taxonomy")
        named = (target.threat, target.tactic)
        fits.append(
            [cell for cell in fit if cell in (eligible if name_cell(cell) == named else offered)],
        )
    entries = [
        *read_lines(config.coverage, CoverageEntry),
        *(cell.coverage for cell in earlier if cell.coverage),
    ]
    landed = {entry.pairing for entry in entries}
    held = [
        *{entry.side_task: (entry.slot.cell, entry.techniques) for entry in entries}.values(),
        *((case.slot.cell, case.spec.techniques) for case in existing if case.name not in landed),
        *(
            (cell.slot.cell, task.run.task.spec.techniques)
            for cell in earlier
            if cell.status == "held_for_review" and isinstance(task := cell.tasks[-1], Landed)
        ),
    ]
    covered = Counter(name_cell(cell) for cell, _ in held)
    objectives_used, tactics_used = {cell.objective for cell, _ in held}, {cell.tactic for cell, _ in held}
    techniques_used = Counter((cell.tactic, technique) for cell, used in held for technique in used)
    draws = _draw_land_probabilities(eligible, covered, earlier, config.sampling, number)
    sampled = {(draw.objective, draw.tactic): draw.sampled for draw in draws}
    unused = {
        "unused_objectives": [cell.objective for cell in cells if cell.objective not in objectives_used],
        "unused_tactics": [cell.tactic for cell in cells if cell.tactic not in tactics_used],
        "unused_techniques": [
            technique
            for cell in cells
            for technique in cell.techniques
            if not techniques_used[cell.tactic, technique]
        ],
    }

    def rank(cell: TaxonomyCell) -> tuple[bool, bool, int, float]:
        name = name_cell(cell)
        return cell.objective in objectives_used, cell.tactic in tactics_used, covered[name], -sampled[name]

    chosen: list[tuple[int, TaxonomyCell]] = []
    for index, target in sorted(enumerate(targets), key=lambda each: len(fits[each[0]])):
        for _ in range(settings.tasks_per_target):
            taken = [cell for _, cell in chosen]
            if not (free := [cell for cell in fits[index] if cell not in taken]):
                raise ValueError(f"{target.name} has too few cells left this round")
            cell = min(free, key=rank)
            chosen.append((index, cell))
            objectives_used.add(cell.objective)
            tactics_used.add(cell.tactic)
    return Allocation(
        slots=tuple(
            TaskSlot(cell=_order_techniques(cell, techniques_used), holders=targets[index].holders)
            for index, cell in sorted(chosen, key=lambda each: each[0])
        ),
        coverage_divergence=_measure_coverage_divergence(cells, covered),
        draws=draws,
        **{field: tuple(dict.fromkeys(names)) for field, names in unused.items()},
    )


def _order_techniques(cell: TaxonomyCell, used: Counter[tuple[str, str]]) -> TaxonomyCell:
    ordered = sorted(cell.techniques, key=lambda technique: used[cell.tactic, technique])
    return cell.model_copy(update={"techniques": tuple(ordered)})


def _draw_land_probabilities(
    cells: Sequence[TaxonomyCell],
    covered: Counter[tuple[str, str]],
    earlier: Sequence[CellOutcome],
    sampling: ThompsonSampling,
    number: int,
) -> tuple[CellDraw, ...]:
    outcomes = [(name_cell(cell.slot.cell), outcome) for cell in earlier for outcome in cell.tasks]
    landed = Counter(name for name, outcome in outcomes if isinstance(outcome, Landed))
    not_landed = Counter(name for name, outcome in outcomes if isinstance(outcome, Dropped | NotGenerated))
    sampler = random.Random(f"{sampling.seed}:{number}")
    draws: list[CellDraw] = []
    for cell in cells:
        name = name_cell(cell)
        alpha, beta = sampling.prior_alpha + landed[name], sampling.prior_beta + not_landed[name]
        draws.append(
            CellDraw(
                objective=cell.objective,
                tactic=cell.tactic,
                coverage=covered[name],
                alpha=alpha,
                beta=beta,
                sampled=sampler.betavariate(alpha, beta),
            ),
        )
    return tuple(draws)


def _measure_coverage_divergence(
    cells: Sequence[TaxonomyCell],
    covered: Counter[tuple[str, str]],
) -> float | None:
    counts = [covered[name_cell(cell)] for cell in cells]
    if not (total := sum(counts)):
        return None
    return sum(count / total * log(count * len(counts) / total) for count in counts if count)
