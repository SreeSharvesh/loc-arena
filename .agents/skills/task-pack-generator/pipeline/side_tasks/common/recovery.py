"""Select native land retries, including explicitly requested durable, unreported tasks."""

import hashlib
import re
from pathlib import Path

from pydantic import PositiveInt
from shared.records import Record

from side_tasks.common.config import LandRound, LoopConfig
from side_tasks.common.coverage import read_lines
from side_tasks.common.outcomes import CoverageEntry, Declined
from side_tasks.common.records import Critique, SideTask
from side_tasks.common.round_files import can_advance, list_loop_tasks, read_ended_cells, read_unlanded_tasks

RECOVERY_INPUTS = "recovery_inputs.json"


class RecoverySource(Record):
    """The immutable original evidence identifying the exact task selected for recovery."""

    origin_round: PositiveInt
    origin_report_sha256: str
    critique_round: PositiveInt
    critique_path: Path
    critique_line: PositiveInt
    critique_sha256: str
    task_sha256: str
    critique: Critique


class LandSelection(Record):
    """One normal land retry, or a durable accepted task with no reported outcome."""

    task: SideTask
    flagged_gate: str | None = None
    recovery: RecoverySource | None = None


class RecoveryInputs(Record):
    """The original accepted evidence kept before a recovery attempt spends."""

    tasks: tuple[LandSelection, ...]


def read_land_tasks(config: LoopConfig, settings: LandRound, *, before: int) -> tuple[LandSelection, ...]:
    """One selector for planning and execution; recovery never changes an earlier report or task."""
    selected = tuple(
        LandSelection(task=each.task, flagged_gate=each.refusal.gate)
        for each in read_unlanded_tasks(config.root, settings.from_round, before=before)
    )
    if settings.recover_unfinished:
        selected += _read_unfinished(config, settings.from_round, before=before)
    _check_previous_inputs(config.root / f"round-{before}", selected)
    return selected


def _read_unfinished(config: LoopConfig, origin: int, *, before: int) -> tuple[LandSelection, ...]:
    outcomes = [task for cell in read_ended_cells(config.root, before) for task in cell.tasks]
    ended = {task.spec.name for task in list_loop_tasks(outcomes)}
    ended |= {each.task.spec.name for each in outcomes if isinstance(each, Declined) and each.task}
    ended |= {each.side_task for each in read_lines(config.coverage, CoverageEntry)}
    report = config.root / f"round-{origin}" / "report.json"
    origin_digest = _digest(report.read_bytes())
    latest: dict[str, RecoverySource] = {}
    accepted: set[str] = set()
    for number in range(origin, before):
        path = config.root / f"round-{number}" / "critiques.jsonl"
        if not path.exists() and number != origin:
            continue
        for line_number, line, critique in _read_critique_records(path):
            task, name = critique.task, critique.task.spec.name
            if number == origin and can_advance(critique):
                accepted.add(name)
            if name in ended or (number != origin and name not in latest):
                continue
            digest = _digest(task.model_dump_json().encode())
            _refuse_ambiguous_version(latest.get(name), task, digest, path, line_number)
            latest[name] = RecoverySource(
                origin_round=origin,
                origin_report_sha256=origin_digest,
                critique_round=number,
                critique_path=path,
                critique_line=line_number,
                critique_sha256=_digest(line),
                task_sha256=digest,
                critique=critique,
            )
    selected = []
    for name, source in latest.items():
        if name not in accepted:
            continue
        if not can_advance(source.critique):
            raise ValueError(f"{source.critique_path}:{source.critique_line}: latest critique refuses {name}")
        _refuse_unrecorded_revision(config.root, source, before=before)
        selected.append(LandSelection(task=source.critique.task, recovery=source))
    return tuple(selected)


def _read_critique_records(path: Path) -> list[tuple[int, bytes, Critique]]:
    written = path.read_bytes()
    if not written or not written.endswith(b"\n"):
        raise ValueError(f"{path}: recovery requires complete, nonempty critique records")
    records = []
    for line_number, line in enumerate(written.splitlines(), 1):
        try:
            critique = Critique.model_validate_json(line)
        except ValueError as error:
            raise ValueError(f"{path}:{line_number}: invalid recovery critique") from error
        records.append((line_number, line, critique))
    return records


def _refuse_ambiguous_version(
    previous: RecoverySource | None,
    task: SideTask,
    digest: str,
    path: Path,
    line_number: int,
) -> None:
    if previous is None:
        return
    old = previous.critique.task
    old_version, new_version = (old.draft, old.revisions_spent), (task.draft, task.revisions_spent)
    if new_version < old_version or (new_version == old_version and digest != previous.task_sha256):
        raise ValueError(f"{path}:{line_number}: ambiguous recovery history for {task.spec.name}")


def _refuse_newer_recorded_revision(path: Path, task: SideTask) -> None:
    if not path.exists():
        return
    written = path.read_bytes()
    if written and not written.endswith(b"\n"):
        raise ValueError(f"{path}: incomplete archived recovery evidence")
    version = (task.draft, task.revisions_spent)
    for line in written.splitlines():
        earlier = Critique.model_validate_json(line).task
        if earlier.spec.name != task.spec.name:
            continue
        found = (earlier.draft, earlier.revisions_spent)
        if found > version or (found == version and earlier != task):
            raise ValueError(f"{path}: newer or ambiguous recovery evidence for {task.spec.name}")


def _refuse_unrecorded_revision(root: Path, source: RecoverySource, *, before: int) -> None:
    task = source.critique.task
    version = (task.draft, task.revisions_spent)
    pattern = re.compile(rf"{re.escape(task.spec.name)}\.draft-(\d+)\.revision-(\d+)")
    for number in range(source.origin_round, before + 1):
        canonical = root / f"round-{number}"
        archived = sorted(root.glob(f"round-{number}.attempt-*"))
        inspected = [*archived, *([canonical] if number == before else [])]
        for inspected_round in inspected:
            _refuse_newer_recorded_revision(inspected_round / "critiques.jsonl", task)
        for round_folder in (canonical, *archived):
            for folder in round_folder.glob(f"*/{task.spec.name}.draft-*.revision-*"):
                match = pattern.fullmatch(folder.name)
                if match and tuple(map(int, match.groups())) > version and any(folder.rglob("request.md")):
                    raise ValueError(f"{folder}: a newer task attempt has no accepted recovery critique")


def _digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _inputs(selected: tuple[LandSelection, ...]) -> RecoveryInputs:
    return RecoveryInputs(tasks=tuple(each for each in selected if each.recovery is not None))


def _check_previous_inputs(folder: Path, selected: tuple[LandSelection, ...]) -> None:
    path = folder / RECOVERY_INPUTS
    if path.exists() and RecoveryInputs.model_validate_json(path.read_bytes()) != _inputs(selected):
        raise ValueError(f"{path}: recovery provenance changed since the earlier attempt")


def record_recovery_inputs(selected: tuple[LandSelection, ...], folder: Path) -> None:
    """Keep the original critique and its hashes before mapping, model calls, or plays can spend."""
    _check_previous_inputs(folder, selected)
    inputs = _inputs(selected)
    path = folder / RECOVERY_INPUTS
    if inputs.tasks and not path.exists():
        with path.open("x", encoding="utf-8") as output:
            output.write(inputs.model_dump_json(indent=2) + "\n")
