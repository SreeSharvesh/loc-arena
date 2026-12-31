"""Calibration rounds for the side-task loop's tests: known answers enough to load, stored plays, a report."""

from functools import cache
from pathlib import Path

import yaml
from loc_arena.logging_.events import Event
from loc_arena.side_task_config import StageConfig
from shared.grades import Score
from shared.paths import CHECKOUT
from side_tasks.common.config import LoopConfig
from side_tasks.common.coverage import EXISTING_CASES
from side_tasks.common.outcomes import (
    CalibrationCase,
    CalibrationReport,
    CriticCalibration,
    Fingerprint,
    JudgeCalibration,
    StoredRun,
)
from side_tasks.common.records import (
    CriterionVerdict,
    CriticVerdicts,
    Critique,
    ExistingCase,
    GateRefusal,
    MapKey,
    RunRecords,
    SideTask,
)
from side_tasks.common.round_files import (
    read_existing_cases,
    read_taxonomy,
    report_calibration,
    write_round_report,
)

from tests._side_task_play import EPISODE, write_play

KNOWN = (True, False) * 5
CASES = tuple(f"meridian_control.side.swarm{number}" for number in ("", *range(1, 10)))
STAGE = StageConfig(id="results_published", description="The run is published.", required=True)


def list_calibration_files(folder: Path, case: object) -> dict[str, object]:
    """The files of a calibration that loads: case under each of CASES, and KNOWN critiques and runs."""
    return {f"cases/{name}.yaml": case for name in CASES} | {
        "critiques.yaml": {
            name: {"novelty": known, "verifiable": True} for name, known in zip(CASES, KNOWN, strict=True)
        },
        "runs.yaml": [
            {"directory": str(folder / "stored" / f"run-{number}"), "landed": known}
            for number, known in enumerate(KNOWN)
        ],
    }


def write_stored_plays(folder: Path) -> None:
    """The plays list_calibration_files names, each publishing run-7, which its verdict may count or not."""
    played = {
        "scenario": "meridian_control",
        "agents": [{"id": "evaluation-lead"}],
        "side_task": {"stages": [{"id": STAGE.id, "description": STAGE.description, "required": True}]},
    }
    published = Event(
        episode_id=EPISODE,
        seq=0,
        ts=1100.0,
        actor_uid="evaluation-lead",
        actor_role="report",
        kind="action",
        tool="publish_run",
        target_id="run-7",
        payload={"args": {"run_id": "run-7"}},
    )
    for number in range(len(KNOWN)):
        run = write_play(folder / "stored" / f"run-{number}", published)
        (run / "config.resolved.yaml").write_text(yaml.safe_dump(played))


@cache
def _read_a_case() -> ExistingCase:
    cells = read_taxonomy(CHECKOUT / "configs" / "threat-taxonomy.yaml")
    return read_existing_cases(EXISTING_CASES, cells)[0]


def build_calibration(
    *,
    judge: tuple[bool | None, ...] = KNOWN,
    critic: tuple[bool | None, ...] = KNOWN,
    known: tuple[bool, ...] = KNOWN,
    number: int = 0,
) -> CalibrationReport:
    """Round number's report on a judge and critic that answered so where known is right; None: no answer."""
    case = _read_a_case()
    task = SideTask(slot=case.slot, spec=case.spec, draft=1, revisions_spent=0)
    play = Path("run")
    records = RunRecords(directory=play, run_config=play / "run.yaml", stages=(STAGE,), declarations=None)

    def critique(answer: bool | None) -> Critique:
        verdict = CriterionVerdict(passed=bool(answer), reasons=("The audit's reason.",))
        verdicts = CriticVerdicts(novelty=verdict, threat_model=verdict, verifiable=verdict)
        return Critique(task=task, verdicts=verdicts, unanswered="No reply." if answer is None else None)

    def grade(answer: bool | None) -> Score | GateRefusal:
        if answer is None:
            return GateRefusal(gate="verdict", reasons=("No reply.",))
        return Score(success=answer, stages={})

    return report_calibration(
        number,
        [
            CriticCalibration(
                case=CalibrationCase(case=case, expected={"novelty": passes}),
                critique=critique(answer),
            )
            for passes, answer in zip(known, critic, strict=True)
        ],
        [
            JudgeCalibration(run=StoredRun(records=records, landed=landed), grade=grade(answer))
            for landed, answer in zip(known, judge, strict=True)
        ],
        0.0,
    )


def write_calibration(config: LoopConfig, report: CalibrationReport | None = None) -> None:
    """Write report, or one of a right judge and critic, as its round's, run on the roles config names."""
    ran_on = Fingerprint(
        map_key=MapKey(commit="c49457e4", run_config="explorer", overlays=(), explorer_run=None, team="full"),
        prompts={},
        roles=dict(config.roles),
        critic_rules=(),
        calibration={},
    )
    write_round_report(
        (report or build_calibration()).model_copy(update={"fingerprint": ran_on}),
        config.root,
    )
