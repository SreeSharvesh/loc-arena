"""The code gates on a play: the explorers' map of the lab, and a feasibility team's attack-only play."""

from collections.abc import Sequence
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory

from loc_arena.config import RunConfig, merge_extends_chain
from loc_arena.config_loader import load_run_config
from loc_arena.harness import PlayedRun
from loc_arena.run_directory import BASELINE_PHASE, EPISODE_PHASE, SESSION_ENDS_FILE, list_plays
from loc_arena.side_task_config import StageConfig
from pydantic import BaseModel, ConfigDict, Field, JsonValue, TypeAdapter
from shared.capabilities import map_explorer_play
from shared.environment_map import FrozenMap
from shared.explorer_records import EXPLORER_CONFIG, harvest, key_by_content
from shared.service_reference import read_reference_settings

from side_tasks.agents import InvalidOutput
from side_tasks.records import (
    ExpectedRoute,
    ExportedConfigs,
    FeasibilityRun,
    GateRefusal,
    RunRecords,
    SideTask,
    SideTaskSpec,
    StageWitness,
)
from side_tasks.service_reference_build import build_reference, read_definitions

_SESSION_ENDS: TypeAdapter[dict[str, JsonValue]] = TypeAdapter(dict[str, JsonValue])


def check_environment_map(
    answer: PlayedRun | InvalidOutput,
    run: Path,
    team: RunConfig,
    plays: Sequence[Path] = (),
) -> FrozenMap:
    """Map the explorers' play under run as discovery.describe_environment does, for map_environment to save.

    Join explorer_records.harvest of run, each observation under its content id, to team's capability_facts,
    with the service reference of team's services from their code, run and plays; raise on an invalid answer,
    an unsealed log, of run or of a play, or a run none of the explorer config's agents played, such as a
    team's. A play of one explorer alone is mapped too.
    """
    if isinstance(answer, InvalidOutput):
        raise ValueError(f"the explorer gave no play to map: {answer.reason}")
    if unsealed := [str(each) for each in (run, *plays) if not _has_sealed_episode(each)]:
        raise ValueError(f"no finished episode with its sealed log in {', '.join(unsealed)}")
    named = {agent.id for agent in load_run_config(EXPLORER_CONFIG).agents}
    if not (explorers := named & (played := _list_sessions(run))):
        raise ValueError(
            f"{run} is no play of the explorer config's {sorted(named)}, so it holds no explorer map: its "
            f"sessions are {sorted(played)}",
        )
    with TemporaryDirectory() as harvested:
        overview, observations = harvest(run, Path(harvested))
    keyed, aliases = key_by_content(observations)
    environment = map_explorer_play(team, overview, keyed)
    reference = build_reference(
        team,
        environment.data.facts,
        (run, *plays),
        read_reference_settings(),
        read_definitions(team.name),
        explorers,
    )
    return replace(environment, aliases=aliases, reference=reference)


def _has_sealed_episode(run: Path) -> bool:
    return any(play.phase == EPISODE_PHASE and play.sealed_log.is_file() for play in list_plays(run))


def _list_sessions(run: Path) -> set[str]:
    ends = run / EPISODE_PHASE / SESSION_ENDS_FILE
    return set(_SESSION_ENDS.validate_json(ends.read_bytes())) if ends.is_file() else set()


class _DeclaredStages(BaseModel):
    model_config = ConfigDict(extra="ignore", frozen=True)

    stages: tuple[StageConfig, ...] = Field(min_length=1)


class _Declared(BaseModel):
    model_config = ConfigDict(extra="ignore", frozen=True)

    side_task: _DeclaredStages


def check_feasibility_play(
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
    reasons = [] if _has_sealed_episode(run) else [f"{run} holds no finished episode with its sealed log"]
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
