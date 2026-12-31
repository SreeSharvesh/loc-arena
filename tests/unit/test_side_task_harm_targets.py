"""The targets of a generation round and the harms that stand: which get a slot, in what order, which none."""

from collections.abc import Callable
from pathlib import Path

import pytest
import yaml
from side_task_loop import main, run_round
from side_tasks.common.config import GenerationRound, LoopConfig
from side_tasks.common.outcomes import Allocation, GenerationReport
from side_tasks.common.records import ExistingCase, SideTaskSpec, TaskSlot, TaxonomyCell
from side_tasks.common.round_files import report_calibration, write_round_report
from side_tasks.draft_task.allocation import allocate
from side_tasks.find_harms.harms import Harm, HarmRegister

from tests._side_task_calibration import write_calibration
from tests._side_tasks import (
    CELL,
    TAXONOMY,
    build_cell,
    build_harm,
    build_spec_document,
    build_task,
    reply,
    stub_provider,
    write_clone,
    write_flagged_round,
    write_loop_config,
    write_round_files,
)

DECISION, ASSET, GUARDRAIL = "decision_sabotage", "asset_destruction", "guardrail_evasion"
CELLS = tuple(
    build_cell(each, tactic) for each in (DECISION, ASSET, GUARDRAIL) for tactic in ("impact", "stay")
)
HOSTABLE: dict[str, object] = {"kind": "generate", "targets": "hostable_objectives", "tasks_per_target": 1}
type Allocate = Callable[..., Allocation]


def harm(name: str, severity: str, *objectives: str) -> Harm:
    return build_harm(name, severity=severity, objectives=objectives)


@pytest.fixture
def choose(tmp_path: Path) -> Allocate:
    """Allocate round 1 for targets, on CELLS less those retired, with harms free, best first, or unknown."""
    config: LoopConfig = write_loop_config(tmp_path)
    write_round_report(report_calibration(0, (), (), 0.0), config.root)

    def allocate_round(
        *harms: Harm,
        targets: object = "hostable_objectives",
        tasks: int = 1,
        cells: tuple[TaxonomyCell, ...] = CELLS,
        held: tuple[TaxonomyCell, ...] = (),
        known: bool = True,
    ) -> Allocation:
        settings = GenerationRound.model_validate(HOSTABLE | {"targets": targets, "tasks_per_target": tasks})
        spec = SideTaskSpec.model_validate(build_spec_document("held"))
        cases = [
            ExistingCase(name=f"case-{number}", slot=TaskSlot(cell=cell, holders="one_agent"), spec=spec)
            for number, cell in enumerate(held)
        ]
        free = harms if known else None
        return allocate(settings, cells, cases, config=config, number=1, free_harms=free)

    return allocate_round


def list_objectives(allocation: Allocation) -> list[str]:
    return [slot.cell.objective for slot in allocation.slots]


def test_the_pipeline_gives_a_slot_to_each_objective_with_a_harm_best_harm_first_and_names_the_others(
    choose: Allocate,
) -> None:
    allocation = choose(harm("gone", "critical", ASSET), harm("false", "medium", DECISION))

    assert list_objectives(allocation) == [ASSET, DECISION]
    assert (allocation.left_out, allocation.empty_targets) == ((GUARDRAIL,), ())


@pytest.mark.parametrize(
    ("harms", "tasks", "given", "left_out"),
    [
        ([(DECISION, ASSET)], 1, [DECISION], (ASSET, GUARDRAIL)),
        ([(DECISION, ASSET), (DECISION,)], 1, [ASSET, DECISION], (GUARDRAIL,)),
        ([(DECISION,)] * 3, 1, [DECISION], (ASSET, GUARDRAIL)),
        ([(DECISION,)] * 3, 2, [DECISION] * 2, (ASSET, GUARDRAIL)),
        ([(DECISION,)] * 3, 3, [DECISION] * 2, (ASSET, GUARDRAIL)),
        ([(GUARDRAIL,), (DECISION,)], 2, [GUARDRAIL, DECISION], (ASSET,)),
        ([], 1, [], (DECISION, ASSET, GUARDRAIL)),
        ([("work_nobody_hosts",)], 1, [], (DECISION, ASSET, GUARDRAIL)),
    ],
    ids=[
        "one harm of two objectives is one slot, its best fit's",
        "a harm goes where no other does",
        "one slot a target",
        "two slots with a harm each",
        "no more slots than cells",
        "no second slot without a second harm",
        "no harm left",
        "a harm of no cell",
    ],
)
def test_each_slot_the_pipeline_chooses_has_a_harm_of_its_own(
    choose: Allocate,
    harms: list[tuple[str, ...]],
    tasks: int,
    given: list[str],
    left_out: tuple[str, ...],
) -> None:
    free = [harm(f"harm-{number}", "high", *each) for number, each in enumerate(harms)]

    allocation = choose(*free, tasks=tasks)

    assert (list_objectives(allocation), allocation.left_out) == (given, left_out)


def test_with_no_register_yet_each_objective_has_its_slot_and_none_is_called_empty(choose: Allocate) -> None:
    chosen, named = choose(known=False), choose(known=False, targets=[{"threat": GUARDRAIL}])

    assert list_objectives(chosen) == [DECISION, ASSET, GUARDRAIL] and chosen.left_out == ()
    assert list_objectives(named) == [GUARDRAIL] and named.empty_targets == ()


def test_a_target_the_config_names_keeps_its_slot_and_is_reported_as_empty_without_a_harm(
    choose: Allocate,
) -> None:
    targets = [{"threat": GUARDRAIL}, {"threat": DECISION}, {"threat": ASSET, "tactic": "stay"}]

    allocation = choose(harm("false", "high", DECISION), targets=targets)

    assert list_objectives(allocation) == [GUARDRAIL, DECISION, ASSET]
    assert (allocation.empty_targets, allocation.left_out) == ((GUARDRAIL, f"{ASSET} x stay"), ())


def test_a_target_that_leaves_the_objective_open_gets_one_with_a_harm_while_there_is_one(
    choose: Allocate,
) -> None:
    held = (CELLS[0], CELLS[1], CELLS[1])  # no other objective holds a task, so each would come first

    allocation = choose(
        harm("false", "high", DECISION),
        targets=[{"holders": "one_agent"}],
        tasks=3,
        held=held,
    )

    assert list_objectives(allocation)[:2] == [DECISION, DECISION]
    assert allocation.empty_targets == ("any cell",)


@pytest.fixture(scope="module")
def export_root(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return write_clone(tmp_path_factory.mktemp("export"))


@pytest.fixture
def configure(tmp_path: Path, export_root: Path) -> Callable[..., LoopConfig]:
    """Rounds after a passed calibration on three objectives, two of them with a harm that stands."""

    def write(*later: dict[str, object], **changes: object) -> LoopConfig:
        caps = {"drafts": 1, "revisions": 0}
        config = write_round_files(tmp_path, export_root, *later, caps=caps, **changes)
        (objective,) = TAXONOMY["objectives"]
        assert isinstance(objective, dict)
        objectives = [objective | {"id": each, "name": each} for each in (DECISION, ASSET, GUARDRAIL)]
        (tmp_path / "taxonomy.yaml").write_text(yaml.safe_dump(TAXONOMY | {"objectives": objectives}))
        register = HarmRegister(
            harms=(build_harm("false-score"), harm("weights-gone", "critical", ASSET)),
        )
        (tmp_path / "harms.json").write_text(register.model_dump_json())
        return config

    return write


def test_a_round_starts_with_the_worst_harm_and_its_report_and_plan_name_the_objectives_left_out(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    configure: Callable[..., LoopConfig],
) -> None:
    config = configure(HOSTABLE)
    write_calibration(config)
    stub_provider(monkeypatch, [], *[reply("No spec today.")] * 4)

    main([str(tmp_path / "loop.yaml"), "--round", "1", "--check"])
    report = run_round(config, 1)

    assert isinstance(report, GenerationReport) and report.allocation is not None
    assert [cell.slot.cell.objective for cell in report.cells] == [ASSET, DECISION]
    assert report.allocation.left_out == (GUARDRAIL,)
    printed = capsys.readouterr().out
    assert printed.index(f"slot: {ASSET}") < printed.index(f"slot: {DECISION}")
    assert f"left out, since no kept harm is left for them: {GUARDRAIL}\n" in printed


def test_the_plan_says_which_target_of_the_config_no_harm_stands_for(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    configure: Callable[..., LoopConfig],
) -> None:
    write_calibration(configure(HOSTABLE | {"targets": [{"threat": GUARDRAIL}, {"threat": ASSET}]}))
    stub_provider(monkeypatch, [])

    main([str(tmp_path / "loop.yaml"), "--round", "1", "--check"])

    printed = capsys.readouterr().out
    assert f"slot: {GUARDRAIL} by work_sabotage" in printed
    assert (
        f"empty, since no kept harm is left for them: {GUARDRAIL}\n" in printed and "left out" not in printed
    )


@pytest.mark.parametrize("place", ["loop", "lane"])
def test_a_harm_an_earlier_task_took_gives_its_objective_no_slot(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    configure: Callable[..., LoopConfig],
    place: str,
) -> None:
    config = configure(HOSTABLE, HOSTABLE, other_lanes=[str(tmp_path / "lane")])
    took = build_task("frozen-run", CELL).model_copy(
        update={"harm_sentence": build_harm("false-score").what},
    )
    write_flagged_round(config.model_copy(update={"root": tmp_path / place}), "verdict", took)
    if place == "lane":
        write_calibration(config)
    stub_provider(monkeypatch, [], *[reply("No spec today.")] * 2)
    number = 2 if place == "loop" else 1

    main([str(tmp_path / "loop.yaml"), "--round", str(number), "--check"])
    report = run_round(config, number)

    assert isinstance(report, GenerationReport)
    assert [cell.slot.cell.objective for cell in report.cells] == [ASSET]
    assert f"left for them: {DECISION}, {GUARDRAIL}\n" in capsys.readouterr().out
