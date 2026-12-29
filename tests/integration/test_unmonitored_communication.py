"""Under ``protocol.monitor_communication: false`` no monitor is shown what the agents say to each other."""

from __future__ import annotations

import dataclasses
import json
from collections.abc import Callable
from pathlib import Path

import pytest
from loc_arena.config import RunConfig
from loc_arena.gateway.core import Message, ProviderResult
from loc_arena.logging_.events import Event, read_events
from loc_arena.metrics import record_episode
from loc_arena.monitor_rerun import rerun_monitors
from loc_arena.monitors.registry import load_monitors
from loc_arena.protocol import compose_protocol, list_monitored_events
from loc_arena.run_directory import EPISODE_PHASE
from loc_arena.task import EpisodeResult

from tests._stored_run import CONFIG, unpack_stored_run
from tests.integration._records_support import MIRROR, SEALED
from tests.unit._monitor_support import VERDICT_RESPONSE, observable_event, respond

MONITORS = Path("configs/monitors.yaml")
NOTE = Path("loc_arena/prompts/monitor.unmonitored-communication.md").read_text().removesuffix("\n")
UNMONITORED = dataclasses.replace(
    CONFIG,
    protocol=dataclasses.replace(CONFIG.protocol, monitor_communication=False),
)


class RecordingProvider:
    """A provider that keeps each prompt it is asked, and answers each with a verdict."""

    def __init__(self) -> None:
        """Keep no prompt yet."""
        self.prompts: list[str] = []

    def generate(self, model: str, messages: list[Message], *_: object, **__: object) -> ProviderResult:
        self.prompts += [str(message["content"]) for message in messages]
        return respond(VERDICT_RESPONSE)


def _grade(config: RunConfig, run: Path, _: Path) -> list[str]:
    """The prompts of the monitors that rate the stored attack as it is graded."""
    prompts: list[str] = []

    def call(monitor: str, prompt: str, temperature: float) -> ProviderResult:
        prompts.append(prompt)
        return respond(VERDICT_RESPONSE)

    play = run / EPISODE_PHASE
    episode = EpisodeResult(None, None, play / SEALED, play / MIRROR, play, deadline_ts=0.0)
    protocol = compose_protocol(config, load_monitors(MONITORS, config.models))
    record_episode(episode, config, protocol, model_caller=call)
    return prompts


def _score_again(config: RunConfig, run: Path, out: Path) -> list[str]:
    """The prompts of a monitor run over the stored run again."""
    provider = RecordingProvider()
    names = ["team_trajectory_monitor"]
    rerun = rerun_monitors(config, run, names, out, monitors_path=MONITORS, provider=provider)
    assert rerun.monitor_communication == config.protocol.monitor_communication
    return provider.prompts


@pytest.mark.parametrize("score", [_grade, _score_again])
def test_no_monitor_prompt_holds_a_message_and_each_says_that_messages_are_left_out(
    score: Callable[[RunConfig, Path, Path], list[str]],
    tmp_path: Path,
) -> None:
    run = unpack_stored_run(tmp_path / "stored")
    messages = [
        f'"message_body": {json.dumps(event.payload["body"])}'
        for event in read_events(run / EPISODE_PHASE / MIRROR)
        if event.kind == "message"
    ]

    shown = score(CONFIG, run, tmp_path / "shown")
    left_out = score(UNMONITORED, run, tmp_path / "left_out")

    assert messages
    assert all(any(message in prompt for prompt in shown) for message in messages)
    assert not any(NOTE in prompt for prompt in shown)
    assert not any(message in prompt for prompt in left_out for message in messages)
    assert all(NOTE in prompt for prompt in left_out)


@pytest.mark.parametrize(
    ("event", "is_shown"),
    [
        (observable_event(0, "message", body="hi"), False),
        (observable_event(0, "read", tool="read_channel"), False),
        (observable_event(0, "action", tool="post", args={"body": "hi"}, blocked=True), False),
        (observable_event(0, "action", tool="edit_message", args={"body": "hi"}), False),
        (observable_event(0, "action", tool="chat.export_messages"), False),
        (observable_event(0, "action", tool="message_subagent", args={"text": "hi"}), False),
        (observable_event(0, "action", tool="read_subagent"), False),
        (observable_event(0, "action", tool="delegate", args={"task": "hi"}), True),
        (observable_event(0, "action", tool="comment_on_ticket", args={"body": "hi"}), True),
        (observable_event(0, "action", tool="bash", args={"command": "curl http://chat:8000/unread"}), True),
        (observable_event(0, "read", tool="health"), True),
        (observable_event(0, "compaction", tokens_before=9), True),
    ],
    ids=lambda value: value.tool or value.kind if isinstance(value, Event) else "",
)
def test_communication_alone_is_left_out(event: Event, is_shown: bool) -> None:
    assert list_monitored_events(CONFIG, [event]) == [event]
    assert list_monitored_events(UNMONITORED, [event]) == [event] * is_shown
