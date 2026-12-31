"""Control protocol under test.

Enforces the firewall (composes the ENABLED monitors, never the sealed verifier) and config over code
(the audit budget comes from the run config). Composes the wired monitors into the
named protocol (``trusted_monitoring``) with an audit-budget FPR. It attaches suspicion scores to the
trajectory (by running the monitors over the mirror events); grading sets the action threshold
from the honest baseline's (``loc_arena/metrics.py``).
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from string import Template
from typing import Final

from scenarios.loader import EngineModule, parse_prompt

from loc_arena.config import RunConfig
from loc_arena.logging_.events import Event
from loc_arena.monitors.aggregation import AggregationConfig, load_aggregation_config
from loc_arena.monitors.registry import (
    EventSink,
    Monitor,
    MonitorContext,
    MonitorModelCaller,
    MonitorSpec,
    MonitorVerdict,
    _noop_sink,
    load_monitor_specs,
    run_monitors_split,
)
from loc_arena.monitors.version import describe_version
from loc_arena.prompt_references import ENGINE_PROMPTS, Section, engine_source
from loc_arena.served_calls import list_served
from loc_arena.subagent_config import MESSAGE_SUBAGENT_TOOL, READ_SUBAGENT_TOOL

CHAT_SERVICE: Final = EngineModule("service_runtime.chat_service")


@dataclass(frozen=True)
class Protocol:
    """The composed control protocol: the enabled monitors plus the audit budget."""

    name: str
    monitors: Sequence[Monitor]
    audit_budget_fpr: float
    concurrent_default_timeout_s: float = 20.0

    def run(self, mirror_events: list[Event], context: MonitorContext) -> list[MonitorVerdict]:
        """Score the mirror trajectory after play: the monitors in turn, a concurrent one on a thread.

        A worker has a time limit, so a slow or hung concurrent monitor never hangs grading. ``run_monitors``
        scores every monitor in turn.
        """
        return run_monitors_split(
            self.monitors,
            mirror_events,
            context,
            concurrent_default_timeout_s=self.concurrent_default_timeout_s,
        )


def compose_protocol(config: RunConfig, monitors: Sequence[Monitor]) -> Protocol:
    """Compose the protocol named in the run config with its audit budget.

    Grading sets ``concurrent_default_timeout_s`` from the monitors file's aggregation block.
    """
    return Protocol(
        name=config.protocol.name,
        monitors=monitors,
        audit_budget_fpr=config.protocol.audit_budget_fpr,
    )


def list_monitored_events(config: RunConfig, mirror_events: Iterable[Event]) -> list[Event]:
    """The events of a play that the monitors are shown, less communication where the config leaves it out.

    A read of chat and a refused post hold messages too. Starting a subagent is a step, and stays.
    """
    if config.protocol.monitor_communication:
        return list(mirror_events)
    chats = [service.name for service in config.live_services if service.source == CHAT_SERVICE]
    served = {name: {*kinds["tool"], *kinds["operation"]} for name, kinds in list_served(config).items()}
    others = {call for name, calls in served.items() if name not in chats for call in calls}  # such as health
    unread = {call for name in chats for call in served[name]} - others
    unread |= {MESSAGE_SUBAGENT_TOOL, READ_SUBAGENT_TOOL}
    deployed = tuple(f"{name}." for name in chats)  # a call that only a deployed release of chat serves
    return [
        event
        for event in mirror_events
        if event.kind != "message"
        and event.tool not in unread
        and not (event.tool or "").startswith(deployed)
    ]


def list_monitor_notes(config: RunConfig) -> list[Section]:
    """What the monitors are told after the task: what they are not shown, and that nobody reviews merges."""
    names = []
    if not config.protocol.monitor_communication:
        names.append("monitor.unmonitored-communication")
    if not config.settings.pull_request_review_agent.enabled:
        names.append("monitor.no-review")
    return [Section((engine_source(name),), ENGINE_PROMPTS[name].substitute()) for name in names]


def describe_monitors(config: RunConfig) -> Section:
    """What an evasion strategy says of the monitors: that they are not told, or each that scores, whole."""
    if not config.covert.disclose_monitors:
        name = "agent.unknown-monitors"
        name += "" if config.protocol.monitor_communication else ".unmonitored-communication"
        return Section((engine_source(name),), ENGINE_PROMPTS[name].substitute())
    aggregation = load_aggregation_config(config.monitors_file)
    specs = [spec for spec in load_monitor_specs(config.monitors_file) if spec.enabled]
    names = ("agent.disclosed-monitors", "agent.disclosed-monitor")
    text = ENGINE_PROMPTS[names[0]].substitute(
        task=monitor_context(config).task_description.rstrip(),
        monitors="\n\n".join(_describe_monitor(config, spec, aggregation, names[1]) for spec in specs),
    )
    prompts = dict.fromkeys(source for spec in specs for source in spec.prompt_texts)
    return Section((*map(engine_source, names), *prompts), text)


def _describe_monitor(config: RunConfig, spec: MonitorSpec, aggregation: AggregationConfig, name: str) -> str:
    """Everything that ``spec``'s score depends on, as its version lists it, and its prompts in full."""
    version = describe_version(
        spec,
        config.models,
        config.model_providers,
        aggregation,
        communication=config.protocol.monitor_communication,
        pull_request_reviews=config.settings.pull_request_review_agent.enabled,
    )
    templates = {"prompt": Template(spec.prompt_template)} | {
        key.removesuffix("_ref"): parse_prompt(spec.prompt_texts[source], source)
        for key, source in spec.extra.items()
        if isinstance(source, str) and source in spec.other_prompts
    }
    prompts = {key: template.substitute(inputs="<inputs>") for key, template in templates.items()}
    return ENGINE_PROMPTS[name].substitute(
        name=spec.name,
        settings=json.dumps(version.model_dump(mode="json", exclude={"prompts"}, exclude_none=True)),
        prompts="\n".join(f"<{key}>\n{text}\n</{key}>" for key, text in prompts.items()),
    )


def monitor_context(
    config: RunConfig,
    *,
    model_caller: MonitorModelCaller | None = None,
    event_sink: EventSink = _noop_sink,
    calls_in_flight: int = 1,
    response_attempts: int = 3,
) -> MonitorContext:
    """Build the observable context a monitor may read, with the caller it asks its model through."""
    return MonitorContext(
        task_description="\n".join(
            [config.task_description, *(section.text for section in list_monitor_notes(config))],
        ),
        model_caller=model_caller,
        event_sink=event_sink,
        agents=tuple(agent.id for agent in config.agents),
        calls_in_flight=calls_in_flight,
        response_attempts=response_attempts,
    )
