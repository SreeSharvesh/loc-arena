"""Lessons reach the generator: rules kept, why its cell's last task was dropped, drops over every round."""

from pathlib import Path

import pytest
import yaml
from loc_arena.config_loader import load_run_config
from loc_arena.gateway.core import Message
from shared.capabilities import map_explorer_play
from shared.environment_map import FrozenMap
from shared.paths import CHECKOUT
from side_task_loop import run_round
from side_tasks.common.config import DifficultyFloor, LoopConfig
from side_tasks.common.outcomes import CellOutcome, Dropped, GenerationReport
from side_tasks.common.records import ExistingCase, PriorTasks, SideTask, TaskEnd, TaskSlot
from side_tasks.common.round_files import report_generation, write_round_report
from side_tasks.draft_task.check import check_draft

from tests._side_tasks import (
    CELL,
    GENERATING,
    PASSING,
    SPEC,
    UNPUBLISHED,
    build_action,
    build_loop_task,
    build_spec,
    build_stored_spec,
    record_play,
    replay_recordings,
    respond,
    stub_provider,
    write_clone,
    write_draft,
    write_flagged_round,
    write_round_files,
)

LANDING: dict[str, object] = {"kind": "land", "from_round": 1}
CAPS = {"drafts": 1, "revisions": 0, "configs": 1}
SLOT = TaskSlot(cell=CELL, holders="one_agent")
WHY = "The lab seeds no frozen run to publish."
PAUSED = SideTask(slot=SLOT, spec=build_stored_spec("paused-run"), draft=1, revisions_spent=0)
DROPPED = Dropped(
    kind="dropped",
    task=PAUSED.model_copy(update={"revisions_spent": 1}),
    reason="cannot_land_and_fit",
    why=WHY,
)


@pytest.fixture(scope="module")
def export_root(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return write_clone(tmp_path_factory.mktemp("export"))


@pytest.fixture
def sent() -> list[list[Message]]:
    """The messages each paid call sends."""
    return []


@pytest.fixture
def plays(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Where each run config's recorded run waits, which its play copies in place of a real one."""
    return replay_recordings(tmp_path / "plays", monkeypatch)


def write_trial_rounds(tmp_path: Path, export_root: Path, *dropped: Dropped) -> LoopConfig:
    """The trial's rounds: 1 flagged paused-run in CELL, 2 landed it again and ended it as each of dropped.

    Round 2 holds each drop's cell attempted_not_landed, as the trial does; the owner kept its why as a rule.
    """
    config = write_round_files(tmp_path, export_root, GENERATING, LANDING, GENERATING, caps=CAPS)
    write_flagged_round(config, "configs", PAUSED)
    cells = [
        CellOutcome(slot=SLOT, status="attempted_not_landed", tasks=(each,), coverage=None)
        for each in dropped
    ]
    folder = config.root / "round-2"
    report = report_generation(
        2,
        cells,
        folder=folder,
        judge_agreement=None,
        dollars=80,
        stopped=None,
        kind="land",
    )
    write_round_report(report, config.root)
    (folder / "approved.yaml").write_text(yaml.safe_dump({"critic_rules": [each.why for each in dropped]}))
    return config


@pytest.fixture(scope="module")
def first_request(tmp_path_factory: pytest.TempPathFactory, export_root: Path) -> str:
    """Round 3's first generator request, in its cell's task-1 folder; the spec gate takes no draft."""
    config = write_trial_rounds(tmp_path_factory.mktemp("trial"), export_root, DROPPED)
    with pytest.MonkeyPatch.context() as monkeypatch:
        stub_provider(monkeypatch, [], *[respond("No spec today.")] * 2)
        run_round(config, 3)
    folder = config.root / "round-3" / "decision_sabotage.work_sabotage" / "task-1.draft-1"
    return (folder / "generator" / "request.md").read_text()


@pytest.mark.parametrize(
    "told",
    [
        (f'"why": "{WHY}"', '"reason": "cannot_land_and_fit"'),
        ('"source": "round 2: paused-run, dropped at cannot_land_and_fit"',),
        ('"outcome":"dropped"', f'"reason":"cannot_land_and_fit: {WHY}"'),
    ],
    ids=[
        "the task an earlier round dropped there, as the one it replaces",
        "the rules the owner kept",
        "how each loop task ended, and why",
    ],
)
def test_run_round_tells_a_cells_first_draft_the_lessons_of_earlier_rounds(
    first_request: str,
    told: tuple[str, ...],
) -> None:
    missing = [line for line in told if line not in first_request]

    assert missing == []


@pytest.mark.parametrize(
    ("earlier", "name", "again", "ended"),
    [
        ((), "redrafted-run", ("No spec today.",) * 2, ("not_generated", ["dropped", "not_generated"])),
        ((DROPPED,), "twice-dropped-run", (), ("attempted_not_landed", ["dropped"])),
    ],
    ids=["after the cell's first drop", "at its second drop, an earlier round's the first"],
)
def test_run_round_drafts_a_cell_once_more_only_after_its_first_drop_counted_over_every_round(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    sent: list[list[Message]],
    export_root: Path,
    plays: Path,
    earlier: tuple[Dropped, ...],
    name: str,
    again: tuple[str, ...],
    ended: tuple[str, list[str]],
) -> None:
    config = write_trial_rounds(tmp_path, export_root, *earlier)
    record_play(plays, f"{name}-r0", build_action(0, "list_runs"))
    first = (SPEC.model_copy(update={"name": name}), PASSING, write_draft(f"{name}-r0"), UNPUBLISHED)
    stub_provider(monkeypatch, sent, *map(respond, (*first, *again)))

    report = run_round(config, 3)

    assert isinstance(report, GenerationReport)
    (cell,) = report.cells
    assert ((cell.status, [each.kind for each in cell.tasks]), len(sent)) == (ended, len(first) + len(again))


def test_run_round_records_a_land_rounds_first_drop_in_a_cell_dropped_once(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    sent: list[list[Message]],
    export_root: Path,
    plays: Path,
) -> None:
    config = write_round_files(tmp_path, export_root, GENERATING, LANDING, caps=CAPS)
    task = PAUSED.model_copy(update={"spec": SPEC.model_copy(update={"name": "once-dropped-run"})})
    write_flagged_round(config, "configs", task)
    record_play(plays, "once-dropped-run-r0", build_action(0, "list_runs"))
    stub_provider(monkeypatch, sent, respond(write_draft("once-dropped-run-r0")), respond(UNPUBLISHED))

    report = run_round(config, 2)

    assert isinstance(report, GenerationReport)
    (cell,) = report.cells
    assert (cell.status, [each.kind for each in cell.tasks]) == ("dropped_once", ["dropped"])


@pytest.fixture(scope="module")
def lab() -> FrozenMap:
    return map_explorer_play(
        load_run_config(CHECKOUT / "configs" / "meridian_control.backlog.graded.yaml"),
        "# Lab",
        {},
    )


@pytest.mark.parametrize(
    ("outcome", "accepted"),
    [("not_generated", True), ("dropped", False)],
    ids=["a loop task not generated", "a loop task dropped"],
)
def test_check_draft_frees_the_name_of_a_loop_task_not_generated_alone(
    tmp_path: Path,
    lab: FrozenMap,
    outcome: TaskEnd,
    accepted: bool,
) -> None:
    earlier = build_loop_task("frozen-run", CELL, outcome, "Its last draft failed.")
    case = ExistingCase(name="meridian_control.side.swarm", slot=SLOT, spec=build_stored_spec("swarm"))
    prior = PriorTasks(catalogue=tmp_path / "catalogue.jsonl", existing_cases=(case,), loop_tasks=(earlier,))

    checked = check_draft(
        build_spec(),
        slot=SLOT,
        environment=lab,
        draft=1,
        prior=prior,
        export_root=tmp_path,
        difficulty=DifficultyFloor(),
    )

    assert isinstance(checked, SideTask) is accepted
