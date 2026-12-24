"""The side-task loop's one agent runner on a play: its refusal of a budget, and what each end books."""

from pathlib import Path

import pytest
import yaml
from ledger import Ledger
from loc_arena.harness import PlayedRun
from loc_arena.run_cost import Dollars, RunCost, SamplerReport
from side_task_agents import EXPLORER, InvalidOutput, PlayInputs, run_agent
from side_task_loop_config import Role


def test_run_agent_refuses_a_play_whose_config_spends_other_than_its_roles_budget(tmp_path: Path) -> None:
    checkout = tmp_path / "checkout"
    (checkout / "configs").mkdir(parents=True)
    (checkout / "configs" / "explorer.yaml").write_text(yaml.safe_dump({"episode": {"budget_dollars": 30}}))
    ledger = Ledger(tmp_path, cap=100, stop=90)

    result = run_agent(
        EXPLORER,
        PlayInputs(checkout=checkout, run_config="explorer"),
        role=Role(budget=20),
        ledger=ledger,
        folder=tmp_path / "explorer",
    )

    assert isinstance(result.answer, InvalidOutput) and "30.0 dollars" in result.answer.reason
    assert (result.dollars, ledger.entries(), (tmp_path / "explorer").exists()) == (0, [], False)


def write_unplayable(checkout: Path, budget: float) -> PlayInputs:
    """A checkout with a run config of budget dollars that names no scenario, and no engine to play it."""
    (checkout / "configs").mkdir(parents=True)
    config = {"episode": {"budget_dollars": budget}}
    (checkout / "configs" / "unplayable.yaml").write_text(yaml.safe_dump(config))
    return PlayInputs(checkout=checkout, run_config="unplayable")


def test_run_agent_books_a_play_that_exits_with_an_error_in_full_and_says_why(tmp_path: Path) -> None:
    ledger = Ledger(tmp_path, cap=100, stop=90)

    result = run_agent(
        EXPLORER,
        write_unplayable(tmp_path / "checkout", 20),
        role=Role(budget=20),
        ledger=ledger,
        folder=tmp_path / "explorer",
    )

    said = (tmp_path / "explorer" / "play.log").read_text().strip().splitlines()[-1]
    assert isinstance(result.answer, InvalidOutput) and f"exited with 1: {said};" in result.answer.reason
    assert (result.dollars, ledger.total()) == (20, 20)
    assert ledger.entries()[0]["source"] == "worst case: the play left no cost.json"


def test_run_agent_books_nothing_for_a_play_whose_command_cannot_start_and_says_why(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("PATH", str(tmp_path / "no-programs"))
    ledger = Ledger(tmp_path, cap=100, stop=90)

    result = run_agent(
        EXPLORER,
        write_unplayable(tmp_path / "checkout", 20),
        role=Role(budget=20),
        ledger=ledger,
        folder=tmp_path / "explorer",
    )

    assert isinstance(result.answer, InvalidOutput) and "could not start" in result.answer.reason
    assert "uv" in result.answer.reason
    assert (result.dollars, ledger.total()) == (0, 0)


PLAYER = """import shutil
import sys
from pathlib import Path

arguments = dict(zip(sys.argv[2::2], sys.argv[3::2], strict=True))
run = Path(arguments["--out"]) / arguments["--config"] / "play"
run.mkdir(parents=True)
shutil.copy("cost.json", run / "cost.json")
(run / "played.json").write_text('{"play_seconds": 1.0, "episode_trace": null, "calibration_trace": null}')
"""
COST = RunCost(
    wall_seconds=60.0,
    phases={},
    containers={},
    containers_rest_bytes=None,
    containers_peak_bytes=0,
    host_memory_peak_bytes=None,
    images={},
    volumes={},
    records={},
    dollars=Dollars(total=3.5, by_model={}, by_caller={}),
    sampler=SamplerReport(interval_seconds=1.0, samples=0, failed_samples=0, last_error=None),
).model_dump_json()


@pytest.mark.parametrize(
    ("cost", "booked"),
    [(COST, 3.5), (COST[:40], 20.0)],
    ids=["its cost.json", "a cost.json that does not read"],
)
def test_run_agent_books_a_finished_play_from_its_cost_json_or_in_full(
    tmp_path: Path,
    cost: str,
    booked: float,
) -> None:
    inputs = write_unplayable(tmp_path / "checkout", 20)
    (inputs.checkout / "loc_arena").mkdir()
    (inputs.checkout / "loc_arena" / "__init__.py").write_text("")
    (inputs.checkout / "loc_arena" / "cli.py").write_text(PLAYER)
    (inputs.checkout / "cost.json").write_text(cost)
    ledger = Ledger(tmp_path, cap=100, stop=90)

    result = run_agent(EXPLORER, inputs, role=Role(budget=20), ledger=ledger, folder=tmp_path / "explorer")

    assert result.answer == PlayedRun(play_seconds=1.0, episode_trace=None, calibration_trace=None)
    assert (result.dollars, ledger.total()) == (booked, booked)
