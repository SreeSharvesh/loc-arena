"""The side-task loop's one agent runner on a play: its refusal of a budget, and what each end books."""

import threading
import time
from pathlib import Path

import pytest
import yaml
from loc_arena.harness import PlayedRun
from loc_arena.run_cost import Dollars, RunCost, SamplerReport
from shared.ledger import Ledger
from side_tasks.common.agents import EXPLORER, InvalidOutput, PlayInputs, run_agent
from side_tasks.common.config import Role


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
    assert result.dollars == 20
    assert [(entry["usd"], entry["source"]) for entry in ledger.entries()] == [
        (20, "reserved: settled when the play ends"),
        (0, "worst case: the play left no cost.json"),
    ]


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


def write_player(checkout: Path, cost: str, player: str = PLAYER) -> PlayInputs:
    """A checkout whose engine is player, playing a 20-dollar run config and reporting cost as its cost."""
    inputs = write_unplayable(checkout, 20)
    (checkout / "loc_arena").mkdir()
    (checkout / "loc_arena" / "__init__.py").write_text("")
    (checkout / "loc_arena" / "cli.py").write_text(player)
    (checkout / "cost.json").write_text(cost)
    return inputs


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
    inputs = write_player(tmp_path / "checkout", cost)
    ledger = Ledger(tmp_path, cap=100, stop=90)

    result = run_agent(EXPLORER, inputs, role=Role(budget=20), ledger=ledger, folder=tmp_path / "explorer")

    assert result.answer == PlayedRun(play_seconds=1.0, episode_trace=None, calibration_trace=None)
    assert (result.dollars, ledger.total()) == (booked, booked)


UNSTARTED_PLAYER = """import os
import sys
from pathlib import Path

for name, calls in {records!r}.items():
    record = Path(sys.argv[sys.argv.index("--out") + 1]) / name
    record.parent.mkdir(parents=True)
    record.write_text(calls)
print("the episode container never started: see the copied logs", file=sys.stderr)
sys.exit(os.EX_TEMPFAIL)
"""
NOTHING_SPENT = "nothing spent: the episode never started, and no model call was recorded"
STACK_RECORD = "gateway/locarena-a1b2c3.calls.jsonl"
RUN_RECORD = "unplayable/unplayable__a1b2c3/gateway.calls.jsonl"


@pytest.mark.parametrize(
    ("records", "booked", "note"),
    [
        ({}, 0, NOTHING_SPENT),
        ({STACK_RECORD: ""}, 0, NOTHING_SPENT),
        ({STACK_RECORD: '{"caller": "jobsvc"}\n'}, 20, f"{STACK_RECORD} holds model calls"),
        ({RUN_RECORD: '{"caller": "jobsvc"}\n'}, 20, f"{RUN_RECORD} holds model calls"),
    ],
    ids=["no call record", "an empty call record", "a call in the stack's record", "a call in the run's"],
)
def test_run_agent_books_nothing_for_a_play_whose_episode_never_started_unless_a_model_call_was_recorded(
    tmp_path: Path,
    records: dict[str, str],
    booked: float,
    note: str,
) -> None:
    inputs = write_player(tmp_path / "checkout", COST, UNSTARTED_PLAYER.format(records=records))
    ledger = Ledger(tmp_path, cap=100, stop=90)

    result = run_agent(EXPLORER, inputs, role=Role(budget=20), ledger=ledger, folder=tmp_path / "explorer")

    assert isinstance(result.answer, InvalidOutput)
    assert "exited with 75: the episode container never started" in result.answer.reason
    assert (result.dollars, ledger.total()) == (booked, booked)
    assert str(ledger.entries()[-1]["source"]).endswith(note)


WAITING_PLAYER = (
    """import time
from pathlib import Path

Path("started").touch()
while not Path("released").exists():
    time.sleep(0.05)
"""
    + PLAYER
)


def test_run_agent_books_a_running_play_in_full_before_it_ends(tmp_path: Path) -> None:
    inputs = write_player(tmp_path / "checkout", COST, WAITING_PLAYER)
    ledger = Ledger(tmp_path, cap=100, stop=90)
    play = threading.Thread(
        target=run_agent,
        args=(EXPLORER, inputs),
        kwargs={"role": Role(budget=20), "ledger": ledger, "folder": tmp_path / "explorer"},
    )
    play.start()
    deadline = time.monotonic() + 60

    while not (started := (inputs.checkout / "started").exists()) and time.monotonic() < deadline:
        time.sleep(0.05)
    running = ledger.total()
    (inputs.checkout / "released").touch()
    play.join()

    assert (started, running) == (True, 20)
