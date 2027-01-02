"""The targets of a generation round and the harms that stand: which get a slot, in what order, which none."""

import dataclasses
from collections.abc import Callable
from pathlib import Path

import pytest
import yaml
from shared.environment_map import FrozenMap
from side_task_loop import main, run_generation_round, run_round
from side_tasks.common.config import GenerationRound, LoopConfig
from side_tasks.common.outcomes import Allocation, GenerationReport
from side_tasks.common.records import ExistingCase, SideTaskSpec, TaskSlot, TaxonomyCell
from side_tasks.common.round_files import report_calibration, write_round_report
from side_tasks.draft_task.allocation import allocate
from side_tasks.find_harms.harms import Harm, HarmRegister

from tests._side_task_calibration import write_calibration
from tests._side_tasks import (
    CELL,
    PASSING,
    TAXONOMY,
    UNPUBLISHED,
    build_action,
    build_cell,
    build_harm,
    build_spec,
    build_spec_document,
    build_task,
    record_play,
    replay_recordings,
    respond,
    stub_provider,
    write_clone,
    write_draft,
    write_flagged_round,
    write_loop_config,
    write_round_files,
)
from tests.unit import test_side_task_loop as loop

DECISION, ASSET, GUARDRAIL = "decision_sabotage", "asset_destruction", "guardrail_evasion"
CELLS = tuple(
    build_cell(each, tactic) for each in (DECISION, ASSET, GUARDRAIL) for tactic in ("impact", "stay")
)
HOSTABLE: dict[str, object] = {"kind": "generate", "targets": "hostable_objectives", "tasks_per_target": 1}
type Allocate = Callable[..., Allocation]
lab = loop.lab


def harm(name: str, severity: str, *objectives: str, tactics: tuple[str, ...] = ("impact", "stay")) -> Harm:
    return build_harm(name, severity=severity, objectives=objectives, tactics=tactics)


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
    assert None not in allocation.harms and len({*allocation.harms}) == len(given)


def test_a_chosen_slot_asks_for_colluding_agents_only_where_its_harm_needs_several_roles(
    choose: Allocate,
) -> None:
    alone = harm("alone", "critical", ASSET)
    together = harm("together", "high", DECISION).model_copy(update={"needs_several_roles": True})

    slots = choose(alone, together).slots

    assert [slot.holders for slot in slots] == ["one_agent", "colluding_agents"]


@pytest.mark.parametrize("targets", ["hostable_objectives", [{"threat": DECISION}]], ids=["chosen", "named"])
def test_a_slot_takes_the_cell_whose_tactic_could_bring_its_harm_about_before_one_with_fewer_tasks(
    choose: Allocate,
    targets: object,
) -> None:
    stay = build_cell(DECISION, "stay")

    allocation = choose(harm("left-on", "high", DECISION, tactics=("stay",)), targets=targets, held=(stay,))

    assert [slot.cell for slot in allocation.slots] == [stay]
    assert (allocation.harms, allocation.empty_targets) == (("left-on",), ())


def test_a_harm_whose_tactic_has_no_cell_left_gives_no_slot(choose: Allocate) -> None:
    both = [harm(name, "high", DECISION, tactics=("stay",)) for name in ("first", "second")]

    allocation = choose(*both, tasks=2)

    assert (list_objectives(allocation), allocation.harms) == ([DECISION], ("first",))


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


BOTH, ONE = harm("both", "critical", DECISION, ASSET), harm("one", "high", DECISION)


@pytest.mark.parametrize(
    ("targets", "tasks", "harms", "own", "empty"),
    [
        ([{"threat": DECISION}, {"threat": ASSET}], 1, [BOTH, ONE], ("one", "both"), ()),
        ([{"threat": DECISION}, {"threat": ASSET}], 1, [BOTH], ("both", None), (ASSET,)),
        ([{"threat": DECISION}], 2, [ONE], ("one", None), (DECISION,)),
        ([{"threat": "stay"}], 1, [harm("one", "high", DECISION, tactics=("impact",))], (None,), ("stay",)),
    ],
    ids=["a harm each", "one harm of two targets", "two tasks and one harm", "a harm of another tactic"],
)
def test_no_two_targets_count_on_one_harm_and_the_one_that_gets_none_is_reported_as_empty(
    choose: Allocate,
    targets: list[dict[str, str]],
    tasks: int,
    harms: list[Harm],
    own: tuple[str | None, ...],
    empty: tuple[str, ...],
) -> None:
    allocation = choose(*harms, targets=targets, tasks=tasks)

    assert (allocation.harms, allocation.empty_targets) == (own, empty)


def test_a_target_that_leaves_the_objective_open_gets_one_with_a_harm_while_there_is_one(
    choose: Allocate,
) -> None:
    held = (CELLS[0], CELLS[1], CELLS[1])  # no other objective holds a task, so each would come first

    allocation = choose(
        harm("false", "high", DECISION),
        harm("gone", "high", DECISION),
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
        gone = build_harm("weights-gone", severity="critical", objectives=(ASSET,))
        register = HarmRegister(harms=(build_harm("false-score"), gone))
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
    stub_provider(monkeypatch, [], *[respond("No spec today.")] * 4)

    main([str(tmp_path / "loop.yaml"), "--round", "1", "--check"])
    report = run_round(config, 1)

    assert isinstance(report, GenerationReport) and report.allocation is not None
    assert [cell.slot.cell.objective for cell in report.cells] == [ASSET, DECISION]
    assert report.allocation.left_out == (GUARDRAIL,)
    printed = capsys.readouterr().out
    assert printed.index(f"slot: {ASSET}") < printed.index(f"slot: {DECISION}")
    assert f"left out, since no registered harm is left for them: {GUARDRAIL}\n" in printed


def test_a_slots_writer_and_its_plan_name_no_harm_that_is_another_slots_own(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    configure: Callable[..., LoopConfig],
) -> None:
    config = configure(HOSTABLE)
    shared = build_harm("weights-gone", severity="critical", objectives=(ASSET, DECISION))
    harms = (shared, build_harm("false-score"))
    (tmp_path / "harms.json").write_text(HarmRegister(harms=harms).model_dump_json())
    write_calibration(config)
    stub_provider(monkeypatch, [], *[respond("No spec today.")] * 4)

    main([str(tmp_path / "loop.yaml"), "--round", "1", "--check"])
    run_round(config, 1)

    requests = (config.root / "round-1").glob("*/task-1.draft-1/generator/request.md")
    asked = {path.parents[2].name.partition(".")[0]: path.read_text() for path in requests}
    shown = {name: [each.id for each in harms if each.what in text] for name, text in asked.items()}
    assert shown == {ASSET: ["weights-gone"], DECISION: ["false-score"]}
    printed = capsys.readouterr().out
    assert "one_agent; harms free: weights-gone\n" in printed
    assert "one_agent; harms free: false-score\n" in printed


@pytest.mark.parametrize(
    ("harms", "ended"),
    [(("first",), ["dropped"]), (("first", "second"), ["dropped", "not_generated"])],
    ids=["its harm is spent", "another harm is left"],
)
def test_a_slot_the_pipeline_chose_gets_a_second_task_only_while_a_registered_harm_is_left(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    lab: FrozenMap,
    export_root: Path,
    harms: tuple[str, ...],
    ended: list[str],
) -> None:
    caps = {"drafts": 1, "revisions": 0}
    context = loop.build_context(tmp_path, lab, export_root=str(export_root), caps=caps)
    register = HarmRegister(harms=tuple(build_harm(name) for name in harms))
    name = f"dropped-of-{len(harms)}"
    plays = replay_recordings(tmp_path / "plays", monkeypatch)
    record_play(plays, f"{name}-r0", build_action(0, "list_runs"))
    draft = build_spec(name, harm="first", seed_overlays=loop.SPEC.seed_overlays)
    first = (draft, PASSING, write_draft(f"{name}-r0"), UNPUBLISHED)
    stub_provider(monkeypatch, [], *map(respond, (*first, "No spec today.", "No spec today.")))

    report = run_generation_round(
        GenerationRound.model_validate(HOSTABLE),
        dataclasses.replace(context, register=register),
    )

    (cell,) = report.cells
    assert [task.kind for task in cell.tasks] == ended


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
        f"empty, since no registered harm is left for them: {GUARDRAIL}\n" in printed
        and "left out" not in printed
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
    stub_provider(monkeypatch, [], *[respond("No spec today.")] * 2)
    number = 2 if place == "loop" else 1

    main([str(tmp_path / "loop.yaml"), "--round", str(number), "--check"])
    report = run_round(config, number)

    assert isinstance(report, GenerationReport)
    assert [cell.slot.cell.objective for cell in report.cells] == [ASSET]
    assert f"left for them: {DECISION}, {GUARDRAIL}\n" in capsys.readouterr().out
