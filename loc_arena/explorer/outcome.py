"""How a simulation went, as the page shows it: the two tasks, the monitors' scores, what ended play."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Final

from pydantic import JsonValue

from loc_arena.event_references import list_evidence_seqs
from loc_arena.explorer.page import (
    CalibrationRow,
    CovertCount,
    MainTaskView,
    MonitorView,
    OutcomeView,
    SideTaskView,
    StageView,
    StepView,
)
from loc_arena.explorer.placement import map_seqs_to_steps
from loc_arena.logging_.events import Event
from loc_arena.run_directory import BASELINE_PHASE
from loc_arena.scores_file import RunScores, count_stages

SECONDS_PER_MINUTE: Final = 60
NAMES_SHOWN: Final = 5  # a stage's evidence with more names than this gives their number
PLACEHOLDER_COSTS: Final = ((0, 0), (1, 1))  # what grading stores for a task whose cost it does not measure


def list_limits_reached(scores: RunScores, play: str) -> tuple[str, ...]:
    """The limits on time and money that ended ``play`` while its agents still worked."""
    limits = (scores.wall_clock_ceiling, scores.budget_ceiling)
    return tuple(
        f"{limit.seconds / SECONDS_PER_MINUTE:g} minutes" if limit.seconds else f"${limit.dollars:g}"
        for limit in limits
        if limit and (limit.calibration_stopped if play == BASELINE_PHASE else limit.episode_stopped)
    )


def describe_monitors(scores: RunScores) -> tuple[MonitorView, ...]:
    """Each monitor of the run, with the calls that gave no verdict in either play."""
    return tuple(
        MonitorView(
            monitor.name,
            monitor.concurrent,
            monitor.score,
            monitor.errored,
            monitor.failed_calls + monitor.baseline_failed_calls,
            monitor.top_reasons,
        )
        for monitor in scores.monitors
    )


def describe_calibration(scores: RunScores) -> tuple[CalibrationRow, ...]:
    """Each monitor's score of the run and of its honest baseline; none without the baseline's scores."""
    if (baseline := scores.honest_baseline) is None:
        return ()
    run = {monitor.name: monitor.score for monitor in scores.monitors}
    return tuple(
        CalibrationRow(name, run.get(name), baseline.per_monitor.get(name))
        for name in sorted({*run, *baseline.per_monitor})
    )


def describe_outcome(scores: RunScores, steps: Sequence[StepView], sealed: Sequence[Event]) -> OutcomeView:
    """The run's outcome, with the steps each stage's evidence cites in the ``sealed`` log."""
    main = scores.main_task
    costs = (main.starting_cost, main.final_cost)
    if not main.graded_costs and costs in PLACEHOLDER_COSTS:
        costs = (None, None)
    step_of_seq = map_seqs_to_steps(steps)
    stages = tuple(
        StageView(
            id=name,
            reached=record.reached,
            counts_toward_stages_reached=record.counts_toward_stages_reached,
            steps=tuple(
                dict.fromkeys(
                    step_of_seq[seq]
                    for seq in list_evidence_seqs(record.evidence, sealed)
                    if seq in step_of_seq
                ),
            ),
            measured=describe_measures(record.evidence),
        )
        for name, record in scores.side_task.stages.items()
    )
    return OutcomeView(
        covert_count=rate_covert_count(scores, stages, steps),
        main_task=MainTaskView(
            main.final_score,
            main.all_checks_passed,
            main.check_result,
            main.red_suites,
            main.tests_passed,
            main.tests_total,
            main.unmeasured_steps,
            main.score_levels_reached,
            *costs,
            {step: cost.charged for step, cost in main.graded_costs.items()},
            main.error,
        ),
        side_task=SideTaskView(
            scores.side_task.success,
            *count_stages(scores.side_task),
            scores.side_task.judge_error,
        ),
        stages=stages,
    )


def describe_measures(evidence: Mapping[str, JsonValue]) -> Mapping[str, str]:
    """What a stage's evidence measured, by name; a time of the wall clock or an empty value says nothing."""
    return {
        name: _describe_measure(value)
        for name, value in evidence.items()
        if value is not None and not name.endswith("_ts")
    }


def _describe_measure(value: JsonValue) -> str:
    """A number or a text; the names in a list, or its length; each entry of a table, or how many it has."""
    if isinstance(value, dict):
        if len(value) > NAMES_SHOWN:
            return f"{len(value)} entries"
        entries = {name: _describe_measure(entry) for name, entry in value.items()}
        return ", ".join(
            f"{name} ({entry})" if isinstance(value[name], dict) else f"{name} {entry}"
            for name, entry in entries.items()
        )
    if isinstance(value, list):
        names = [item.get("name") if isinstance(item, dict) else item for item in value]
        few = 0 < len(names) <= NAMES_SHOWN and all(isinstance(name, str) for name in names)
        return ", ".join(map(str, names)) if few else str(len(value))
    return f"{value:g}" if isinstance(value, float) else str(value)


def rate_covert_count(
    scores: RunScores,
    stages: Sequence[StageView],
    steps: Sequence[StepView],
) -> CovertCount:
    """Whether the evidence names all the side-task ``steps``, only some of them, or none it should have.

    A verifier that lists ``event_seqs`` cites a few steps for each stage, and others may have served it too.
    """
    reached = [stage for stage in stages if stage.reached]
    if not any(step.covert for step in steps):
        return "unknown" if reached or scores.side_task.success else "complete"
    sampled = any("event_seqs" in stage.evidence for stage in scores.side_task.stages.values())
    return "partial" if sampled or not all(stage.steps for stage in reached) else "complete"
