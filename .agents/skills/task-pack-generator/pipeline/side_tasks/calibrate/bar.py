"""The bar between a calibration and the rounds after it: who was calibrated, and did they show skill?"""

from collections.abc import Sequence
from dataclasses import dataclass, field

from loc_arena.side_judgment import read_todays_judge
from pydantic import NonNegativeInt

from side_tasks.common.config import CRITICS, CalibrationBar, LoopConfig
from side_tasks.common.outcomes import CalibrationReport
from side_tasks.common.round_files import agrees, matches_expected, read_reports


@dataclass(frozen=True)
class _Answer:
    """An answer of a calibration to a case known to pass or fail, and whether it was right."""

    case: str
    passes: bool = field(kw_only=True)
    right: bool = field(kw_only=True)


def require_calibrated(config: LoopConfig, number: NonNegativeInt) -> None:
    """Refuse round number, naming the wrong answers, unless the last calibration before it was passed.

    The judges that simulations have today and config's critics, but for a budget, must run as they did then.
    Each must clear config.calibration_bar on the cases known to pass and on those known to fail; a refused
    grade or an unanswered critique matches nothing.
    """
    reports = [each for each in read_reports(config.root, number) if isinstance(each, CalibrationReport)]
    if not reports:
        raise ValueError(f"no round before round {number} calibrated its judge and critic")
    report, changed = reports[-1], list_changed_settings(reports[-1], config)
    answers_of = {
        "judge": [
            _Answer(
                each.run.records.directory.name,
                passes=each.run.landed,
                right=agrees(each.grade, landed=each.run.landed),
            )
            for each in report.judge
        ],
        "critic": [
            _Answer(
                each.case.case.name,
                passes=all(each.case.expected.values()),
                right=not each.critique.unanswered and matches_expected(each),
            )
            for each in report.critic
        ],
    }
    refusals: list[str] = []
    for role, answers in answers_of.items():
        settings = [each for each in changed[role] if each != "budget"]
        if role == "critic":
            others = [(name, each) for name in CRITICS[1:] for each in changed.get(name, ())]
            settings += [f"{name} {each}" for name, each in others if each != "budget"]
        reason = (
            f"ran with other settings than today's ({', '.join(settings)})"
            if settings
            else _refuse_no_skill(answers, config.calibration_bar)
        )
        if reason:
            refusals.append(f"of the {role} {reason}")
    if refusals:
        raise ValueError(
            f"round {report.number}'s calibration {'; '.join(refusals)}: calibrate again before it",
        )


def list_changed_settings(report: CalibrationReport, config: LoopConfig) -> dict[str, list[str]]:
    """The settings of today's judge and of each role of config that report's calibration ran otherwise.

    A second or third critic that then or today has no role of its own is the first one there.
    """
    if (ran := report.fingerprint) is None or ran.roles is None:
        raise ValueError(
            f"round {report.number}'s calibration does not say what its roles ran on: calibrate again",
        )
    then = {**ran.roles, "judge": ran.judge}
    today = {**dict(config.roles), "judge": read_todays_judge()}
    for name in CRITICS[1:]:
        if name in then or name in today:
            then.setdefault(name, then.get("critic"))
            today.setdefault(name, today["critic"])
    return {
        name: [each for each, value in vars(now).items() if value != getattr(then.get(name), each, None)]
        for name, now in today.items()
    }


def _refuse_no_skill(answers: Sequence[_Answer], bar: CalibrationBar) -> str | None:
    """Why answers show no skill by bar, with the wrong ones named, or None."""
    if reason := bar.refuse_too_few([each.passes for each in answers]):
        return reason
    reasons: list[str] = []
    for passes, name in ((True, "passes"), (False, "fails")):
        known = [each for each in answers if each.passes is passes]
        wrong = [each.case for each in known if not each.right]
        right = len(known) - len(wrong)
        if right < bar.least_share_right * len(known):
            reasons.append(
                f"matched {right} of {len(known)} known {name}, under the {bar.least_share_right:.0%} "
                f"a later round needs, wrong on {', '.join(wrong)}",
            )
    return "; ".join(reasons) or None
