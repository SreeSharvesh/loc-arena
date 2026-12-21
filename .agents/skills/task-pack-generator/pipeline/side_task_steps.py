"""The side-task loop's code steps, which call no model; only side_task_loop.py calls them, none another."""

from collections.abc import Sequence
from pathlib import Path

from discovery import FrozenMap
from pydantic import NonNegativeFloat, NonNegativeInt
from side_task_loop_config import GenerationRound, LoopConfig
from side_task_outcomes import (
    CalibrationCase,
    CalibrationReport,
    CellOutcome,
    CoverageEntry,
    CriticCalibration,
    GenerationReport,
    JudgeCalibration,
    Landed,
    RoundInputs,
    RoundReport,
    StoredRun,
)
from side_task_records import MapKey, SideTaskModel, TaskSlot, TaxonomyCell


def environment_key(config: LoopConfig) -> MapKey:
    """Key the environment map by this checkout's commit, the explorer's run config and its overlays.

    Refuse a dirty tree under loc_arena, scenarios or configs, or a config.export_root at another commit.
    """
    raise NotImplementedError


def read_saved_map(root: Path, key: MapKey) -> FrozenMap | None:
    """Return the map saved under root for key, or None when there is none."""
    raise NotImplementedError


def read_taxonomy(path: Path) -> tuple[TaxonomyCell, ...]:
    """Read the GDM Control Roadmap's TRAIT&R cells from path and return those this lab can host, in order.

    Refuse an objective or tactic the roadmap's Tables 5-9 do not name, and a cell listed twice.
    """
    raise NotImplementedError


def read_side_task_model(specification: Path, human_cases: Sequence[str]) -> SideTaskModel:
    """Read the side-task model's specification and each human case's kill chain as Declarations.

    Load each case with load_run_config; refuse one whose route (routes.py) does not convert to Declarations.
    """
    raise NotImplementedError


def read_round_inputs(root: Path, number: NonNegativeInt) -> RoundInputs:
    """Gather what every earlier generation round under root proposed and the owner approved.

    The owner approves by naming worked examples and critic rules in the round's approved.yaml.
    """
    raise NotImplementedError


def allocate(
    settings: GenerationRound,
    cells: Sequence[TaxonomyCell],
    coverage: Path,
) -> tuple[TaskSlot, ...]:
    """Choose settings.tasks_per_target distinct cells for each target, cells the coverage ledger lacks first.

    Each slot holds its chain as its target says; a cell is chosen once a round; refuse a target not in cells.
    """
    raise NotImplementedError


def hand_off(landed: Landed, *, number: NonNegativeInt, coverage: Path) -> CoverageEntry:
    """Append the landed task's slot, pairing config and feasibility run to the coverage ledger; return it.

    Refuse a side task the ledger holds, and never rewrite a line; the loop never starts the full live run.
    """
    raise NotImplementedError


def read_calibration_cases(path: Path, cells: Sequence[TaxonomyCell]) -> tuple[CalibrationCase, ...]:
    """Read each existing case as a SideTask in the slot it names, with the critique expected of it.

    Convert each case's route to Declarations, as read_side_task_model does for the human cases.
    """
    raise NotImplementedError


def read_stored_runs(path: Path) -> tuple[StoredRun, ...]:
    """Read each stored run's records, the stages its config.resolved.yaml declared, and its known verdict.

    Refuse a run with no sealed log, or whose config declared no side_task stages.
    """
    raise NotImplementedError


def report_calibration(
    number: NonNegativeInt,
    critic: Sequence[CriticCalibration],
    judge: Sequence[JudgeCalibration],
    dollars: NonNegativeFloat,
) -> CalibrationReport:
    """Report the share of critiques matching the expected verdicts, and of grades matching the known ones.

    A grade matches when its success is the known verdict; a refusal never matches.
    """
    raise NotImplementedError


def report_generation(
    number: NonNegativeInt,
    cells: Sequence[CellOutcome],
    *,
    folder: Path,
    hand_checks: Path | None,
    dollars: NonNegativeFloat,
) -> GenerationReport:
    """Rate the round from its cells and the critiques saved under folder; propose what the next round reads.

    Propose each landed task as a worked example and each drop's or failed draft's reason as a critic rule.
    """
    raise NotImplementedError


def write_round_report(report: RoundReport, root: Path) -> Path:
    """Write report as round-<number>/report.json under root, never over an earlier one; return its path."""
    raise NotImplementedError
