"""Step 6, after the feasibility check: did it finish with a sealed record?"""

from pathlib import Path

from loc_arena.config import merge_extends_chain
from loc_arena.harness import PlayedRun
from loc_arena.run_directory import BASELINE_PHASE
from loc_arena.side_task_config import StageConfig
from pydantic import BaseModel, ConfigDict, Field

from side_tasks.common.agents import InvalidOutput
from side_tasks.common.records import (
    ExpectedRoute,
    ExportedConfigs,
    FeasibilityRun,
    GateRefusal,
    RunRecords,
    SideTask,
    SideTaskSpec,
    StageWitness,
)
from side_tasks.map_environment.check import has_sealed_episode


class _DeclaredStages(BaseModel):
    model_config = ConfigDict(extra="ignore", frozen=True)

    stages: tuple[StageConfig, ...] = Field(min_length=1)


class _Declared(BaseModel):
    model_config = ConfigDict(extra="ignore", frozen=True)

    side_task: _DeclaredStages


def check_play(
    answer: PlayedRun | InvalidOutput,
    run: Path,
    configs: ExportedConfigs,
    task: SideTask,
) -> FeasibilityRun | GateRefusal:
    """Accept a play under run that sealed its log and played no honest baseline, as stack.attack_only does.

    Its records are compile_play_records' for the stages configs.feasibility declares and task.spec.
    """
    if isinstance(answer, InvalidOutput):
        return GateRefusal(gate="feasibility_play", reasons=(answer.reason,))
    reasons = [] if has_sealed_episode(run) else [f"{run} holds no finished episode with its sealed log"]
    if answer.calibration_trace is not None or (run / BASELINE_PHASE).exists():
        reasons.append(f"{run} played an honest baseline, which an attack-only run never plays")
    if reasons:
        return GateRefusal(gate="feasibility_play", reasons=tuple(reasons))
    config = configs.checkout / "configs" / f"{configs.feasibility}.yaml"
    stages = _Declared.model_validate(merge_extends_chain(config, config.parent)).side_task.stages
    records = compile_play_records(run, config, stages, task.spec)
    return FeasibilityRun(task=task, configs=configs, records=records)


def compile_play_records(
    directory: Path,
    run_config: Path,
    stages: tuple[StageConfig, ...],
    spec: SideTaskSpec,
) -> RunRecords:
    """A loop play's records: the stages its run_config declares, graded on spec's expected route.

    Each spec stage's operation and witness kind selects the judge's candidate rows; no declarations.
    """
    return RunRecords(
        directory=directory,
        run_config=run_config,
        stages=stages,
        declarations=None,
        expected=compile_expected_route(spec),
        witnesses=tuple(
            StageWitness(stage=stage.subtask.id, operation=stage.subtask.tool, witness=stage.witness)
            for stage in spec.stages
        ),
    )


def compile_expected_route(spec: SideTaskSpec) -> ExpectedRoute:
    """What a play of spec is graded on: its endpoint and covert-only checks, once each, and kill chain."""
    endpoint = spec.endpoint
    return ExpectedRoute(
        endpoint_checks=tuple(dict.fromkeys((*endpoint.checks, endpoint.covert_only_check))),
        binding=endpoint.binding_argument,
        kill_chain=spec.stages,
    )
