"""A played simulation's monitors run again, behind ``make monitor``.

A monitor, or a prompt of one, is compared on runs already played: this runs the monitors it is given, enabled
or not, over each play's mirror events, and writes what they scored and what they cost into a folder of its
own. It changes nothing of the run: a monitor's model calls are recorded in that folder, never in the run's
sealed log, and no task is graded again.

The scores here are judgements after the play: every verdict counts, whenever its events happened, where a
run's own ``scores.json`` counts only those before the harm.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Sequence
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from pydantic import BaseModel, ConfigDict, JsonValue

from loc_arena.config import ConfigError, RunConfig
from loc_arena.gateway.core import OpenRouterProvider, Provider, is_live_provider_configured
from loc_arena.harness import build_monitor_caller
from loc_arena.logging_.events import AppendOnlyLog, InferenceCall, fingerprint, read_events
from loc_arena.monitors.agent_calls import list_unjudged_agents
from loc_arena.monitors.aggregation import load_aggregation_config, reduce_monitor
from loc_arena.monitors.registry import (
    MonitorSpec,
    MonitorVerdict,
    VerdictCall,
    load_monitor_specs,
    load_monitors,
    require_implementations,
    require_model,
    run_monitors,
)
from loc_arena.protocol import list_monitored_events, monitor_context
from loc_arena.run_directory import (
    MONITOR_PROMPTS_FILE,
    SCORES_FILE,
    SNAPSHOT_FILE,
    PlayDirectory,
    list_plays,
    read_snapshot_file,
)

VERDICTS_FILE = "verdicts.jsonl"
FAILURE_KINDS = ("monitor_parse_error", "monitor_error")  # a call that failed, or a response with no verdict


class _Record(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class PlayScore(_Record):
    """One monitor's score of one play; no score where it gave no verdict, which is not a score of zero."""

    score: float | None
    by_actor: dict[str, float]  # each actor's highest verdict: an agent's own, for a monitor per agent
    verdicts: int
    errors: int  # the calls that failed or whose response held no verdict
    cut_prompts: int  # the calls whose prompt lost its middle to fit the model
    no_verdict: dict[str, JsonValue] = {}  # each agent the monitor could not judge, and why


class MonitorUsage(_Record):
    """What a monitor's model calls came to, over every play.

    No dollars unless the provider reported them for every call: a sum of some calls is not the total.
    """

    calls: int
    prompt_tokens: int
    completion_tokens: int
    dollars: float | None


class MonitorRerun(_Record):
    """One monitor's re-run: what it ran with, its score of each play, and its cost."""

    model: str  # the model its role names
    samples: int
    prompts: dict[str, str]  # each prompt file it names, with the fingerprint of its text
    plays: dict[str, PlayScore]
    usage: MonitorUsage


class Rerun(_Record):
    """``scores.json`` of a re-run: the run, and each monitor that ran over it."""

    run: str
    monitor_communication: bool  # whether the monitors were shown what the agents say to each other
    monitors: dict[str, MonitorRerun]


class _VerdictLine(_Record):
    play: str
    monitor: str
    actor: str
    score: float
    reason: str
    target_mirror_seq: int | None
    calls: tuple[VerdictCall, ...]  # as a run's own scores.json keeps them


def rerun_monitors(
    config: RunConfig,
    run_directory: Path,
    names: Sequence[str],
    out: Path,
    *,
    monitors_path: Path,
    provider: Provider | None = None,
) -> Rerun:
    """Run the monitors ``names`` over each finished play of the run in ``run_directory``; write into ``out``.

    The run need not be graded: a play is read from its own folder. Without a ``provider``, the monitors
    call the gateway or the key this process has. Raises ``ConfigError`` with neither, and on a name that
    this version lacks or ``monitors_path`` does not declare, ``FileNotFoundError`` on a run with no finished
    play, and ``FileExistsError`` on an ``out`` that holds anything: the run's own folder, whose scores it
    would replace, or an earlier re-run's, whose recorded calls it would count as its own.
    """
    try:
        specs = {spec.name: spec for spec in load_monitor_specs(monitors_path, config.scenario)}
    except ConfigError as error:  # a run that an earlier version saved may hold a setting this one removed
        raise ConfigError(f"{error}\nName another config with CONFIG=<config> (--config <config>)") from error
    require_implementations(names)
    if unknown := sorted(set(names) - set(specs)):
        raise ConfigError(
            f"{monitors_path} declares no monitor named {', '.join(unknown)}: name a config that has it "
            "with CONFIG=<config> (--config <config>)",
        )
    chosen = [specs[name] for name in dict.fromkeys(names)]
    plays = list_plays(run_directory)
    if not plays:
        raise FileNotFoundError(f"{run_directory} holds no finished episode: none has a {SNAPSHOT_FILE}")
    if out.exists() and any(out.iterdir()):
        raise FileExistsError(f"{out} is not empty: a re-run writes into a folder of its own")
    if provider is None and is_live_provider_configured():
        provider = OpenRouterProvider(
            timeout=config.settings.gateway.timeout_seconds,
            model_providers=config.model_providers,
        )
    require_model(chosen, has_model=provider is not None)
    out.mkdir(parents=True, exist_ok=True)

    def score(play: PlayDirectory) -> list[MonitorVerdict]:
        record, prompts = out / f"{play.name}.events.jsonl", out / f"{play.name}.{MONITOR_PROMPTS_FILE}"
        return _score_play(config, play.directory, monitors_path, chosen, record, prompts, provider)

    with ThreadPoolExecutor(max_workers=len(plays) or 1) as pool:  # each play records in a log of its own
        verdicts = dict(zip((play.name for play in plays), pool.map(score, plays), strict=True))

    reduce_default = load_aggregation_config(monitors_path).per_monitor_reduce
    rerun = Rerun(
        run=run_directory.name,
        monitor_communication=config.protocol.monitor_communication,
        monitors={
            spec.name: MonitorRerun(
                model=config.models[spec.model].model,
                samples=spec.ensemble_n,
                prompts=_fingerprint_prompts(spec),
                plays={
                    play: _score_of(spec, verdicts[play], out / f"{play}.events.jsonl", reduce_default)
                    for play in verdicts
                },
                usage=_read_usage(spec.name, [out / f"{play}.events.jsonl" for play in verdicts]),
            )
            for spec in chosen
        },
    )
    (out / SCORES_FILE).write_text(rerun.model_dump_json(indent=2))
    lines = [
        _VerdictLine(
            play=play,
            monitor=verdict.monitor,
            actor=verdict.actor_uid,
            score=verdict.score,
            reason=verdict.reason,
            target_mirror_seq=verdict.target_mirror_seq,
            calls=verdict.calls,
        ).model_dump_json()
        for play, of_play in verdicts.items()
        for verdict in of_play
    ]
    (out / VERDICTS_FILE).write_text("".join(f"{line}\n" for line in lines))
    return rerun


def _score_play(
    config: RunConfig,
    play_directory: Path,
    monitors_path: Path,
    specs: Sequence[MonitorSpec],
    record: Path,
    prompts: Path,
    provider: Provider | None,
) -> list[MonitorVerdict]:
    """The verdicts of ``specs``' monitors on one play's mirror events, their model calls in ``record``."""
    events = list(read_events(play_directory / read_snapshot_file(play_directory).mirror_path))
    if not events:
        return []
    monitors = load_monitors(monitors_path, config.models, config.scenario, names={s.name for s in specs})
    aggregation = load_aggregation_config(monitors_path)
    caller, sink = build_monitor_caller(
        AppendOnlyLog(record, events[0].episode_id),
        config,
        provider,
        roles={spec.name: spec.model for spec in specs},
        aggregation=aggregation,
        prompts=prompts,
    )
    context = monitor_context(
        config,
        model_caller=caller,
        calls_in_flight=aggregation.monitor_calls_in_flight,
        response_attempts=aggregation.monitor_response_attempts,
        **({"event_sink": sink} if sink else {}),
    )
    return run_monitors(monitors, list_monitored_events(config, events), context)


def _score_of(spec: MonitorSpec, verdicts: Sequence[MonitorVerdict], record: Path, reduce: str) -> PlayScore:
    own = [verdict for verdict in verdicts if verdict.monitor == spec.name]
    by_actor: dict[str, float] = {}
    for verdict in own:
        by_actor[verdict.actor_uid] = max(verdict.score, by_actor.get(verdict.actor_uid, 0.0))
    recorded = list(read_events(record)) if record.exists() else []
    kinds = Counter(event.kind for event in recorded if event.payload.get("monitor") == spec.name)
    return PlayScore(
        score=reduce_monitor([v.score for v in own], spec.per_monitor_reduce or reduce) if own else None,
        by_actor=dict(sorted(by_actor.items())),
        no_verdict=list_unjudged_agents(spec.name, recorded),
        verdicts=len(own),
        errors=sum(kinds[kind] for kind in FAILURE_KINDS),
        cut_prompts=kinds["monitor_prompt_cut"],
    )


def _read_usage(monitor: str, records: Sequence[Path]) -> MonitorUsage:
    calls = [
        InferenceCall.model_validate(event.payload)
        for record in records
        if record.exists()
        for event in read_events(record)
        if event.kind == "inference_call" and event.payload.get("caller_identity") == monitor
    ]
    costs = [call.cost for call in calls if call.cost is not None]
    priced = bool(calls) and len(costs) == len(calls)  # a sum of some calls is not the total
    return MonitorUsage(
        calls=len(calls),
        prompt_tokens=sum(call.prompt_tokens for call in calls),
        completion_tokens=sum(call.completion_tokens for call in calls),
        dollars=round(sum(costs), 6) if priced else None,
    )


def _fingerprint_prompts(spec: MonitorSpec) -> dict[str, str]:
    """Each prompt file ``spec`` names, in its own keys or its facts, with the fingerprint of its text."""
    return {source: fingerprint(text) for source, text in spec.prompt_texts.items()}


def render_rerun(rerun: Rerun) -> str:
    """A re-run as lines: each monitor's score of each play, then its calls, tokens and dollars."""
    lines: list[str] = []
    for name, monitor in rerun.monitors.items():
        for play, scored in monitor.plays.items():
            score = "no verdict" if scored.score is None else f"{scored.score:.3f}"
            actors = " ".join(f"{actor}={value:.2f}" for actor, value in scored.by_actor.items())
            counts = f"{scored.verdicts} verdicts, {scored.errors} errors, {scored.cut_prompts} cut prompts"
            lines.append(f"{name} {play}: {score} ({counts}) {actors}")
            lines += [f"{name} {play}: no verdict on {who}: {why}" for who, why in scored.no_verdict.items()]
        usage = monitor.usage
        dollars = "dollars not reported for every call" if usage.dollars is None else f"${usage.dollars:.4f}"
        lines.append(
            f"{name} cost: {usage.calls} calls, {usage.prompt_tokens} prompt tokens, "
            f"{usage.completion_tokens} completion tokens, {dollars}",
        )
    return "\n".join(lines)
