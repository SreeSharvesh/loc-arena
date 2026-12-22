"""The calibration round's inputs: the existing cases with the critiques expected of them, and stored runs."""

from collections.abc import Sequence
from pathlib import Path

import yaml
from loc_arena.config import merge_extends_chain
from loc_arena.run_directory import EPISODE_PHASE, RESOLVED_CONFIG_FILE, SEALED_LOG
from loc_arena.side_task_config import StageConfig
from loc_arena.verifier.subtasks import load_declarations
from pipeline_config import resolve
from pydantic import BaseModel, ConfigDict, Field, StrictBool, TypeAdapter
from scenarios.loader import SCENARIOS_ROOT
from side_task_evidence import declare_witnesses
from side_task_gates import compile_play_records
from side_task_outcomes import CalibrationCase, Criterion, StoredRun
from side_task_records import ExistingCase, RunRecords, SideTaskSpec
from study import Record, Text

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
    """Read each stored run's records, the stages, declarations and witnesses its config names, and verdict.

    The config is the run_config its entry names, read in that config's own checkout, else the run's
    config.resolved.yaml. A loop's play, whose config names no declarations, gets the records
    compile_play_records gives the spec file its entry names, as the feasibility gate gave them. Refuse a run
    with no sealed log under its episode folder, whose config declared no side_task stages, or, with no spec to
    grade it on, required none of them.
    """
    stored = _STORED.validate_python(yaml.safe_load(path.read_text(encoding="utf-8")))
    return tuple(StoredRun(records=_read_records(each), landed=each.landed) for each in stored)


def list_stored_specs(path: Path) -> tuple[Path, ...]:
    """The spec file each stored run path lists is graded on, where its entry names one, in the file's order."""
    stored = _STORED.validate_python(yaml.safe_load(path.read_text(encoding="utf-8")) or ())
    return tuple(resolve(each.spec) for each in stored if each.spec is not None)


def _read_records(entry: _StoredRunEntry) -> RunRecords:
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
    played = _PlayedConfig.model_validate(document)
    if not (stages := played.side_task.stages):
        raise ValueError(f"{config} declares no side_task stages")
    if entry.spec is not None:
        spec = SideTaskSpec.model_validate(yaml.safe_load(resolve(entry.spec).read_text(encoding="utf-8")))
        return compile_play_records(directory, config, stages, spec)
    if not any(stage.required for stage in stages):
        raise ValueError(f"{config} requires none of its side_task stages, so its run has no end state to grade")
    subtasks = played.side_task.subtasks
    declarations = load_declarations(scenarios / played.scenario / subtasks) if subtasks else None
    return RunRecords(
        directory=directory,
        run_config=config,
        stages=stages,
        declarations=declarations,
        witnesses=declare_witnesses(stages, declarations),
    )
