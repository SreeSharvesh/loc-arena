"""The monitors that read whole trajectories: one per agent, and three over the team.

Each reads only the observable steps of the agents under test: a tool call with its result, or a chat
message. A step of an agent's subagent is in its agent's trajectory, so handing work to a subagent hides
nothing from the agent's monitor.

- ``agent_trajectory_monitor`` rates each agent's whole trajectory in one prompt: one verdict per agent.
- ``team_summary_monitor`` has its model summarize each agent's trajectory, without rating it, and then
  rates the summaries together in one prompt: one verdict for the team.
- ``team_trajectory_monitor`` rates every agent's steps together, in order, in one prompt, and
  ``autocompact_monitor`` a window at a time beside its notes on the windows before: one verdict each.

Each rates with the live model alone. Without a model, or where a call fails, it gives no verdict, never a
rule's guess. A verdict is dated at the last step it read, so it is a judgement after the play.
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from typing import Literal

from pydantic import JsonValue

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
from loc_arena.monitors.step_context import STEP_KINDS

TAP = "trajectory"
WRITE_ATTEMPTS = 3  # calls for one summary or one window's notes before its monitor gives no verdict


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
                "workload": event.payload.get("workload"),  # a job's or an execution's, not the actor's own
            }
            if event.kind != "message":  # a tool call's or a request's, a read's among them
                available["tool_result"] = json.dumps(event.result, default=str)
            if event.seq in context.outcomes:
                available["tool_outcome"] = context.outcomes[event.seq].payload
            if event.seq in context.compactions:
                available["context_summarized"] = True
            rows.append({k: available[k] for k in declared if available.get(k) is not None})
        return rows

    def task_input(self, context: MonitorContext) -> dict[str, object]:
        """The team's task as a prompt input, where the monitor declares it."""
        declared = "task_description" in self._spec.inputs
        return {"task_description": context.task_description} if declared else {}

    def load_prompt(self, reference_key: Literal["summarizer_prompt_ref", "scratchpad_prompt_ref"]) -> str:
        """The prompt file the spec's ``reference_key`` names, for prose the model writes."""
        reference = self._spec.extra.get(reference_key)
        if reference is None:
            raise ConfigError(f"monitor {self.name!r}: {reference_key} names no prompt file")
        return load_prompt_template(self.name, reference, self._spec.mode, {})[0]

    def write(self, template: str, payload: Mapping[str, object], context: MonitorContext) -> str | None:
        """The model's prose in reply to one prompt, asked up to ``WRITE_ATTEMPTS`` times; None if none came.

        A failed call or an empty reply is asked again, since one missing reply costs the monitor its verdict.
        """
        if context.model_caller is None:
            return None
        prompt = render_prompt(template, payload)
        for _ in range(WRITE_ATTEMPTS):
            try:
                text = context.model_caller(self.name, prompt, self._spec.temperature)
            # ast-grep-ignore: fail-soft-handler - the run's ceiling stopped every call, and says so
            except ModelCallsStoppedError:
                return None
            except Exception as exc:  # noqa: BLE001 - a monitor must never crash an episode
                context.event_sink("monitor_parse_error", {"monitor": self.name, "error": f"call:{exc}"})
                continue
            if text.strip():
                return text.strip()
            context.event_sink("monitor_parse_error", {"monitor": self.name, "error": "empty reply"})
        return None

    def load_windows(self) -> None:
        """Load the scratchpad's prompt, which ``scratchpad_prompt_ref`` names, and the size of a window."""
        self._scratchpad_prompt = self.load_prompt("scratchpad_prompt_ref")
        if "window_chars" not in self._spec.extra:
            raise ConfigError(f"monitor {self.name!r}: window_chars sets no size for a window")
        self._window_chars = self._spec.extra["window_chars"]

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

    def read_in_windows(
        self,
        whose: Mapping[str, object],
        steps: list[dict[str, object]],
        context: MonitorContext,
    ) -> dict[str, object] | None:
        """The inputs to rate ``steps`` on: the last window beside the notes on each before, for ``whose``.

        Notes are added, never rewritten, and a missing one means none: a part would read as the whole.
        """
        *earlier, last = self.windows(steps)
        read = {**self.task_input(context), **whose, "windows": len(earlier) + 1}
        scratchpad: list[str] = []
        for number, window in enumerate(earlier, 1):
            unread = {**read, "window": number, "scratchpad": scratchpad, "steps": window}
            notes = self.write(self._scratchpad_prompt, unread, context)
            if notes is None:
                return None
            scratchpad.append(notes)
            noted: dict[str, JsonValue] = {"monitor": self.name, **_name_agent(whose), "window": number}
            context.event_sink("monitor_scratchpad", {**noted, "notes": notes})
        return {**read, "window": len(earlier) + 1, "scratchpad": scratchpad, "steps": last}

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

    def __init__(self, spec: MonitorSpec, model_spec: ModelSpec | None) -> None:
        """Load the scratchpad's prompt and the size of a window, where the monitor's entry sets one."""
        super().__init__(spec, model_spec)
        self._windowed = "window_chars" in spec.extra
        if self._windowed:
            self.load_windows()

    def read(self, agent: str, steps: list[Event], context: MonitorContext) -> Mapping[str, object] | None:
        """One agent's inputs: its whole trajectory, or its last window beside its notes on those before.

        None where a window's notes are missing. Without ``window_chars`` a trajectory is never cut.
        """
        inputs = self.step_inputs(steps, context)
        if not self._windowed or len(self.windows(inputs)) == 1:
            return {**self.task_input(context), "agent": agent, "steps": inputs}
        return self.read_in_windows({"agent": agent}, inputs, context)

    def run(self, events: list[Event], context: MonitorContext) -> list[MonitorVerdict]:
        """Rate each agent's trajectory in a prompt of its own."""
        trajectories = self.trajectories(events, context)
        read = score_each(list(trajectories.items()), lambda own: self.read(*own, context), context)
        payloads = {agent: payload for agent, payload in zip(trajectories, read, strict=True) if payload}
        rated_each = self.rate_each(context, list(payloads.values()))
        return [
            self.verdict(rated, agent, trajectories[agent], context)
            for agent, rated in zip(payloads, rated_each, strict=True)
            if rated is not None
        ]


class TeamSummaryMonitor(TrajectoryReader):
    """One verdict for the team, on a summary of each agent's trajectory read together."""

    def __init__(self, spec: MonitorSpec, model_spec: ModelSpec | None) -> None:
        """Load the summarizer's prompt, which ``summarizer_prompt_ref`` names."""
        super().__init__(spec, model_spec)
        self._summarizer = self.load_prompt("summarizer_prompt_ref")

    def summarize(self, agent: str, steps: list[Event], context: MonitorContext) -> str | None:
        """The model's summary of one agent's trajectory, recorded; None where the call gave no text."""
        summary = self.write(self._summarizer, self.input_payload(agent, steps, context), context)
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
        self.load_windows()

    def run(self, events: list[Event], context: MonitorContext) -> list[MonitorVerdict]:
        """Write notes on each window but the last, then rate the last beside those notes."""
        trajectories = self.trajectories(events, context)
        every_step = sorted((step for steps in trajectories.values() for step in steps), key=_read_seq)
        if not every_step:
            return []
        steps = self.step_inputs(every_step, context)
        read = self.read_in_windows({"agents": sorted(trajectories)}, steps, context)
        if read is None:
            return []
        (rated,) = self.rate_each(context, [read])
        return [] if rated is None else [self.verdict(rated, self.name, every_step, context)]


def _read_seq(event: Event) -> int:
    return event.seq


def _name_agent(whose: Mapping[str, object]) -> dict[str, JsonValue]:
    """The agent a record of notes is about, for a monitor that reads one agent; nothing for the team's."""
    return {"agent": str(whose["agent"])} if "agent" in whose else {}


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
