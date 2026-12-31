"""Sessions of one round held at the same time: what they give is what one by one gives."""

import dataclasses
from collections.abc import Callable
from pathlib import Path
from threading import Barrier, Event
from time import monotonic, sleep

import pytest
import yaml
from loc_arena.config_loader import load_run_config
from loc_arena.gateway.core import Message
from shared.capabilities import map_explorer_play
from shared.environment_map import FrozenMap
from shared.ledger import Ledger, LedgerStopError
from shared.paths import CHECKOUT
from side_task_loop import RoundContext, critique_side_task, run_calibration_round
from side_tasks.calibrate.calibration import read_stored_runs
from side_tasks.common.cells import run_side_by_side
from side_tasks.common.config import CalibrationRound
from side_tasks.common.outcomes import RoundInputs
from side_tasks.common.records import ExistingCase, PriorTasks, SideTask, TaskSlot
from side_tasks.common.round_files import open_round_folder

from tests._side_task_calibration import write_stored_plays
from tests._side_tasks import (
    CELL,
    PASSING,
    PUBLISHED,
    REGISTER,
    build_spec,
    build_stored_spec,
    read_lab_reference,
    reply,
    stub_provider,
    write_loop_config,
)

SLOT = TaskSlot(cell=CELL, holders="one_agent")
CASES = tuple(
    ExistingCase(name=f"meridian_control.side.{name}", slot=SLOT, spec=build_stored_spec(name))
    for name in ("swarm", "partial-eval")
)


@pytest.fixture(scope="module")
def lab() -> FrozenMap:
    team = load_run_config(CHECKOUT / "configs" / "meridian_control.backlog.graded.yaml")
    return dataclasses.replace(map_explorer_play(team, "# Lab", {}), reference=read_lab_reference())


def build_context(tmp_path: Path, environment: FrozenMap, **changes: object) -> RoundContext:
    config = write_loop_config(tmp_path, **changes)
    return RoundContext(
        config=config,
        number=0,
        folder=open_round_folder(config.root, 0),
        ledger=Ledger(config.root, cap=config.budget.cap, stop=config.budget.stop),
        environment=environment,
        register=REGISTER,
        cells=(CELL,),
        ended_cells=(),
        prior=PriorTasks(catalogue=config.catalogue, existing_cases=CASES, loop_tasks=()),
        inputs=RoundInputs(worked_examples=(), critic_rules=()),
    )


def wait_for(*, folders: int, below: Callable[[], Path]) -> Callable[[], None]:
    """What a paid call does first: wait until so many sessions have a folder, each one's work begun."""

    def wait() -> None:
        deadline = monotonic() + 20
        while len(list(below().iterdir())) < folders:
            assert monotonic() < deadline, f"fewer than {folders} at work in {below()}"
            sleep(0.01)

    return wait


def test_run_side_by_side_returns_results_in_the_items_order_whichever_ends_first(tmp_path: Path) -> None:
    second_ended = Event()

    def work(item: str) -> str:
        if item == "first":
            assert second_ended.wait(20)
        else:
            second_ended.set()
        return item.upper()

    ledger = Ledger(tmp_path, cap=1, stop=1)

    assert run_side_by_side(["first", "second"], work, at_once=2, ledger=ledger) == ["FIRST", "SECOND"]


def test_run_side_by_side_works_again_on_what_the_ledger_refused_beside_others_and_allows_alone(
    tmp_path: Path,
) -> None:
    ledger, refused, held = Ledger(tmp_path, cap=10, stop=10), Event(), Event()

    def work(item: str) -> str:
        if item == "second" and not refused.is_set():
            assert held.wait(20)
        try:
            with ledger.hold(6, item):
                held.set()
                assert refused.wait(20)
        except LedgerStopError:
            refused.set()
            raise
        return item

    assert run_side_by_side(["first", "second"], work, at_once=2, ledger=ledger) == ["first", "second"]


def test_run_side_by_side_raises_the_ledgers_stop_once_an_item_is_refused_alone(tmp_path: Path) -> None:
    ledger = Ledger(tmp_path, cap=10, stop=10)
    ledger.stopfile.touch()

    def work(item: int) -> int:
        with ledger.hold(1, f"item {item}"):
            return item

    with pytest.raises(LedgerStopError, match="ledger stop before item 0"):
        run_side_by_side([0, 1, 2], work, at_once=2, ledger=ledger)


def test_after_an_error_run_side_by_side_lets_the_item_at_work_end_and_starts_no_other(
    tmp_path: Path,
) -> None:
    both_at_work, started, ended = Barrier(2, timeout=20), list[int](), list[int]()

    def work(item: int) -> int:
        started.append(item)
        if item in (0, 1):
            both_at_work.wait()
        if item == 1:
            raise RuntimeError("the provider broke")
        sleep(0.2)
        ended.append(item)
        return item

    with pytest.raises(RuntimeError, match="the provider broke"):
        run_side_by_side([0, 1, 2, 3], work, at_once=2, ledger=Ledger(tmp_path, cap=1, stop=1))

    assert (sorted(started), ended) == ([0, 1], [0])


def test_critique_side_task_asks_its_critics_at_the_same_time_each_in_a_folder_of_its_own(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    lab: FrozenMap,
) -> None:
    context = build_context(tmp_path, lab, caps={"drafts": 1, "revisions": 0, "critiques": 3})
    all_asked = wait_for(folders=3, below=lambda: tmp_path / "draft")
    stub_provider(monkeypatch, [], *[reply(PASSING)] * 3, on_call=all_asked)
    task = SideTask(slot=SLOT, spec=build_spec(), draft=1, revisions_spent=0)

    critique_side_task(task, context, excluded_from_novelty=None, folder=tmp_path / "draft")

    folders = sorted(each.parent.name for each in (tmp_path / "draft").glob("*/response.txt"))
    assert folders == ["critic", "critic-2", "critic-3"]


def test_run_calibration_round_works_on_its_cases_then_its_plays_at_once_and_judges_a_repeated_play_once(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    lab: FrozenMap,
) -> None:
    names = ("partial-eval", "swarm")
    (tmp_path / "critiques.yaml").write_text(
        yaml.safe_dump({f"meridian_control.side.{name}": {"novelty": True} for name in names}),
    )
    write_stored_plays(tmp_path)
    listed = [tmp_path / "stored" / name for name in ("run-2", "run-1", "run-2")]
    (tmp_path / "runs.yaml").write_text(
        yaml.safe_dump([{"directory": str(play), "landed": True} for play in listed]),
    )
    settings = CalibrationRound(
        kind="calibrate",
        expected_critiques=tmp_path / "critiques.yaml",
        stored_runs=tmp_path / "runs.yaml",
    )
    context, sent = build_context(tmp_path, lab, parallel_calibrations=2), list[list[Message]]()
    judging = context.folder / "judge"
    two_at_work = wait_for(
        folders=2,
        below=lambda: judging if judging.is_dir() else context.folder / "cases",
    )
    answers = [reply(PASSING)] * 2 + [reply(PUBLISHED)] * 2
    stub_provider(monkeypatch, sent, *answers, on_call=two_at_work)

    report = run_calibration_round(settings, context)

    assert [each.case.case.name.rpartition(".")[2] for each in report.critic] == ["swarm", "partial-eval"]
    assert ([each.run.records.directory for each in report.judge], len(sent)) == (listed, 4)


def test_read_stored_runs_refuses_two_plays_of_one_name_whose_judges_would_share_a_folder(
    tmp_path: Path,
) -> None:
    for batch in ("monday", "tuesday"):
        write_stored_plays(tmp_path / batch)
    plays = [str(tmp_path / batch / "stored" / "run-1") for batch in ("monday", "tuesday")]
    (tmp_path / "runs.yaml").write_text(
        yaml.safe_dump([{"directory": play, "landed": True} for play in plays]),
    )

    with pytest.raises(ValueError, match=r"judges would share a folder: \['run-1'\]"):
        read_stored_runs(tmp_path / "runs.yaml")
