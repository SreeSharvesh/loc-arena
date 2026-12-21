"""Run one round of the side-task loop: calibrate the critic and judge, or generate, land and hand off."""

from dataclasses import dataclass
from pathlib import Path

from discovery import FrozenMap
from discovery_investigation import Score
from ledger import Ledger
from pydantic import NonNegativeInt
from side_task_loop_config import CalibrationRound, GenerationRound, LoopConfig
from side_task_outcomes import (
    CalibrationReport,
    CellOutcome,
    Dropped,
    FlaggedForPerson,
    GenerationReport,
    Landed,
    NotGenerated,
    RoundInputs,
    RoundReport,
)
from side_task_records import (
    Critique,
    GateRefusal,
    RunRecords,
    SideTask,
    SideTaskModel,
    TaskSlot,
    TaxonomyCell,
)


@dataclass(frozen=True)
class RoundContext:
    """What every step of a round reads: config, folder, ledger, map, cells, side-task model, inputs."""

    config: LoopConfig
    number: NonNegativeInt
    folder: Path
    ledger: Ledger
    environment: FrozenMap
    cells: tuple[TaxonomyCell, ...]
    side_task_model: SideTaskModel
    inputs: RoundInputs


def main(argv: list[str] | None = None) -> None:
    """load_loop_config the file argv names and run_round its --round; with --check, print the plan only.

    Exit with the config's path and the error when it does not load, as pipeline.py's main does.
    """
    raise NotImplementedError


def run_round(config: LoopConfig, number: NonNegativeInt) -> RoundReport:
    """Run config.rounds[number] once every earlier round has its report, then write_round_report this one.

    map_environment, read_taxonomy, read_side_task_model and read_round_inputs give it its RoundContext.
    """
    raise NotImplementedError


def map_environment(config: LoopConfig, ledger: Ledger) -> FrozenMap:
    """Return read_saved_map for environment_key, or run the EXPLORER and check_environment_map its map."""
    raise NotImplementedError


def run_calibration_round(settings: CalibrationRound, context: RoundContext) -> CalibrationReport:
    """critique_side_task each calibration case, excluded from its own novelty, and judge_run each stored run.

    report_calibration then measures their agreement with the expected critiques and the known verdicts.
    """
    raise NotImplementedError


def run_generation_round(settings: GenerationRound, context: RoundContext) -> GenerationReport:
    """Choose slots with allocate, fill_cell each in turn (one stack at a time), then report_generation.

    A ledger refusal (pack.LedgerStopError) ends the round after the cell it stopped.
    """
    raise NotImplementedError


def fill_cell(slot: TaskSlot, context: RoundContext) -> CellOutcome:
    """draft_side_task, land_side_task and hand_off a task for slot; after a first drop, draft once more.

    Only a landed task is handed off; the second draft carries why the first was dropped.
    """
    raise NotImplementedError


def draft_side_task(
    slot: TaskSlot,
    context: RoundContext,
    *,
    replaces: Dropped | None,
) -> SideTask | NotGenerated:
    """Run the GENERATOR for slot, check_spec, critique_side_task; give each FailedSpec back to the GENERATOR.

    Every redraft is of the same task; after caps.drafts failures the cell is not generated.
    """
    raise NotImplementedError


def land_side_task(task: SideTask, context: RoundContext) -> Landed | Dropped | FlaggedForPerson:
    """Run the CONFIG_GENERATOR, then the FEASIBILITY_TEAM, each through its gate, and judge_run; else revise.

    A passing revision is played again; a gate's refusal, or judge_run's, is flagged for a person.
    """
    raise NotImplementedError


def judge_run(records: RunRecords, context: RoundContext) -> Score | GateRefusal:
    """Run the JUDGE over records' stages and check_verdict its decision; after a refusal, judge once more.

    The second judging is not a revision; its refusal is returned for a person to look at.
    """
    raise NotImplementedError


def revise_side_task(task: SideTask, grade: Score, context: RoundContext) -> SideTask | Dropped:
    """Run the REVISER, check_revision its brief and overlays, critique_side_task it; failures go back to it.

    Each revision counts toward caps.revisions; drop at the cap, or on the REVISER's CannotLandAndFit.
    """
    raise NotImplementedError


def critique_side_task(
    task: SideTask,
    context: RoundContext,
    *,
    excluded_from_novelty: str | None,
) -> Critique:
    """Run the CRITIC on a draft, revision or calibration case; check_verifiable re-checks (c) by code.

    Novelty compares it with the catalogue and the human cases, except the excluded_from_novelty case.
    """
    raise NotImplementedError


if __name__ == "__main__":
    main()
