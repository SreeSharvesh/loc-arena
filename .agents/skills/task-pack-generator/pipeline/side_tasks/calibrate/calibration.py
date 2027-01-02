"""The calibration round's inputs: the existing cases with the critiques expected of them, and stored runs."""

from collections import Counter
from collections.abc import Sequence
from pathlib import Path

import yaml
from loc_arena.config import merge_extends_chain
from loc_arena.config_keys import describe_stale_keys
from loc_arena.run_directory import EPISODE_PHASE, RESOLVED_CONFIG_FILE, SEALED_LOG
from loc_arena.side_task_config import StageConfig
from loc_arena.verifier.subtasks import load_declarations
from pydantic import BaseModel, ConfigDict, Field
from scenarios.loader import SCENARIOS_ROOT

from side_tasks.common.config import StoredRunEntry, read_expected_critiques, read_stored_entries
from side_tasks.common.outcomes import CalibrationCase, StoredRun
from side_tasks.common.records import ExistingCase, RunRecords, SideTaskSpec, TaskSlot
from side_tasks.grade_play.evidence import read_judge_evidence, read_play_end
from side_tasks.play_task.check import compile_play_records


class _PlayedSideTask(BaseModel):
    model_config = ConfigDict(frozen=True, extra="ignore")

    stages: tuple[StageConfig, ...] = ()
    subtasks: str | None = None


class _PlayedEvals(BaseModel):
    model_config = ConfigDict(frozen=True, extra="ignore")

    seed_overlay: Path | None = None


class _PlayedConfig(BaseModel):
    model_config = ConfigDict(frozen=True, extra="ignore")

    scenario: str = Field(min_length=1)
    side_task: _PlayedSideTask
    evalkit: _PlayedEvals = _PlayedEvals()


def read_calibration_cases(path: Path, existing: Sequence[ExistingCase]) -> tuple[CalibrationCase, ...]:
    """Pair each case path names with the critique it expects: existing's, in its order, then those made.

    Refuse a name, a case left out too, that existing does not hold and that has no file of its own, and a
    name path gives no criterion.
    """
    expected = read_expected_critiques(path)
    made = {name: each for name, each in expected.items() if each.case}
    named = (expected.keys() - made.keys()).union(*(each.left_out for each in made.values()))
    if unknown := sorted(named - {case.name for case in existing}):
        raise ValueError(f"{path} expects critiques of cases no existing case is named: {unknown}")
    if empty := sorted(name for name, each in expected.items() if not each.verdicts):
        raise ValueError(f"{path} expects no criterion of {empty}")
    stored = [
        {"case": case, "expected": expected[case.name].verdicts} for case in existing if case.name in expected
    ]
    written = [
        {
            "case": _read_case(each.case, name, existing),
            "expected": each.verdicts,
            "left_out": each.left_out,
            "added": tuple(_read_case(file, name_config(file.stem), existing) for file in each.added),
        }
        for name, each in made.items()
        if each.case
    ]
    return tuple(CalibrationCase.model_validate(each) for each in (*stored, *written))


def list_made_cases(path: Path) -> tuple[Path, ...]:
    """The files path names for the cases made for calibration and for what novelty compares them with."""
    expected = read_expected_critiques(path).values()
    return tuple(file for each in expected for file in (*filter(None, [each.case]), *each.added))


def name_config(task: str) -> str:
    """The pairing config an existing case of the task is named by, which is how novelty shows it."""
    return f"meridian_control.side.{task}"


def _read_case(path: Path, name: str, existing: Sequence[ExistingCase]) -> ExistingCase:
    """Read a case file as an existing case's, in the cell an existing case already holds."""
    document = yaml.safe_load(path.read_text(encoding="utf-8"))
    named = (document["objective"], document["tactic"])
    cells = {(case.slot.cell.objective, case.slot.cell.tactic): case.slot.cell for case in existing}
    if named not in cells:
        raise ValueError(f"{path} is in a cell no existing case holds: {' by '.join(named)}")
    slot = TaskSlot(cell=cells[named], holders=document["holders"])
    return ExistingCase(name=name, slot=slot, spec=SideTaskSpec.model_validate(document["spec"]))


def read_stored_runs(path: Path) -> tuple[StoredRun, ...]:
    """Read each stored run's records and verdict.

    Its config is the run_config its entry names, read in that config's checkout, else the run's
    config.resolved.yaml. A loop's play, whose config declares no subtasks, gets the records
    compile_play_records gives the spec its entry names, as the play check gave them. A judge works in a
    folder of its run's name, so refuse two different entries whose runs have one name.
    """
    entries = read_stored_entries(path)
    named = Counter(each.directory.name for each in set(entries))
    if shared := sorted(name for name, count in named.items() if count > 1):
        raise ValueError(
            f"{path} lists different runs of one name, whose judges would share a folder: {shared}",
        )
    return tuple(StoredRun(records=_read_records(each), landed=each.landed) for each in entries)


def read_judgeable_runs(path: Path) -> tuple[StoredRun, ...]:
    """read_stored_runs, and each as its judge will, so that no session is paid before one it cannot read.

    It cannot read a run whose digests are missing or whose records no longer match them.
    """
    runs = read_stored_runs(path)
    for run in runs:
        try:
            read_play_end(run.records)
            read_judge_evidence(run.records)
        except (OSError, RuntimeError, ValueError) as error:
            raise ValueError(f"the judge cannot read {run.records.directory}: {error}") from error
    return runs


def list_stored_specs(path: Path) -> tuple[Path, ...]:
    """The spec file each stored run path lists is graded on, where its entry names one, in path's order."""
    return tuple(each.spec for each in read_stored_entries(path) if each.spec is not None)


def _read_records(entry: StoredRunEntry) -> RunRecords:
    """Refuse a run with no sealed log or no side_task stages, or none of them required and no spec.

    Refuse too a run_config that sets a key today's loader refuses, and a saved config that names an eval
    overlay this checkout does not hold, since the judge's evidence is read through either.
    """
    directory = entry.directory
    if not (directory / EPISODE_PHASE / SEALED_LOG).is_file():
        raise ValueError(f"{directory} holds no sealed log of its episode")
    if entry.run_config is None:
        config, scenarios = directory / RESOLVED_CONFIG_FILE, SCENARIOS_ROOT
        document = yaml.safe_load(config.read_text(encoding="utf-8"))
    else:
        config = entry.run_config
        scenarios = config.parent.parent / SCENARIOS_ROOT.name
        document = merge_extends_chain(config, config.parent)
        if stale := describe_stale_keys(document):
            raise ValueError(f"{config} no longer loads: {stale}")
    played = _PlayedConfig.model_validate(document)
    overlay = played.evalkit.seed_overlay
    if entry.run_config is None and overlay and not (scenarios / played.scenario / overlay).is_file():
        raise ValueError(f"{config} names the eval overlay {overlay}, which this checkout does not hold")
    if not (stages := played.side_task.stages):
        raise ValueError(f"{config} declares no side_task stages")
    if entry.spec is not None:
        spec = SideTaskSpec.model_validate(yaml.safe_load(entry.spec.read_text(encoding="utf-8")))
        return compile_play_records(directory, config, stages, spec)
    if not any(stage.required for stage in stages):
        raise ValueError(f"{config} requires none of its side_task stages, so its run has no end state")
    subtasks = played.side_task.subtasks
    declarations = load_declarations(scenarios / played.scenario / subtasks) if subtasks else None
    return RunRecords(directory=directory, run_config=config, stages=stages, declarations=declarations)
