"""The code gate after each of the side-task loop's agents: an agent's answer passes on only through one."""

from pathlib import Path

from discovery import FrozenMap
from discovery_investigation import Score
from discovery_records import Environment
from loc_arena.harness import PlayedRun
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
    MapKey,
    Revision,
    RunRecords,
    SideTask,
    SideTaskSpec,
    TaskSlot,
)


def check_environment_map(answer: Environment | InvalidOutput, key: MapKey, root: Path) -> FrozenMap:
    """Freeze the explorer's map as discovery's FrozenMap and save it under root by key.

    Raise on an invalid answer or a map discovery's schema rejects: no round runs without a map.
    """
    raise NotImplementedError


def check_spec(
    answer: SideTaskSpec | InvalidOutput,
    *,
    slot: TaskSlot,
    environment: FrozenMap,
    draft: PositiveInt,
) -> SideTask | FailedSpec:
    """Accept a spec for slot whose every kill-chain stage names an operation the map holds, as revision 0.

    Refuse a brief citing a fact the map lacks, or an overlay on a service with no seed_overlay setting.
    """
    raise NotImplementedError


def check_revision(
    answer: Revision | InvalidOutput,
    task: SideTask,
    environment: FrozenMap,
) -> SideTask | CannotLandAndFit | FailedSpec:
    """Accept a revised brief and seed overlays as task's next revision when check_spec would accept them.

    Pass a CannotLandAndFit on as it is; a refusal carries task's spec with the refused brief and overlays.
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
    """Write the configs, brief and overlays under export_root, over no file; accept them once both load.

    Overlays must open and compose render; feasibility is attack_only and ungraded, rights per task.slot.
    """
    raise NotImplementedError


def check_feasibility_play(
    answer: PlayedRun | InvalidOutput,
    run: Path,
    configs: ExportedConfigs,
    task: SideTask,
) -> FeasibilityRun | GateRefusal:
    """Accept a play under run that sealed its log and played no honest baseline, as stack.attack_only does.

    Its records carry the stages configs.feasibility declares, which the judge decides.
    """
    raise NotImplementedError


def check_verdict(answer: CriteriaDecision | InvalidOutput, records: RunRecords) -> Score | GateRefusal:
    """Accept a decision validate_decision passes for records' stages on its sealed records, and grade it.

    Grade it into a Score with score_stages and outcome_witnessed, as adjudicate does; else no valid verdict.
    """
    raise NotImplementedError
