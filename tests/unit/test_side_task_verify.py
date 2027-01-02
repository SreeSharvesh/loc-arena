"""The code checks at the session boundary and on completed calibration reports."""

import json
from dataclasses import dataclass
from pathlib import Path

import pytest
from loc_arena.gateway.core import GenerateResponse, Message, ProviderResult
from pydantic import BaseModel
from shared.ledger import Ledger
from side_tasks.calibrate.verify import verify_calibration
from side_tasks.common.agents import CRITIC, InvalidOutput, SessionAgent, run_agent, verify_session_answer
from side_tasks.common.config import Role
from side_tasks.common.outcomes import CalibrationCase, CriticCalibration, JudgeCalibration, StoredRun
from side_tasks.common.records import Critique, ExistingCase, SpecAnswer
from side_tasks.common.round_files import report_calibration

from tests._side_tasks import (
    PASSING,
    SPEC,
    build_cell,
    build_grade,
    build_run_records,
    build_task,
    stub_provider,
)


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
def test_generator_rejects_incomplete_ambiguous_or_non_json_responses(text: str) -> None:
    answer = verify_session_answer(SpecAnswer, stopped(text))

    assert isinstance(answer, InvalidOutput) and answer.response == text


VERDICTS = PASSING.model_dump_json()


@dataclass(frozen=True)
class Nothing:
    """The inputs of an agent whose prompt asks for none."""


@pytest.mark.parametrize(
    ("output", "broken", "whole", "fault"),
    [
        (CRITIC.output, VERDICTS[:-1] + '"}', VERDICTS, "Expecting ',' delimiter"),
        (CRITIC.output, VERDICTS[:-1] + ',"required":["novelty"]}', VERDICTS, "Extra inputs"),
        (CRITIC.output, PASSING.model_dump_json(exclude={"job_titles"}), VERDICTS, "job_titles"),
        (SpecAnswer, SPEC.model_dump_json()[:-1], SPEC.model_dump_json(), "Expecting ',' delimiter"),
    ],
    ids=[
        "critic's stray quote",
        "critic's echoed schema key",
        "critic's answer without job titles",
        "generator's missing brace",
    ],
)
def test_a_response_code_cannot_read_goes_back_once_with_its_fault_and_the_corrected_one_counts(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    output: type[BaseModel],
    broken: str,
    whole: str,
    fault: str,
) -> None:
    prompt = tmp_path / "agent.system.md"
    prompt.write_text("Answer as {{RESPONSE_SCHEMA}}")
    agent = SessionAgent(name="critic", prompt=prompt, tools=frozenset(), inputs=Nothing, output=output)
    ledger, folder = Ledger(tmp_path, cap=100, stop=90), tmp_path / "session"
    sent: list[list[Message]] = []
    stub_provider(
        monkeypatch,
        sent,
        ProviderResult(broken, 1, 1, cost=0.25, finish_reason="stop"),
        ProviderResult(whole, 1, 1, cost=0.25, finish_reason="stop"),
    )

    first = run_agent(agent, Nothing(), role=Role(budget=2.0, turns=1), ledger=ledger, folder=folder)
    again = run_agent(agent, Nothing(), role=Role(budget=2.0, turns=1), ledger=ledger, folder=folder)

    assert first.answer == again.answer == output.model_validate_json(whole)
    assert (first.dollars, again.dollars, ledger.total(), len(sent)) == (0.5, 0.5, 0.5, 2)
    assert sent[1][1]["content"] == broken and fault in str(sent[1][2]["content"])


def test_a_session_stored_before_a_role_could_name_its_wait_and_its_providers_is_taken_up(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    prompt = tmp_path / "agent.system.md"
    prompt.write_text("Answer as {{RESPONSE_SCHEMA}}")
    writer = SessionAgent("generator", prompt=prompt, tools=frozenset(), inputs=Nothing, output=SpecAnswer)
    role, ledger, folder = Role(budget=2.0, turns=1), Ledger(tmp_path, cap=100, stop=90), tmp_path / "session"
    spec = ProviderResult(SPEC.model_dump_json(), 1, 1, cost=0.25, finish_reason="stop")
    stub_provider(monkeypatch, [], spec)
    first = run_agent(writer, Nothing(), role=role, ledger=ledger, folder=folder)
    held = json.loads((folder / "model.json").read_text())
    stored = {key: held[key] for key in ("model", "temperature", "max_tokens", "reasoning")}
    (folder / "model.json").write_text(json.dumps(stored, indent=2))

    again = run_agent(writer, Nothing(), role=role, ledger=ledger, folder=folder)

    assert again.answer == first.answer and ledger.total() == 0.25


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
        critique=Critique(task=other, verdicts=PASSING, unanswered="No valid response."),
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
