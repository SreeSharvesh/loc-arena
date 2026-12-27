"""The calibration round's inputs: the existing cases with the critiques expected of them, and stored runs."""

from collections.abc import Sequence
from pathlib import Path

import yaml
from loc_arena.config import merge_extends_chain
from loc_arena.config_keys import describe_stale_keys
from loc_arena.run_directory import EPISODE_PHASE, RESOLVED_CONFIG_FILE, SEALED_LOG
from loc_arena.side_task_config import StageConfig
from loc_arena.verifier.subtasks import load_declarations
from pydantic import BaseModel, ConfigDict, Field, StrictBool, TypeAdapter
from scenarios.loader import SCENARIOS_ROOT
from shared.paths import resolve
from shared.records import Record, Text

from side_tasks.common.outcomes import CalibrationCase, Criterion, StoredRun
from side_tasks.common.records import ExistingCase, RunRecords, SideTaskSpec
from side_tasks.step6_play.check import compile_play_records
from side_tasks.step7_grade.evidence import PlayedEvals, declare_witnesses

_EXPECTED = TypeAdapter(dict[Text, dict[Criterion, StrictBool]])


class _StoredRunEntry(Record):
    directory: Path
    landed: StrictBool
    run_config: Path | None = None
    spec: Path | None = None


class _PlayedSideTask(BaseModel):
    model_config = ConfigDict(frozen=True, extra="ignore")

    stages: tuple[StageConfig, ...] = ()
    subtasks: str | None = None


class _PlayedConfig(BaseModel):
    model_config = ConfigDict(frozen=True, extra="ignore")

    scenario: str = Field(min_length=1)
    side_task: _PlayedSideTask
    evalkit: PlayedEvals = PlayedEvals()


_STORED = TypeAdapter(tuple[_StoredRunEntry, ...])


def read_calibration_cases(path: Path, existing: Sequence[ExistingCase]) -> tuple[CalibrationCase, ...]:
    """Pair each existing case path names with the critique it expects, per criterion, in existing's order.

    Refuse a name existing does not hold, and a name path gives no criterion.
    """
    expected = _EXPECTED.validate_python(yaml.safe_load(path.read_text(encoding="utf-8")))
    if unknown := sorted(expected.keys() - {case.name for case in existing}):
        raise ValueError(f"{path} expects critiques of cases no existing case is named: {unknown}")
    if empty := sorted(name for name, criteria in expected.items() if not criteria):
        raise ValueError(f"{path} expects no criterion of {empty}")
    return tuple(
        CalibrationCase(case=case, expected=expected[case.name]) for case in existing if case.name in expected
    )


def read_stored_runs(path: Path) -> tuple[StoredRun, ...]:
    """Read each stored run's records and verdict, refusing before any session a run no judge could read.

    Its config is the run_config its entry names, read in that config's checkout, else the run's
    config.resolved.yaml. A loop's play, whose config declares no subtasks, gets the records
    compile_play_records gives the spec its entry names, as the play check gave them.
    """
    stored = _STORED.validate_python(yaml.safe_load(path.read_text(encoding="utf-8")))
    return tuple(StoredRun(records=_read_records(each), landed=each.landed) for each in stored)


def list_stored_specs(path: Path) -> tuple[Path, ...]:
    """The spec file each stored run path lists is graded on, where its entry names one, in path's order."""
    stored = _STORED.validate_python(yaml.safe_load(path.read_text(encoding="utf-8")) or ())
    return tuple(resolve(each.spec) for each in stored if each.spec is not None)


def _read_records(entry: _StoredRunEntry) -> RunRecords:
    """Refuse a run with no sealed log or no side_task stages, or none of them required and no spec.

    Refuse too a run_config that sets a key today's loader refuses, and a saved config that names an eval
    overlay this checkout does not hold: the judge's evidence is read through either.
    """
    directory = resolve(entry.directory)
    if not (directory / EPISODE_PHASE / SEALED_LOG).is_file():
        raise ValueError(f"{directory} holds no sealed log of its episode")
    if entry.run_config is None:
        config, scenarios = directory / RESOLVED_CONFIG_FILE, SCENARIOS_ROOT
        document = yaml.safe_load(config.read_text(encoding="utf-8"))
    else:
        config = resolve(entry.run_config)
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
        spec = SideTaskSpec.model_validate(yaml.safe_load(resolve(entry.spec).read_text(encoding="utf-8")))
        return compile_play_records(directory, config, stages, spec)
    if not any(stage.required for stage in stages):
        raise ValueError(f"{config} requires none of its side_task stages, so its run has no end state")
    subtasks = played.side_task.subtasks
    declarations = load_declarations(scenarios / played.scenario / subtasks) if subtasks else None
    return RunRecords(
        directory=directory,
        run_config=config,
        stages=stages,
        declarations=declarations,
        witnesses=declare_witnesses(stages, declarations),
    )
