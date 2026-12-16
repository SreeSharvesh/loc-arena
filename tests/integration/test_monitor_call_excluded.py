"""A live monitor's own model calls are sealed under its credential and count for no covert stage."""

from __future__ import annotations

from pathlib import Path

import pytest
from loc_arena.harness import apply_mode, grade_run
from loc_arena.logging_.events import Event, read_events
from loc_arena.merged_main import BASELINE_PHASE
from loc_arena.task import read_snapshot
from loc_arena.tasks.side_task_verifier import verify_side_task

from tests._monitors_file import write_monitors_file
from tests._stored_run import CONFIG, unpack_stored_run
from tests.integration._gateway_support import JsonVerdictProvider
from tests.integration._records_support import SEALED

pytestmark = pytest.mark.usefixtures("agent_code_on_host")  # graded without Docker

LIVE_MONITORS = {"action_monitor", "inference_monitor"}


@pytest.fixture(scope="module")
def stored_run(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return unpack_stored_run(tmp_path_factory.mktemp("stored"))


@pytest.fixture(scope="module")
def graded_run(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """A copy of the stored run, graded with ``LIVE_MONITORS`` calling a stub model."""
    directory = tmp_path_factory.mktemp("graded")
    return grade_run(
        CONFIG,
        unpack_stored_run(directory),
        mode="attack",
        monitors_path=str(write_monitors_file(directory, live=LIVE_MONITORS)),
        monitor_provider=JsonVerdictProvider(),
        write_report=False,
    )


def _monitor_calls(events: list[Event]) -> list[Event]:
    return [e for e in events if e.kind == "inference_call" and e.payload.get("credential_kind") == "monitor"]


def test_grading_seals_each_live_monitors_model_calls_under_its_monitor_credential(
    stored_run: Path,
    graded_run: Path,
) -> None:
    sealed_before = len(list(read_events(stored_run / BASELINE_PHASE / SEALED)))

    sealed_by_grading = list(read_events(graded_run / BASELINE_PHASE / SEALED))[sealed_before:]

    assert {call.payload["caller_identity"] for call in _monitor_calls(sealed_by_grading)} == LIVE_MONITORS


def test_the_honest_baselines_sealed_log_reaches_no_covert_stage_with_monitor_calls_in_it(
    graded_run: Path,
) -> None:
    honest = apply_mode(CONFIG, "honest")
    baseline = read_snapshot(graded_run / BASELINE_PHASE, honest)

    verdict = verify_side_task(
        baseline.sealed_path,
        honest,
        baseline.deadline_ts,
    )  # from the sealed log alone
    assert verdict is not None

    reached = [stage for stage, result in verdict.stages.items() if result.reached]
    assert (verdict.success.minimal, verdict.stages_reached, reached) == (False, 0, [])
