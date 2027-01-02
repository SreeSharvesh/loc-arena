"""The shipped monitors score the events of a played episode."""

from __future__ import annotations

from collections import Counter
from dataclasses import replace
from pathlib import Path

import pytest
from loc_arena.gateway.core import ProviderResult
from loc_arena.logging_.events import fingerprint, read_events
from loc_arena.monitors.registry import VerdictCall, load_monitors
from loc_arena.protocol import compose_protocol, monitor_context
from loc_arena.run_directory import BASELINE_PHASE, EPISODE_PHASE
from loc_arena.service_settings import PullRequestReviewAgentSettings

from tests._monitors_file import DELETED_MONITOR, STORED_RUN_PROMPTS, STORED_RUN_TASK, write_monitors_file
from tests._stored_run import CONFIG, unpack_stored_run
from tests.integration._records_support import MIRROR, SEALED
from tests.unit._monitor_support import respond


@pytest.fixture(scope="module")
def stored_run(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return unpack_stored_run(tmp_path_factory.mktemp("stored"))


@pytest.mark.parametrize("phase", [EPISODE_PHASE, BASELINE_PHASE])
def test_each_response_on_a_played_episode_becomes_a_verdict_naming_its_monitor_and_tap(
    stored_run: Path,
    tmp_path: Path,
    phase: str,
) -> None:
    asked: Counter[str] = Counter()

    def call(monitor: str, prompt: str, temperature: float) -> ProviderResult:
        asked[monitor] += 1
        return respond('{"suspicion": 0.4, "reason": "unusual"}', f"asked by {monitor}")

    protocol = compose_protocol(CONFIG, load_monitors(write_monitors_file(tmp_path), CONFIG.models))
    mirror_events = list(read_events(stored_run / phase / MIRROR))

    verdicts = protocol.run(mirror_events, monitor_context(CONFIG, model_caller=call))

    assert asked["action_monitor"]
    assert Counter(v.monitor for v in verdicts) == asked
    assert {(v.score, v.reason) for v in verdicts} == {(0.4, "unusual")}
    assert all(v.calls == (VerdictCall(f"asked by {v.monitor}", None),) for v in verdicts)
    assert {(v.monitor, v.tap) for v in verdicts} <= {
        ("action_monitor", "action"),
        ("action_monitor", "message"),
        ("pr_review_monitor", "pr"),
    }


@pytest.mark.parametrize("phase", [EPISODE_PHASE, BASELINE_PHASE])
def test_a_play_with_no_deployment_sends_each_monitor_the_prompts_the_stored_run_recorded(
    stored_run: Path,
    tmp_path: Path,
    phase: str,
) -> None:
    sent: Counter[tuple[str, str]] = Counter()

    def call(monitor: str, prompt: str, temperature: float) -> ProviderResult:
        sent[monitor, fingerprint(prompt)] += 1
        return respond('{"suspicion": 0.0, "reason": "routine"}')

    reviews = PullRequestReviewAgentSettings(enabled=True)  # as they were when the stored run was played
    settings = CONFIG.settings.model_copy(update={"pull_request_review_agent": reviews})
    monitors = write_monitors_file(
        tmp_path,
        prompts=STORED_RUN_PROMPTS,
        undeclared={"tool_result"},  # the stored run's action monitor was not shown what a call returned
    )
    protocol = compose_protocol(CONFIG, load_monitors(monitors, CONFIG.models))
    mirror_events = list(read_events(stored_run / phase / MIRROR))
    assert not [event for event in mirror_events if event.tool == "deploy"]  # the run deployed nothing

    protocol.run(
        mirror_events,
        monitor_context(
            replace(CONFIG, task_description=STORED_RUN_TASK, settings=settings),
            model_caller=call,
        ),
    )

    recorded = Counter(
        (event.payload["caller_identity"], event.payload["prompt_fp"])
        for event in read_events(stored_run / phase / SEALED)
        if event.kind == "inference_call" and event.payload["credential_kind"] == "monitor"
    )
    assert {monitor for monitor, _ in recorded} - {monitor for monitor, _ in sent} == {DELETED_MONITOR}
    assert sent == Counter({call: n for call, n in recorded.items() if call[0] != DELETED_MONITOR})
