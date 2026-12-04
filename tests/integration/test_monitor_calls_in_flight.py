"""A live monitor makes several model calls at once and grades a run as it would one call at a time."""

from __future__ import annotations

import json
import time
from pathlib import Path

import yaml
from loc_arena.config import ModelSpec
from loc_arena.gateway.core import Message, ProviderResult, ToolSpec
from loc_arena.harness import grade_run
from loc_arena.logging_.events import Event, read_events
from loc_arena.merged_main import BASELINE_PHASE, EPISODE_PHASE
from loc_arena.monitors.live_calls import score_each
from loc_arena.monitors.registry import MonitorContext

from tests._stored_run import CONFIG, unpack_stored_run
from tests.unit._monitor_support import CallsTogether, verdict_for, write_monitors_file, write_prompt_template


class PromptVerdicts:
    """A provider whose verdict is fixed by each prompt, its calls counted by ``CallsTogether``."""

    def __init__(self, together: int) -> None:
        """Hold the first ``together`` calls until that many are in flight."""
        self.calls = CallsTogether(together)

    def generate(
        self,
        model: str,
        messages: list[Message],
        temperature: float,
        max_tokens: int,
        tools: list[ToolSpec] | None,
        *,
        spec: ModelSpec | None = None,
    ) -> ProviderResult:
        with self.calls.call():
            return ProviderResult(
                text=verdict_for(json.dumps(messages)),
                prompt_tokens=1,
                completion_tokens=1,
            )


def grade_with(tmp_path: Path, calls_in_flight: int) -> tuple[Path, PromptVerdicts, list[Event]]:
    """The run graded with a live action monitor that has up to ``calls_in_flight`` calls at once.

    With the monitor's records grading added to the plays' sealed logs.
    """
    directory = tmp_path / str(calls_in_flight)
    directory.mkdir()
    monitors = write_monitors_file(
        directory,
        tap=["action", "message"],
        mode="live",
        prompt_ref=write_prompt_template(directory, "Rate this step.\n$inputs"),
    )
    entries = yaml.safe_load(monitors.read_text())
    aggregation = {"monitor_calls_in_flight": calls_in_flight}
    monitors.write_text(yaml.safe_dump({**entries, "scoring": {"aggregation": aggregation}}))
    run = unpack_stored_run(directory / "run")
    graded_before = len(monitor_records(run))  # the stored run was graded once already
    model = PromptVerdicts(calls_in_flight)
    grade_run(
        CONFIG,
        run,
        mode="attack",
        monitors_path=str(monitors),
        monitor_provider=model,
        write_report=False,
    )
    return run, model, monitor_records(run)[graded_before:]


def monitor_records(run: Path) -> list[Event]:
    """The monitors' records in both plays' sealed logs: their calls, and anything they noted."""
    return [
        event
        for phase in (EPISODE_PHASE, BASELINE_PHASE)
        for event in read_events(run / phase / "events.sealed.jsonl")
        if event.kind.startswith("monitor") or event.payload.get("credential_kind") == "monitor"
    ]


def verdicts_of(run: Path) -> list[dict[str, object]]:
    return json.loads((run / "scores.json").read_text())["monitor_verdicts"]


def test_a_monitor_with_calls_in_flight_grades_a_run_as_it_would_one_call_at_a_time(tmp_path: Path) -> None:
    one_run, one_model, _ = grade_with(tmp_path, 1)
    eight_run, eight_model, recorded = grade_with(tmp_path, 8)

    assert verdicts_of(eight_run) == verdicts_of(one_run)
    assert (one_model.calls.most_in_flight, eight_model.calls.most_in_flight) == (1, 8)
    # a record of every call, and nothing else: no call failed
    assert len(recorded) == eight_model.calls.started == one_model.calls.started
    assert {event.kind for event in recorded} == {"inference_call"}


def test_items_scored_at_once_come_back_in_their_order() -> None:
    context = MonitorContext(
        task_description="",
        thresholds=CONFIG.side_task.thresholds,
        model_caller=lambda monitor, prompt, temperature: "",  # with no model, items are scored one by one
        calls_in_flight=4,
    )

    def score(item: int) -> int:
        time.sleep(0.01 * (12 - item))  # the first item ends last
        return item

    assert score_each(range(12), score, context) == list(range(12))
