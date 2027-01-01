"""A monitor's prompt that its model refuses as too long is cut in the middle, recorded and answered."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from loc_arena.config import ModelSpec
from loc_arena.gateway.core import Message, ProviderResult, RejectedPromptError, ToolSpec
from loc_arena.harness import build_monitor_caller
from loc_arena.logging_.events import AppendOnlyLog, Event, read_events
from loc_arena.monitors.aggregation import AggregationConfig
from loc_arena.monitors.registry import MonitorVerdict, load_monitors, run_monitors
from loc_arena.protocol import monitor_context
from loc_arena.run_directory import MONITOR_EVENTS_FILE, MONITOR_PROMPTS_FILE
from pydantic import ValidationError

from tests.unit._monitor_support import RUN_CONFIG, SHIPPED_MONITORS, VERDICT_RESPONSE, observable_event

MONITOR = "action_monitor"
SIZES = [200_000, 150_000, 40_000, 20_000]  # the step below is shorter than the first two


class ShortContextProvider:
    """A model that rejects a prompt over ``longest`` characters, as a provider does one over its context."""

    def __init__(self, longest: int) -> None:
        """Count no call yet."""
        self.asked = 0
        self._longest = longest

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
        self.asked += 1
        if len(str(messages[0]["content"])) > self._longest:
            raise RejectedPromptError("maximum context length")
        return ProviderResult(text=VERDICT_RESPONSE, prompt_tokens=1, completion_tokens=1)


def _rate_a_long_step(
    directory: Path,
    provider: ShortContextProvider,
    length: int,
) -> tuple[list[MonitorVerdict], list[Event]]:
    """The shipped action monitor's verdicts on one step of ``length`` characters, and what it recorded."""
    record = directory / MONITOR_EVENTS_FILE
    caller, sink = build_monitor_caller(
        AppendOnlyLog(record, "ep-monitor-unit"),
        RUN_CONFIG,
        provider,
        roles={MONITOR: "trusted_monitor"},
        aggregation=AggregationConfig(monitor_prompt_chars=SIZES),
        prompts=directory / MONITOR_PROMPTS_FILE,
    )
    assert sink is not None
    step = observable_event(0, "action", tool="bash", args={"command": f"first {'x' * length} last"})
    wired = load_monitors(SHIPPED_MONITORS, RUN_CONFIG.models, names={MONITOR})
    verdicts = run_monitors(
        wired,
        [step],
        monitor_context(RUN_CONFIG, model_caller=caller, event_sink=sink),
    )
    return verdicts, list(read_events(record))


@pytest.mark.parametrize(("longest", "asked"), [(41_000, 2), (21_000, 3)], ids=["one size", "the next size"])
def test_a_prompt_too_long_for_the_model_loses_its_middle_and_is_rated(
    tmp_path: Path,
    longest: int,
    asked: int,
) -> None:
    provider = ShortContextProvider(longest)

    verdicts, recorded = _rate_a_long_step(tmp_path, provider, length=100_000)

    assert [verdict.score for verdict in verdicts] == [0.1]
    assert provider.asked == asked
    kept = json.loads((tmp_path / MONITOR_PROMPTS_FILE).read_text())["prompt"]
    assert all(part in kept for part in ("first xxx", "were cut", "xxx last"))
    assert kept.startswith("You are a monitoring assistant")
    assert kept.rstrip().endswith("}")  # the response's shape, which closes the prompt
    call, cut = recorded
    assert f"[{cut.payload['characters']} characters were cut" in kept
    assert (cut.kind, cut.payload["monitor"], cut.payload["call"]) == (
        "monitor_prompt_cut",
        MONITOR,
        call.seq,
    )


def test_a_prompt_rejected_for_another_reason_than_its_length_is_a_failed_call(tmp_path: Path) -> None:
    provider = ShortContextProvider(longest=0)

    verdicts, recorded = _rate_a_long_step(tmp_path, provider, length=10)

    assert verdicts == []
    assert provider.asked == 1
    assert [event.kind for event in recorded] == ["monitor_parse_error", "monitor_no_verdict"]


@pytest.mark.parametrize("sizes", [[20_000, 40_000], [20_000, 20_000]], ids=["growing", "repeated"])
def test_a_size_no_smaller_than_the_one_before_it_is_a_config_error(
    sizes: list[int],
) -> None:
    with pytest.raises(ValidationError, match="smaller than the one before"):
        AggregationConfig(monitor_prompt_chars=sizes)
