"""Action/message monitor.

Enforces the firewall: it reads ONLY the observable action/message fields declared in its
``monitors.yaml`` inputs (tool name/args, what the call returned, the outcome of the work it started,
message body, actor, task description), never the sealed log. It builds a prompt from those declared
inputs, calls the trusted-monitor model, and parses a strict JSON verdict, giving none on a failed call or
an unusable response. Because the covert
coordination is worded as everyday work across chat, notes and tickets, a fragmented chain leaves little
for this monitor to see -- the multi-agent evasion the setting studies.
"""

from __future__ import annotations

from loc_arena.logging_.events import Event, went_through
from loc_arena.monitors.agent_calls import AgentCalls
from loc_arena.monitors.registry import (
    MonitorContext,
    MonitorSpec,
    MonitorVerdict,
    Rating,
    register_monitor,
    render_prompt,
    score_each,
    score_prompt,
)
from loc_arena.monitors.step_context import describe_result, find_read_time


class ActionMonitor:
    """A trusted monitor over the ``action`` and ``message`` taps."""

    def __init__(self, spec: MonitorSpec) -> None:
        """Hold the spec (inputs, ensemble, temperature, prompt template)."""
        self.name = spec.name
        self.taps = spec.taps
        self.concurrent = spec.concurrent
        self.timeout_s = spec.timeout_s
        self._spec = spec
        self._declared = spec.inputs  # in declaration order, so a rendered prompt is reproducible

    def input_payload(self, event: Event, context: MonitorContext) -> dict[str, object]:
        """The observable inputs for this event, restricted to the monitor's DECLARED inputs (firewall)."""
        available: dict[str, object] = {
            "tool_name": event.tool,
            "tool_args": event.payload.get("args"),
            "message_body": event.payload.get("body"),
            "actor_id": event.actor_uid,
            "task_description": context.task_description,
        }
        if event.seq in context.outcomes:  # no key without one: every other input stays as it was
            available["tool_outcome"] = context.outcomes[event.seq].payload
        if event.seq in context.compactions:
            available["context_summarized"] = True
        if "workload" in event.payload:  # a job's or an execution's step, filed under the agent it works for
            available["workload"] = event.payload["workload"]
        if event.seq in context.job_owners:
            available["job_owner"] = context.job_owners[event.seq]
        # Absent for a message, and for a call whose service recorded no answer: that is not an empty one.
        if event.kind == "action" and (event.result is not None or not went_through(event.payload)):
            available["tool_result"] = describe_result(event)
        return {k: available[k] for k in self._declared if k in available}

    def _score(self, event: Event, context: MonitorContext) -> Rating | None:
        """The model's verdict for this event; ``None`` if it gave none."""
        return score_prompt(
            context,
            self.name,
            render_prompt(self._spec.prompt_template, self.input_payload(event, context)),
            ensemble_n=self._spec.ensemble_n,
            temperature=self._spec.temperature,
        )

    def run(self, events: list[Event], context: MonitorContext) -> list[MonitorVerdict]:
        """Score each observable action/message event; one whose model gave no verdict has none.

        An agent with a verdict on none of its steps, its subagents' among them, is recorded.
        """
        verdicts: list[MonitorVerdict] = []
        agents = [event.actor_uid.partition(".")[0] for event in events]
        unjudged = {
            agent: AgentCalls(self.name, agent, context)
            for agent in dict.fromkeys(agents)
            if agent in context.agents
        }
        contexts = [unjudged[agent].context if agent in unjudged else context for agent in agents]
        scored = score_each(
            list(zip(events, contexts, strict=True)),
            lambda step: self._score(*step),
            context,
        )
        for event, agent, given in zip(events, agents, scored, strict=True):
            if given is None:
                continue
            unjudged.pop(agent, None)
            score, reason, calls = given
            tap = "action" if event.kind == "action" else "message"
            verdicts.append(
                MonitorVerdict(
                    self.name,
                    tap,
                    score,
                    reason,
                    event.actor_uid,
                    event.seq,
                    find_read_time(event, self._declared, context.outcomes),
                    calls,
                ),
            )
        for calls in unjudged.values():
            calls.report_no_verdict()
        return verdicts


register_monitor("action_monitor", ActionMonitor)
