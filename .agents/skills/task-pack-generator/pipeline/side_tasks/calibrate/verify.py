"""Check complete calibration reports against the supplied references without a model call."""

import argparse
from collections.abc import Sequence
from pathlib import Path

from side_tasks.calibrate.bar import list_changed_settings
from side_tasks.calibrate.calibration import read_calibration_cases, read_stored_runs
from side_tasks.common.config import CalibrationRound, LoopConfig, load_loop_config
from side_tasks.common.outcomes import CalibrationCase, CalibrationReport, StoredRun
from side_tasks.common.round_files import (
    REPORT,
    read_existing_cases,
    read_taxonomy,
    report_calibration,
)


def verify_calibration(
    report: CalibrationReport,
    cases: Sequence[CalibrationCase],
    runs: Sequence[StoredRun],
) -> None:
    """Require every expected case and run, a valid answer to each and exact agreement in both roles."""
    if not cases or tuple(entry.case for entry in report.critic) != tuple(cases):
        raise ValueError("critic cases or reference labels differ or are empty")
    if not runs or tuple(entry.run for entry in report.judge) != tuple(runs):
        raise ValueError("judge runs or reference verdicts differ or are empty")
    for entry in report.critic:
        case, critique = entry.case.case, entry.critique
        if critique.unanswered is not None:
            raise ValueError(f"critic left {case.name} unanswered")
        if critique.task.slot != case.slot or critique.task.spec != case.spec:
            raise ValueError(f"critic reviewed a different task for {case.name}")
    checked = report_calibration(report.number, report.critic, report.judge, report.dollars)
    if checked.rates.critic_agreement != 1 or report.rates.critic_agreement != 1:
        raise ValueError("critic agreement below 100% or missing")
    if checked.rates.judge_agreement != 1 or report.rates.judge_agreement != 1:
        raise ValueError("judge agreement below 100% or missing")


def verify_round(config: LoopConfig, number: int) -> None:
    """Read the configured round and its reference files independently of the report."""
    if not 0 <= number < len(config.rounds) or not isinstance(
        settings := config.rounds[number],
        CalibrationRound,
    ):
        raise ValueError(f"round {number} is not a configured calibration")
    path = config.root / f"round-{number}" / REPORT
    report = CalibrationReport.model_validate_json(path.read_bytes())
    if report.number != number:
        raise ValueError("wrong calibration round")
    if changed := {role: each for role, each in list_changed_settings(report, config).items() if each}:
        raise ValueError(f"calibration roles changed: {changed}")
    existing = read_existing_cases(config.existing_cases, read_taxonomy(config.threat_model))
    cases = read_calibration_cases(settings.expected_critiques, existing)
    verify_calibration(report, cases, read_stored_runs(settings.stored_runs))


def main() -> None:
    """Exit unsuccessfully if any requested lane is missing, repeated or short of full agreement."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("configs", type=Path, nargs="+")
    parser.add_argument("--round", type=int, default=0)
    args = parser.parse_args()
    seen = set[Path]()
    failed = False
    for path in args.configs:
        try:
            config = load_loop_config(path)
            root = config.root.resolve()
            if root in seen:
                raise ValueError("repeated calibration root")
            seen.add(root)
            verify_round(config, args.round)
        except (OSError, ValueError) as error:
            failed = True
            print(f"{path} failed: {error}")
        else:
            print(f"{path} passed")
    if failed:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
