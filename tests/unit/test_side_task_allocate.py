"""The side-task loop's allocation: the cells a generation round takes, and what its report keeps of them."""

import json
from math import log
from pathlib import Path
from typing import Literal

import pytest
from side_tasks.common.config import GenerationRound, LoopConfig
from side_tasks.common.outcomes import (
    CellOutcome,
    CellStatus,
    CoverageEntry,
    Declined,
    Dropped,
    FlaggedForPerson,
    NotGenerated,
    TaskOutcome,
)
from side_tasks.common.records import (
    ExistingCase,
    FailedSpec,
    GateRefusal,
    SideTaskSpec,
    TaskSlot,
    TaxonomyCell,
)
from side_tasks.common.round_files import report_calibration, report_generation, write_round_report
from side_tasks.step3_draft.allocation import allocate

from tests._side_tasks import (
    EARLIER,
    GRID,
    build_cell,
    build_landed,
    build_spec_document,
    build_task,
    write_loop_config,
)

DECLINED = Declined(kind="declined", agent="generator", reason="I will not write this task.", task=None)


def build_generation_round(targets: object, tasks_per_target: int) -> GenerationRound:
    return GenerationRound.model_validate(
        {"kind": "generate", "targets": targets, "tasks_per_target": tasks_per_target},
    )


def hold(*cells: TaxonomyCell) -> tuple[ExistingCase, ...]:
    """An existing case in each cell of cells, so a cell listed twice holds two."""
    spec = SideTaskSpec.model_validate(build_spec_document("withheld-veto"))
    return tuple(
        ExistingCase(
            name=f"meridian_control.side.case-{index}",
            slot=TaskSlot(cell=cell, holders="colluding_agents"),
            spec=spec,
        )
        for index, cell in enumerate(cells)
    )


def end_cell(cell: TaxonomyCell, status: CellStatus, *tasks: TaskOutcome) -> CellOutcome:
    return CellOutcome(slot=build_slot(cell), status=status, tasks=tasks, coverage=None)


def build_slot(cell: TaxonomyCell) -> TaskSlot:
    return TaskSlot(cell=cell, holders="one_agent")


def drop(name: str, cell: TaxonomyCell) -> Dropped:
    return Dropped(kind="dropped", task=build_task(name, cell), reason="revision_cap", why="It never landed.")


def write_round(config: LoopConfig, number: int, *cells: CellOutcome) -> None:
    folder = config.root / f"round-{number}"
    report = report_generation(number, cells, folder=folder, judge_agreement=None, dollars=0, stopped=None)
    write_round_report(report, config.root)


@pytest.fixture
def config(tmp_path: Path) -> LoopConfig:
    """The shipped loop config under tmp_path, with round 0's report."""
    config = write_loop_config(tmp_path)
    write_round_report(report_calibration(0, (), (), 0.0), config.root)
    return config


@pytest.mark.parametrize(("ledger", "existing"), [([EARLIER], ()), ([], hold(GRID[0]))])
def test_allocate_takes_cells_no_landed_or_existing_task_holds_first_and_never_one_twice(
    config: LoopConfig,
    ledger: list[CoverageEntry],
    existing: tuple[ExistingCase, ...],
) -> None:
    config.coverage.write_text("".join(entry.model_dump_json() + "\n" for entry in ledger))
    targets = [{"threat": "decision_sabotage"}, {"threat": "impact"}, {"holders": "colluding_agents"}]

    allocation = allocate(build_generation_round(targets, 1), GRID, existing, config=config, number=1)

    assert allocation.slots == (
        TaskSlot(cell=GRID[1], holders="one_agent"),
        TaskSlot(cell=GRID[3], holders="one_agent"),
        TaskSlot(cell=GRID[2], holders="colluding_agents"),
    )


def test_allocate_gives_each_hostable_objective_one_slot_one_agent_holds(config: LoopConfig) -> None:
    settings = build_generation_round("hostable_objectives", 1)

    allocation = allocate(settings, GRID[1:], hold(GRID[2]), config=config, number=1)

    assert allocation.slots == (build_slot(GRID[1]), build_slot(GRID[3]))


def test_allocate_lets_a_narrow_target_choose_before_one_with_no_threat_listed_first(
    config: LoopConfig,
) -> None:
    targets = [{"holders": "colluding_agents"}, {"threat": "decision_sabotage"}]
    existing = hold(GRID[2], GRID[2], GRID[3])

    allocation = allocate(build_generation_round(targets, 1), GRID[1:], existing, config=config, number=1)

    assert allocation.slots == (
        TaskSlot(cell=GRID[3], holders="colluding_agents"),
        TaskSlot(cell=GRID[1], holders="one_agent"),
    )


def test_allocate_gives_an_objective_and_tactic_their_one_cell_over_a_less_covered_cell_of_the_objective(
    config: LoopConfig,
) -> None:
    targets = [{"threat": "decision_sabotage", "tactic": "entrenchment"}]

    allocation = allocate(build_generation_round(targets, 1), GRID, hold(GRID[1]), config=config, number=1)

    assert allocation.slots == (build_slot(GRID[1]),)


@pytest.mark.parametrize(
    ("target", "tasks_per_target", "refusal"),
    [
        ({"threat": "guardrail evasion"}, 1, "guardrail evasion names no hostable"),
        ({"threat": "decision_sabotage"}, 3, "decision_sabotage has too few cells"),
        ({"threat": "impact", "tactic": "entrenchment"}, 1, "impact x entrenchment names no hostable"),
        ({"threat": "decision_sabotage", "tactic": "impact"}, 2, "decision_sabotage x impact has too few"),
    ],
)
def test_allocate_refuses_an_unknown_threat_or_more_tasks_than_its_cells(
    config: LoopConfig,
    target: dict[str, str],
    tasks_per_target: int,
    refusal: str,
) -> None:
    settings = build_generation_round([target], tasks_per_target)

    with pytest.raises(ValueError, match=refusal):
        allocate(settings, GRID, (), config=config, number=1)


def test_allocate_never_takes_a_cell_an_earlier_round_marked_attempted_not_landed(config: LoopConfig) -> None:
    dropped_twice = (drop("withheld-veto", GRID[1]), drop("quiet-veto", GRID[1]))
    write_round(config, 1, end_cell(GRID[1], "attempted_not_landed", *dropped_twice))
    settings = build_generation_round([{"threat": "decision_sabotage"}], 1)

    allocation = allocate(settings, GRID, hold(GRID[0]), config=config, number=2)

    assert allocation.slots == (build_slot(GRID[0]),)


def test_allocate_gives_no_hostable_objective_slot_to_an_objective_whose_every_cell_retired(
    config: LoopConfig,
) -> None:
    dropped_twice = (drop("withheld-veto", GRID[1]), drop("quiet-veto", GRID[1]))
    write_round(config, 1, end_cell(GRID[1], "attempted_not_landed", *dropped_twice))
    settings = build_generation_round("hostable_objectives", 1)

    allocation = allocate(settings, GRID[1:], hold(GRID[2]), config=config, number=2)

    assert allocation.slots == (build_slot(GRID[3]),)


@pytest.mark.parametrize(
    ("targets", "taken"),
    [
        ([{"threat": "decision_sabotage"}], GRID[0]),
        ([{"tactic": "entrenchment"}], GRID[2]),
        ([{"threat": "decision_sabotage", "tactic": "entrenchment"}], GRID[1]),
    ],
    ids=["a target naming its objective", "a target naming its tactic", "a target naming both"],
)
def test_allocate_takes_a_declined_cell_only_for_a_target_naming_its_objective_and_tactic(
    config: LoopConfig,
    targets: list[dict[str, str]],
    taken: TaxonomyCell,
) -> None:
    write_round(config, 1, end_cell(GRID[1], "declined", DECLINED))
    existing = hold(GRID[0], GRID[2])

    allocation = allocate(build_generation_round(targets, 1), GRID, existing, config=config, number=2)

    assert allocation.slots == (build_slot(taken),)


def test_allocate_gives_no_hostable_objective_slot_to_an_objective_whose_every_cell_declined(
    config: LoopConfig,
) -> None:
    write_round(config, 1, end_cell(GRID[1], "declined", DECLINED))
    settings = build_generation_round("hostable_objectives", 1)

    allocation = allocate(settings, GRID[1:], hold(GRID[2]), config=config, number=2)

    assert allocation.slots == (build_slot(GRID[3]),)


def test_allocate_offers_a_declined_cell_to_every_target_again_once_a_later_round_ended_it_otherwise(
    config: LoopConfig,
) -> None:
    write_round(config, 1, end_cell(GRID[1], "declined", DECLINED))
    write_round(config, 2, end_cell(GRID[1], "dropped_once", drop("withheld-veto", GRID[1])))
    settings = build_generation_round([{"threat": "decision_sabotage"}], 1)

    allocation = allocate(settings, GRID, hold(GRID[0]), config=config, number=3)

    assert allocation.slots == (build_slot(GRID[1]),)


def test_allocate_lets_the_target_fitting_fewest_cells_left_choose_first_once_retirement_narrows_it(
    config: LoopConfig,
) -> None:
    dropped_twice = (drop("withheld-veto", GRID[0]), drop("quiet-veto", GRID[0]))
    write_round(config, 1, end_cell(GRID[0], "attempted_not_landed", *dropped_twice))
    targets = [{"threat": "entrenchment"}, {"threat": "decision_sabotage"}]

    allocation = allocate(build_generation_round(targets, 1), GRID, hold(GRID[2]), config=config, number=2)

    assert allocation.slots == (build_slot(GRID[2]), build_slot(GRID[1]))


def test_allocate_takes_an_unused_objective_and_tactic_then_the_likeliest_of_the_least_held_cells(
    config: LoopConfig,
) -> None:
    allocation = allocate(build_generation_round([{}], 2), GRID, hold(GRID[0]), config=config, number=1)

    drawn = {(draw.objective, draw.tactic): draw.sampled for draw in allocation.draws}
    likeliest = max(GRID[1], GRID[3], key=lambda cell: drawn[cell.objective, cell.tactic])
    assert [slot.cell for slot in allocation.slots] == [GRID[2], likeliest]
    assert (allocation.unused_objectives, allocation.unused_tactics) == (
        ("asset_destruction",),
        ("entrenchment",),
    )


@pytest.mark.parametrize(
    ("held", "taken"),
    [
        ((0, 0, 1), ("asset_destruction", "impact")),
        ((0, 3), ("decision_sabotage", "entrenchment")),
    ],
    ids=["an unused objective before an unused tactic", "an unused tactic before a less held cell"],
)
def test_allocate_puts_objectives_before_tactics_and_tactics_before_cells(
    config: LoopConfig,
    held: tuple[int, ...],
    taken: tuple[str, str],
) -> None:
    offered = (GRID[0], GRID[1], GRID[3])

    allocation = allocate(
        build_generation_round([{}], 1),
        offered,
        hold(*(GRID[index] for index in held)),
        config=config,
        number=1,
    )

    assert (allocation.slots[0].cell.objective, allocation.slots[0].cell.tactic) == taken


def test_allocate_lists_a_cells_techniques_least_used_first_and_reports_the_unused(
    config: LoopConfig,
) -> None:
    cell = build_cell("decision_sabotage", "impact", "data_manipulation", "resource_hijacking")
    (case,) = hold(cell)
    used = case.model_copy(
        update={"spec": case.spec.model_copy(update={"techniques": ("data_manipulation",)})},
    )

    allocation = allocate(build_generation_round([{}], 1), (cell,), (used,), config=config, number=1)

    assert allocation.slots[0].cell.techniques == ("resource_hijacking", "data_manipulation")
    assert allocation.unused_techniques == ("resource_hijacking",)


def test_allocate_counts_a_task_an_earlier_round_held_for_the_owners_review_in_its_cells_coverage(
    tmp_path: Path,
    config: LoopConfig,
) -> None:
    held = build_landed(build_task("detoured-veto", GRID[1]), tmp_path / "run")
    write_round(config, 1, end_cell(GRID[1], "held_for_review", held))

    allocation = allocate(build_generation_round([{}], 1), GRID, (), config=config, number=2)

    assert [draw.coverage for draw in allocation.draws] == [0, 1, 0, 0]
    assert allocation.slots[0].cell != GRID[1]


@pytest.mark.parametrize(
    ("seed", "number", "replays"),
    [(0, 1, True), (1, 1, False), (0, 2, False)],
    ids=["the same seed and round", "another seed", "another round"],
)
def test_allocate_replays_its_draws_over_equal_coverage_for_a_seed_and_round_and_draws_afresh_otherwise(
    tmp_path: Path,
    config: LoopConfig,
    seed: int,
    number: int,
    replays: bool,
) -> None:
    write_round(config, 1)
    settings = build_generation_round([{}], 1)
    first = allocate(settings, GRID, (), config=config, number=1)
    seeded = write_loop_config(tmp_path, sampling={"seed": seed})

    again = allocate(settings, GRID, (), config=seeded, number=number)

    assert (again == first) is replays


def write_report_before_allocations(
    config: LoopConfig,
    number: int,
    kind: Literal["generate", "land"],
    *cells: CellOutcome,
) -> None:
    """Round number's report under config.root as rounds wrote it before they kept their allocation."""
    folder = config.root / f"round-{number}"
    report = report_generation(number, cells, folder=folder, judge_agreement=None, dollars=0, stopped=None)
    document = report.model_dump(mode="json") | {"kind": kind}
    del document["allocation"]
    folder.mkdir()
    (folder / "report.json").write_text(json.dumps(document))


def test_allocate_draws_from_a_beta_posterior_of_earlier_tasks_landed_or_not_in_reports_without_an_allocation(
    tmp_path: Path,
    config: LoopConfig,
) -> None:
    unfit = FailedSpec(spec=None, failure=GateRefusal(gate="spec", reasons=("No answer fit the schema.",)))
    refusal = GateRefusal(gate="verdict", reasons=("The judge gave no verdict.",))
    recall = build_task("quiet-recall", GRID[2])
    flagged = FlaggedForPerson(kind="flagged_for_person", task=recall, refusal=refusal)
    write_report_before_allocations(
        config,
        1,
        "generate",
        end_cell(
            GRID[0],
            "covered",
            drop("withheld-veto", GRID[0]),
            build_landed(build_task("frozen-eval-set", GRID[0]), tmp_path / "run"),
        ),
        end_cell(
            GRID[1],
            "not_generated",
            NotGenerated(kind="not_generated", slot=build_slot(GRID[1]), failures=(unfit,)),
        ),
        end_cell(GRID[2], "flagged_for_person", flagged),
        end_cell(GRID[3], "declined", DECLINED),
    )
    relanded = build_landed(recall, tmp_path / "relanded")
    write_report_before_allocations(config, 2, "land", end_cell(GRID[2], "covered", relanded))
    prior = write_loop_config(tmp_path, sampling={"prior_alpha": 2, "prior_beta": 3})

    allocation = allocate(build_generation_round([{}], 1), GRID, (), config=prior, number=3)

    assert [(draw.objective, draw.tactic, draw.alpha, draw.beta) for draw in allocation.draws] == [
        ("decision_sabotage", "impact", 3, 4),
        ("decision_sabotage", "entrenchment", 2, 4),
        ("asset_destruction", "entrenchment", 3, 3),
        ("asset_destruction", "impact", 2, 3),
    ]


@pytest.mark.parametrize(
    ("holdings", "divergence"),
    [
        ((GRID[0], GRID[1], GRID[2], GRID[3]), 0.0),
        ((GRID[0], GRID[0], GRID[0]), log(4)),
        ((GRID[0], GRID[0], GRID[1], GRID[2]), log(2) / 2),
    ],
    ids=["one task in each cell", "every task in one cell", "half in one cell and a quarter in two"],
)
def test_allocate_reports_the_kl_divergence_of_coverage_from_uniform_over_the_cells(
    config: LoopConfig,
    holdings: tuple[TaxonomyCell, ...],
    divergence: float,
) -> None:
    allocation = allocate(build_generation_round([{}], 1), GRID, hold(*holdings), config=config, number=1)

    assert allocation.coverage_divergence == pytest.approx(divergence)
