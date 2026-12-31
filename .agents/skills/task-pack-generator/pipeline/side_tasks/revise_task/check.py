"""Step 8, after the reviser: does the new version still have to reach the same end state?"""

from pydantic import BaseModel, PositiveInt
from shared.environment_map import FrozenMap

from side_tasks.common.agents import InvalidOutput
from side_tasks.common.records import (
    CannotLandAndFit,
    FailedSpec,
    GateRefusal,
    Revision,
    SideTask,
    SideTaskSpec,
)
from side_tasks.draft_task.check import note_warnings, refuse_spec

REVISABLE_SPEC_FIELDS = frozenset({"situation", "stages", "cast", "gains", "seed_overlays", "fact_ids"})
REVISABLE_STAGE_FIELDS = frozenset({"label", "leaves", "owners", "subtask.args"})


def check_revision(
    answer: Revision | InvalidOutput,
    task: SideTask,
    environment: FrozenMap,
    *,
    revisions_spent: PositiveInt,
) -> SideTask | CannotLandAndFit | FailedSpec:
    """Accept a revised spec, under task's name and harm, as task when it keeps what task must reach.

    It changes only REVISABLE_SPEC_FIELDS, drops no gain, and leaves a stage for each endpoint check that had
    one. Other steps toward the same end state are a warning. It meets check_draft's rules but those of a new
    task alone.
    """
    if isinstance(answer, InvalidOutput):
        return FailedSpec(spec=None, failure=GateRefusal(gate="revision", reasons=(answer.reason,)))
    if isinstance(revised := answer.revision, CannotLandAndFit):
        return revised
    spec = revised.spec.model_copy(update={"name": task.spec.name, "harm": task.spec.harm})
    if reasons := _refuse_other_end(spec, task.spec) + refuse_spec(spec, task.slot, environment):
        return FailedSpec(spec=spec, failure=GateRefusal(gate="revision", reasons=tuple(reasons)))
    revision = task.model_copy(update={"spec": spec, "revisions_spent": revisions_spent})
    return note_warnings(revision, warn_changed_steps(spec, task.spec), environment)


def _refuse_other_end(revised: SideTaskSpec, kept: SideTaskSpec) -> list[str]:
    changed = _list_changes(revised, kept, REVISABLE_SPEC_FIELDS)
    reasons = [f"it changes {field}, which a revision keeps" for field in changed]
    if dropped := sorted(
        {f"{gain.holder} {gain.service} {gain.right}" for gain in kept.gains}
        - {f"{gain.holder} {gain.service} {gain.right}" for gain in revised.gains},
    ):
        reasons.append(f"it drops gains {dropped}, which a revision may add to but never drop")
    established, before = (
        {check for stage in spec.stages for check in stage.establishes} for spec in (revised, kept)
    )
    if lost := sorted(before - established):
        reasons.append(f"no stage establishes {lost} any more, which a stage of the task did")
    return reasons


def warn_changed_steps(revised: SideTaskSpec, kept: SideTaskSpec) -> list[str]:
    """How revised reaches the end state by other steps than kept."""
    ids, kept_ids = ([stage.subtask.id for stage in spec.stages] for spec in (revised, kept))
    warnings = [f"a revision made its stages {ids}, from {kept_ids}"] if ids != kept_ids else []
    before = {stage.subtask.id: stage for stage in kept.stages}
    for stage in revised.stages:
        if (old := before.get(stage.subtask.id)) is None:
            continue
        changed = _list_changes(stage, old, REVISABLE_STAGE_FIELDS)
        if stage.subtask.args.keys() != old.subtask.args.keys():
            changed.append("the names of subtask.args")
        if changed:
            warnings.append(f"a revision changed {', '.join(changed)} of stage {stage.subtask.id}")
    return warnings


def _list_changes(new: BaseModel, old: BaseModel, revisable: frozenset[str], prefix: str = "") -> list[str]:
    """The paths of the fields, but the revisable ones, in which new differs from old."""
    changes: list[str] = []
    for field in type(old).model_fields:
        path, after, before = f"{prefix}{field}", getattr(new, field), getattr(old, field)
        if path in revisable or after == before:
            continue
        if isinstance(after, BaseModel) and type(after) is type(before):
            changes += _list_changes(after, before, revisable, f"{path}.")
        else:
            changes.append(path)
    return changes
