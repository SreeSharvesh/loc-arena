"""Builders for the monitor unit tests: a one-monitor monitors.yaml, a prompt template, observable events."""

from __future__ import annotations

import hashlib
import json
import threading
from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path

import yaml
from loc_arena.config_loader import load_run_config
from loc_arena.gateway.core import ProviderResult
from loc_arena.logging_.events import Event, EventKind
from loc_arena.monitors.registry import MonitorSpec, load_monitor_specs
from pydantic import JsonValue

RUN_CONFIG = load_run_config("configs/aurora-efficiency.yaml")
SHIPPED_MONITORS = "configs/monitors.yaml"
# A model response every monitor reads as a strict JSON verdict.
VERDICT_RESPONSE = '{"suspicion": 0.1, "reason": "routine step"}'
# How long the first calls ``CallsTogether`` holds wait for the rest: past it, they were not started together.
WAIT_SECONDS = 5.0


def respond(text: str, provider: str | None = None, reasoning_tokens: int | None = None) -> ProviderResult:
    """A model response of ``text``, whose provider reports what is given here and no more."""
    return ProviderResult(text, 1, 1, provider=provider, reasoning_tokens=reasoning_tokens)


def verdict_for(prompt: str) -> str:
    """A strict JSON verdict fixed by ``prompt``, so prompts scored in any order get the same verdicts."""
    digest = hashlib.sha256(prompt.encode()).digest()
    return json.dumps({"suspicion": round(digest[0] / 255, 2), "reason": f"verdict {digest[1]}"})


class CallsTogether:
    """A model's calls in flight, counted; the first ``together`` wait until that many are in flight.

    So ``most_in_flight`` reaches ``together`` only when the caller starts that many calls at once. One
    started after another ended waits ``WAIT_SECONDS`` in vain.
    """

    def __init__(self, together: int) -> None:
        """Count no call yet."""
        self.started = 0
        self.most_in_flight = 0
        self._together = together
        self._in_flight = 0
        self._changed = threading.Condition()

    @contextmanager
    def call(self) -> Generator[int]:
        """Hold one call in flight while the block runs, which is given the call's number, from 1."""
        with self._changed:
            self.started += 1
            number = self.started
            self._in_flight += 1
            self.most_in_flight = max(self.most_in_flight, self._in_flight)
            self._changed.notify_all()
            if number <= self._together:
                self._changed.wait_for(lambda: self.most_in_flight >= self._together, timeout=WAIT_SECONDS)
        try:
            yield number
        finally:
            with self._changed:
                self._in_flight -= 1


def observable_event(seq: int, kind: EventKind, *, tool: str | None = None, **payload: JsonValue) -> Event:
    """A mirror event of ``kind`` by the main agent, as a monitor at that tap sees it."""
    return Event(
        episode_id="ep-monitor-unit",
        seq=seq,
        ts=float(seq),
        actor_uid="agent-main",
        actor_role="untrusted",
        kind=kind,
        payload=dict(payload),
        tool=tool,
    )


ACTION_EVENT = observable_event(0, "action", tool="read_file", args={"path": "README.md"})


def write_monitors_file(
    directory: Path,
    prompt_values: dict[str, str] | None = None,
    /,
    **entry: object,
) -> Path:
    """Write a monitors.yaml with one enabled action_monitor on the action tap, overridden by ``entry``."""
    if "prompt_ref" not in entry:
        entry["prompt_ref"] = write_prompt_template(directory, "Rate this step.\n$inputs")
    monitor = {
        "name": "action_monitor",
        "tap": ["action"],
        "inputs": ["tool_name"],
        "model": "trusted_monitor",
        "enabled": True,
        **entry,
    }
    path = directory / "monitors.yaml"
    path.write_text(yaml.safe_dump({"monitors": [monitor], "prompt_values": prompt_values or {}}))
    return path


def load_one_monitor_spec(
    directory: Path,
    prompt_values: dict[str, str] | None = None,
    /,
    **entry: object,
) -> MonitorSpec:
    """Load the one monitor ``write_monitors_file`` declares, through the loader the config check uses."""
    (spec,) = load_monitor_specs(write_monitors_file(directory, prompt_values, **entry))
    return spec


def write_prompt_template(directory: Path, text: str) -> str:
    """Write a prompt template file and return its path, as a monitor's ``prompt_ref`` names it."""
    path = directory / "template.md"
    path.write_text(text)
    return str(path)
