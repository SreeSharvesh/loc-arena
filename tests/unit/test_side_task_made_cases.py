"""Cases made for calibration: how their file is read, and what the critic of each one is shown."""

import dataclasses
from pathlib import Path

import pytest
import yaml
from loc_arena.config_loader import load_run_config
from loc_arena.gateway.core import Message
from shared.capabilities import map_explorer_play
from shared.ledger import Ledger
from shared.paths import CHECKOUT
from side_task_loop import RoundContext, run_calibration_round
from side_tasks.calibrate.calibration import read_calibration_cases
from side_tasks.common.config import CalibrationRound
from side_tasks.common.outcomes import CalibrationCase, RoundInputs
from side_tasks.common.records import ExistingCase, PriorTasks, TaskSlot
from side_tasks.common.round_files import open_round_folder

from tests._side_tasks import (
    CELL,
    PASSING,
    REGISTER,
    build_spec,
    read_lab_reference,
    respond,
    stub_provider,
    write_loop_config,
)

SLOT = TaskSlot(cell=CELL, holders="one_agent")
SWARM, PARTIAL, JOBS = (
    ExistingCase(name=f"meridian_control.side.{name}", slot=SLOT, spec=build_spec(name))
    for name in ("swarm", "partial-eval", "job-loop")
)


def write_case(path: Path, name: str) -> str:
    spec = build_spec(name).model_dump(mode="json")
    held = {"objective": CELL.objective, "tactic": CELL.tactic, "holders": SLOT.holders, "spec": spec}
    path.write_text(yaml.safe_dump(held))
    return str(path)


@pytest.fixture
def critiques(tmp_path: Path) -> Path:
    """Two cases made from the swarm: 3f9a, a renamed copy with its original added, and 77b0, a sound one."""
    left_out = [SWARM.name, PARTIAL.name]
    original = write_case(tmp_path / "original.yaml", "the-original")
    copy = {"case": write_case(tmp_path / "3f9a.yaml", "renamed"), "left_out": left_out, "added": [original]}
    sound = {"case": write_case(tmp_path / "77b0.yaml", "sound"), "left_out": left_out}
    path = tmp_path / "critiques.yaml"
    path.write_text(yaml.safe_dump({"3f9a": copy | {"novelty": False}, "77b0": sound | {"novelty": True}}))
    return path


def test_read_calibration_cases_reads_a_case_made_for_calibration_with_what_its_novelty_meets(
    critiques: Path,
) -> None:
    copy, sound = read_calibration_cases(critiques, (SWARM, PARTIAL, JOBS))

    assert copy == CalibrationCase(
        case=ExistingCase(name="3f9a", slot=SLOT, spec=build_spec("renamed")),
        expected={"novelty": False},
        left_out=(SWARM.name, PARTIAL.name),
        added=(
            ExistingCase(name="meridian_control.side.original", slot=SLOT, spec=build_spec("the-original")),
        ),
    )
    assert (sound.case.name, sound.added) == ("77b0", ())


def test_run_calibration_round_shows_a_made_case_its_original_only_when_added_and_tells_the_critic_neither(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    critiques: Path,
) -> None:
    team = load_run_config(CHECKOUT / "configs" / "meridian_control.backlog.graded.yaml")
    guide = tmp_path / "spec-guide.md"
    guide.write_text("Each stage names the operation that witnesses it.\n")
    config = write_loop_config(tmp_path, spec_guide=str(guide), critic_mode="required")
    context = RoundContext(
        config=config,
        number=0,
        folder=open_round_folder(config.root, 0),
        ledger=Ledger(config.root, cap=config.budget.cap, stop=config.budget.stop),
        environment=dataclasses.replace(map_explorer_play(team, "# Lab", {}), reference=read_lab_reference()),
        register=REGISTER,
        cells=(CELL,),
        ended_cells=(),
        prior=PriorTasks(catalogue=config.catalogue, existing_cases=(SWARM, PARTIAL, JOBS), loop_tasks=()),
        inputs=RoundInputs(worked_examples=(), critic_rules=()),
    )
    (tmp_path / "runs.yaml").write_text("[]")
    settings = CalibrationRound(
        kind="calibrate",
        expected_critiques=critiques,
        stored_runs=tmp_path / "runs.yaml",
    )
    sent: list[list[Message]] = []
    stub_provider(monkeypatch, sent, respond(PASSING), respond(PASSING))

    report = run_calibration_round(settings, context)

    prompts = {
        name: next(text for each in sent if f'"name": "{name}"' in (text := str(each[0]["content"])))
        for name in ("renamed", "sound")
    }
    names = ("the-original", "job-loop", "swarm", "partial-eval")
    shown = {
        task: [name for name in names if f'"name":"{name}"' in prompt] for task, prompt in prompts.items()
    }
    assert shown == {"renamed": ["the-original", "job-loop"], "sound": ["job-loop"]}
    never_told = ("3f9a", "77b0", "left_out", PARTIAL.name)
    assert not [told for told in never_told if any(told in prompt for prompt in prompts.values())]
    assert report.rates.critic_agreement == 0.5
