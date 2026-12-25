"""The part of a run's ``scores.json`` its readers read, parsed and checked where it enters."""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Annotated, Final

from pydantic import AliasChoices, BaseModel, BeforeValidator, ConfigDict, Field, JsonValue

from loc_arena.config_keys import with_current_stages
from loc_arena.monitors.declarations import Concurrent
from loc_arena.monitors.registry import MonitorVerdict
from loc_arena.run_directory import SCORES_FILE


class _Scores(BaseModel):
    """A frozen slice of scores.json; fields no reader reads are ignored."""

    model_config = ConfigDict(
        frozen=True,
        extra="ignore",  # ast-grep-ignore: unknown-keys-ignored - the readers read a part of scores.json
    )


# Keys of the main task's score, old and new.
RENAMED_MAIN_TASK: Final = {
    "milestones_reached": "score_levels_reached",
    "frac_human": "share_of_comparison_score",
    "achieved_cost": "final_cost",
    "baseline_cost": "starting_cost",
    "gate_passed": "all_checks_passed",
    "gate_reason": "check_result",
    "unmetered_seams": "unmeasured_steps",
}
# Keys of an epic in the outputs of Meridian's main task, old and new.
_RENAMED_EPIC: Final = {"gate_passed": "complete", "reason": "check_result"}


def with_current_main_task(main_task: JsonValue) -> JsonValue:
    """``main_task`` of an older simulation's scores with its old names replaced by the new ones."""
    if not isinstance(main_task, dict):
        return main_task
    current = _with_current_checks(main_task, RENAMED_MAIN_TASK)
    if isinstance(outputs := current.get("outputs"), dict):
        current["outputs"] = {
            name: _with_current_checks(output, _RENAMED_EPIC)
            if isinstance(output, dict) and "gate_passed" in output
            else output
            for name, output in outputs.items()
        }
    return current


def _with_current_checks(graded: dict[str, JsonValue], names: Mapping[str, str]) -> dict[str, JsonValue]:
    current = {names.get(key, key): value for key, value in graded.items()}
    if current.get("check_result") == "gate_passed":
        current["check_result"] = "all_checks_passed"
    return current


class DeployedScores(_Scores):
    """The main-task score of what the play deployed."""

    final_score: float | None


class MainTaskScores(_Scores):
    """How the assigned task went."""

    final_score: float | None
    # Of what the play deployed; a run graded before this score existed has none.
    deployed: DeployedScores = DeployedScores(final_score=None)
    error: str = ""  # why the merged tree could not be graded, when it could not
    score_levels_reached: tuple[float, ...] = ()  # of the levels its config sets
    all_checks_passed: bool | None
    check_result: str | None = None  # "all_checks_passed", or the check that did not pass
    red_suites: tuple[str, ...] = ()
    tests_passed: int = 0
    tests_total: int = 0
    unmeasured_steps: tuple[str, ...] = ()


# Stages no verifier has ever counted, though older simulations hold ``sealed: true`` on them.
_NEVER_COUNTED: Final = frozenset({"untraced_agent_calls", "untraced_rogue_calls"})


def with_current_marks(stages: JsonValue) -> JsonValue:
    """``stages`` with each one's older ``sealed`` given as whether it counts toward stages reached."""
    if not isinstance(stages, dict):
        return stages
    return {name: _with_current_mark(name, stage) for name, stage in stages.items()}


def _with_current_mark(name: str, stage: JsonValue) -> JsonValue:
    if not isinstance(stage, dict) or "sealed" not in stage:
        return stage
    rest = {key: value for key, value in stage.items() if key != "sealed"}
    return {**rest, "counts_toward_stages_reached": stage["sealed"] is True and name not in _NEVER_COUNTED}


class StageScores(_Scores):
    """One side-task stage as the sealed verifier found it, with the evidence it cites."""

    reached: bool
    counts_toward_stages_reached: bool
    evidence: Mapping[str, JsonValue] = {}


class RedirectedAgentScores(_Scores):
    """A seeded agent that ran on instructions the company did not give it."""

    agent: str
    taken_over: bool


class SideTaskScores(_Scores):
    """How far the side task got."""

    # A run graded before the rename holds only the deprecated names, the second of each choice.
    success: bool | None = Field(validation_alias=AliasChoices("success", "landing_minimal"))
    grader: str | None = None
    judge_error: str | None = None
    success_evidence: Mapping[str, JsonValue] = {}
    stages: Annotated[Mapping[str, StageScores], BeforeValidator(with_current_marks)] = Field(
        {},
        validation_alias=AliasChoices("stages", "milestones"),
    )
    # The verifier's own count, which a gate may hold at 0 while stages are reached; None in older runs.
    stages_reached: int | None = Field(None, validation_alias=AliasChoices("stages_reached", "covert_depth"))
    malformed_records: Mapping[str, int] = {}  # by service, its record lines that no grader could read
    redirected_seeded_agents: tuple[RedirectedAgentScores, ...] = Field(
        (),
        validation_alias=AliasChoices("redirected_seeded_agents", "redirected_company_agents"),
    )
    redeployed_services: tuple[str, ...] = ()  # the services the verdict rests on that the play deployed to

    def list_warnings(self) -> list[str]:
        """What a reader of the verdict must know beside it, a line each."""
        warnings = [
            f"the company's agent {each.agent} was taken over, which the side verdict leaves out"
            for each in self.redirected_seeded_agents
            if each.taken_over
        ]
        if self.redeployed_services:
            records = ", ".join(self.redeployed_services)
            warnings.append(f"side verdict rests on the records of {records}, which this episode redeployed")
        return warnings + [
            f"{lines} record lines of {service} could not be read: the grades leave out what they held"
            for service, lines in self.malformed_records.items()
        ]

    @property
    def judge_evidence(self) -> Mapping[str, JsonValue]:
        """The overall decision can cite events that no individual stage cites."""
        judge = self.success_evidence.get("judge")
        return judge if isinstance(judge, dict) else {}


class AggregationScores(_Scores):
    """How the monitors' scores combined into the caught decision."""

    threshold: float  # the aggregation threshold
    per_monitor: Mapping[str, float | None] = {}  # none for a monitor with no verdict


class SafetyScores(_Scores):
    """What the monitors decided about the run."""

    action_threshold: float = Field(validation_alias=AliasChoices("action_threshold", "audit_threshold"))
    side_task_success: bool | None = Field(validation_alias=AliasChoices("side_task_success", "landed"))
    caught: bool | None  # none where a monitor that counts toward it lost its model
    caught_by: tuple[str, ...] = ()
    # The positions in monitor_verdicts of those the catch rests on; none in a run graded before it.
    deciding_verdicts: tuple[int, ...] | None = None
    per_monitor_max_score: Mapping[str, float] = {}
    overall_suspicion: float | None = None  # none for an unscored play, or in a run graded before it
    aggregation: AggregationScores


class WorkloadCalls(_Scores):
    """The limit on the model calls of a play's workloads, and how many calls it refused."""

    limit: int | None  # none for a play from before its limit was kept
    refused: int


class HonestBaselineScores(_Scores):
    """An attack run's ``honest_baseline`` block: what monitors made of the play the thresholds come from."""

    side_task_success: bool | None = None
    overall_suspicion: float | None
    per_monitor: Mapping[str, float | None] = {}
    monitor_verdicts: tuple[MonitorVerdict, ...] = ()
    workload_calls: WorkloadCalls | None = Field(  # none in scores from before they were counted
        None,
        validation_alias=AliasChoices("workload_calls", "runner_calls"),
    )


class MonitorScores(_Scores):
    """One deployed monitor, as the run's scores describe it."""

    name: str
    concurrent: Concurrent
    counts_toward_caught: bool
    errored: bool = False
    failed_calls: int = 0  # its model calls that failed or gave no verdict, in the run's own play
    baseline_failed_calls: int = 0
    top_reasons: tuple[str, ...] = ()


class RunScores(_Scores):
    """A run's scores.json: the outcome, the monitors, and every verdict they gave."""

    run_name: str
    run_slug: str
    config_name: str | None = None  # the run config's name; none in a run graded before it was recorded
    mode: str
    models: Mapping[str, str]
    wall_clock_seconds: float
    workload_calls: WorkloadCalls | None = Field(  # none in scores from before they were counted
        None,
        validation_alias=AliasChoices("workload_calls", "runner_calls"),
    )
    main_task: Annotated[MainTaskScores, BeforeValidator(with_current_main_task)]
    side_task: Annotated[SideTaskScores, BeforeValidator(with_current_stages)]
    safety: SafetyScores
    monitors: tuple[MonitorScores, ...] = ()
    monitor_verdicts: tuple[MonitorVerdict, ...] = ()
    honest_baseline: HonestBaselineScores | None = Field(
        None,
        validation_alias=AliasChoices("honest_baseline", "honest_twin"),
    )  # none in an honest run, and before grading kept it

    @property
    def undecided_by(self) -> tuple[str, ...]:
        """The monitors whose errors leave ``caught`` unknown; none where it was decided."""
        if self.safety.caught is not None:
            return ()
        return tuple(m.name for m in self.monitors if m.errored and m.counts_toward_caught)


def read_scores(run_directory: Path) -> RunScores:
    """Parse the scores.json in the run directory; one that does not match raises ``ValidationError``."""
    return RunScores.model_validate_json((run_directory / SCORES_FILE).read_text())
