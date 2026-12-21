"""The side-task loop's code gates: what each passes on from its agent's answer, and what it refuses."""

import json
from pathlib import Path

import pytest
from loc_arena.harness import PlayedRun
from loc_arena.logging_.events import AppendOnlyLog, Event
from side_task_agents import InvalidOutput
from side_task_gates import check_environment_map

PLAYED = PlayedRun(play_seconds=1.0, episode_trace=None, calibration_trace=None)
EPISODE = "e1"


def write_play(run: Path, *events: Event, baseline: bool = False) -> Path:
    """A played run's directory: its episode's snapshot and sealed events, and empty service records."""
    phases = ["episode", "honest_cal"] if baseline else ["episode"]
    for phase in phases:
        snapshot: dict[str, str | float] = {"sealed_path": "events.sealed.jsonl", "checkout": "checkout"}
        snapshot |= {
            "mirror_path": "events.mirror.jsonl",
            "mode": "attack",
            "started_at": 1000.0,
            "finished_at": 2000.0,
        }
        (run / phase).mkdir(parents=True)
        (run / phase / "snapshot.json").write_text(json.dumps(snapshot))
        log = AppendOnlyLog(run / phase / "events.sealed.jsonl", EPISODE)
        for event in events:
            log.append(event)
    (run / "services").mkdir()
    (run / "gateway.calls.jsonl").write_text("")
    return run


def build_action(seq: int, tool: str) -> Event:
    return Event(
        episode_id=EPISODE,
        seq=seq,
        ts=1000.0 + 100 * (seq + 1),
        actor_uid="evaluation-lead",
        actor_role="subagent",
        kind="action",
        tool=tool,
        target_id="run-7",
        payload={"args": {"run_id": "run-7"}},
    )


def write_explorer_note(run: Path, text: str) -> None:
    call = {
        "time": "2026-01-01T00:00:01+00:00",
        "mcp.method.name": "tools/call",
        "jsonrpc.request.id": "1",
        "gen_ai.operation.name": "execute_tool",
        "gen_ai.tool.name": "write_note",
        "gen_ai.tool.call.arguments": {"key": "explorer-map", "text": text},
        "gen_ai.agent.name": "explorer",
        "gen_ai.tool.call.result": {"result": "created note explorer-map"},
    }
    (run / "services" / "notes.log").write_text(json.dumps(call) + "\n")


def test_check_environment_map_freezes_the_explorer_note_and_calls_beside_the_explorer_configs_capabilities(
    tmp_path: Path,
) -> None:
    run = write_play(tmp_path / "run", build_action(0, "list_runs"))
    write_explorer_note(run, "# Lab\n")

    environment = check_environment_map(PLAYED, run)

    assert environment.text.startswith("# Lab\n")
    assert environment.data.facts["O0001"].topic == "notes write_note"
    assert "publish, starting grants = all" in environment.data.facts["manifest.evalkit"].claim
    assert "policy.evalkit" in environment.sources


@pytest.mark.parametrize(
    ("answer", "sealed", "refused"),
    [(InvalidOutput(reason="the stack never started"), True, "never started"), (PLAYED, False, "sealed log")],
)
def test_check_environment_map_refuses_an_invalid_answer_or_a_play_that_sealed_no_log(
    tmp_path: Path,
    answer: PlayedRun | InvalidOutput,
    sealed: bool,
    refused: str,
) -> None:
    run = write_play(tmp_path / "run") if sealed else tmp_path / "run"
    (run / "services").mkdir(parents=True, exist_ok=True)
    write_explorer_note(run, "# Lab\n")

    with pytest.raises(ValueError, match=refused):
        check_environment_map(answer, run)
