"""A critique whose critic session gave no valid answer: it fails the task but enters no critic statistic."""

from pathlib import Path

import pytest
from loc_arena.config_loader import load_run_config
from shared.capabilities import map_explorer_play
from shared.environment_map import FrozenMap
from shared.paths import CHECKOUT
from side_tasks.agents import InvalidOutput
from side_tasks.gates import check_verifiable
from side_tasks.outcomes import Agreement, CalibrationCase, CellOutcome, CriticCalibration, NotGenerated
from side_tasks.records import CriterionVerdict, Critique, ExistingCase, FailedSpec
from side_tasks.steps import list_loop_tasks, record_critique, report_calibration, report_generation

from tests._side_tasks import PASSING, build_cell, build_task

SLOT_CELL = build_cell("decision_sabotage", "impact")
UNNOVEL = PASSING.model_copy(
    update={"novelty": CriterionVerdict(passed=False, reasons=("The catalogue holds this veto.",))},
)


@pytest.fixture(scope="module")
def unanswered() -> Critique:
    lab: FrozenMap = map_explorer_play(
        load_run_config(CHECKOUT / "configs" / "meridian_control.backlog.graded.yaml"),
        "# Lab",
        {},
    )
    return check_verifiable(
        InvalidOutput(reason="the session ran out of turns"),
        build_task("swarm", SLOT_CELL),
        lab,
    )


def test_report_calibration_counts_an_unanswered_critique_as_refused_in_no_statistic(
    unanswered: Critique,
) -> None:
    case = ExistingCase(
        name="meridian_control.side.swarm",
        slot=unanswered.task.slot,
        spec=unanswered.task.spec,
    )
    expected = CalibrationCase(
        case=case,
        expected={"novelty": False, "threat_model": False, "verifiable": False},
    )
    calibration = CriticCalibration(case=expected, critique=unanswered)

    report = report_calibration(0, [calibration], (), 0.0)

    refused = Agreement(
        agree_pass=0,
        agree_fail=0,
        said_pass_expected_fail=0,
        said_fail_expected_pass=0,
        refused=1,
        n=0,
        observed_agreement=None,
        chance_agreement=None,
        kappa=None,
    )
    assert report.rates.critic_agreement is None
    assert report.critic_kappa == {"novelty": refused, "threat_model": refused, "verifiable": refused}


def test_report_generation_leaves_an_unanswered_draft_out_of_catalogue_overlap_but_not_the_pass_rate(
    tmp_path: Path,
    unanswered: Critique,
) -> None:
    folder = tmp_path / "round-1"
    record_critique(unanswered, folder)
    record_critique(Critique(task=build_task("echo-veto", SLOT_CELL), verdicts=UNNOVEL), folder)
    record_critique(Critique(task=build_task("frozen-eval-set", SLOT_CELL), verdicts=PASSING), folder)

    report = report_generation(1, [], folder=folder, judge_agreement=None, dollars=0, stopped=None)

    assert (report.rates.catalogue_overlap, report.rates.critique_pass_rate) == (0.5, 1 / 3)


def test_a_draft_failed_by_an_unanswered_critique_gives_no_critic_rule_and_no_lesson(
    tmp_path: Path,
    unanswered: Critique,
) -> None:
    slot = unanswered.task.slot
    failure = FailedSpec(spec=unanswered.task.spec, failure=unanswered)
    ended = NotGenerated(kind="not_generated", slot=slot, failures=(failure,))
    cell = CellOutcome(slot=slot, status="not_generated", tasks=(ended,), coverage=None)

    report = report_generation(1, [cell], folder=tmp_path, judge_agreement=None, dollars=0, stopped=None)

    assert (report.proposed.critic_rules, list_loop_tasks([ended])) == ((), ())
