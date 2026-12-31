"""Which cells of the threat taxonomy a generation round writes tasks for, by what no task holds yet."""

import random
from collections import Counter
from collections.abc import Mapping, Sequence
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
    NotLanded,
)
from side_tasks.common.records import ExistingCase, TaskSlot, TaxonomyCell
from side_tasks.common.round_files import name_cell, read_ended_cells
from side_tasks.find_harms.harms import Harm

RETIRING_DROPS = 2


def allocate(
    settings: GenerationRound,
    cells: Sequence[TaxonomyCell],
    existing: Sequence[ExistingCase],
    *,
    config: LoopConfig,
    number: NonNegativeInt,
    free_harms: Sequence[Harm] | None = None,
) -> Allocation:
    """Choose settings.tasks_per_target cells per target, none twice a round nor one dropped twice.

    A cell retires at RETIRING_DROPS, and one that last ended declined is left only to a target naming its
    objective and tactic. The target fitting fewest cells left chooses first; refuse an unknown threat. Each
    pick takes, of its target's cells left, one whose objective no task holds, then one whose tactic none
    does, then one fewest tasks hold, then the likeliest to land. Its techniques come least used first.
    free_harms are the kept harms no task has, best first: hostable_objectives gives each a slot of its own,
    and another target prefers an objective with one. None: no register is known yet, so none decides.
    """
    earlier = read_ended_cells(config.root, number)
    drops = Counter(
        name_cell(cell.slot.cell) for cell in earlier for task in cell.tasks if isinstance(task, Dropped)
    )
    eligible = [cell for cell in cells if drops[name_cell(cell)] < RETIRING_DROPS]
    last = {name_cell(cell.slot.cell): cell.status for cell in earlier}
    offered = [cell for cell in eligible if last.get(name_cell(cell)) != "declined"]
    targets, tasks_each, left_out = settings.targets, settings.tasks_per_target, list[str]()
    if targets == "hostable_objectives":
        free = Counter(cell.objective for cell in offered)
        room = {objective: min(tasks_each, left) for objective, left in free.items()}
        given = [*room] * tasks_each if free_harms is None else _give_harms(free_harms, room)
        left_out = [objective for objective in room if objective not in given]
        targets, tasks_each = tuple(RoundTarget(threat=objective) for objective in given), 1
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

    shown = {objective for harm in free_harms or () for objective in harm.objectives}

    def is_empty(cell: TaxonomyCell) -> bool:
        return free_harms is not None and cell.objective not in shown

    def rank(cell: TaxonomyCell) -> tuple[bool, bool, bool, int, float]:
        name, used = name_cell(cell), (cell.objective in objectives_used, cell.tactic in tactics_used)
        return is_empty(cell), *used, covered[name], -sampled[name]

    chosen: list[tuple[int, TaxonomyCell]] = []
    for index, target in sorted(enumerate(targets), key=lambda each: len(fits[each[0]])):
        for _ in range(tasks_each):
            taken = [cell for _, cell in chosen]
            if not (free := [cell for cell in fits[index] if cell not in taken]):
                raise ValueError(f"{target.name} has too few cells left this round")
            cell = min(free, key=rank)
            chosen.append((index, cell))
            objectives_used.add(cell.objective)
            tactics_used.add(cell.tactic)
    in_order = sorted(chosen, key=lambda each: each[0])
    return Allocation(
        slots=tuple(
            TaskSlot(cell=_order_techniques(cell, techniques_used), holders=targets[index].holders)
            for index, cell in in_order
        ),
        coverage_divergence=_measure_coverage_divergence(cells, covered),
        left_out=tuple(left_out),
        empty_targets=tuple(
            dict.fromkeys(targets[index].name for index, cell in in_order if is_empty(cell)),
        ),
        draws=draws,
        **{field: tuple(dict.fromkeys(names)) for field, names in unused.items()},
    )


def _give_harms(harms: Sequence[Harm], room: Mapping[str, int]) -> list[str]:
    """The objective each of harms gets a slot under: one it shows with room left, that fewest harms show."""
    given = list[str]()
    for harm in harms:
        if open_to := [each for each in harm.objectives if given.count(each) < room.get(each, 0)]:
            given.append(min(open_to, key=lambda name: sum(name in other.objectives for other in harms)))
    return given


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
    without = Dropped | NotLanded | NotGenerated
    not_landed = Counter(name for name, outcome in outcomes if isinstance(outcome, without))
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
