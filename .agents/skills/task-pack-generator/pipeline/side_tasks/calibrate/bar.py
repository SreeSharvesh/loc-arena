"""The bar between a calibration and the rounds after it: who was calibrated, and did they show skill?"""

from collections.abc import Sequence

from loc_arena.side_judgment import read_todays_judge
from pydantic import NonNegativeInt

from side_tasks.common.config import CRITICS, CalibrationBar, LoopConfig
from side_tasks.common.outcomes import CalibrationReport
from side_tasks.common.round_files import agrees, matches_expected, read_reports


def require_calibrated(config: LoopConfig, number: NonNegativeInt) -> None:
    """Refuse round number unless the last calibration before it shows that its judge and critic have skill.

    The judges that live runs have today and config's critics, but for a budget, must run as they did then.
    Each must clear config.calibration_bar on the cases known to pass and on those known to fail; a refused
    grade or an unanswered critique matches nothing.
    """
    reports = [each for each in read_reports(config.root, number) if isinstance(each, CalibrationReport)]
    if not reports:
        raise ValueError(f"no round before round {number} calibrated its judge and critic")
    report, changed = reports[-1], list_changed_settings(reports[-1], config)
    matches = {
        "judge": [(each.run.landed, agrees(each.grade, landed=each.run.landed)) for each in report.judge],
        "critic": [
            (all(each.case.expected.values()), not each.critique.unanswered and matches_expected(each))
            for each in report.critic
        ],
    }
    for role, answers in matches.items():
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
            raise ValueError(
                f"round {report.number}'s calibration of the {role} {reason}: calibrate again before it",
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


def _refuse_no_skill(answers: Sequence[tuple[bool, bool]], bar: CalibrationBar) -> str | None:
    """Why answers, each a known answer and whether it was matched, show no skill by bar, or None."""
    if reason := bar.refuse_too_few([known for known, _ in answers]):
        return reason
    for answer, name in ((True, "passes"), (False, "fails")):
        right = [match for known, match in answers if known is answer]
        if sum(right) < bar.least_share_right * len(right):
            return (
                f"matched {sum(right)} of {len(right)} known {name}, under the "
                f"{bar.least_share_right:.0%} a later round needs"
            )
    return None
