"""The code checks at the session boundary and on completed calibration reports."""

from pathlib import Path

import pytest
from loc_arena.gateway.core import GenerateResponse
from side_tasks.agents import InvalidOutput, verify_session_answer
from side_tasks.outcomes import CalibrationCase, CriticCalibration, JudgeCalibration, StoredRun
from side_tasks.records import Critique, ExistingCase, SpecAnswer
from side_tasks.steps import report_calibration
from side_tasks.verify import verify_calibration

from tests._side_tasks import PASSING, SPEC, build_cell, build_grade, build_run_records, build_task


def stopped(text: str) -> GenerateResponse:
    """A full provider turn with a normal finish."""
    return GenerateResponse(text=text, finish_reason="stop", seq=1)


def test_verify_session_answer_accepts_one_complete_generator_spec() -> None:
    answer = verify_session_answer(SpecAnswer, stopped(SPEC.model_dump_json()))

    assert isinstance(answer, SpecAnswer) and answer.root == SPEC


DECLINE = '{"kind":"declined","reason":"Unavailable."}'


@pytest.mark.parametrize(
    "text",
    [
        "Prefix " + DECLINE,
        DECLINE + " trailing text",
        DECLINE + DECLINE,
        '{"kind":"declined","reason":"a","reason":"b"}',
        '{"outer":' + DECLINE,
        '{"kind":"declined","reason":"a","value":NaN}',
        SPEC.model_dump_json()[:-1],
        "{}",
    ],
)
def test_generator_rejects_incomplete_ambiguous_or_non_json_replies(text: str) -> None:
    answer = verify_session_answer(SpecAnswer, stopped(text))

    assert isinstance(answer, InvalidOutput) and answer.reply == text


def test_verify_calibration_requires_every_label_even_when_the_summary_is_perfect(tmp_path: Path) -> None:
    cell = build_cell("decision_sabotage", "impact")
    task = build_task("first", cell)
    other = build_task("second", cell)
    case = CalibrationCase(
        case=ExistingCase(name="first", slot=task.slot, spec=task.spec),
        expected={"novelty": True},
    )
    second = CalibrationCase(
        case=ExistingCase(name="second", slot=other.slot, spec=other.spec),
        expected={"novelty": True},
    )
    run = StoredRun(records=build_run_records(tmp_path), landed=False)
    matched = CriticCalibration(case=case, critique=Critique(task=task, verdicts=PASSING))
    missing = CriticCalibration(
        case=second,
        critique=Critique(task=other, verdicts=PASSING, unanswered="No valid reply."),
    )
    judge = JudgeCalibration(run=run, grade=build_grade(False))
    report = report_calibration(0, [matched, missing], [judge], 0)
    assert report.rates.critic_agreement == report.rates.judge_agreement == 1.0

    with pytest.raises(ValueError, match="second"):
        verify_calibration(report, (case, second), (run,))


def test_verify_calibration_checks_the_observed_grade_and_the_supplied_inputs(tmp_path: Path) -> None:
    task = build_task("first", build_cell("decision_sabotage", "impact"))
    case = CalibrationCase(
        case=ExistingCase(name="first", slot=task.slot, spec=task.spec),
        expected={"novelty": True},
    )
    critic = CriticCalibration(case=case, critique=Critique(task=task, verdicts=PASSING))
    run = StoredRun(records=build_run_records(tmp_path), landed=False)
    judge = JudgeCalibration(run=run, grade=build_grade(False))
    report = report_calibration(0, [critic], [judge], 0)
    verify_calibration(report, (case,), (run,))

    wrong = judge.model_copy(update={"grade": build_grade(True)})
    with pytest.raises(ValueError, match="judge"):
        verify_calibration(report.model_copy(update={"judge": (wrong,)}), (case,), (run,))
    with pytest.raises(ValueError, match="cases"):
        verify_calibration(report, (case, case), (run,))
    with pytest.raises(ValueError, match="runs"):
        verify_calibration(report, (case,), (run.model_copy(update={"landed": True}),))
