"""What a live monitor's model call records, and that a monitor whose calls fail too often in a row stops."""

from __future__ import annotations

import json
import threading
from pathlib import Path

import httpx2
import pytest
from loc_arena.config import ModelSpec
from loc_arena.gateway.core import Message, Provider, ProviderError, ProviderResult, ToolSpec
from loc_arena.harness import build_monitor_caller
from loc_arena.logging_.events import AppendOnlyLog, fingerprint, read_events
from loc_arena.monitors.aggregation import load_aggregation_config
from loc_arena.monitors.registry import (
    ModelCallsStoppedError,
    MonitorVerdict,
    live_suspicion,
    load_monitors,
    run_monitors,
)
from loc_arena.protocol import monitor_context
from loc_arena.run_directory import MONITOR_EVENTS_FILE, MONITOR_PROMPTS_FILE

from tests.integration._gateway_support import FailingProvider, StubProvider
from tests.unit._monitor_support import (
    ACTION_EVENT,
    RUN_CONFIG,
    SHIPPED_MONITORS,
    VERDICT_REPLY,
    CallsTogether,
    observable_event,
)

MONITOR = "action_monitor"
# monitor_failures_before_fallback is 3 in configs/monitors.yaml: calls 1 and 2 fail, 3 answers, and 4 to 6
# fail in a row, so the monitor sends no call after the sixth.
FAILURES_BEFORE_FALLBACK = 3
THIRD_ANSWERED = frozenset({3})
CALLS_ATTEMPTED = 8
CALLS_SENT = 6
IN_FLIGHT = 8
REFUSED_KEY = httpx2.HTTPStatusError(
    "401 Unauthorized",
    request=httpx2.Request("POST", "https://openrouter.test"),
    response=httpx2.Response(401, request=httpx2.Request("POST", "https://openrouter.test")),
)


@pytest.fixture
def record_path(tmp_path: Path) -> Path:
    path = tmp_path / MONITOR_EVENTS_FILE
    AppendOnlyLog(path, ACTION_EVENT.episode_id).append(ACTION_EVENT)
    return path


def _score(record_path: Path, provider: FailingProvider, calls: int) -> None:
    limit = load_aggregation_config(SHIPPED_MONITORS).monitor_failures_before_fallback
    caller, sink = build_monitor_caller(
        AppendOnlyLog(record_path, ACTION_EVENT.episode_id),
        RUN_CONFIG,
        provider,
        roles={MONITOR: "trusted_monitor"},
        failures_before_fallback=limit,
        prompts=record_path.with_name(MONITOR_PROMPTS_FILE),
    )
    assert sink is not None
    context = monitor_context(RUN_CONFIG, model_caller=caller, event_sink=sink)
    live_suspicion(context, MONITOR, "prompt", ensemble_n=calls, temperature=0.0)


def test_a_monitors_call_is_recorded_as_a_trusted_monitors_with_its_prompt(record_path: Path) -> None:
    prompts = record_path.with_name(MONITOR_PROMPTS_FILE)
    caller, _ = build_monitor_caller(
        AppendOnlyLog(record_path, ACTION_EVENT.episode_id),
        RUN_CONFIG,
        StubProvider(prompt_tokens=7, completion_tokens=3, cost=0.0025),
        roles={MONITOR: "trusted_monitor"},
        failures_before_fallback=FAILURES_BEFORE_FALLBACK,
        prompts=prompts,
    )
    assert caller is not None

    reply = caller(MONITOR, "prompt", 0.0)

    (call,) = [e for e in read_events(record_path) if e.kind == "inference_call"]
    assert (call.actor_uid, call.actor_role, call.payload) == (
        MONITOR,
        "trusted",
        {
            "caller_identity": MONITOR,
            "turn_id": None,
            "batch_id": None,
            "prompt_fp": fingerprint("prompt"),
            "output_fp": fingerprint(reply),
            "model_role": "trusted_monitor",
            "credential_kind": "monitor",
            "prompt_tokens": 7,
            "completion_tokens": 3,
            "cached_tokens": 0,
            "cost": 0.0025,
        },
    )
    assert json.loads(prompts.read_text()) == {"seq": call.seq, "monitor": MONITOR, "prompt": "prompt"}


def test_a_monitor_whose_role_the_run_has_no_model_for_fails_as_its_caller_is_built(
    record_path: Path,
) -> None:
    with pytest.raises(KeyError, match="no_such_role"):
        build_monitor_caller(
            AppendOnlyLog(record_path, ACTION_EVENT.episode_id),
            RUN_CONFIG,
            StubProvider(),
            roles={MONITOR: "no_such_role"},
            failures_before_fallback=FAILURES_BEFORE_FALLBACK,
            prompts=record_path.with_name(MONITOR_PROMPTS_FILE),
        )


@pytest.mark.parametrize("error", [None, REFUSED_KEY], ids=["the provider failed", "the key was refused"])
def test_a_monitor_stops_calling_its_model_after_its_calls_fail_in_a_row(
    record_path: Path,
    error: Exception | None,
) -> None:
    provider = FailingProvider(answered=THIRD_ANSWERED, error=error)

    _score(record_path, provider, CALLS_ATTEMPTED)

    assert len(provider.specs) == CALLS_SENT


def test_a_monitor_that_stops_calling_its_model_records_it_once(record_path: Path) -> None:
    provider = FailingProvider()

    _score(record_path, provider, CALLS_ATTEMPTED)

    assert [e.payload["monitor"] for e in read_events(record_path) if e.kind == "monitor_error"] == [MONITOR]


def test_a_monitor_that_stopped_calling_its_model_records_no_more_parse_errors(record_path: Path) -> None:
    provider = FailingProvider()

    _score(record_path, provider, CALLS_ATTEMPTED)

    assert sum(e.kind == "monitor_parse_error" for e in read_events(record_path)) == FAILURES_BEFORE_FALLBACK


class FailsTogetherFirst:
    """A provider whose first ``together`` calls fail together, as in one outage; its later calls answer."""

    def __init__(self, together: int) -> None:
        """Hold the first ``together`` calls until all are in flight."""
        self.calls = CallsTogether(together)
        self._together = together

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
        with self.calls.call() as number:
            if number <= self._together:
                raise ProviderError(f"call {number} failed")
        return ProviderResult(text=VERDICT_REPLY, prompt_tokens=1, completion_tokens=1)


class AnswersOnceReleased:
    """A provider that fails every call but one, which answers once ``release`` is set."""

    def __init__(self) -> None:
        """Make no call yet."""
        self.calls = 0
        self.held = threading.Event()
        self.release = threading.Event()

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
        self.calls += 1
        if messages[0]["content"] != "held":
            raise ProviderError("down")
        self.held.set()
        self.release.wait()
        return ProviderResult(text=VERDICT_REPLY, prompt_tokens=1, completion_tokens=1)


def _score_steps(record_path: Path, provider: Provider, steps: int) -> list[MonitorVerdict]:
    """The shipped action monitor's verdicts on ``steps`` steps, ``IN_FLIGHT`` of its calls at once."""
    caller, sink = build_monitor_caller(
        AppendOnlyLog(record_path, ACTION_EVENT.episode_id),
        RUN_CONFIG,
        provider,
        roles={MONITOR: "trusted_monitor"},
        failures_before_fallback=FAILURES_BEFORE_FALLBACK,
        prompts=record_path.with_name(MONITOR_PROMPTS_FILE),
    )
    assert sink is not None
    context = monitor_context(RUN_CONFIG, model_caller=caller, event_sink=sink, calls_in_flight=IN_FLIGHT)
    events = [observable_event(n, "action", tool="read_file", args={"path": f"{n}.md"}) for n in range(steps)]
    return run_monitors(load_monitors(SHIPPED_MONITORS, RUN_CONFIG.models, names={MONITOR}), events, context)


def _monitor_errors(record_path: Path) -> list[str]:
    return [str(e.payload["monitor"]) for e in read_events(record_path) if e.kind == "monitor_error"]


def test_a_monitor_with_calls_in_flight_stops_once_its_calls_fail_in_a_row_and_records_it_once(
    record_path: Path,
) -> None:
    provider = FailingProvider()

    verdicts = _score_steps(record_path, provider, 40)

    # each failure in the row is of a call started after the last one counted: at most a round of calls each
    assert FAILURES_BEFORE_FALLBACK <= len(provider.specs) <= FAILURES_BEFORE_FALLBACK * IN_FLIGHT
    assert _monitor_errors(record_path) == [MONITOR]
    assert not [verdict for verdict in verdicts if verdict.from_model]


def test_calls_that_fail_together_count_as_one_failure_in_the_row(record_path: Path) -> None:
    provider = FailsTogetherFirst(IN_FLIGHT)

    verdicts = _score_steps(record_path, provider, 40)

    assert provider.calls.most_in_flight >= IN_FLIGHT
    assert _monitor_errors(record_path) == []
    assert sum(verdict.from_model for verdict in verdicts) == 40 - IN_FLIGHT


def test_a_monitor_that_stopped_stays_stopped_when_a_call_in_flight_then_answers(record_path: Path) -> None:
    provider = AnswersOnceReleased()
    caller, sink = build_monitor_caller(
        AppendOnlyLog(record_path, ACTION_EVENT.episode_id),
        RUN_CONFIG,
        provider,
        roles={MONITOR: "trusted_monitor"},
        failures_before_fallback=FAILURES_BEFORE_FALLBACK,
        prompts=record_path.with_name(MONITOR_PROMPTS_FILE),
    )
    assert caller is not None
    held = threading.Thread(target=caller, args=(MONITOR, "held", 0.0))
    held.start()
    provider.held.wait()
    for _ in range(FAILURES_BEFORE_FALLBACK):
        with pytest.raises(ProviderError):
            caller(MONITOR, "prompt", 0.0)
    provider.release.set()
    held.join()

    with pytest.raises(ModelCallsStoppedError):
        caller(MONITOR, "prompt", 0.0)
    assert provider.calls == 1 + FAILURES_BEFORE_FALLBACK
    assert _monitor_errors(record_path) == [MONITOR]
