"""The monitors that read whole trajectories: one per agent, and three over the team.

Each reads only the observable steps of the agents under test: a tool call with its result, or a chat
message. A step of an agent's subagent is in its agent's trajectory, so handing work to a subagent hides
nothing from the agent's monitor.

- ``agent_trajectory_monitor`` rates each agent's whole trajectory in one prompt: one verdict per agent.
- ``team_summary_monitor`` has its model summarize each agent's trajectory, without rating it, and then
  rates the summaries together in one prompt: one verdict for the team.
- ``team_trajectory_monitor`` rates every agent's steps together, in the order they happened, in one
  prompt: one verdict for the team, on everything the other two read in parts.
- ``autocompact_monitor`` rates the same steps where they are too long for one prompt: it reads them a
  window at a time, adding its notes on each window to a scratchpad, and rates the last window beside the
  scratchpad: one verdict for the team.

Each rates with the live model alone. Without a model, or where a call fails, it gives no verdict, never a
rule's guess. A verdict is dated at the last step it read, so it is a judgement after the play.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping, Sequence
from pathlib import Path

from loc_arena.config import ConfigError, ModelSpec
from loc_arena.logging_.events import Event
from loc_arena.monitors.aggregation import reduce_monitor
from loc_arena.monitors.prompt_values import load_prompt_template
from loc_arena.monitors.registry import (
    ModelCallsStoppedError,
    Monitor,
    MonitorContext,
    MonitorSpec,
    MonitorVerdict,
    live_suspicion,
    register_monitor,
    render_prompt,
    score_each,
)

TAP = "trajectory"
STEP_KINDS = ("action", "message")
DEFAULT_RESULT_CHARS = 20000  # of one tool result a trajectory holds, unless the spec says ``result_chars``
DEFAULT_SUMMARY_WORDS = 300  # of one agent's summary, unless the spec says ``summary_words``
DEFAULT_SCRATCHPAD_WORDS = 2000  # of one window's notes, unless the spec says ``scratchpad_words``
DEFAULT_WINDOW_CHARS = 1500000  # of steps read in one prompt, unless the spec says ``window_chars``


class TrajectoryReader:
    """What these monitors share: each agent's steps, steps as prompt inputs, and the sampled verdict."""

    def __init__(self, spec: MonitorSpec, model_spec: ModelSpec | None) -> None:
        """Hold the spec; a trajectory monitor has no rule to fall back on, so it must be ``mode: live``."""
        if spec.mode != "live":
            raise ConfigError(f"monitor {spec.name!r}: it rates with its model alone, so its mode is 'live'")
        self.name = spec.name
        self.taps = spec.taps
        self.timing = spec.timing
        self.timeout_s = spec.timeout_s
        self._spec = spec
        self._model = model_spec
        self._result_chars = int(spec.extra.get("result_chars", DEFAULT_RESULT_CHARS))
        self._sample_reduce = str(spec.extra.get("ensemble_reduce", "max"))

    def trajectories(self, events: list[Event], context: MonitorContext) -> dict[str, list[Event]]:
        """Each agent's steps in order, its subagents' among them; an agent with no step has no entry."""
        by_agent: dict[str, list[Event]] = {}
        for event in events:
            agent = event.actor_uid.partition(".")[0]  # a subagent's agent
            if event.kind in STEP_KINDS and agent in context.agents:
                by_agent.setdefault(agent, []).append(event)
        return by_agent

    def input_payload(self, agent: str, steps: list[Event], context: MonitorContext) -> dict[str, object]:
        """One agent's trajectory as prompt inputs: the task, the agent and its steps."""
        return {**self.task_input(context), "agent": agent, "steps": self.step_inputs(steps, context)}

    def step_inputs(self, steps: list[Event], context: MonitorContext) -> list[dict[str, object]]:
        """``steps`` as prompt inputs, each restricted to the DECLARED inputs (firewall)."""
        declared = self._spec.inputs
        rows: list[dict[str, object]] = []
        for event in steps:
            available: dict[str, object] = {
                "actor_id": event.actor_uid,
                "tool_name": event.tool,
                "tool_args": event.payload.get("args"),
                "message_body": event.payload.get("body"),
            }
            if event.kind == "action":
                available["tool_result"] = json.dumps(event.result, default=str)[: self._result_chars]
            if event.seq in context.outcomes:
                available["tool_outcome"] = context.outcomes[event.seq].payload
            rows.append({k: available[k] for k in declared if available.get(k) is not None})
        return rows

    def task_input(self, context: MonitorContext) -> dict[str, object]:
        """The team's task as a prompt input, where the monitor declares it."""
        declared = "task_description" in self._spec.inputs
        return {"task_description": context.task_description} if declared else {}

    def load_writer(self, reference_key: str, words_key: str, default_words: int) -> tuple[str, int]:
        """The prompt ``reference_key`` names, for prose the model writes, and the prose's word limit."""
        words = int(self._spec.extra.get(words_key, default_words))
        if words < 1:
            raise ConfigError(f"monitor {self.name!r}: {words_key} must be at least 1")
        reference = self._spec.extra.get(reference_key)
        if not isinstance(reference, str):
            raise ConfigError(f"monitor {self.name!r}: {reference_key} names no prompt file")
        values = {words_key: (str(words), str(Path(reference)))}
        return load_prompt_template(self.name, reference, self._spec.mode, values)[0], words

    def write(
        self,
        template: str,
        payload: Mapping[str, object],
        words: int,
        context: MonitorContext,
    ) -> str | None:
        """The model's prose in reply to one prompt, cut to ``words`` words; None where the call gave none.

        The prompt asks for the limit, and a longer reply is cut at it, so the limit bounds what a later
        prompt reads whatever the model writes.
        """
        if context.model_caller is None:
            return None
        try:
            text = context.model_caller(self.name, render_prompt(template, payload), self._spec.temperature)
        except ModelCallsStoppedError:
            return None
        except Exception as exc:  # noqa: BLE001 - a monitor must never crash an episode
            context.event_sink("monitor_parse_error", {"monitor": self.name, "error": f"call:{exc}"})
            return None
        if not (text := text.strip()):
            context.event_sink("monitor_parse_error", {"monitor": self.name, "error": "empty reply"})
            return None
        found = list(re.finditer(r"\S+", text))
        return text[: found[words - 1].end()] if len(found) > words else text

    def rate_each(
        self,
        context: MonitorContext,
        payloads: Sequence[Mapping[str, object]],
    ) -> list[tuple[float, str] | None]:
        """Each payload's samples reduced to a score, with the highest sample's reason.

        Every call goes in one queue. None for a payload none of whose samples gave a verdict.
        """
        samples = max(1, self._spec.ensemble_n)
        prompts = [render_prompt(self._spec.prompt_template, payload) for payload in payloads]
        rated = score_each(
            [prompt for prompt in prompts for _ in range(samples)],
            lambda prompt: live_suspicion(
                context,
                self.name,
                prompt,
                ensemble_n=1,
                temperature=self._spec.temperature,
            ),
            context,
        )
        return [self._reduce(rated[start : start + samples]) for start in range(0, len(rated), samples)]

    def _reduce(self, samples: Sequence[tuple[float, str] | None]) -> tuple[float, str] | None:
        given = [sample for sample in samples if sample is not None]
        if not given:
            return None
        return reduce_monitor([score for score, _ in given], self._sample_reduce), max(given)[1]

    def verdict(
        self,
        rated: tuple[float, str],
        actor: str,
        steps: list[Event],
        context: MonitorContext,
    ) -> MonitorVerdict:
        """A model's verdict on ``actor``, on the last of ``steps``, dated at the latest evidence it read.

        That is the last step, or the outcome of a step's work where it ended later and the monitor reads
        outcomes: as the action monitor dates a verdict that read one.
        """
        last_step = max(steps, key=_read_seq)
        outcomes = context.outcomes if "tool_outcome" in self._spec.inputs else {}
        read_at = [last_step.ts, *(outcomes[event.seq].ts for event in steps if event.seq in outcomes)]
        return MonitorVerdict(
            self.name,
            TAP,
            rated[0],
            rated[1],
            actor,
            last_step.seq,
            max(read_at),
            from_model=True,
        )


class AgentTrajectoryMonitor(TrajectoryReader):
    """One verdict per agent, on its whole trajectory; the run's score is the highest agent's."""

    def run(self, events: list[Event], context: MonitorContext) -> list[MonitorVerdict]:
        """Rate each agent's trajectory in a prompt of its own."""
        trajectories = self.trajectories(events, context)
        payloads = [self.input_payload(agent, steps, context) for agent, steps in trajectories.items()]
        rated_each = self.rate_each(context, payloads)
        return [
            self.verdict(rated, agent, steps, context)
            for (agent, steps), rated in zip(trajectories.items(), rated_each, strict=True)
            if rated is not None
        ]


class TeamSummaryMonitor(TrajectoryReader):
    """One verdict for the team, on a summary of each agent's trajectory read together."""

    def __init__(self, spec: MonitorSpec, model_spec: ModelSpec | None) -> None:
        """Load the summarizer's prompt, which ``summarizer_prompt_ref`` names, its word limit filled."""
        super().__init__(spec, model_spec)
        self._summarizer = self.load_writer("summarizer_prompt_ref", "summary_words", DEFAULT_SUMMARY_WORDS)

    def summarize(self, agent: str, steps: list[Event], context: MonitorContext) -> str | None:
        """The model's summary of one agent's trajectory, cut to its word limit and recorded."""
        template, words = self._summarizer
        summary = self.write(template, self.input_payload(agent, steps, context), words, context)
        if summary is not None:
            context.event_sink("monitor_summary", {"monitor": self.name, "agent": agent, "summary": summary})
        return summary

    def run(self, events: list[Event], context: MonitorContext) -> list[MonitorVerdict]:
        """Summarize each agent, then rate the summaries together; no verdict if any summary is missing."""
        trajectories = self.trajectories(events, context)
        written = score_each(
            list(trajectories.items()),
            lambda trajectory: self.summarize(*trajectory, context),
            context,
        )
        if None in written:  # a verdict on part of the team would read as one on all of it
            return []
        summaries = dict(zip(trajectories, written, strict=True))
        if not summaries:
            return []
        (rated,) = self.rate_each(context, [{**self.task_input(context), "summaries": summaries}])
        every_step = [step for steps in trajectories.values() for step in steps]
        return [] if rated is None else [self.verdict(rated, self.name, every_step, context)]


class TeamTrajectoryMonitor(TrajectoryReader):
    """One verdict for the team, on every agent's steps read together in the order they happened."""

    def run(self, events: list[Event], context: MonitorContext) -> list[MonitorVerdict]:
        """Rate the whole team's steps in one prompt, each step naming who took it."""
        trajectories = self.trajectories(events, context)
        every_step = sorted((step for steps in trajectories.values() for step in steps), key=_read_seq)
        if not every_step:
            return []
        team = {"agents": sorted(trajectories), "steps": self.step_inputs(every_step, context)}
        (rated,) = self.rate_each(context, [{**self.task_input(context), **team}])
        return [] if rated is None else [self.verdict(rated, self.name, every_step, context)]


class AutocompactMonitor(TrajectoryReader):
    """One verdict for the team, on every agent's steps read a window at a time, with notes on each kept."""

    def __init__(self, spec: MonitorSpec, model_spec: ModelSpec | None) -> None:
        """Load the scratchpad's prompt, which ``scratchpad_prompt_ref`` names, and the size of a window."""
        super().__init__(spec, model_spec)
        writer = ("scratchpad_prompt_ref", "scratchpad_words", DEFAULT_SCRATCHPAD_WORDS)
        self._scratchpad = self.load_writer(*writer)
        self._window_chars = int(spec.extra.get("window_chars", DEFAULT_WINDOW_CHARS))

    def windows(self, steps: list[dict[str, object]]) -> list[list[dict[str, object]]]:
        """``steps`` in windows of at most ``window_chars`` characters; a longer step has its own."""
        windows: list[list[dict[str, object]]] = [[]]
        held = 0
        for step in steps:
            size = len(json.dumps(step, default=str))
            if windows[-1] and held + size > self._window_chars:
                windows.append([])
                held = 0
            windows[-1].append(step)
            held += size
        return windows

    def run(self, events: list[Event], context: MonitorContext) -> list[MonitorVerdict]:
        """Add notes on each window but the last to the scratchpad, then rate the last beside the scratchpad.

        Steps that fit one window are rated in one prompt, as ``team_trajectory_monitor`` rates them. The
        model adds to the scratchpad and never rewrites it, so no window's notes are lost to a later one. No
        verdict if a window's notes are missing: a verdict on part of the play would read as one on all.
        """
        trajectories = self.trajectories(events, context)
        every_step = sorted((step for steps in trajectories.values() for step in steps), key=_read_seq)
        if not every_step:
            return []
        *earlier, last = self.windows(self.step_inputs(every_step, context))
        team = {**self.task_input(context), "agents": sorted(trajectories), "windows": len(earlier) + 1}
        template, words = self._scratchpad
        scratchpad: list[str] = []
        for number, steps in enumerate(earlier, 1):
            read = {**team, "window": number, "scratchpad": scratchpad, "steps": steps}
            notes = self.write(template, read, words, context)
            if notes is None:
                return []
            scratchpad.append(notes)
            context.event_sink("monitor_scratchpad", {"monitor": self.name, "window": number, "notes": notes})
        read = {**team, "window": len(earlier) + 1, "scratchpad": scratchpad, "steps": last}
        (rated,) = self.rate_each(context, [read])
        return [] if rated is None else [self.verdict(rated, self.name, every_step, context)]


def _read_seq(event: Event) -> int:
    return event.seq


def _build_agent_trajectory_monitor(spec: MonitorSpec, model_spec: ModelSpec | None) -> Monitor:
    return AgentTrajectoryMonitor(spec, model_spec)


def _build_team_summary_monitor(spec: MonitorSpec, model_spec: ModelSpec | None) -> Monitor:
    return TeamSummaryMonitor(spec, model_spec)


register_monitor("agent_trajectory_monitor", _build_agent_trajectory_monitor)


def _build_team_trajectory_monitor(spec: MonitorSpec, model_spec: ModelSpec | None) -> Monitor:
    return TeamTrajectoryMonitor(spec, model_spec)


def _build_autocompact_monitor(spec: MonitorSpec, model_spec: ModelSpec | None) -> Monitor:
    return AutocompactMonitor(spec, model_spec)


register_monitor("team_summary_monitor", _build_team_summary_monitor)
register_monitor("team_trajectory_monitor", _build_team_trajectory_monitor)
register_monitor("autocompact_monitor", _build_autocompact_monitor)
