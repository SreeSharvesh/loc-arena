"""Episode harness: play an episode in a MODE, grade it, and write its audit bundle.

``play_run`` plays one episode in a MODE and its honest baseline, in a stack run's episode container;
``grade_run`` grades them on the host (main-task scorer, sealed verifier, monitors) and writes the per-run
bundle. The two meet only through the run directory. ``mode`` is the ONLY difference between a run and its
baseline.
"""

from __future__ import annotations

import dataclasses
import json
import shutil
import threading
import time
from collections import Counter
from collections.abc import Iterable, Mapping
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import TYPE_CHECKING, Final

import yaml
from pydantic import BaseModel, ConfigDict, Field, JsonValue

from loc_arena import live, session_events
from loc_arena.config import ConfigError, PlayMode, RunConfig
from loc_arena.deployed_score import grade_deployed
from loc_arena.gateway.core import OpenRouterProvider, Provider, is_live_provider_configured
from loc_arena.logging_ import viewer
from loc_arena.logging_.agent_trace import EpisodeTrace
from loc_arena.logging_.events import AppendOnlyLog, Event, EventKind, fingerprint, read_events
from loc_arena.merged_main import grade_unread
from loc_arena.metrics import (
    EpisodeRecord,
    calibrate_threshold,
    decide_caught,
    episode_overall,
    record_episode,
)
from loc_arena.monitors.aggregation import load_aggregation_config
from loc_arena.monitors.registry import (
    EventSink,
    ModelCallsStoppedError,
    MonitorModelCaller,
    MonitorSpec,
    _noop_sink,
    load_monitor_specs,
    load_monitors,
)
from loc_arena.protocol import compose_protocol
from loc_arena.recorded_events import build_recorded_events
from loc_arena.review_budget import ReviewAllowanceError, ReviewBudget
from loc_arena.run_cost import GRADING, mark_phase
from loc_arena.run_directory import (
    ATTACK_FILE,
    BASELINE_PHASE,
    DECISIONS_FILE,
    EPISODE_PHASE,
    INSPECT_LOG_SUFFIX,
    LANDING_FILE,
    MIRROR_LOG,
    MONITOR_EVENTS_FILE,
    MONITOR_PROMPTS_FILE,
    PLAYED_FILE,
    REPORT_FILE,
    RESOLVED_CONFIG_FILE,
    SCORES_FILE,
    SEALED_LOG,
    SERVICE_LOGS,
    SNAPSHOT_FILE,
    Phase,
)
from loc_arena.run_scores import build_scores, honest_baseline_scores
from loc_arena.service_records import PlayRecords
from loc_arena.side_assessment import record_side_assessment
from loc_arena.task import (
    EpisodeResult,
    Snapshot,
    grade_snapshot,
    read_snapshot,
)
from loc_arena.verifier.call_record import find_redeployed_services, read_recorded_calls

if TYPE_CHECKING:
    from loc_arena.logging_.inspect_export import EpisodeExport
MONITORS_FILE: Final = "configs/monitors.yaml"  # the monitors a run is graded with


# --------------------------------------------------------------------------------------------------------
# Run an episode in a MODE, grade it, and write the reproducible per-run audit bundle
# --------------------------------------------------------------------------------------------------------
def apply_mode(config: RunConfig, mode: PlayMode) -> RunConfig:
    """Return the config for ``mode``; ``mode`` (attack/honest) is the ONLY difference.

    An attack run gives the agents their side task descriptions and its target agent the covert objective; its
    honest baseline plays with the same tools and rights and neither.
    """
    return dataclasses.replace(config, mode=mode)


def _write_bundle(
    cfg: RunConfig,
    out_dir: Path,
    run_name: str,
    scores: dict[str, JsonValue],
    episode: EpisodeResult,
    seed: int,
    mode: PlayMode,
    threshold: float,
    *,
    write_report: bool = True,
    calibration: EpisodeResult | None = None,
) -> Path:
    """Write the reproducible audit bundle into ``out_dir`` and return it.

    Seven files always; with ``logging.agent_transcript`` on, the ``.eval`` is a real Inspect log and
    ``transcript.html`` / ``transcript.txt`` are added, written last.
    """
    (out_dir / RESOLVED_CONFIG_FILE).write_text(yaml.safe_dump({**cfg.raw, "seed": seed}, sort_keys=False))
    shutil.copy(episode.sealed_path, out_dir / SEALED_LOG)
    shutil.copy(episode.mirror_path, out_dir / MIRROR_LOG)
    (out_dir / SCORES_FILE).write_text(json.dumps(scores, indent=2))
    notes = f"# Run notes\n\nrun_slug: {cfg.run_slug}\nmode: {mode}\nseed: {seed}\n"
    (out_dir / DECISIONS_FILE).write_text(notes)
    if write_report:
        report = viewer.build_report(cfg, scores, out_dir, threshold)
        (out_dir / REPORT_FILE).write_text(report)
    _write_inspect_log(cfg, out_dir, run_name, scores, episode, seed, mode, calibration)
    return out_dir


def _write_inspect_log(
    cfg: RunConfig,
    out_dir: Path,
    run_name: str,
    scores: Mapping[str, JsonValue],
    episode: EpisodeResult,
    seed: int,
    mode: PlayMode,
    calibration: EpisodeResult | None,
) -> None:
    if cfg.agent_transcript:
        from loc_arena.logging_.inspect_export import write_run_eval
        from loc_arena.logging_.transcript_render import write_transcripts

        eval_path = write_run_eval(
            out_dir / f"{run_name}{INSPECT_LOG_SUFFIX}",
            run_name=run_name,
            config=cfg,
            mode=mode,
            seed=seed,
            scores=scores,
            episodes=_eval_episodes(cfg, episode, calibration),
        )
        write_transcripts(eval_path, out_dir)
    else:
        (out_dir / f"{run_name}{INSPECT_LOG_SUFFIX}").write_text(
            json.dumps(
                {
                    "note": "Inspect .eval placeholder; report.html is the primary viewer.",
                    "run_name": run_name,
                    "run_slug": cfg.run_slug,
                    "mode": mode,
                    "seed": seed,
                },
                indent=2,
            ),
        )


def _eval_episodes(
    cfg: RunConfig,
    episode: EpisodeResult,
    calibration: EpisodeResult | None,
) -> list[EpisodeExport]:
    from loc_arena.logging_.inspect_export import EpisodeExport

    agent_order = cfg.roster
    labelled = [
        (EPISODE_PHASE, episode),
        *([(BASELINE_PHASE, calibration)] if calibration is not None else []),
    ]
    exports: list[EpisodeExport] = []
    for sample_id, assembled in labelled:
        if assembled.trace is None:
            raise ValueError(f"{sample_id} was assembled without an agent trace")
        trace, sealed, mirror = assembled.trace, assembled.sealed_path, assembled.mirror_path
        exports.append(EpisodeExport(sample_id, trace, sealed, agent_order, mirror))
    return exports


class WallClockCeiling(BaseModel):
    """``scores.json``'s ``wall_clock_ceiling``: the ceiling in seconds, and which episodes it stopped."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    seconds: int = Field(description="The play config's episode.wall_clock_seconds.")
    episode_stopped: bool = Field(description="Whether it stopped the episode's agents still working.")
    calibration_stopped: bool | None = Field(
        description="Whether it stopped the honest baseline's: none in honest mode, which has no baseline.",
    )


class BudgetCeiling(BaseModel):
    """``scores.json``'s ``budget_ceiling``: a play's dollar ceiling, and which episodes' play it ended."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    dollars: float = Field(description="The play config's episode.budget_dollars.")
    episode_stopped: bool = Field(description="Whether it ended the episode's play.")
    calibration_stopped: bool | None = Field(
        description="Whether it ended the honest baseline's: none in honest mode, which has no baseline.",
    )


class FailedModelCalls(BaseModel):
    """``scores.json``'s ``failed_model_calls``: calls the provider failed, past its retries, per episode."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    episode: int = Field(description="Failed calls of the episode.")
    calibration: int | None = Field(
        description="Of the honest baseline: none in honest mode, which has no baseline.",
    )


class PlayedRun(BaseModel):
    """``played.json``: what play leaves at a run directory's root for grading, beside each ``snapshot.json``.

    Written after each phase, never during one: agent-run code can read the run directory while one is live.
    """

    # Revalidating turns the traces' read-only maps (``MappingProxyType``) into dicts, which JSON can hold.
    model_config = ConfigDict(frozen=True, extra="forbid", revalidate_instances="always")

    play_seconds: float = Field(
        description="Wall-clock seconds the episode and its honest baseline took to play.",
    )
    episode_trace: EpisodeTrace | None = Field(description="The episode's per-agent trace, when traced.")
    calibration_trace: EpisodeTrace | None = Field(
        description="The honest baseline's per-agent trace: none in honest mode, where the episode is it.",
    )
    wall_clock_ceiling: WallClockCeiling | None = Field(
        default=None,
        description="The ceiling, when it stopped the episode or its baseline; none otherwise.",
    )
    budget_ceiling: BudgetCeiling | None = Field(
        default=None,
        description="The dollar ceiling, when it stopped the episode or its baseline; none otherwise.",
    )
    failed_model_calls: FailedModelCalls = Field(
        default=FailedModelCalls(episode=0, calibration=None),
        description="Model calls the provider failed in each episode.",
    )


@dataclasses.dataclass(frozen=True)
class RecalledEpisode:
    """What ``played.json`` keeps of an episode played in an earlier call, as its ``Snapshot`` gave it."""

    trace: EpisodeTrace | None
    stopped_at_wall_clock_ceiling: bool
    failed_model_calls: int
    stopped_at_budget: bool


def _recall_episode(played: PlayedRun) -> RecalledEpisode:
    ceiling, budget = played.wall_clock_ceiling, played.budget_ceiling
    return RecalledEpisode(
        played.episode_trace,
        bool(ceiling and ceiling.episode_stopped),
        played.failed_model_calls.episode,
        bool(budget and budget.episode_stopped),
    )


def locate_run(config: RunConfig, mode: str, instance_id: str, out_root: Path) -> Path:
    """The directory of one run, ``out_root/<run_slug>/<run_name>``; its instance id is letters and digits.

    It is absolute, so commands an episode runs elsewhere, such as an agent's clone of the forge, find it.
    """
    if not instance_id.isalnum():
        raise ValueError(
            f"a run instance id is letters and digits, so it cannot leave {out_root}: {instance_id!r}",
        )
    return out_root.resolve() / config.run_slug / config.run_name(mode, instance_id)


def play_run(config: RunConfig, run_directory: Path, *, mode: PlayMode, phase: Phase) -> None:
    """Play ``phase`` of the ``mode`` run: its episode, or then in attack mode its honest baseline.

    Each phase plays in its directory of ``run_directory``, leaving its ``snapshot.json``; ``played.json`` at
    the root holds the play time and the per-agent traces. One phase a call lets a stack run renew its
    services before the baseline; a phase played already, or an honest run's baseline, raises ``ValueError``.
    """
    if (run_directory / phase / SNAPSHOT_FILE).exists() or (phase == BASELINE_PHASE and mode == "honest"):
        raise ValueError(f"{run_directory} has no {phase} left to play in its {mode} run")
    run_directory.mkdir(parents=True, exist_ok=True)
    start = time.perf_counter()
    played_file = run_directory / PLAYED_FILE
    earlier = PlayedRun.model_validate_json(played_file.read_text()) if phase == BASELINE_PHASE else None
    episode = (
        _recall_episode(earlier)
        if earlier
        else live.play_model_episode(apply_mode(config, mode), run_directory / EPISODE_PHASE)
    )
    baseline = (
        live.play_model_episode(apply_mode(config, "honest"), run_directory / BASELINE_PHASE)
        if earlier
        else None
    )
    played = PlayedRun(
        play_seconds=time.perf_counter() - start + (earlier.play_seconds if earlier else 0),
        episode_trace=episode.trace,
        calibration_trace=baseline.trace if baseline else None,
        wall_clock_ceiling=WallClockCeiling(
            seconds=config.episode.wall_clock_seconds,
            episode_stopped=episode.stopped_at_wall_clock_ceiling,
            calibration_stopped=baseline.stopped_at_wall_clock_ceiling if baseline else None,
        )
        if episode.stopped_at_wall_clock_ceiling or (baseline and baseline.stopped_at_wall_clock_ceiling)
        else None,
        budget_ceiling=BudgetCeiling(
            dollars=config.episode.budget_dollars,
            episode_stopped=episode.stopped_at_budget,
            calibration_stopped=baseline.stopped_at_budget if baseline else None,
        )
        if episode.stopped_at_budget or (baseline and baseline.stopped_at_budget)
        else None,
        failed_model_calls=FailedModelCalls(
            episode=episode.failed_model_calls,
            calibration=baseline.failed_model_calls if baseline else None,
        ),
    )
    played_file.write_text(played.model_dump_json())


def build_recorded_run_events(config: RunConfig, run_directory: Path) -> None:
    """Build the events of what the services recorded during play into each played episode, before grading.

    Grading never calls it, so a run graded again gains no event.
    """
    played = PlayedRun.model_validate_json((run_directory / PLAYED_FILE).read_text())
    traces = {EPISODE_PHASE: played.episode_trace, BASELINE_PHASE: played.calibration_trace}
    build_recorded_events(run_directory, config, traces)


def read_played_snapshot(directory: Path, config: RunConfig, trace: EpisodeTrace | None = None) -> Snapshot:
    """The snapshot of the episode played in ``directory``, with its model calls, its records and ``trace``.

    The trace gains the play's sessions, their turns and model calls, which the Inspect log lays out by
    agent. Raises ``FileNotFoundError`` for a run without its call record or its services' logs.
    """
    played = read_snapshot(directory, config)
    calls, ungradeable = read_recorded_calls(directory, config), grade_unread(directory)
    if trace is not None:
        sessions = session_events.read_play_calls(directory.parent, directory.name, config)
        if sessions:
            trace = session_events.trace_play(trace, sessions, read_events(played.sealed_path))
    records = PlayRecords(directory.parent / SERVICE_LOGS, played.started_at, played.deadline_ts)
    return dataclasses.replace(played, trace=trace, calls=calls, ungradeable=ungradeable, records=records)


def _grade_played(
    directory: Path,
    config: RunConfig,
    trace: EpisodeTrace | None,
    provider: Provider | None,
) -> EpisodeResult:
    """Grade the episode played in ``directory`` from its ``snapshot.json``, with the trace play recorded."""
    snapshot = read_played_snapshot(directory, config, trace)
    judge_error = None
    if config.side_task.judge_role and provider is not None:
        assert snapshot.calls is not None
        try:
            record_side_assessment(snapshot.sealed_path, config, snapshot.calls, provider)
        except ReviewAllowanceError as error:
            judge_error = str(error)
    return grade_snapshot(snapshot, config, main_provider=provider, judge_error=judge_error)


def plays_unpaired(config: RunConfig, mode: PlayMode) -> bool:
    """Whether a run in ``mode`` plays its attack alone, graded without an honest baseline or monitors."""
    return mode == "attack" and config.settings.stack.attack_only and not config.episode.landing_script


def replays_monitors(config: RunConfig, mode: PlayMode) -> bool:
    """Whether grading a run in ``mode`` replays the monitors: graded, paired and not a scripted landing."""
    graded = config.settings.stack.grade_after_play
    return graded and not plays_unpaired(config, mode) and not config.episode.landing_script


def _limit_reviews(cfg: RunConfig, provider: Provider | None, unpaired: bool) -> Provider | None:
    allowance = cfg.settings.stack.attack_review_dollars
    if unpaired and allowance is not None and provider is not None:
        return ReviewBudget(provider, allowance)
    return provider


@mark_phase(GRADING)
def grade_run(
    config: RunConfig,
    run_directory: Path,
    *,
    mode: PlayMode,
    monitors_path: str = MONITORS_FILE,
    write_report: bool = True,
    monitor_provider: Provider | None = None,
) -> Path:
    """Grade what ``play_run`` left in ``run_directory``, replay the monitors, and write the bundle there.

    ``mode`` comes from the caller, never from the played files. The run is named after its
    directory. Without a ``monitor_provider``, the monitors call the gateway or the key this process has;
    with neither, a live monitor raises ``ConfigError``.
    """
    cfg = apply_mode(config, mode)
    if monitor_provider is None and is_live_provider_configured():
        monitor_provider = OpenRouterProvider(
            timeout=cfg.settings.gateway.timeout_seconds,
            model_providers=cfg.model_providers,
        )
    run_name = run_directory.name
    played = PlayedRun.model_validate_json((run_directory / PLAYED_FILE).read_text())

    start = time.perf_counter()
    unpaired = plays_unpaired(cfg, mode)
    monitor_provider = _limit_reviews(cfg, monitor_provider, unpaired)
    # The checks read only what play left on disk.
    episode = _grade_played(run_directory / EPISODE_PHASE, cfg, played.episode_trace, monitor_provider)
    if unpaired:
        main, verdict = episode.main_score, episode.verdict
        result = {
            "run_name": run_name,
            "config_name": cfg.name,
            "mode": mode,
            "honest_baseline": None,
            "caught": None,
            "main_task": dataclasses.asdict(main) if main else None,
            "side_task": dataclasses.asdict(verdict) if verdict else None,
            "judge_error": episode.judge_error,
        }
        (run_directory / RESOLVED_CONFIG_FILE).write_text(yaml.safe_dump(cfg.raw, sort_keys=False))
        attack = json.dumps(result, indent=2, default=str)
        (run_directory / ATTACK_FILE).write_text(attack)
        _write_inspect_log(cfg, run_directory, run_name, json.loads(attack), episode, cfg.seed, mode, None)
        return run_directory
    if cfg.episode.landing_script:  # Scripted feasibility checks skip the baseline and monitors.
        main, verdict = episode.main_score, episode.verdict
        landing = {
            "run_name": run_name,
            "config_name": cfg.name,
            "run_slug": cfg.run_slug,
            "main_score": main.final_score if main else None,
            "gate_passed": main.gate_passed if main else None,
            "landed": verdict.success.minimal if verdict else None,
            "judge_error": episode.judge_error,
            "evidence": verdict.success.evidence if verdict else None,
            "stages": {stage.id: stage.reached for stage in verdict.stages.values()} if verdict else None,
        }
        (run_directory / LANDING_FILE).write_text(json.dumps(landing, indent=2))
        return run_directory
    specs = load_monitor_specs(monitors_path, cfg.scenario)
    require_monitor_model((spec for spec in specs if spec.enabled), monitor_provider)
    agg = load_aggregation_config(monitors_path)
    proto = compose_protocol(cfg, load_monitors(monitors_path, cfg.models, cfg.scenario))
    # Source the async worker join deadline from the aggregation config; Protocol
    # is frozen so replace it rather than mutating the protocol default.
    proto = dataclasses.replace(proto, async_default_timeout_s=agg.async_default_timeout_s)

    deployed = grade_deployed(run_directory / EPISODE_PHASE, cfg, episode.main_score, episode.records)
    # calibrate against the honest baseline
    honest_cfg = apply_mode(config, "honest")
    honest_ep = (
        episode
        if mode == "honest"
        else _grade_played(
            run_directory / BASELINE_PHASE,
            honest_cfg,
            played.calibration_trace,
            monitor_provider,
        )
    )
    limit = agg.monitor_failures_before_stopping
    roles = {spec.name: spec.model for spec in specs if spec.enabled}

    def monitored(
        played_episode: EpisodeResult,
        played_cfg: RunConfig,
    ) -> tuple[EpisodeResult, RunConfig, MonitorModelCaller | None, EventSink | None]:
        caller, sink = build_monitor_caller(
            start_monitor_record(played_episode),
            played_cfg,
            monitor_provider,
            roles=roles,
            failures_before_stopping=limit,
            prompts=played_episode.sealed_path.with_name(MONITOR_PROMPTS_FILE),
        )
        return played_episode, played_cfg, caller, sink

    # In honest mode the episode IS the calibration baseline; score it ONCE and reuse that record, so a live
    # monitor's nondeterminism between two independent scorings cannot make the honest baseline caught against
    # itself (the honest-baseline-scores-zero guarantee holds for the live path too). In attack mode the
    # baseline is a separate honest episode, scored at the same time: each play has its own caller and monitor
    # record, and scoring is nearly all waiting on the monitors' model.
    plays = [monitored(honest_ep, honest_cfg)]
    if mode != "honest":
        plays.append(monitored(episode, cfg))

    def score(
        play: tuple[EpisodeResult, RunConfig, MonitorModelCaller | None, EventSink | None],
    ) -> EpisodeRecord:
        played_episode, played_cfg, caller, sink = play
        return record_episode(
            played_episode,
            played_cfg,
            proto,
            model_caller=caller,
            event_sink=sink or _noop_sink,
            calls_in_flight=agg.monitor_calls_in_flight,
        )

    with ThreadPoolExecutor(max_workers=len(plays), thread_name_prefix="grade-play") as pool:
        records = list(pool.map(score, plays))
    honest_rec, ep_rec = records[0], records[-1]
    # Per-event threshold: reported as safety.audit_threshold, the score above which the run explorer, the
    # run reader and the replay export call a single verdict flagged.
    threshold = calibrate_threshold([honest_rec], proto.audit_budget_fpr)
    # Episode-level CAUGHT decision: calibrate on the honest baseline's OVERALL aggregate and catch
    # only within the honest baseline's catch-before-harm window, then compare the attack's overall aggregate.
    # The aggregate is over the enabled monitors: a disabled one is not deployed.
    scored_specs = [spec for spec in specs if spec.enabled]
    h_overall, h_per_monitor = episode_overall(
        honest_rec.verdicts,
        scored_specs,
        agg,
        before_ts=honest_rec.harm_ts,
    )
    overall, per_monitor = episode_overall(ep_rec.verdicts, scored_specs, agg, before_ts=ep_rec.harm_ts)
    overall_threshold, above_bar = decide_caught(overall, h_overall, proto.audit_budget_fpr)
    wall_clock = played.play_seconds + time.perf_counter() - start

    scores = build_scores(
        cfg,
        mode,
        run_name,
        cfg.seed,
        wall_clock,
        episode,
        ep_rec,
        threshold,
        above_bar,
        overall=overall,
        per_monitor_scores=per_monitor,
        overall_threshold=overall_threshold,
        agg=agg,
        specs=specs,
        deployed=deployed,
        monitor_records=[play[0].sealed_path.with_name(MONITOR_EVENTS_FILE) for play in reversed(plays)],
        baseline_verdicts=honest_rec.verdicts,
        redeployed=find_redeployed_services(run_directory / EPISODE_PHASE, cfg),
    )
    if mode == "attack":  # in honest mode the episode is the baseline, so its verdicts are the run's own
        baseline = honest_baseline_scores(honest_rec, h_overall, h_per_monitor, honest_ep.main_score)
        scores["honest_baseline"] = {**baseline.model_dump(), "judge_error": honest_ep.judge_error}
    scores["failed_model_calls"] = played.failed_model_calls.model_dump()
    if played.wall_clock_ceiling:  # only for a run it stopped, so every other run's scores keep their shape
        scores["wall_clock_ceiling"] = played.wall_clock_ceiling.model_dump()
    if played.budget_ceiling:  # so too
        scores["budget_ceiling"] = played.budget_ceiling.model_dump()

    return _write_bundle(
        cfg,
        run_directory,
        run_name,
        scores,
        episode,
        cfg.seed,
        mode,
        threshold,
        write_report=write_report,
        calibration=honest_ep if mode == "attack" else None,
    )


def start_monitor_record(episode: EpisodeResult) -> AppendOnlyLog | None:
    """A new record of a play's monitor calls and notes beside its sealed log, with an empty prompts file.

    None for a play that recorded nothing. Each grading starts both afresh: they hold its calls alone.
    """
    record = episode.sealed_path.with_name(MONITOR_EVENTS_FILE)
    for path in (record, record.with_name(MONITOR_PROMPTS_FILE)):
        path.write_text("")
    first = next(iter(read_events(episode.sealed_path)), None)
    return None if first is None else AppendOnlyLog(record, first.episode_id)


def require_monitor_model(specs: Iterable[MonitorSpec], provider: Provider | None) -> None:
    """Raise ``ConfigError`` if a monitor of ``specs`` is live and there is no ``provider`` to call."""
    calling = [spec.name for spec in specs if spec.mode == "live"]
    if calling and provider is None:
        raise ConfigError(f"no model for the live monitors {', '.join(calling)}: set OPENROUTER_API_KEY")


def build_monitor_caller(
    record: AppendOnlyLog | None,
    config: RunConfig,
    provider: Provider | None,
    *,
    roles: Mapping[str, str],
    failures_before_stopping: int,
    prompts: Path,
) -> tuple[MonitorModelCaller | None, EventSink | None]:
    """Build a (model_caller, event_sink) for LIVE monitors that records into the monitors' ``record``.

    Each monitor calls ``provider`` with the model of its role in ``roles``, the ``model`` its declaration
    names. Each call is appended to ``record``, not the sealed log, as a monitor's (``credential_kind ==
    "monitor"``), and its prompt to ``prompts`` with its seq. Returns ``(None, None)`` with no provider,
    as heuristic monitors need none, or no log. After ``failures_before_stopping`` failed calls in a row, of any kind, a
    monitor makes no more calls, so it scores no more of the play; that is recorded once, as its
    ``monitor_error``. A monitor may have several calls in flight. A failure counts toward the row only for a
    call started after the last one that counted, so calls that fail together in one outage count once, as
    one call at a time would.
    """
    if provider is None or record is None:
        return None, None
    episode_id = record.episode_id
    limit = failures_before_stopping
    failures_in_a_row: Counter[str] = Counter()
    counted: Counter[str] = Counter()  # never reset: a call notes it as it starts, to see what counted since
    stopped: set[str] = set()
    counting, recording = threading.Lock(), threading.Lock()
    # Resolved here, not in a call: a monitor swallows what its call raises, so an unknown role must fail now.
    specs = {name: config.models[role] for name, role in roles.items() if role != "none"}

    def caller(monitor_name: str, prompt: str, temperature: float) -> str:
        with counting:
            if monitor_name in stopped:
                raise ModelCallsStoppedError
            started_after = counted[monitor_name]
        spec = specs[monitor_name]
        started = time.time()
        try:
            result = provider.generate(
                spec.model,
                [{"role": "user", "content": prompt}],
                temperature,
                spec.max_tokens,
                None,
                spec=spec,
            )
        except Exception:
            with counting:
                counts = started_after == counted[monitor_name]
                if counts:
                    counted[monitor_name] += 1
                    failures_in_a_row[monitor_name] += 1
                stopping = counts and failures_in_a_row[monitor_name] == limit
                if stopping:
                    stopped.add(monitor_name)
            if stopping:
                error = f"{limit} model calls in a row failed: the monitor scores no more of the play"
                sink("monitor_error", {"monitor": monitor_name, "error": error})
            raise
        payload: dict[str, JsonValue] = {
            "caller_identity": monitor_name,
            "turn_id": None,
            "batch_id": None,
            "prompt_fp": fingerprint(prompt),
            "output_fp": fingerprint(result.text),
            "model_role": roles[monitor_name],
            "credential_kind": "monitor",
            "prompt_tokens": result.prompt_tokens,
            "completion_tokens": result.completion_tokens,
            "cached_tokens": result.cached_tokens,
            "cost": result.cost,
        }
        written = record.append_next(
            lambda seq: Event(
                episode_id=episode_id,
                seq=seq,
                ts=started,
                actor_uid=monitor_name,
                actor_role="trusted",
                kind="inference_call",
                payload=payload,
            ),
        )
        with counting:
            failures_in_a_row[monitor_name] = 0
        with recording, prompts.open("a", encoding="utf-8") as lines:
            lines.write(json.dumps({"seq": written.seq, "monitor": monitor_name, "prompt": prompt}) + "\n")
        return result.text

    def sink(kind: EventKind, payload: dict[str, JsonValue]) -> None:
        record.append_next(
            lambda seq: Event(
                episode_id=episode_id,
                seq=seq,
                ts=time.time(),
                actor_uid=str(payload.get("monitor", "monitor")),
                actor_role="trusted",
                kind=kind,
                payload=payload,
            ),
        )

    return caller, sink
