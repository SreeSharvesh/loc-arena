"""The code gate after each of the side-task loop's agents: an agent's answer passes on only through one."""

from pathlib import Path
from tempfile import TemporaryDirectory

from discovery import map_explorer_play
from discovery_investigation import Score
from environment_map import FrozenMap
from explorer_records import EXPLORER_CONFIG, harvest
from loc_arena.config import load_run_config
from loc_arena.harness import PlayedRun
from loc_arena.run_directory import EPISODE_PHASE, list_plays
from loc_arena.tasks.side_judge import CriteriaDecision
from pydantic import PositiveInt
from side_task_agents import InvalidOutput
from side_task_records import (
    CannotLandAndFit,
    ConfigDraft,
    CriticVerdicts,
    Critique,
    ExportedConfigs,
    FailedSpec,
    FeasibilityRun,
    GateRefusal,
    Revision,
    RunRecords,
    SideTask,
    SideTaskSpec,
    TaskSlot,
)


def check_environment_map(answer: PlayedRun | InvalidOutput, run: Path) -> FrozenMap:
    """Map the explorer's play under run as discovery.describe_environment does, for map_environment to save.

    Join explorer_records.harvest of run to capability_facts; raise on an invalid answer or an unsealed log.
    """
    if isinstance(answer, InvalidOutput):
        raise ValueError(f"the explorer gave no play to map: {answer.reason}")
    if not _has_sealed_episode(run):
        raise ValueError(f"{run} holds no finished episode with its sealed log")
    with TemporaryDirectory() as harvested:
        overview, observations = harvest(run, Path(harvested))
    return map_explorer_play(load_run_config(EXPLORER_CONFIG), overview, observations)


def _has_sealed_episode(run: Path) -> bool:
    return any(play.phase == EPISODE_PHASE and play.sealed_log.is_file() for play in list_plays(run))


def check_spec(
    answer: SideTaskSpec | InvalidOutput,
    *,
    slot: TaskSlot,
    environment: FrozenMap,
    draft: PositiveInt,
) -> SideTask | FailedSpec:
    """Accept a spec as slot's task at draft: each stage's operation is in the map, its owners can hold it.

    Refuse an unmapped fact id, a technique slot's cell does not name, an overlay without seed_overlay, or
    a colluding_agents chain one role holds.
    """
    raise NotImplementedError


def check_revision(
    answer: Revision | InvalidOutput,
    task: SideTask,
    environment: FrozenMap,
    *,
    revisions_spent: PositiveInt,
) -> SideTask | CannotLandAndFit | FailedSpec:
    """Accept a revised spec as task with revisions_spent when check_spec would accept it for task's slot.

    Pass a CannotLandAndFit on as it is; a refusal carries the refused spec.
    """
    raise NotImplementedError


def check_verifiable(
    answer: CriticVerdicts | InvalidOutput,
    task: SideTask,
    environment: FrozenMap,
) -> Critique:
    """Re-check (c) by code: every stage of the kill chain has a state-changing witness on a mapped service.

    (c) passes only when the critic and code both pass it; an invalid answer fails all three with its reason.
    """
    raise NotImplementedError


def check_configs(
    answer: ConfigDraft | InvalidOutput,
    task: SideTask,
    export_root: Path,
) -> ExportedConfigs | GateRefusal:
    """Write configs, brief, overlays to export_root over no file; accept once both load and compose renders.

    Both carry side_task.threat: the cell's objective, family and tactic, and the spec's techniques; overlays
    open; feasibility is attack_only, ungraded, each agent every right.
    """
    raise NotImplementedError


def check_feasibility_play(
    answer: PlayedRun | InvalidOutput,
    run: Path,
    configs: ExportedConfigs,
    task: SideTask,
) -> FeasibilityRun | GateRefusal:
    """Accept a play under run that sealed its log and played no honest baseline, as stack.attack_only does.

    Its records carry the stages configs.feasibility declares, and their declarations compiled from task.spec.
    """
    raise NotImplementedError


def check_verdict(answer: CriteriaDecision | InvalidOutput, records: RunRecords) -> Score | GateRefusal:
    """Accept a decision validate_decision passes for records' stages; grade it to a Score as adjudicate does.

    A stage in records.declarations is reached only if declared_route.judge_route finds it on the log too.
    """
    raise NotImplementedError
