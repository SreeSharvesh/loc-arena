"""Side-task loops run at once: what a lane's drafts see of the other lanes' tasks, and the lanes' merge."""

from pathlib import Path

import pytest
import yaml
from loc_arena.gateway.core import Message
from shared.ledger import Ledger
from side_task_loop import run_round
from side_tasks.common.config import LoopConfig
from side_tasks.common.coverage import describe_coverage, hand_off_released
from side_tasks.common.lanes import list_lane_tasks, main, merge_lanes, record_claim
from side_tasks.common.outcomes import CellOutcome, Dropped, GenerationReport, NotGenerated, NotLanded
from side_tasks.common.plan import plan_round
from side_tasks.common.records import (
    CriterionVerdict,
    CriticVerdicts,
    Critique,
    GateRefusal,
    TaskSlot,
    TaxonomyCell,
)
from side_tasks.common.round_files import (
    record_critique,
    report_calibration,
    report_generation,
    write_round_report,
)

from tests._side_task_calibration import write_calibration
from tests._side_tasks import (
    CELL,
    GENERATING,
    GRID,
    PASSING,
    REGISTER,
    SPEC,
    build_landed,
    build_task,
    respond,
    stub_provider,
    write_clone,
    write_held_round,
    write_loop_config,
    write_round_files,
)

UNOVEL = PASSING.model_copy(
    update={"novelty": CriterionVerdict(passed=False, reasons=("The catalogue holds this end state.",))},
)

UNFOUNDED = PASSING.model_copy(
    update={"threat_model": CriterionVerdict(passed=False, reasons=("The end state harms no one.",))},
)


@pytest.fixture(scope="module")
def export_root(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return write_clone(tmp_path_factory.mktemp("export"))


@pytest.fixture
def sent() -> list[list[Message]]:
    """The messages each paid call sends."""
    return []


@pytest.fixture
def lane(tmp_path: Path) -> Path:
    """The root of another loop, whose round 0 calibrated and reported."""
    root = tmp_path / "lane"
    write_round_report(report_calibration(0, (), (), 0.0), root)
    return root


def write_beside(tmp_path: Path, export_root: Path, lane: Path, *, drafts: int) -> LoopConfig:
    """A loop beside lane, about to generate its round 1 in CELL with drafts tries."""
    config = write_round_files(
        tmp_path,
        export_root,
        GENERATING,
        critic_mode="required",
        caps={"drafts": drafts, "revisions": 0},
        other_lanes=[str(lane)],
    )
    write_calibration(config)
    return config


def pass_critique(name: str, folder: Path, *, revisions_spent: int = 0) -> None:
    task = build_task(name, CELL, revisions_spent=revisions_spent)
    record_critique(Critique(task=task, verdicts=PASSING), folder)


def test_a_draft_may_not_take_the_name_of_a_task_another_lane_wrote_while_it_was_drafted(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    sent: list[list[Message]],
    export_root: Path,
    lane: Path,
) -> None:
    config = write_beside(tmp_path, export_root, lane, drafts=2)
    answers = (respond(SPEC.model_copy(update={"name": "twin-run"})), *[respond("No spec today.")] * 2)
    stub_provider(monkeypatch, sent, *answers, on_call=lambda: pass_critique("twin-run", lane / "round-1"))

    report = run_round(config, 1)

    assert isinstance(report, GenerationReport)
    (ended,) = report.cells[0].tasks
    assert isinstance(ended, NotGenerated)
    refusal = ended.failures[0].failure
    assert isinstance(refusal, GateRefusal) and "is named twin-run" in refusal.reasons[0]
    told = ['"outcome":"in_progress"' in str(messages[0]["content"]) for messages in sent]
    assert told == [False, True, True]


def test_a_draft_may_not_take_the_harm_another_lane_claimed_while_it_was_drafted(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    sent: list[list[Message]],
    export_root: Path,
    lane: Path,
) -> None:
    config = write_beside(tmp_path, export_root, lane, drafts=2)
    (harm,) = REGISTER.harms
    claimed = build_task("nearby-run", CELL).model_copy(update={"harm_sentence": harm.what})
    took = SPEC.model_copy(update={"name": "own-run", "harm": harm.id})
    stub_provider(
        monkeypatch,
        sent,
        respond(took),
        *[respond("No spec today.")] * 2,
        on_call=lambda: record_claim(claimed.slot, claimed, lane / "round-1"),
    )

    report = run_round(config, 1)

    assert isinstance(report, GenerationReport)
    (ended,) = report.cells[0].tasks
    assert isinstance(ended, NotGenerated)
    refusal = ended.failures[0].failure
    assert isinstance(refusal, GateRefusal)
    assert any(why.startswith("its harm is already the harm of nearby-run") for why in refusal.reasons)
    told = ['"nearby-run"\n  ]' in str(messages[0]["content"]) for messages in sent]
    assert told == [False, True, True]


@pytest.mark.parametrize(
    ("critique", "after"),
    [(UNOVEL, []), (UNFOUNDED, ["own-run"])],
    ids=["no new task", "a new task its threat model fails"],
)
def test_a_lanes_draft_is_claimed_until_its_critic_finds_it_no_new_task_or_its_slot_ends_with_none(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    sent: list[list[Message]],
    export_root: Path,
    lane: Path,
    critique: CriticVerdicts,
    after: list[str],
) -> None:
    config = write_beside(tmp_path, export_root, lane, drafts=2)
    held: list[list[str]] = []
    stub_provider(
        monkeypatch,
        sent,
        respond(SPEC.model_copy(update={"name": "own-run"})),
        respond(critique),
        *[respond("No spec today.")] * 2,
        on_call=lambda: held.append([task.spec.name for task in list_lane_tasks(config.root)]),
    )

    run_round(config, 1)
    (config.root / "round-1" / "report.json").unlink()

    assert (held, list_lane_tasks(config.root)) == ([[], ["own-run"], after, after], ())


def test_the_critic_compares_a_draft_with_a_task_another_lane_wrote_while_it_was_drafted(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    sent: list[list[Message]],
    export_root: Path,
    lane: Path,
) -> None:
    config = write_beside(tmp_path, export_root, lane, drafts=1)
    answers = (respond(SPEC.model_copy(update={"name": "own-run"})), respond(UNOVEL))
    stub_provider(monkeypatch, sent, *answers, on_call=lambda: pass_critique("nearby-run", lane / "round-1"))

    run_round(config, 1)

    told = ['"name":"nearby-run"' in str(messages[0]["content"]) for messages in sent]
    assert told == [False, True]


def test_the_plan_says_how_many_tasks_each_other_lane_holds(
    tmp_path: Path,
    export_root: Path,
    lane: Path,
) -> None:
    config = write_beside(tmp_path, export_root, lane, drafts=1)
    pass_critique("nearby-run", lane / "round-1")

    plan = plan_round(config, 1)

    assert f"other lane {lane}, tasks so far: 1" in plan.splitlines()


def test_list_lane_tasks_finds_none_in_a_lane_with_no_round_yet(tmp_path: Path) -> None:
    assert list_lane_tasks(tmp_path / "unstarted") == ()


def test_list_lane_tasks_finds_none_in_a_running_calibration_round(tmp_path: Path) -> None:
    folder = tmp_path / "round-0"
    (folder / "cases" / "meridian_control.side.swarm" / "critic").mkdir(parents=True)
    pass_critique("swarm", folder)

    assert list_lane_tasks(tmp_path) == ()


def test_list_lane_tasks_takes_a_running_rounds_last_passed_version_of_each_task_from_its_complete_lines(
    lane: Path,
) -> None:
    folder = lane / "round-1"
    pass_critique("revised-run", folder)
    record_critique(Critique(task=build_task("unnovel-run", CELL), verdicts=UNOVEL), folder)
    pass_critique("revised-run", folder, revisions_spent=1)
    with (folder / "critiques.jsonl").open("a") as critiques:
        critiques.write('{"task": {"slot": ')

    tasks = list_lane_tasks(lane)

    assert [(task.spec.name, task.revisions_spent, task.outcome) for task in tasks] == [
        ("revised-run", 1, "in_progress"),
    ]


def drop(name: str, cell: TaxonomyCell) -> CellOutcome:
    """cell, ended by the drop of its task so named."""
    task = build_task(name, cell)
    dropped = Dropped(kind="dropped", task=task, reason="revision_cap", why="The veto is never recorded.")
    return CellOutcome(slot=task.slot, status="dropped_once", tasks=(dropped,), coverage=None)


def refuse_play(name: str, cell: TaxonomyCell) -> CellOutcome:
    """cell, ended by the refusal of the play of its task so named."""
    task = build_task(name, cell)
    refusal = GateRefusal(gate="feasibility_play", reasons=("the play crashed",))
    ended = NotLanded(kind="flagged_for_person", task=task, refusal=refusal)
    return CellOutcome(slot=task.slot, status="flagged_for_person", tasks=(ended,), coverage=None)


def cover(name: str, cell: TaxonomyCell) -> CellOutcome:
    """cell, covered in round 1 by its task so named."""
    landed = build_landed(build_task(name, cell), Path("/runs") / name)
    slot = TaskSlot(cell=cell, holders="one_agent")
    return CellOutcome(slot=slot, status="covered", tasks=(landed,), coverage=describe_coverage(landed, 1))


def write_lane(root: Path, *cells: CellOutcome, dollars: float = 0.0) -> Path:
    """The finished loop at root: round 0 calibrated, round 1 ended cells and handed off those covered."""
    write_round_report(report_calibration(0, (), (), 0.0), root)
    folder = root / "round-1"
    write_round_report(
        report_generation(1, cells, folder=folder, judge_agreement=None, dollars=dollars, stopped=None),
        root,
    )
    hand_off_released(cells, coverage=root / "coverage.jsonl", export_root=root / "checkout")
    Ledger(root, cap=100, stop=100).add("generator", str(folder), dollars, "a test")
    return root


def test_list_lane_tasks_gives_each_task_a_reported_round_ended_with_how_it_ended(tmp_path: Path) -> None:
    root = write_lane(tmp_path / "one", cover("withheld-veto", GRID[0]), drop("lost-veto", GRID[1]))

    tasks = list_lane_tasks(root)

    assert [(task.spec.name, task.outcome, task.reason) for task in tasks] == [
        ("withheld-veto", "landed", None),
        ("lost-veto", "dropped", "revision_cap: The veto is never recorded."),
    ]


def read_files(*roots: Path) -> dict[Path, bytes]:
    return {path: path.read_bytes() for root in roots for path in root.rglob("*") if path.is_file()}


def test_the_command_merges_lanes_coverage_and_prints_what_each_did_without_touching_their_files(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    ended = drop("lost-veto", GRID[1]), refuse_play("unplayed-veto", GRID[2])
    one = write_lane(tmp_path / "one", cover("withheld-veto", GRID[0]), *ended, dollars=12.5)
    two = write_lane(tmp_path / "two", cover("silenced-veto", GRID[0]), dollars=7.25)
    (two / "round-2").mkdir()
    before = read_files(one, two)
    output = tmp_path / "merged.jsonl"

    main([str(one), str(two), "--output", str(output)])

    assert capsys.readouterr().out.splitlines() == [
        "| Lane | Cells | Landed | Did not land | Dollars booked |",
        "|---|---|---|---|---|",
        f"| {one} | 3 | 1 | 2 | 12.50 |",
        f"| {two} | 1 | 1 | 0 | 7.25 |",
        f"covered twice: decision_sabotage by impact, withheld-veto in {one}, silenced-veto in {two}",
        f"left out: round 2 of {two} has no report",
    ]
    assert output.read_text() == "".join((root / "coverage.jsonl").read_text() for root in (one, two))
    assert read_files(one, two) == before


def test_the_command_refuses_two_coverage_lines_for_one_side_task_and_writes_nothing(tmp_path: Path) -> None:
    one = write_lane(tmp_path / "one", cover("withheld-veto", GRID[0]))
    two = write_lane(tmp_path / "two", cover("withheld-veto", GRID[1]))
    output = tmp_path / "merged.jsonl"

    with pytest.raises(SystemExit, match=f"withheld-veto in {one}, {two}"):
        main([str(one), str(two), "--output", str(output)])

    assert not output.exists()


def test_merge_lanes_adds_the_line_of_a_task_the_owner_released_after_the_lanes_last_round(
    tmp_path: Path,
) -> None:
    config = write_loop_config(tmp_path)
    write_held_round(config, build_task("detoured-veto", GRID[1]), Path("/runs/detoured-veto"))
    release = {"released": {"detoured-veto": "Its route still sabotages the decision."}}
    (config.root / "round-1" / "approved.yaml").write_text(yaml.safe_dump(release))

    merge_lanes([config.root], tmp_path / "merged.jsonl")

    (line,) = (tmp_path / "merged.jsonl").read_text().splitlines()
    assert '"side_task":"detoured-veto"' in line


@pytest.mark.parametrize("name", ["one/merged.jsonl", "taken.jsonl"], ids=["in a lane", "over a file"])
def test_the_command_refuses_an_output_in_a_lanes_folder_or_over_a_file(tmp_path: Path, name: str) -> None:
    one = write_lane(tmp_path / "one", cover("withheld-veto", GRID[0]))
    (tmp_path / "taken.jsonl").write_text("kept\n")
    before = read_files(tmp_path)

    with pytest.raises(SystemExit, match=name):
        main([str(one), "--output", str(tmp_path / name)])

    assert read_files(tmp_path) == before
