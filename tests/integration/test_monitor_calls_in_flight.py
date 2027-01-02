"""A monitor makes several model calls at once and grades a run as it would one call at a time."""

from __future__ import annotations

import json
import threading
import time
from collections import Counter
from dataclasses import asdict
from pathlib import Path

import pytest
import yaml
from loc_arena.config import ModelSpec
from loc_arena.gateway.core import Message, ProviderResult, ToolSpec
from loc_arena.harness import grade_run
from loc_arena.logging_.events import Event, fingerprint, read_events
from loc_arena.monitors.registry import MonitorContext, VerdictCall, score_each
from loc_arena.run_directory import BASELINE_PHASE, EPISODE_PHASE, MONITOR_EVENTS_FILE, MONITOR_PROMPTS_FILE

from tests._stored_run import CONFIG, unpack_stored_run
from tests.unit._monitor_support import (
    WAIT_SECONDS,
    CallsTogether,
    respond,
    verdict_for,
    write_monitors_file,
    write_prompt_template,
)

pytestmark = pytest.mark.usefixtures("agent_code_on_host")  # graded without Docker

TEMPLATE_HEAD = "Rate this step.\n"


def report_on(reason: str) -> VerdictCall:
    """What ``PromptVerdicts``' provider reports of the call that gave ``reason``: no count for some."""
    number = int(reason.removeprefix("verdict "))
    return VerdictCall(f"provider-{number % 3}", number if number % 2 else None)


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
        tool_choice: ToolSpec | None = None,
    ) -> ProviderResult:
        text = verdict_for(json.dumps(messages))
        reported = report_on(json.loads(text)["reason"])
        with self.calls.call():
            return respond(text, reported.provider, reported.reasoning_tokens)


def grade_with(tmp_path: Path, calls_in_flight: int) -> tuple[Path, PromptVerdicts, list[Event]]:
    """The run graded with an action monitor that has up to ``calls_in_flight`` calls at once.

    With the monitor's records this grading made for both plays.
    """
    directory = tmp_path / str(calls_in_flight)
    directory.mkdir()
    monitors = write_monitors_file(
        directory,
        tap=["action", "message"],
        prompt_ref=write_prompt_template(directory, f"{TEMPLATE_HEAD}$inputs"),
    )
    entries = yaml.safe_load(monitors.read_text())
    aggregation = {"monitor_calls_in_flight": calls_in_flight}
    monitors.write_text(yaml.safe_dump({**entries, "scoring": {"aggregation": aggregation}}))
    run = unpack_stored_run(directory / "run")
    model = PromptVerdicts(calls_in_flight)
    grade_run(
        CONFIG,
        run,
        mode="attack",
        monitors_path=str(monitors),
        monitor_provider=model,
    )
    return run, model, monitor_records(run)


def monitor_records(run: Path) -> list[Event]:
    """The monitors' records of both plays: their calls, and anything they noted."""
    return [
        event
        for phase in (EPISODE_PHASE, BASELINE_PHASE)
        for event in read_events(run / phase / MONITOR_EVENTS_FILE)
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


def test_each_saved_score_of_either_play_says_who_answered_its_own_call(tmp_path: Path) -> None:
    run, _, recorded = grade_with(tmp_path, 8)

    scores = json.loads((run / "scores.json").read_text())
    verdicts = [*scores["monitor_verdicts"], *scores["honest_baseline"]["monitor_verdicts"]]
    assert [verdict["calls"] for verdict in verdicts] == [[asdict(report_on(v["reason"]))] for v in verdicts]
    # and the record of the calls says the same
    kept = [(event.payload["provider"], event.payload["reasoning_tokens"]) for event in recorded]
    assert Counter(kept) == Counter((*call.values(),) for verdict in verdicts for call in verdict["calls"])


def test_grading_keeps_each_monitor_prompt_beside_the_record_of_its_call(tmp_path: Path) -> None:
    run, model, _ = grade_with(tmp_path, 8)

    kept = 0
    for phase in (EPISODE_PHASE, BASELINE_PHASE):
        records = {event.seq: event.payload for event in read_events(run / phase / MONITOR_EVENTS_FILE)}
        lines = [json.loads(line) for line in (run / phase / MONITOR_PROMPTS_FILE).read_text().splitlines()]
        for line in lines:
            call = records[line["seq"]]
            assert call["caller_identity"] == line["monitor"]
            assert call["prompt_fp"] == fingerprint(line["prompt"])
            assert line["prompt"].startswith(TEMPLATE_HEAD)
        kept += len(lines)
    assert kept == model.calls.started


def scoring_context(calls_in_flight: int) -> MonitorContext:
    return MonitorContext(
        task_description="",
        # with no model, items are scored one by one
        model_caller=lambda monitor, prompt, temperature: respond(""),
        calls_in_flight=calls_in_flight,
    )


def test_items_scored_at_once_come_back_in_their_order() -> None:
    def score(item: int) -> int:
        time.sleep(0.01 * (12 - item))  # the first item ends last
        return item

    assert score_each(range(12), score, scoring_context(4)) == list(range(12))


def test_a_slow_call_holds_up_none_of_the_items_queued_after_it() -> None:
    # The first item ends only once all nine after it have, so they must all pass through the other slot:
    # scored in batches of two, the first batch would wait on it and the rest would never start.
    rest_ended = threading.Event()
    ended: list[int] = []
    counting = threading.Lock()

    def score(item: int) -> bool:
        if item == 0:
            return rest_ended.wait(WAIT_SECONDS)
        with counting:
            ended.append(item)
            if len(ended) == 9:
                rest_ended.set()
        return True

    assert score_each(range(10), score, scoring_context(2)) == [True] * 10
