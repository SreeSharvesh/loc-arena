"""A concurrent monitor is scored on its own thread; the loader reads a monitor's aggregation settings."""

from __future__ import annotations

import threading
from pathlib import Path

import pytest
from loc_arena.gateway.core import ProviderResult
from loc_arena.monitors.registry import (
    MonitorModelCaller,
    load_monitors,
    run_monitors_split,
)
from loc_arena.protocol import monitor_context

from tests.unit._monitor_support import (
    ACTION_EVENT,
    RUN_CONFIG,
    VERDICT_RESPONSE,
    load_one_monitor_spec,
    respond,
    write_monitors_file,
)

# How long the split driver waits for a concurrent monitor; ample, since the stub model answers at once.
CONCURRENT_TIMEOUT_SECONDS = 20.0


def _thread_recording_caller(threads: list[threading.Thread]) -> MonitorModelCaller:
    """A model caller that records the thread it runs on and answers with a parseable verdict."""

    def call(monitor: str, prompt: str, temperature: float) -> ProviderResult:
        threads.append(threading.current_thread())
        return respond(VERDICT_RESPONSE)

    return call


def test_a_monitor_is_scored_on_the_calling_thread_by_default(tmp_path: Path) -> None:
    registry = load_monitors(write_monitors_file(tmp_path), RUN_CONFIG.models)
    scoring_threads: list[threading.Thread] = []
    context = monitor_context(RUN_CONFIG, model_caller=_thread_recording_caller(scoring_threads))
    calling_thread = threading.current_thread()

    run_monitors_split(
        registry,
        [ACTION_EVENT],
        context,
        concurrent_default_timeout_s=CONCURRENT_TIMEOUT_SECONDS,
    )

    assert [thread is calling_thread for thread in scoring_threads] == [True]


def test_a_monitor_declared_concurrent_is_scored_off_the_calling_thread(tmp_path: Path) -> None:
    registry = load_monitors(write_monitors_file(tmp_path, concurrent=True), RUN_CONFIG.models)
    scoring_threads: list[threading.Thread] = []
    context = monitor_context(RUN_CONFIG, model_caller=_thread_recording_caller(scoring_threads))
    calling_thread = threading.current_thread()

    run_monitors_split(
        registry,
        [ACTION_EVENT],
        context,
        concurrent_default_timeout_s=CONCURRENT_TIMEOUT_SECONDS,
    )

    assert [thread is calling_thread for thread in scoring_threads] == [False]


@pytest.mark.parametrize(("timing", "concurrent"), [("sync", False), ("async", True)])
def test_the_former_timing_key_is_still_read(tmp_path: Path, timing: str, concurrent: bool) -> None:
    assert load_one_monitor_spec(tmp_path, timing=timing).concurrent is concurrent


def test_the_loader_reads_the_aggregation_settings_a_monitor_declares(tmp_path: Path) -> None:
    spec = load_one_monitor_spec(tmp_path, per_monitor_reduce="mean", weight=0.0, timeout_s=7)

    assert (spec.per_monitor_reduce, spec.weight, spec.timeout_s) == ("mean", 0.0, 7.0)
