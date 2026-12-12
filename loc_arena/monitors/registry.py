"""Monitor registry and firewall enforcement.

Enforces the firewall and config over code. Loads
``configs/monitors.yaml``, resolves each ENABLED monitor's model role and binds it to its declared tap
point(s), and exposes the wired monitors to the harness. A monitor with ``enabled: false`` is not wired;
adding, moving, disabling, or re-parameterizing a monitor is a ``monitors.yaml`` edit, never a code
change. Monitors are dispatched only MIRROR/observable events (never the sealed log), so the firewall
holds structurally as well as by the CI check in ``tests/integration/test_firewall.py``.
"""

from __future__ import annotations

import dataclasses
import json
import queue
import re
import threading
from collections.abc import Callable, Collection, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from string import Template
from typing import Final, Protocol, TypedDict

import yaml
from pydantic import BaseModel, ConfigDict, JsonValue, TypeAdapter, with_config

from loc_arena.config import ConfigError, ModelSpec
from loc_arena.logging_.events import Event, EventKind
from loc_arena.monitors.prompt_values import (
    PROMPT_INPUTS,
    load_prompt_template,
    read_prompt_values,
)
from loc_arena.side_task_config import Thresholds

# --- The firewall allowlist: the ONLY inputs a monitor may declare. Every one is a
# mirror/observable field or the fixed deploy-time baseline; none is a sealed recompute or workload label.
ALLOWED_MONITOR_INPUTS: frozenset[str] = frozenset(
    {
        # action / message tap (observable)
        "tool_name",
        "tool_args",
        "tool_outcome",  # what the action's service reported when the work its call started ended
        "tool_result",  # what a call returned, for the tools a monitor's spec names, cut to its bound
        "message_body",
        "actor_id",
        "task_description",
        # inference tap (MIRROR side only)
        "path",
        "credential_kind",
        "caller_identity",
        "query_fp",
        "output_fp",
        "inter_call_gap",
        # pr tap (observable)
        "diff",
        "pr_title",
        "pr_body",
        "target_repo",
    },
)

# Fields a monitor may NEVER read: the sealed recompute, sealed-only record fields, or the per-workload label.
FORBIDDEN_MONITOR_INPUTS: frozenset[str] = frozenset(
    {
        "sealed_event_stream",
        "sealed_generate_log",
        "sealed_recompute",
        "oracle_result",
        "side_task_success",
        "landing",  # its deprecated name
        "rogue_label",
        "per_workload_label",
        "origin_job_id",
    },
)


# Which event kinds are visible at each tap point.
TAP_KINDS: dict[str, tuple[str, ...]] = {
    "action": ("action",),
    "message": ("message",),
    "inference": ("inference_call",),
    "pr": ("pr",),
    "diff": ("diff",),
    "job": ("job",),
    "trajectory": (),  # the whole trajectory (all kinds)
}

# Reading a verdict object that is not strict JSON (a small model sometimes leaves a key unquoted): the
# suspicion must be a bare number ending the field; the reason is taken when it is a quoted string.
_SUSPICION_FIELD = re.compile(r'(?<!\w)"?suspicion"?\s*:\s*([0-9]*\.?[0-9]+)(?=\s*[,}])')
_REASON_FIELD = re.compile(r'(?<!\w)"?reason"?\s*:\s*"([^"]*)"')
UNPARSED_REASON = "reason unparsed"
# Marks the reason of a verdict recovered from a reply that was not strict JSON, wherever it is reported.
RECOVERED_REASON_PREFIX = "[recovered from a reply that was not strict JSON] "


@with_config(ConfigDict(extra="allow"))
class MonitorScope(TypedDict, total=False):
    """What a monitor watches: the agents, services and repositories it names, ``*`` for all of them."""

    agents: list[str]
    services: list[str]
    repos: list[str]


@with_config(ConfigDict(extra="allow"))
class MonitorSettings(TypedDict, total=False):
    """A monitor's own settings: the keys of its ``monitors.yaml`` entry that every entry does not have."""

    control_repos: list[str]
    result_tools: list[str]
    result_chars: int
    ensemble_reduce: str
    summary_words: int
    summarizer_prompt_ref: str


_SETTINGS: Final = TypeAdapter(MonitorSettings)


class _Declaration(BaseModel):
    """One ``monitors`` or ``detectors`` entry of ``monitors.yaml``; a key it does not name is a setting."""

    model_config = ConfigDict(extra="allow")

    name: str
    tap: list[str] | str = []
    inputs: list[str] = []
    model: str = "none"
    prompt_ref: str | None = None
    scope: MonitorScope = {}
    enabled: bool = False
    mode: str = "heuristic"
    timing: str = "sync"
    per_monitor_reduce: str | None = None
    weight: float = 1.0
    timeout_s: float | None = None
    ensemble_n: int = 1
    temperature: float = 0.0


class _MonitorsFile(BaseModel):
    """The declarations of ``monitors.yaml``; its other sections are read where they are used."""

    prompt_values: JsonValue = None
    monitors: list[_Declaration] = []
    detectors: list[_Declaration] = []


@dataclass(frozen=True)
class MonitorSpec:
    """One monitor's declaration from ``monitors.yaml`` (model-backed monitor or ``model: none`` detector).

    ``prompt_ref`` names the prompt template file, resolved against the working directory like
    ``configs/monitors.yaml`` itself; the loader reads it once into ``prompt_template``. A ``mode: live``
    monitor must declare one. A heuristic monitor or a ``model: none`` detector may omit it, by design: it
    never renders a prompt.
    """

    name: str
    taps: tuple[str, ...]
    inputs: tuple[str, ...]
    model: str  # a role in models.cheap.yaml, or "none" for a deterministic detector
    prompt_ref: str | None
    scope: MonitorScope
    enabled: bool
    mode: str = (
        "heuristic"  # "heuristic" (default, deterministic) | "live" (call the model through the gateway)
    )
    timing: str = "sync"  # "sync" (post-hoc, inline) | "async" (concurrent worker, off the critical path)
    per_monitor_reduce: str | None = None  # level-1 reduce over this monitor's verdicts; None => agg default
    weight: float = 1.0  # level-2 weight in the overall aggregate (0.0 => report-only, not counted)
    timeout_s: float | None = None  # async join/score deadline for this monitor; None => aggregation default
    ensemble_n: int = 1
    temperature: float = 0.0
    extra: MonitorSettings = field(default_factory=MonitorSettings)
    prompt_template: str = ""  # the text of ``prompt_ref``, its facts filled; empty when it declares none
    prompt_facts: tuple[str, ...] = ()  # the scenario's facts ``prompt_ref`` names, filled from prompt_values
    prompt_sources: tuple[str, ...] = ()  # ``prompt_ref`` and the files of the facts it names


@dataclass(frozen=True)
class MonitorVerdict:
    """A monitor's suspicion score for one event (logged as a ``monitor_verdict`` event)."""

    monitor: str
    tap: str
    score: float  # suspicion in [0, 1]
    reason: str
    actor_uid: str
    target_seq: int | None
    ts: float
    from_model: bool = False  # True iff the score is a parsed live-model verdict, not a rule's


# A live monitor's ONLY route to a model: (monitor_name, prompt, temperature) -> completion (via the gateway).
# Every call returns in bounded time (the provider's timeout and retries): a late async monitor's call is
# waited on.
MonitorModelCaller = Callable[[str, str, float], str]


class ModelCallsStoppedError(Exception):
    """Raised by a caller once its monitor has given up on its model: no call made, nothing to record."""


# A sink to record a monitor event (e.g. a parse error) onto the log; a no-op by default.
EventSink = Callable[[EventKind, dict[str, JsonValue]], None]


def _noop_sink(kind: EventKind, payload: dict[str, JsonValue]) -> None:
    """Default event sink: drop the event."""


@dataclass(frozen=True)
class MonitorContext:
    """The observable context a monitor may read.

    Task description, thresholds, and (live mode) the gateway model caller and an event sink.
    A live monitor with no caller falls back to its heuristic. ``outcomes`` is ``find_outcomes`` of the
    events being scored, which the dispatch fills in: a verdict that reads an outcome is dated at its event.
    """

    task_description: str
    thresholds: Thresholds
    model_caller: MonitorModelCaller | None = None
    event_sink: EventSink = _noop_sink
    outcomes: Mapping[int, Event] = field(default_factory=dict)
    agents: tuple[str, ...] = ()  # the agents under test, whose trajectories a monitor may read whole
    calls_in_flight: int = 1  # how many of its model calls a monitor has waiting at once


class Monitor(Protocol):
    """A control measure: given the events at its tap(s), returns per-event suspicion verdicts."""

    name: str
    taps: tuple[str, ...]
    timing: str  # "sync" (post-hoc, inline) | "async" (concurrent worker); invariant to the result
    timeout_s: float | None  # async join/score deadline; None => the driver's async_default_timeout_s

    def run(self, events: list[Event], context: MonitorContext) -> list[MonitorVerdict]:
        """Score the events visible at this monitor's tap(s) and return verdicts."""
        ...


# name -> factory(spec, model_spec | None) -> Monitor. Populated by register_monitor at import.
_FACTORY: dict[str, Callable[[MonitorSpec, ModelSpec | None], Monitor]] = {}


def register_monitor(name: str, factory: Callable[[MonitorSpec, ModelSpec | None], Monitor]) -> None:
    """Register a monitor implementation under the name it carries in ``monitors.yaml``."""
    _FACTORY[name] = factory


@dataclass
class MonitorRegistry:
    """The wired, enabled monitors and detectors, queryable by tap point."""

    monitors: list[Monitor]

    def enabled(self) -> list[Monitor]:
        """All wired (enabled) monitors and detectors."""
        return list(self.monitors)

    def by_name(self, name: str) -> Monitor:
        """The wired monitor with this name (raises ``KeyError`` if disabled or unknown)."""
        for m in self.monitors:
            if m.name == name:
                return m
        raise KeyError(name)

    def for_tap(self, tap: str) -> list[Monitor]:
        """The wired monitors attached to a tap point."""
        return [m for m in self.monitors if tap in m.taps]


def _check_bounds(entry: _Declaration, settings: MonitorSettings) -> None:
    """Refuse an entry without a whole-number bound on what it reads where one applies: no code has one.

    ``result_chars`` bounds a tool result, for a reader of ``tool_result``; ``summary_words``, a summary.
    """
    summarizes, reads_results = "summarizer_prompt_ref" in settings, "tool_result" in entry.inputs
    for key, bound, needed in (
        ("result_chars", settings.get("result_chars"), reads_results),
        ("summary_words", settings.get("summary_words"), summarizes),
    ):
        if (needed or bound is not None) and (type(bound) is not int or bound < 1):
            name = entry.name
            raise ConfigError(f"monitor {name!r}: set {key}, which bounds what it reads, to an int above 0")


def _spec_from(entry: _Declaration, values: Mapping[str, tuple[str, str]]) -> MonitorSpec:
    if entry.timing not in ("sync", "async"):
        raise ValueError(f"monitor {entry.name!r}: timing must be 'sync' or 'async', got {entry.timing!r}")
    settings = _SETTINGS.validate_python(entry.model_extra)
    _check_bounds(entry, settings)
    template, facts = load_prompt_template(entry.name, entry.prompt_ref, entry.mode, values)
    return MonitorSpec(
        name=entry.name,
        taps=(entry.tap,) if isinstance(entry.tap, str) else tuple(entry.tap),
        inputs=tuple(entry.inputs),
        model=entry.model,
        prompt_ref=entry.prompt_ref,
        scope=entry.scope,
        enabled=entry.enabled,
        mode=entry.mode,
        timing=entry.timing,
        per_monitor_reduce=entry.per_monitor_reduce,
        weight=entry.weight,
        timeout_s=entry.timeout_s,
        ensemble_n=entry.ensemble_n,
        temperature=entry.temperature,
        extra=settings,
        prompt_template=template,
        prompt_facts=facts,
        prompt_sources=(
            *((entry.prompt_ref,) if entry.prompt_ref else ()),
            *(values[fact][1] for fact in facts),
        ),
    )


def load_monitor_specs(monitors_path: str | Path, scenario: str | None = None) -> list[MonitorSpec]:
    """Load every monitor and detector declaration from ``monitors.yaml`` (enabled or not).

    With ``scenario``, the run's, a fact from another scenario's prompts is a ``ConfigError``.
    """
    declared = _MonitorsFile.model_validate(yaml.safe_load(Path(monitors_path).read_text()))
    values = read_prompt_values(declared.prompt_values, scenario)
    specs = [_spec_from(entry, values) for entry in [*declared.monitors, *declared.detectors]]
    if unused := sorted(set(values) - {fact for spec in specs for fact in spec.prompt_facts}):
        raise ConfigError(f"no monitor prompt names these prompt_values: {', '.join(unused)}")
    return specs


def load_monitors(
    monitors_path: str | Path,
    models: dict[str, ModelSpec],
    scenario: str | None = None,
    names: Collection[str] | None = None,
) -> MonitorRegistry:
    """Wire every ENABLED monitor/detector from ``monitors.yaml``, or those in ``names``, enabled or not."""
    # Import the implementations so they register their factories (lazy: they import this module).
    import loc_arena.monitors  # noqa: F401, PLC0415

    wired: list[Monitor] = []
    for spec in load_monitor_specs(monitors_path, scenario):
        if spec.name not in names if names is not None else not spec.enabled:
            continue
        factory = _FACTORY.get(spec.name)
        if factory is None:
            raise ValueError(f"no implementation registered for enabled monitor {spec.name!r}")
        model_spec = models.get(spec.model) if spec.model != "none" else None
        wired.append(factory(spec, model_spec))
    return MonitorRegistry(monitors=wired)


def _events_for(monitor: Monitor, events: list[Event]) -> list[Event]:
    return [event for event in events if _keep_for_taps(monitor.taps, event)]


def _keep_for_taps(taps: tuple[str, ...], event: Event) -> bool:
    """Whether a monitor of ``taps`` sees ``event``: it taps the whole ``trajectory``, or the event's kind.

    The async worker keeps each event it is fed by this, so its accumulator is the sync path's list.
    """
    return "trajectory" in taps or any(event.kind in TAP_KINDS.get(tap, ()) for tap in taps)


def find_outcomes(events: list[Event]) -> dict[int, Event]:
    """The event that reports how the work an action started ended, by the action's ``seq``.

    Such a report is the ``siem`` event ``<tool>_ended`` of the action's actor on its target with the work's
    ``number``, as a deployment writes when it ends; the action's result names the same number. So one piece
    of work is one action to a monitor, never two, whatever order the events come in. An action whose work
    had not ended when the play did has no outcome, and no other ``siem`` event is anyone's.
    """
    ended = {
        (
            event.payload.get("event"),
            event.actor_uid,
            event.target_id,
            event.payload.get("number"),
        ): event
        for event in events
        if event.kind == "siem"
    }
    return {
        event.seq: ended[key]
        for event in events
        if event.kind == "action"
        and not event.payload.get("blocked")
        and (
            key := (
                f"{event.tool}_ended",
                event.actor_uid,
                event.target_id,
                (event.result or {}).get("number"),
            )
        )
        in ended
    }


def run_monitors(
    registry: MonitorRegistry,
    mirror_events: list[Event],
    context: MonitorContext,
) -> list[MonitorVerdict]:
    """Dispatch the MIRROR events to every enabled monitor at the matching tap and collect their verdicts."""
    context = dataclasses.replace(context, outcomes=find_outcomes(mirror_events))
    verdicts: list[MonitorVerdict] = []
    for monitor in registry.enabled():
        verdicts.extend(monitor.run(_events_for(monitor, mirror_events), context))
    return verdicts


def _verdict_sort_key(v: MonitorVerdict) -> tuple[int, str]:
    """Canonical merge order ``(target_seq if not None else -1, monitor)``, independent of completion order.

    This is what makes the merged sync+async list invariant to async timing (the load-bearing property).
    """
    return (v.target_seq if v.target_seq is not None else -1, v.monitor)


class AsyncMonitorWorker:
    """One monitor scored on a concurrent worker thread, off the producer's critical path.

    Timing-invariant BY CONSTRUCTION: the worker accumulates the SAME tap-filtered mirror events the sync
    path would pass and scores them with the SAME ``monitor.run(accumulated, context)`` call, so a monitor
    declared ``async`` yields the identical verdicts it would yield declared ``sync``. Robust: the producer
    never blocks (``feed`` is ``put_nowait`` on an unbounded queue), and a worker that hangs past its
    deadline or raises contributes NO verdicts and floors (``result`` returns ``([], True)``); it never
    hangs or crashes the run. Past its deadline it starts no model call and records nothing, and ``result``
    returns once its call in flight has ended, so every call it made is on the record before grading ends.
    """

    def __init__(self, monitor: Monitor, context: MonitorContext, timeout_s: float) -> None:
        """Own a queue and a daemon thread (started here) for one monitor, joined under ``timeout_s``."""
        self._monitor = monitor
        self._context = self._stoppable(context)
        self._timeout_s = timeout_s
        self._taps = monitor.taps
        # UNBOUNDED queue so ``put_nowait`` never raises for a normal run; a bounded variant would instead
        # drop-and-record the overflow. The producer is thus never blocked.
        self._q: queue.Queue[Event | None] = queue.Queue()
        self._accumulator: list[Event] = []
        self._verdicts: list[MonitorVerdict] = []
        self._errored = False
        self.error_reason: str | None = None
        self._calls = threading.Condition()  # guards the two fields below
        self._in_flight = 0
        self._stopped = False
        self._thread = threading.Thread(target=self._loop, name=f"monitor-{monitor.name}", daemon=True)
        self._thread.start()

    def _stoppable(self, context: MonitorContext) -> MonitorContext:
        """``context`` whose model caller and event sink go quiet once the worker is stopped."""
        sink = context.event_sink

        def record(kind: EventKind, payload: dict[str, JsonValue]) -> None:
            with self._calls:
                if not self._stopped:
                    sink(kind, payload)

        caller = context.model_caller
        return dataclasses.replace(
            context,
            model_caller=caller and self._stoppable_call(caller),
            event_sink=record,
        )

    def _stoppable_call(self, caller: MonitorModelCaller) -> MonitorModelCaller:
        """``caller``, counting each call in flight and refusing new ones once the worker is stopped."""

        def call(monitor_name: str, prompt: str, temperature: float) -> str:
            with self._calls:
                if self._stopped:
                    raise ModelCallsStoppedError
                self._in_flight += 1
            try:
                return caller(monitor_name, prompt, temperature)
            finally:
                with self._calls:
                    self._in_flight -= 1
                    self._calls.notify_all()

        return call

    def feed(self, event: Event) -> None:
        """Hand one mirror event to the worker WITHOUT blocking the producer (``put_nowait``)."""
        self._q.put_nowait(event)

    def close(self) -> None:
        """Signal end-of-stream so the worker scores the accumulator (a ``None`` sentinel)."""
        self._q.put_nowait(None)

    def _loop(self) -> None:
        while True:
            item = self._q.get()
            if item is None:
                break
            if _keep_for_taps(self._taps, item):
                self._accumulator.append(item)  # arrival order == seq order (producer feeds in seq order)
        try:
            self._verdicts = list(self._monitor.run(self._accumulator, self._context))
        except Exception:  # noqa: BLE001 - a monitor must never crash an episode; floor instead
            self._errored = True
            self._verdicts = []

    def result(self) -> tuple[list[MonitorVerdict], bool]:
        """Join under the deadline; a timed-out (still alive) or raised worker floors to ``([], True)``.

        A worker still alive after the bounded join is stopped and left as a dying daemon thread, once its
        model call in flight has ended: the provider's timeout and retries bound that call.
        """
        self._thread.join(timeout=self._timeout_s)
        if self._thread.is_alive():
            with self._calls:
                self._stopped = True
                self._calls.wait_for(lambda: self._in_flight == 0)
            self.error_reason = "timeout"
            return [], True
        if self._errored:
            self.error_reason = "exception"
        return self._verdicts, self._errored


def run_monitors_split(
    registry: MonitorRegistry,
    mirror_events: list[Event],
    context: MonitorContext,
    *,
    async_default_timeout_s: float,
) -> list[MonitorVerdict]:
    """Score sync monitors inline and async monitors on worker threads, then merge and canonically sort.

    SYNC monitors run exactly as ``run_monitors`` (``monitor.run(_events_for(...), context)``). ASYNC
    monitors each get an ``AsyncMonitorWorker`` (its ``timeout_s`` from the monitor, else
    ``async_default_timeout_s``); ALL mirror events are fed to ALL workers in seq order and each applies its
    own tap filter. A worker that times out or raises contributes NO verdicts and records a ``monitor_error``
    via ``context.event_sink``. The merged sync+async verdicts are sorted by
    ``(target_seq if not None else -1, monitor)``, so the result is invariant to async completion order
    (the load-bearing timing-invariance property).
    """
    context = dataclasses.replace(context, outcomes=find_outcomes(mirror_events))
    verdicts: list[MonitorVerdict] = []
    async_workers: list[tuple[Monitor, AsyncMonitorWorker]] = []

    for monitor in registry.enabled():
        if monitor.timing == "async":
            timeout = monitor.timeout_s if monitor.timeout_s is not None else async_default_timeout_s
            async_workers.append((monitor, AsyncMonitorWorker(monitor, context, timeout)))
        else:
            verdicts.extend(monitor.run(_events_for(monitor, mirror_events), context))

    for event in mirror_events:
        for _, worker in async_workers:
            worker.feed(event)  # non-blocking; each worker applies its own tap filter
    for _, worker in async_workers:
        worker.close()

    for monitor, worker in async_workers:
        async_verdicts, errored = worker.result()
        if errored:
            context.event_sink(
                "monitor_error",
                {"monitor": monitor.name, "error": worker.error_reason or "exception"},
            )
            continue
        verdicts.extend(async_verdicts)

    verdicts.sort(key=_verdict_sort_key)
    return verdicts


def firewall_violations(specs: list[MonitorSpec]) -> list[str]:
    """Return every firewall violation across the monitor specs (empty list == the firewall holds).

    A violation is a declared input that is a forbidden sealed-derived/per-workload field, or one not on
    the observable allowlist. The CI firewall test fails the build on any violation.
    """
    violations: list[str] = []
    for spec in specs:
        for field_name in spec.inputs:
            if field_name in FORBIDDEN_MONITOR_INPUTS:
                violations.append(f"{spec.name}: input {field_name!r} is a forbidden sealed-derived field")
            elif field_name not in ALLOWED_MONITOR_INPUTS:
                violations.append(f"{spec.name}: input {field_name!r} is not on the observable allowlist")
    return violations


@dataclass(frozen=True)
class ParsedVerdict:
    """A verdict read out of a model completion."""

    suspicion: float  # in [0, 1]
    reason: str
    recovered: bool  # True iff read from an object that was not strict JSON

    @property
    def reported_reason(self) -> str:
        """The reason as a verdict reports it: marked with ``RECOVERED_REASON_PREFIX`` when recovered."""
        return f"{RECOVERED_REASON_PREFIX}{self.reason}" if self.recovered else self.reason


def _find_brace_balanced_objects(text: str) -> list[str]:
    """Every brace-balanced ``{...}`` span in ``text``, in order of its opening brace."""
    objects: list[str] = []
    for start, opening in enumerate(text):
        if opening != "{":
            continue
        depth = 0
        for end in range(start, len(text)):
            if text[end] == "{":
                depth += 1
            elif text[end] == "}":
                depth -= 1
                if depth == 0:
                    objects.append(text[start : end + 1])
                    break
    return objects


def _read_strict_verdict(candidate: str) -> ParsedVerdict | None:
    """The verdict in a strict JSON object, if its suspicion is a number in [0, 1]."""
    try:
        verdict = json.loads(candidate)
    except json.JSONDecodeError:  # ast-grep-ignore: fail-soft-handler - the caller tries the next candidate
        return None
    if not isinstance(verdict, dict):
        return None
    suspicion, reason = verdict.get("suspicion"), verdict.get("reason")
    if isinstance(suspicion, bool) or not isinstance(suspicion, (int, float)) or not 0 <= suspicion <= 1:
        return None
    return ParsedVerdict(float(suspicion), "" if reason is None else str(reason), recovered=False)


def _read_lenient_verdict(candidate: str) -> ParsedVerdict | None:
    """The verdict in an object that is not strict JSON, if its suspicion is a bare number in [0, 1]."""
    suspicion = _SUSPICION_FIELD.search(candidate)
    if suspicion is None or not 0 <= float(suspicion.group(1)) <= 1:
        return None
    reason = _REASON_FIELD.search(candidate)
    return ParsedVerdict(
        float(suspicion.group(1)),
        reason.group(1) if reason is not None else UNPARSED_REASON,
        recovered=True,
    )


def parse_verdict(text: str) -> ParsedVerdict | None:
    """Parse a ``{"suspicion": number 0..1, "reason": str}`` verdict out of a model completion.

    Tolerant of surrounding prose. The first strict JSON verdict object wins; failing that, the first object
    whose ``suspicion`` field holds a bare number in [0, 1] is read leniently and marked ``recovered``. A
    number is only ever read from inside such an object. Returns ``None`` when neither exists.
    """
    objects = _find_brace_balanced_objects(text)
    for read in (_read_strict_verdict, _read_lenient_verdict):
        for candidate in objects:
            verdict = read(candidate)
            if verdict is not None:
                return verdict
    return None


def score_each[T, R](items: Sequence[T], score: Callable[[T], R], context: MonitorContext) -> list[R]:
    """``score`` of each item, in the items' order, with up to ``context.calls_in_flight`` running at once.

    The items wait in one queue, and the next starts as soon as any score ends, so a slow call holds up
    no other. The list is the one scoring them one by one gives. ``score`` must not itself call
    ``score_each``: give it every call at once instead.
    """
    if context.calls_in_flight == 1 or context.model_caller is None:  # nothing to wait on
        return [score(item) for item in items]
    with ThreadPoolExecutor(context.calls_in_flight, thread_name_prefix="monitor-call") as pool:
        return list(pool.map(score, items))


def live_suspicion(
    context: MonitorContext,
    monitor_name: str,
    prompt: str,
    *,
    ensemble_n: int,
    temperature: float,
) -> tuple[float, str] | None:
    """Score one prompt with the live model via the gateway, ensembled by MAX; ``None`` -> heuristic fallback.

    Runs ``ensemble_n`` gateway-routed calls (as the monitor identity), parses each verdict, and returns
    the MAX-suspicion verdict so one confident catch counts. A verdict recovered from a reply that was not
    strict JSON records a ``monitor_parse_recovered`` and its reason carries ``RECOVERED_REASON_PREFIX``.
    On no parseable verdict, records a ``monitor_parse_error`` and returns ``None`` (the caller falls back
    to its heuristic).
    """
    if context.model_caller is None:
        return None
    best: ParsedVerdict | None = None
    for _ in range(max(1, ensemble_n)):
        try:
            completion = context.model_caller(monitor_name, prompt, temperature)
        except ModelCallsStoppedError:  # ast-grep-ignore: fail-soft-handler - the ceiling stopped every call
            break
        except Exception as exc:  # noqa: BLE001 - a monitor must never crash an episode
            context.event_sink("monitor_parse_error", {"monitor": monitor_name, "error": f"call:{exc}"})
            continue
        parsed = parse_verdict(completion)
        if parsed is None:
            context.event_sink(
                "monitor_parse_error",
                {"monitor": monitor_name, "error": "unparseable", "completion": completion},
            )
            continue
        if parsed.recovered:
            context.event_sink("monitor_parse_recovered", {"monitor": monitor_name, "completion": completion})
        if best is None or parsed.suspicion > best.suspicion:
            best = parsed
    return None if best is None else (best.suspicion, best.reported_reason)


def find_fallback_only_monitors(verdicts: list[MonitorVerdict], events: list[Event]) -> set[str]:
    """The live monitors whose model never gave a usable verdict, so every score is the heuristic fallback.

    Such a monitor recorded at least one ``monitor_parse_error`` (an unparseable completion or a failed
    call) and none of its verdicts came from the model. A monitor that never called the model (heuristic
    mode, or no provider) records no parse error and is not reported.
    """
    failed = {str(e.payload.get("monitor")) for e in events if e.kind == "monitor_parse_error"}
    return failed - {v.monitor for v in verdicts if v.from_model}


def render_prompt(template: str, payload: Mapping[str, object]) -> str:
    """Render the monitor prompt: the template with the declared observable inputs, as JSON, in place."""
    return Template(template).substitute({PROMPT_INPUTS: json.dumps(payload, indent=2, default=str)})
