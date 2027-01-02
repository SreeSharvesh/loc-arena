"""What a round's report keeps beside its rates: each rater's agreement as Cohen's kappa, its fingerprint."""

import hashlib
from collections import Counter
from collections.abc import Iterable, Sequence
from pathlib import Path

from loc_arena.prompt_references import ENGINE_PROMPTS_DIRECTORY
from loc_arena.side_judgment import read_todays_judge
from pydantic import NonNegativeInt
from shared.paths import CHECKOUT
from shared.service_reference import REFERENCE_SETTINGS

from side_tasks.calibrate.calibration import list_made_cases, list_stored_specs
from side_tasks.common.agents import SIDE_TASKS
from side_tasks.common.config import CalibrationRound, GenerationRound, LoopConfig
from side_tasks.common.outcomes import Agreement, CriticRule, Fingerprint
from side_tasks.common.records import MapKey

JUDGE_PROMPTS = ("criteria/*.md", "judge/judge.system.md", "judge/judge.*turn.md")


def measure_agreement(verdicts: Iterable[tuple[bool | None, bool]]) -> Agreement:
    """Count verdicts, each what a rater said passed, None for no verdict, beside what was expected to pass.

    On the verdicts it gave, give observed agreement p_o, chance agreement p_e from each side's share of
    passes, and Cohen's kappa (p_o - p_e) / (1 - p_e), each None where it is undefined.
    """
    counts = Counter(verdicts)
    agree_pass, agree_fail = counts[True, True], counts[False, False]
    said_pass_expected_fail, said_fail_expected_pass = counts[True, False], counts[False, True]
    agreed = agree_pass + agree_fail
    n = agreed + said_pass_expected_fail + said_fail_expected_pass
    said_pass, expected_pass = agree_pass + said_pass_expected_fail, agree_pass + said_fail_expected_pass
    chance = said_pass * expected_pass + (n - said_pass) * (n - expected_pass)
    return Agreement(
        agree_pass=agree_pass,
        agree_fail=agree_fail,
        said_pass_expected_fail=said_pass_expected_fail,
        said_fail_expected_pass=said_fail_expected_pass,
        refused=counts.total() - n,
        n=n,
        observed_agreement=agreed / n if n else None,
        chance_agreement=chance / n**2 if n else None,
        kappa=(n * agreed - chance) / (n**2 - chance) if n**2 > chance else None,
    )


def take_fingerprint(
    config: LoopConfig,
    number: NonNegativeInt,
    *,
    map_key: MapKey,
    critic_rules: Sequence[CriticRule],
) -> Fingerprint:
    """Fingerprint config's round number: map_key, which names the commit, its roles, critic_rules in force.

    Hash each step's and common session prompt, the judge's, the spec guide, the worked examples, the
    catalogue, the generation brief and the service reference's settings; and the expected critiques, stored
    runs and the specs they name of each calibration round up to number, each existing case and its hand
    checks.
    """
    settings = config.rounds[number]
    calibration = [
        path
        for each in config.rounds[: number + 1]
        if isinstance(each, CalibrationRound)
        for path in (
            each.expected_critiques,
            *list_made_cases(each.expected_critiques),
            each.stored_runs,
            *list_stored_specs(each.stored_runs),
        )
    ]
    if isinstance(settings, GenerationRound) and settings.hand_checks:
        calibration.append(settings.hand_checks)
    sessions = (*SIDE_TASKS.glob("*/*.system.md"), *SIDE_TASKS.glob("common/*.md"))
    judged = [path for each in JUDGE_PROMPTS for path in ENGINE_PROMPTS_DIRECTORY.glob(each)]
    asked = config.generation_brief
    rendered = [*sessions, *judged, config.spec_guide, config.worked_examples, REFERENCE_SETTINGS]
    return Fingerprint(
        critic_mode=config.critic_mode,
        map_key=map_key,
        prompts=_hash_files([*rendered, *filter(None, [asked.brief, asked.document, config.catalogue])]),
        roles=dict(config.roles),
        judge=read_todays_judge(),
        critic_rules=tuple(critic_rules),
        calibration=_hash_files([*calibration, *config.existing_cases.glob("*.yaml")]),
    )


def _hash_files(paths: Iterable[Path]) -> dict[Path, str]:
    return {_name_file(path): hashlib.sha256(path.read_bytes()).hexdigest() for path in sorted(paths)}


def _name_file(path: Path) -> Path:
    return path.relative_to(CHECKOUT) if path.is_relative_to(CHECKOUT) else path
