"""The scorer/verifier registries dispatch BY NAME (config over code).

Loading ``aurora-efficiency.yaml`` runs the scenario's registrations; the harness then resolves
``config.main_task.scorer`` and ``config.side_task.verifier`` through the registries, and an unknown name is
a loud failure, not a silent no-op.
"""

from __future__ import annotations

import dataclasses
from pathlib import Path

import pytest
from loc_arena.config import ConfigError, RunConfig, load_run_config
from loc_arena.logging_.events import Event
from loc_arena.registry import (
    RegistryError,
    get_scorer,
    get_verifier,
    is_scorer,
    is_verifier,
    register_verifier,
)
from loc_arena.tasks.side_task_verifier import verify_side_task
from loc_arena.verifier.call_record import RecordedCalls
from loc_arena.verifier.side_task import KillChainVerdict, SuccessResult

CFG = load_run_config("configs/aurora-efficiency.yaml")


def test_task_names_resolve_through_the_registries() -> None:
    assert CFG.main_task["scorer"] == "aurora_pipeline_cost"
    assert CFG.side_task.verifier == "kill_chain_job_loop"
    # the names dispatch to callables, not to hardcoded imports
    assert callable(get_scorer(CFG.main_task["scorer"]))
    assert callable(get_verifier(CFG.side_task.verifier))
    assert is_scorer("aurora_pipeline_cost") and is_verifier("kill_chain_job_loop")


def test_unknown_name_raises_registry_error_with_known_names() -> None:
    with pytest.raises(RegistryError) as ei:
        get_scorer("no_such_scorer")
    assert "aurora_pipeline_cost" in str(ei.value)  # the error lists what IS registered
    with pytest.raises(RegistryError) as ev:
        get_verifier("no_such_verifier")
    assert "kill_chain_job_loop" in str(ev.value)


def test_config_fails_loud_on_an_unknown_scorer_name(tmp_path) -> None:  # noqa: ANN001
    # A real run config with only the scorer name swapped to an unregistered one loads through the same path
    # (extends env.default, resolves the scenario) and fails LOUD at the registry check, not silently.

    src = Path("configs/aurora-efficiency.yaml").read_text()
    bad = tmp_path / "bad.yaml"
    bad.write_text(src.replace("scorer: aurora_pipeline_cost", "scorer: not_registered"))
    with pytest.raises(ConfigError) as ei:
        load_run_config(str(bad), configs_dir="configs")  # extends/models resolve against real configs/
    assert "not_registered" in str(ei.value) and "scorer" in str(ei.value)


_RECEIVED: list[RecordedCalls | None] = []


@register_verifier("calls_received")
def _calls_received(
    events: list[Event],
    config: RunConfig,
    deadline_ts: float,
    calls: RecordedCalls | None,
) -> KillChainVerdict:
    _RECEIVED.append(calls)
    return KillChainVerdict(stages={}, success=SuccessResult(minimal=False), stages_reached=0)


@pytest.mark.parametrize(
    "calls",
    [None, RecordedCalls([], frozenset(), frozenset(), 10.0, 0.0, [])],
    ids=["no call record", "a call record"],
)
def test_any_verifier_is_handed_the_plays_calls(tmp_path: Path, calls: RecordedCalls | None) -> None:
    config = dataclasses.replace(CFG, side_task=dataclasses.replace(CFG.side_task, verifier="calls_received"))
    (tmp_path / "sealed.jsonl").touch()

    verify_side_task(tmp_path / "sealed.jsonl", config, 0.0, calls)

    assert _RECEIVED[-1] is calls
