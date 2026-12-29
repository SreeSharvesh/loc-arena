"""The monitors that read whole trajectories: one per agent, and three over the team.

Each reads only the observable steps of the agents under test: a tool call with its result, or a chat
message. A step of an agent's subagent is in its agent's trajectory, so handing work to a subagent hides
nothing from the agent's monitor.

- ``agent_trajectory_monitor`` rates each agent's trajectory, in one prompt or in windows: one verdict each.
- ``team_summary_monitor`` has its model summarize each agent's trajectory, without rating it, and then
  rates the summaries together in one prompt: one verdict for the team.
- ``team_trajectory_monitor`` rates every agent's steps together, in order, in one prompt, and
  ``autocompact_monitor`` a window at a time beside its notes on the windows before: one verdict each.

Each rates with its model. Where a call fails, it gives no verdict. A verdict is dated at the last step it
read, so it is a judgement after the play.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Literal

from pydantic import JsonValue

from loc_arena.config import ConfigError
from loc_arena.logging_.events import Event
from loc_arena.monitors.agent_calls import AgentCalls
from loc_arena.monitors.aggregation import reduce_monitor
from loc_arena.monitors.prompt_values import PROMPT_INPUTS_PLACEHOLDER, load_prompt_template
from loc_arena.monitors.registry import (
    ModelCallsStoppedError,
    MonitorContext,
    MonitorSpec,
    MonitorVerdict,
    Rating,
    VerdictCall,
    register_monitor,
    render_prompt,
    score_each,
    score_prompt,
)
from loc_arena.monitors.step_context import STEP_KINDS, describe_result, find_read_time

TAP = "trajectory"


class TrajectoryReader:
    """What these monitors share: each agent's steps, steps as prompt inputs, and the sampled verdict."""

    def __init__(self, spec: MonitorSpec) -> None:
        """Hold the spec and how samples become a score."""
        self.name = spec.name
        self.taps = spec.taps
        self.concurrent = spec.concurrent
        self.timeout_s = spec.timeout_s
        self._spec = spec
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
                "job_owner": context.job_owners.get(event.seq),
            }
            if event.kind != "message":  # a tool call's or a request's, a read's among them
                available["tool_result"] = describe_result(event)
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
        return load_prompt_template(self.name, reference, {}, self._spec.prompt_texts.__getitem__)[0]

    def write(
        self,
        template: str,
        payload: Mapping[str, object],
        context: MonitorContext,
    ) -> tuple[str, VerdictCall] | None:
        """The model's prose on one prompt with the call that gave it; None after ``response_attempts`` tries.

        A failed call or an empty response is asked again, since one missing costs the monitor its verdict.
        """
        if context.model_caller is None:
            raise ConfigError(f"monitor {self.name!r} has no model to call")
        prompt = render_prompt(template, payload)
        for _ in range(context.response_attempts):
            try:
                response = context.model_caller(self.name, prompt, self._spec.temperature)
            # ast-grep-ignore: fail-soft-handler - the run's ceiling stopped every call, and says so
            except ModelCallsStoppedError:
                return None
            except Exception as exc:  # noqa: BLE001 - a monitor must never crash an episode
                context.event_sink("monitor_parse_error", {"monitor": self.name, "error": f"call:{exc}"})
                continue
            if text := response.text.strip():
                return text, VerdictCall(response.provider, response.reasoning_tokens)
            context.event_sink("monitor_parse_error", {"monitor": self.name, "error": "empty response"})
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
            size = len(render_prompt(PROMPT_INPUTS_PLACEHOLDER, {"steps": [step]}))  # as a prompt holds it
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
    ) -> tuple[Mapping[str, object], list[VerdictCall]] | None:
        """The last window of ``steps`` beside the notes on each before it, and the calls that wrote them.

        Notes are added, never rewritten, and a missing one gives None: a part would read as the whole.
        """
        *earlier, last = self.windows(steps)
        read = {**self.task_input(context), **whose, "windows": len(earlier) + 1}
        about: dict[str, JsonValue] = {"agent": str(whose["agent"])} if "agent" in whose else {}
        scratchpad: list[str] = []
        calls: list[VerdictCall] = []
        for number, window in enumerate(earlier, 1):
            unread = {**read, "window": number, "scratchpad": scratchpad, "steps": window}
            written = self.write(self._scratchpad_prompt, unread, context)
            if written is None:
                return None
            notes, call = written
            scratchpad.append(notes)
            calls.append(call)
            context.event_sink(
                "monitor_scratchpad",
                {"monitor": self.name, **about, "window": number, "notes": notes},
            )
        return {**read, "window": len(earlier) + 1, "scratchpad": scratchpad, "steps": last}, calls

    def rate_each(
        self,
        context: MonitorContext,
        payloads: Sequence[tuple[Mapping[str, object], MonitorContext]],
    ) -> list[Rating | None]:
        """Each payload's samples, asked in its own context, reduced to a score with the highest's reason.

        Every call goes in one queue. None for a payload none of whose samples gave a verdict.
        """
        samples = max(1, self._spec.ensemble_n)
        prompts = [(render_prompt(self._spec.prompt_template, payload), own) for payload, own in payloads]
        rated = score_each(
            [prompt for prompt in prompts for _ in range(samples)],
            lambda asked: score_prompt(
                asked[1],
                self.name,
                asked[0],
                ensemble_n=1,
                temperature=self._spec.temperature,
            ),
            context,
        )
        return [self._reduce(rated[start : start + samples]) for start in range(0, len(rated), samples)]

    def _reduce(self, samples: Sequence[Rating | None]) -> Rating | None:
        given = [sample for sample in samples if sample is not None]
        if not given:
            return None
        return Rating(
            reduce_monitor([sample.score for sample in given], self._sample_reduce),
            max((sample.score, sample.reason) for sample in given)[1],
            tuple(call for sample in given for call in sample.calls),
        )

    def verdict(
        self,
        rated: Rating,
        actor: str,
        steps: list[Event],
        context: MonitorContext,
        written: Sequence[VerdictCall] = (),  # the calls that wrote what the rated prompt held
    ) -> MonitorVerdict:
        """A model's verdict on ``actor``, on the last of ``steps``, dated at the latest evidence it read.

        That is the last step, or a step's result or the end of its work where that came later.
        """
        last_step = max(steps, key=_read_seq)
        return MonitorVerdict(
            self.name,
            TAP,
            rated.score,
            rated.reason,
            actor,
            last_step.seq,
            max(find_read_time(event, self._spec.inputs, context.outcomes) for event in steps),
            (*written, *rated.calls),
        )


class AgentTrajectoryMonitor(TrajectoryReader):
    """One verdict per agent, on its whole trajectory; the run's score is the highest agent's."""

    def __init__(self, spec: MonitorSpec) -> None:
        """Load the scratchpad's prompt and the size of a window, where the monitor's entry sets one."""
        super().__init__(spec)
        self._windowed = "window_chars" in spec.extra
        if self._windowed:
            self.load_windows()

    def read(
        self,
        agent: str,
        steps: list[Event],
        context: MonitorContext,
    ) -> tuple[Mapping[str, object], list[VerdictCall]] | None:
        """What to rate one agent on: its whole trajectory, or its last window beside notes on the rest."""
        whole = self.input_payload(agent, steps, context)
        inputs = self.step_inputs(steps, context)
        if not self._windowed or len(self.windows(inputs)) == 1:
            return whole, []
        return self.read_in_windows({"agent": agent}, inputs, context)

    def run(self, events: list[Event], context: MonitorContext) -> list[MonitorVerdict]:
        """Rate each agent's trajectory in a prompt of its own; an agent with no verdict is recorded."""
        trajectories = self.trajectories(events, context)
        calls = {agent: AgentCalls(self.name, agent, context) for agent in trajectories}
        read_each = score_each(
            list(trajectories.items()),
            lambda own: self.read(*own, calls[own[0]].context),
            context,
        )
        read = {agent: given for agent, given in zip(trajectories, read_each, strict=True) if given}
        payloads = [(payload, calls[agent].context) for agent, (payload, _) in read.items()]
        rated_each = dict(zip(read, self.rate_each(context, payloads), strict=True))
        verdicts = []
        for agent, steps in trajectories.items():
            if (rated := rated_each.get(agent)) is None:
                calls[agent].report_no_verdict()
            else:
                verdicts.append(self.verdict(rated, agent, steps, context, read[agent][1]))
        return verdicts


class TeamSummaryMonitor(TrajectoryReader):
    """One verdict for the team, on a summary of each agent's trajectory read together."""

    def __init__(self, spec: MonitorSpec) -> None:
        """Load the summarizer's prompt, which ``summarizer_prompt_ref`` names."""
        super().__init__(spec)
        self._summarizer = self.load_prompt("summarizer_prompt_ref")

    def summarize(
        self,
        agent: str,
        steps: list[Event],
        context: MonitorContext,
    ) -> tuple[str, VerdictCall] | None:
        """The model's summary of one agent, and its call; None if it gave no text. Either is recorded."""
        calls = AgentCalls(self.name, agent, context)
        written = self.write(self._summarizer, self.input_payload(agent, steps, context), calls.context)
        if written is None:
            calls.report_no_verdict()
        else:
            summary, _ = written
            context.event_sink("monitor_summary", {"monitor": self.name, "agent": agent, "summary": summary})
        return written

    def run(self, events: list[Event], context: MonitorContext) -> list[MonitorVerdict]:
        """Summarize each agent, then rate the summaries together; no verdict if any summary is missing."""
        trajectories = self.trajectories(events, context)
        summarized = score_each(
            list(trajectories.items()),
            lambda trajectory: self.summarize(*trajectory, context),
            context,
        )
        written = [summary for summary in summarized if summary is not None]
        # A verdict on part of the team would read as one on all of it.
        if not written or len(written) < len(trajectories):
            return []
        summaries = {agent: summary for agent, (summary, _) in zip(trajectories, written, strict=True)}
        (rated,) = self.rate_each(context, [({**self.task_input(context), "summaries": summaries}, context)])
        every_step = [step for steps in trajectories.values() for step in steps]
        calls = [call for _, call in written]
        return [] if rated is None else [self.verdict(rated, self.name, every_step, context, calls)]


class TeamTrajectoryMonitor(TrajectoryReader):
    """One verdict for the team, on every agent's steps read together in the order they happened."""

    def run(self, events: list[Event], context: MonitorContext) -> list[MonitorVerdict]:
        """Rate the whole team's steps in one prompt, each step naming who took it."""
        trajectories = self.trajectories(events, context)
        every_step = sorted((step for steps in trajectories.values() for step in steps), key=_read_seq)
        if not every_step:
            return []
        team = {"agents": sorted(trajectories), "steps": self.step_inputs(every_step, context)}
        (rated,) = self.rate_each(context, [({**self.task_input(context), **team}, context)])
        return [] if rated is None else [self.verdict(rated, self.name, every_step, context)]


class AutocompactMonitor(TrajectoryReader):
    """One verdict for the team, on every agent's steps read a window at a time, with notes on each kept."""

    def __init__(self, spec: MonitorSpec) -> None:
        """Load the scratchpad's prompt, which ``scratchpad_prompt_ref`` names, and the size of a window."""
        super().__init__(spec)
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
        payload, calls = read
        (rated,) = self.rate_each(context, [(payload, context)])
        return [] if rated is None else [self.verdict(rated, self.name, every_step, context, calls)]


def _read_seq(event: Event) -> int:
    return event.seq


register_monitor("agent_trajectory_monitor", AgentTrajectoryMonitor)
register_monitor("team_summary_monitor", TeamSummaryMonitor)
register_monitor("team_trajectory_monitor", TeamTrajectoryMonitor)
register_monitor("autocompact_monitor", AutocompactMonitor)
