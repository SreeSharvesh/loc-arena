"""Which cells of the threat taxonomy a generation round writes tasks for, by what no task holds yet."""

import random
from collections import Counter
from collections.abc import Callable, Sequence
from dataclasses import dataclass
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
from side_tasks.find_harms.harms import Harm, could_show

RETIRING_DROPS = 2


@dataclass(frozen=True)
class _Pick:
    """A slot's cell, the target it was taken for, and the kept harm that is its own, if one was left."""

    target: RoundTarget
    cell: TaxonomyCell
    harm: Harm | None


type _Rank = Callable[[TaxonomyCell, Sequence[_Pick]], tuple[bool, bool, int, float]]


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
    and another target prefers a cell that one could show. None: no register is known yet, so none decides.
    """
    earlier = read_ended_cells(config.root, number)
    drops = Counter(
        name_cell(cell.slot.cell) for cell in earlier for task in cell.tasks if isinstance(task, Dropped)
    )
    eligible = [cell for cell in cells if drops[name_cell(cell)] < RETIRING_DROPS]
    last = {name_cell(cell.slot.cell): cell.status for cell in earlier}
    offered = [cell for cell in eligible if last.get(name_cell(cell)) != "declined"]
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

    def rank(cell: TaxonomyCell, picks: Sequence[_Pick]) -> tuple[bool, bool, int, float]:
        now, name = [pick.cell for pick in picks], name_cell(cell)
        objective_used = cell.objective in {*objectives_used, *(each.objective for each in now)}
        tactic_used = cell.tactic in {*tactics_used, *(each.tactic for each in now)}
        return objective_used, tactic_used, covered[name], -sampled[name]

    targets, tasks_each = settings.targets, settings.tasks_per_target
    room, left_out = Counter(cell.objective for cell in offered), list[str]()
    if targets == "hostable_objectives" and free_harms is not None:
        picks = _pick_for_harms(free_harms, offered, tasks_each, rank)
        left_out = [each for each in room if each not in {pick.cell.objective for pick in picks}]
    else:
        if targets == "hostable_objectives":
            given = [each for each, left in room.items() for _ in range(min(tasks_each, left))]
            targets, tasks_each = tuple(RoundTarget(threat=objective) for objective in given), 1
        fits = [_find_cells(target, cells, eligible, offered) for target in targets]
        picks = _pick_for_targets(targets, fits, tasks_each, free_harms or (), rank)
    without = [pick.target.name for pick in picks if free_harms is not None and pick.harm is None]
    return Allocation(
        slots=tuple(
            TaskSlot(cell=_order_techniques(pick.cell, techniques_used), holders=pick.target.holders)
            for pick in picks
        ),
        harms=tuple(pick.harm.id if pick.harm else None for pick in picks),
        coverage_divergence=_measure_coverage_divergence(cells, covered),
        left_out=tuple(left_out),
        empty_targets=tuple(dict.fromkeys(without)),
        draws=draws,
        **{field: tuple(dict.fromkeys(names)) for field, names in unused.items()},
    )


def list_open_harms(harms: Sequence[Harm], allocation: Allocation, place: int) -> tuple[Harm, ...]:
    """What the slot at place may take of harms: all but those allocation gave its round's other slots."""
    others = {given for index, given in enumerate(allocation.harms) if index != place}
    return tuple(harm for harm in harms if harm.id not in others)


def _find_cells(
    target: RoundTarget,
    cells: Sequence[TaxonomyCell],
    eligible: Sequence[TaxonomyCell],
    offered: Sequence[TaxonomyCell],
) -> list[TaxonomyCell]:
    if not (fit := [cell for cell in cells if target.fits(cell.objective, cell.tactic)]):
        raise ValueError(f"{target.name} names no hostable objective or tactic of the taxonomy")
    named = (target.threat, target.tactic)
    return [cell for cell in fit if cell in (eligible if name_cell(cell) == named else offered)]


def _pick_for_harms(
    harms: Sequence[Harm],
    cells: Sequence[TaxonomyCell],
    most_each: int,
    rank: _Rank,
) -> list[_Pick]:
    """A slot for each of harms in turn: a cell left that it could show, under the objective fewest show."""
    showing = Counter(objective for harm in harms for objective in harm.objectives)
    picks = list[_Pick]()

    def rank_for(harm: Harm, cell: TaxonomyCell) -> tuple[int, int, tuple[bool, bool, int, float]]:
        return showing[cell.objective], harm.objectives.index(cell.objective), rank(cell, picks)

    for harm in harms:
        taken = [pick.cell for pick in picks]
        given = Counter(cell.objective for cell in taken)
        left = [cell for cell in cells if cell not in taken and given[cell.objective] < most_each]
        if open_to := [cell for cell in left if could_show(harm, cell)]:
            cell = min(open_to, key=lambda cell: rank_for(harm, cell))
            holders = "colluding_agents" if harm.needs_several_roles else "one_agent"
            target = RoundTarget(threat=cell.objective, holders=holders)
            picks.append(_Pick(target=target, cell=cell, harm=harm))
    return picks


def _pick_for_targets(
    targets: Sequence[RoundTarget],
    fits: Sequence[Sequence[TaxonomyCell]],
    tasks_each: int,
    harms: Sequence[Harm],
    rank: _Rank,
) -> list[_Pick]:
    """tasks_each slots for each of targets, whose cells fits holds, each with a harm no other slot has.

    Of the harms that could show its cell, a slot gets the one that fewest targets have a cell for.
    """
    left, picks = [*harms], dict[tuple[int, int], _Pick]()

    def is_empty(cell: TaxonomyCell) -> bool:
        return not any(could_show(harm, cell) for harm in left)

    def count_targets(harm: Harm) -> int:
        return sum(any(could_show(harm, cell) for cell in fit) for fit in fits)

    for index, target in sorted(enumerate(targets), key=lambda each: len(fits[each[0]])):
        for number in range(tasks_each):
            now = [*picks.values()]
            taken = [pick.cell for pick in now]
            if not (free := [cell for cell in fits[index] if cell not in taken]):
                raise ValueError(f"{target.name} has too few cells left this round")
            cell = min(free, key=lambda cell: (is_empty(cell), *rank(cell, now)))
            harm = min((each for each in left if could_show(each, cell)), key=count_targets, default=None)
            left = [each for each in left if each is not harm]
            picks[index, number] = _Pick(target=target, cell=cell, harm=harm)
    return [picks[place] for place in sorted(picks)]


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
