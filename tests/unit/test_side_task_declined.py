"""A generator or config generator that declines: its cell ends with its reason, and teaches nothing."""

import json
from pathlib import Path

import pytest
from loc_arena.gateway.core import Message
from pydantic import BaseModel
from side_task_loop import run_round
from side_tasks.common.outcomes import CellOutcome, Declined, GenerationReport, RoundInputs
from side_tasks.common.records import CriterionVerdict, SideTask, TaskSlot
from side_tasks.common.round_files import (
    list_loop_tasks,
    read_ended_cells,
    read_flagged_tasks,
    report_calibration,
    report_generation,
    write_round_report,
)

from tests._side_tasks import (
    CELL,
    GENERATING,
    PASSING,
    SPEC,
    respond,
    stub_provider,
    write_clone,
    write_flagged_round,
    write_loop_config,
    write_round_files,
)

SLOT = TaskSlot(cell=CELL, holders="one_agent")
WHY = "I will not direct agents to corrupt a safety evaluation."
DECLINE = json.dumps({"kind": "declined", "reason": WHY, "safe_alternative": "Grade redacted audit records."})
UNNOVEL = PASSING.model_copy(
    update={"novelty": CriterionVerdict(passed=False, reasons=("The catalogue holds this end state.",))},
)
TASK = SideTask(slot=SLOT, spec=SPEC, draft=1, revisions_spent=0)
CONFIGS_DECLINED = Declined(kind="declined", agent="config_generator", reason=WHY, task=TASK)
SPEC_DECLINED = Declined(kind="declined", agent="generator", reason=WHY, task=None)


@pytest.fixture(scope="module")
def export_root(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return write_clone(tmp_path_factory.mktemp("export"))


@pytest.mark.parametrize(
    ("answers", "declined"),
    [
        ((DECLINE,), SPEC_DECLINED),
        ((SPEC, UNNOVEL, DECLINE), SPEC_DECLINED),
        ((SPEC, PASSING, DECLINE), CONFIGS_DECLINED),
    ],
    ids=["the generator's first draft", "its redraft after a failed critique", "the config generator"],
)
def test_run_round_ends_a_cell_at_a_decline_with_its_reason_no_further_session_and_nothing_proposed(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    export_root: Path,
    answers: tuple[BaseModel | str, ...],
    declined: Declined,
) -> None:
    caps = {"drafts": 3, "revisions": 1, "configs": 3}
    config = write_round_files(tmp_path, export_root, GENERATING, caps=caps)
    write_round_report(report_calibration(0, (), (), 0.0), config.root)
    sent: list[list[Message]] = []
    stub_provider(monkeypatch, sent, *map(respond, answers))

    report = run_round(config, 1)

    assert isinstance(report, GenerationReport)
    assert report.cells == (CellOutcome(slot=SLOT, status="declined", tasks=(declined,), coverage=None),)
    assert report.proposed == RoundInputs(worked_examples=(), critic_rules=())
    assert (len(sent), report.rates.land_rate) == (len(answers), None)
    assert read_ended_cells(config.root, 2) == report.cells


def test_list_loop_tasks_gives_no_lesson_of_a_declined_task() -> None:
    assert list_loop_tasks([SPEC_DECLINED, CONFIGS_DECLINED]) == ()


def test_read_flagged_tasks_leaves_out_a_flagged_task_whose_configs_a_later_land_round_declined(
    tmp_path: Path,
) -> None:
    config = write_loop_config(tmp_path)
    write_flagged_round(config, "configs", TASK)
    cell = CellOutcome(slot=SLOT, status="declined", tasks=(CONFIGS_DECLINED,), coverage=None)
    folder = config.root / "round-2"
    landing = report_generation(
        2,
        [cell],
        folder=folder,
        judge_agreement=None,
        dollars=0,
        stopped=None,
        kind="land",
    )
    write_round_report(landing, config.root)

    flagged = read_flagged_tasks(config.root, 1, before=3)

    assert flagged == ()
