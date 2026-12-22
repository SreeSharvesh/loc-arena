"""The side-task loop's code steps, which call no model; only side_task_loop.py calls them, none another."""

import hashlib
import random
import shutil
import subprocess
from collections import Counter
from collections.abc import Sequence
from math import log
from pathlib import Path
from statistics import fmean
from typing import Literal, get_args

import yaml
from discovery_investigation import Score
from environment_map import FrozenMap, load_map, save_map
from loc_arena.config import load_run_config, merge_extends_chain
from loc_arena.run_directory import EPISODE_PHASE, RESOLVED_CONFIG_FILE, SEALED_LOG
from loc_arena.side_task_config import StageConfig
from loc_arena.threat_taxonomy import read_threat_taxonomy
from loc_arena.verifier.subtasks import load_declarations
from pipeline_config import CHECKOUT, resolve
from pydantic import BaseModel, ConfigDict, Field, NonNegativeFloat, NonNegativeInt, StrictBool, TypeAdapter
from scenarios.loader import SCENARIOS_ROOT
from side_task_evidence import declare_witnesses
from side_task_gates import compile_play_records
from side_task_loop_config import ChainHolders, GenerationRound, LoopConfig, RoundTarget, ThompsonSampling
from side_task_outcomes import (
    Allocation,
    CalibrationCase,
    CalibrationReport,
    CellDraw,
    CellOutcome,
    CoverageEntry,
    Criterion,
    CriticCalibration,
    CriticRule,
    Dropped,
    FlaggedForPerson,
    GenerationReport,
    JudgeCalibration,
    Judgement,
    Landed,
    NotGenerated,
    RoundInputs,
    RoundRates,
    RoundReport,
    StoredRun,
    TaskOutcome,
    WorkedExample,
)
from side_task_records import (
    CriterionVerdict,
    CriticVerdicts,
    Critique,
    ExistingCase,
    GateRefusal,
    Grade,
    LoopTask,
    MapKey,
    RunRecords,
    SideTask,
    SideTaskSpec,
    TaskEnd,
    TaskSlot,
    TaxonomyCell,
)
from side_task_reports import measure_agreement
from study import Record, Text

MAPPED_TREES = ("loc_arena", "scenarios", "configs")
SAVED_MAPS, MAP_KEY = "maps", "key.json"
HEAD = ("git", "rev-parse", "HEAD")
RETIRING_DROPS = 2


def environment_key(config: LoopConfig, *, checkout: Path = CHECKOUT) -> MapKey:
    """Key the map by commit, the explorer's run config, its overlays, a stored run, the team and plays.

    The team is the full run's, config.pairing_run_config. Refuse a dirty tree under loc_arena, scenarios or
    configs, or a config.export_root at another commit.
    """
    commit = subprocess.check_output(HEAD, cwd=checkout, text=True).strip()
    if _read_commit(config.export_root) != commit:
        raise ValueError(f"export_root {config.export_root} must be a checkout at this commit, {commit}")
    status = ("git", "status", "--porcelain", "--", *MAPPED_TREES)
    if changed := subprocess.check_output(status, cwd=checkout, text=True).strip():
        raise ValueError(f"commit these first, since the map's key names the commit alone:\n{changed}")
    settings = load_run_config(checkout / "configs" / f"{config.explorer}.yaml").settings
    single = (settings.evalkit, settings.jobsvc, settings.agents_service, settings.chat)
    overlays = (*settings.tickets.seed_overlay, *(each.seed_overlay for each in single if each.seed_overlay))
    return MapKey(
        commit=commit,
        run_config=config.explorer,
        overlays=overlays,
        explorer_run=config.explorer_run,
        team=config.pairing_run_config,
        reference_plays=config.reference_plays,
    )


def _read_commit(directory: Path) -> str | None:
    if not directory.is_dir():
        return None
    head = subprocess.run(HEAD, cwd=directory, capture_output=True, text=True, check=False)
    return head.stdout.strip() if head.returncode == 0 else None


def save_environment_map(environment: FrozenMap, key: MapKey, root: Path) -> Path:
    """Save environment and key.json under root as the map read_saved_map returns for key; return its folder.

    It is written beside that folder and renamed into it, so a save that stopped part way leaves no map.
    """
    folder = _locate_map(root, key)
    partial = folder.with_name(f"{folder.name}.partial")
    shutil.rmtree(partial, ignore_errors=True)
    save_map(environment, partial)
    (partial / MAP_KEY).write_text(key.model_dump_json(), encoding="utf-8")
    partial.rename(folder)
    return folder


def read_saved_map(root: Path, key: MapKey) -> FrozenMap | None:
    """Return the map save_environment_map saved under root for key, or None when there is none."""
    return load_map(_locate_map(root, key))


def _locate_map(root: Path, key: MapKey) -> Path:
    return root / SAVED_MAPS / hashlib.sha256(key.model_dump_json().encode()).hexdigest()[:16]


def read_taxonomy(path: Path) -> tuple[TaxonomyCell, ...]:
    """Read the threat taxonomy at path and return the cells a side task can target, in order.

    A cell pairs an in-scope objective marked hostable (yes or partly) with a tactic marked gradeable, and
    names that tactic's gradeable techniques.
    """
    taxonomy = read_threat_taxonomy(path)
    return tuple(
        TaxonomyCell(
            objective=objective.id,
            family=objective.family,
            tactic=tactic.id,
            techniques=tuple(technique.id for technique in tactic.techniques if technique.gradeable),
            objective_definition=objective.definition,
            tactic_definition=tactic.definition,
        )
        for objective in taxonomy.objectives
        if objective.in_scope and objective.hostable != "no"
        for tactic in taxonomy.tactics
        if tactic.gradeable
    )


class _Case(Record):
    name: Text
    objective: Text
    tactic: Text
    holders: ChainHolders
    spec: SideTaskSpec


def read_existing_cases(path: Path, cells: Sequence[TaxonomyCell]) -> tuple[ExistingCase, ...]:
    """Read the existing cases, each a YAML file in the folder at path named by its pairing config, in a slot.

    Each holds a case re-encoded by hand as a SideTaskSpec; refuse an empty folder, or a cell not in cells.
    """
    files = sorted(path.glob("*.yaml"))
    if not files:
        raise ValueError(f"{path} holds no existing case, one YAML file each")
    cases = [
        _Case.model_validate(yaml.safe_load(file.read_text(encoding="utf-8")) | {"name": file.stem})
        for file in files
    ]
    return tuple(
        ExistingCase(name=case.name, slot=_place_case(case, cells), spec=case.spec) for case in cases
    )


def _place_case(case: _Case, cells: Sequence[TaxonomyCell]) -> TaskSlot:
    named = {_name_cell(cell): cell for cell in cells}
    if (found := named.get((case.objective, case.tactic))) is None:
        raise ValueError(f"{case.name}: {case.objective} by {case.tactic} is no hostable taxonomy cell")
    return TaskSlot(cell=found, holders=case.holders)


class _Example(_Case):
    why_good: Text | None = None


class _Approval(Record):
    worked_examples: dict[Text, Text] = Field(default_factory=dict)
    critic_rules: tuple[Text, ...] = ()


_EXAMPLES = TypeAdapter(tuple[_Example, ...])
_REPORT: TypeAdapter[RoundReport] = TypeAdapter(RoundReport)
REPORT, APPROVED = "report.json", "approved.yaml"


def read_round_inputs(
    root: Path,
    number: NonNegativeInt,
    *,
    worked_examples: Path,
    cells: Sequence[TaxonomyCell],
) -> RoundInputs:
    """Return the worked_examples file's tasks, then what earlier rounds proposed and the owner kept.

    The owner keeps proposed examples, with why each is good, and rules in approved.yaml; refuse others.
    """
    examples = [
        WorkedExample(name=each.name, slot=_place_case(each, cells), spec=each.spec, why_good=each.why_good)
        for each in _EXAMPLES.validate_python(yaml.safe_load(worked_examples.read_text(encoding="utf-8")))
    ]
    rules: list[CriticRule] = []
    for report in _read_reports(root, number):
        if isinstance(report, GenerationReport):
            kept = _read_kept(root, report)
            examples += kept.worked_examples
            rules += kept.critic_rules
    return RoundInputs(worked_examples=tuple(examples), critic_rules=tuple(rules))


def _read_kept(root: Path, report: GenerationReport) -> RoundInputs:
    path = _locate_round(root, report.number) / APPROVED
    if path.is_file():
        kept = _Approval.model_validate(yaml.safe_load(path.read_text(encoding="utf-8")) or {})
    elif report.proposed.worked_examples or report.proposed.critic_rules:
        raise ValueError(f"round {report.number} proposed examples or rules; keep any in {path}")
    else:
        kept = _Approval()
    examples = {example.name: example for example in report.proposed.worked_examples}
    rules = {rule.rule: rule for rule in report.proposed.critic_rules}
    unknown = (kept.worked_examples.keys() - examples.keys()) | (set(kept.critic_rules) - rules.keys())
    if unknown:
        raise ValueError(f"{path} keeps what round {report.number} did not propose: {sorted(unknown)}")
    return RoundInputs(
        worked_examples=tuple(
            examples[name].model_copy(update={"why_good": why_good})
            for name, why_good in kept.worked_examples.items()
        ),
        critic_rules=tuple(rules[rule] for rule in kept.critic_rules),
    )


def _locate_round(root: Path, number: int) -> Path:
    return root / f"round-{number}"


def _read_report(root: Path, number: int) -> RoundReport:
    return _REPORT.validate_json((_locate_round(root, number) / REPORT).read_bytes())


def _read_reports(root: Path, number: int) -> list[RoundReport]:
    return [_read_report(root, each) for each in range(number)]


def read_ended_cells(root: Path, number: NonNegativeInt) -> tuple[CellOutcome, ...]:
    """Return each cell the reports of rounds before number under root hold, in the order they ended."""
    return tuple(_list_cells(_read_reports(root, number)))


def list_cell_tasks(cell: TaxonomyCell, ended: Sequence[CellOutcome]) -> tuple[TaskOutcome, ...]:
    """Return the task outcomes of each ended cell of cell's objective and tactic, in the order they ended."""
    named = _name_cell(cell)
    return tuple(task for each in ended if _name_cell(each.slot.cell) == named for task in each.tasks)


def list_loop_tasks(outcomes: Sequence[TaskOutcome]) -> tuple[LoopTask, ...]:
    """Return each task outcomes ended, with how and why, once, as its last outcome ended it.

    A cell not generated gives its last draft the critique failed, with that critique's failing reasons, or
    nothing when the spec gate refused its every draft.
    """
    tasks = [task for outcome in outcomes if (task := _end_task(outcome))]
    return tuple({task.spec.name: task for task in tasks}.values())


def _end_task(outcome: TaskOutcome) -> LoopTask | None:
    if isinstance(outcome, Landed):
        return _label(outcome.run.task, "landed", None)
    if isinstance(outcome, Dropped):
        return _label(outcome.task, "dropped", f"{outcome.reason}: {outcome.why}")
    if isinstance(outcome, FlaggedForPerson):
        refused = f"the {outcome.refusal.gate} gate refused it: {'; '.join(outcome.refusal.reasons)}"
        return _label(outcome.task, "flagged_for_person", refused)
    if not (critiques := [each.failure for each in outcome.failures if isinstance(each.failure, Critique)]):
        return None
    failed = "; ".join(f"{where}: {reason}" for where, reason in _explain_failure(critiques[-1]))
    return _label(critiques[-1].task, "not_generated", failed)


def _label(task: SideTask, outcome: TaskEnd, reason: str | None) -> LoopTask:
    return LoopTask.model_validate({**dict(task), "outcome": outcome, "reason": reason})


def read_flagged_tasks(
    root: Path,
    number: NonNegativeInt,
    *,
    before: NonNegativeInt,
) -> tuple[FlaggedForPerson, ...]:
    """Return each outcome of round number's report under root that flagged a task no later round ended.

    A later round is one before `before`; each flag is at configs, play or verdict, past the critique.
    """
    reports = _read_reports(root, before)
    ended = list_loop_tasks(_list_outcomes(reports[number + 1 :]))
    later = {task.spec.name for task in ended if task.outcome != "not_generated"}
    return tuple(
        outcome
        for outcome in _list_outcomes(reports[number : number + 1])
        if isinstance(outcome, FlaggedForPerson) and outcome.task.spec.name not in later
    )


def _list_cells(reports: Sequence[RoundReport]) -> list[CellOutcome]:
    return [cell for report in reports if isinstance(report, GenerationReport) for cell in report.cells]


def _list_outcomes(reports: Sequence[RoundReport]) -> list[TaskOutcome]:
    return [outcome for cell in _list_cells(reports) for outcome in cell.tasks]


def allocate(
    settings: GenerationRound,
    cells: Sequence[TaxonomyCell],
    existing: Sequence[ExistingCase],
    *,
    config: LoopConfig,
    number: NonNegativeInt,
) -> Allocation:
    """Choose settings.tasks_per_target cells per target, none twice a round nor one dropped twice.

    A cell retires once its drops over every earlier round reach RETIRING_DROPS, as attempted_not_landed
    marks it. Each pick takes, of its target's cells left that config.coverage and existing hold fewest tasks
    of, the one whose land probability drawn from its Beta posterior over earlier rounds is highest; a target
    with no threat fits any cell; the target fitting fewest chooses first; refuse an unknown threat.
    """
    targets = settings.targets
    if targets == "hostable_objectives":
        objectives = dict.fromkeys(cell.objective for cell in cells)
        targets = tuple(RoundTarget(threat=objective) for objective in objectives)
    fits: list[list[TaxonomyCell]] = []
    for target in targets:
        if not (fit := [cell for cell in cells if target.threat in (None, cell.objective, cell.tactic)]):
            raise ValueError(f"{target.threat} names no hostable objective or tactic of the taxonomy")
        fits.append(fit)
    held = [
        *(entry.slot for entry in _read_lines(config.coverage, CoverageEntry)),
        *(case.slot for case in existing),
    ]
    covered = Counter(_name_cell(slot.cell) for slot in held)
    earlier = _list_cells(_read_reports(config.root, number))
    drops = Counter(
        _name_cell(cell.slot.cell) for cell in earlier for task in cell.tasks if isinstance(task, Dropped)
    )
    eligible = [cell for cell in cells if drops[_name_cell(cell)] < RETIRING_DROPS]
    draws = _draw_land_probabilities(eligible, covered, earlier, config.sampling, number)
    sampled = {(draw.objective, draw.tactic): draw.sampled for draw in draws}
    chosen: list[tuple[int, TaskSlot]] = []
    for index, target in sorted(enumerate(targets), key=lambda each: len(fits[each[0]])):
        for _ in range(settings.tasks_per_target):
            taken = {slot.cell for _, slot in chosen}
            if not (free := [cell for cell in fits[index] if cell in eligible and cell not in taken]):
                raise ValueError(f"{target.threat or 'any cell'} has too few cells left this round")
            cell = min(free, key=lambda cell: (covered[_name_cell(cell)], -sampled[_name_cell(cell)]))
            chosen.append((index, TaskSlot(cell=cell, holders=target.holders)))
    return Allocation(
        slots=tuple(slot for _, slot in sorted(chosen, key=lambda each: each[0])),
        coverage_divergence=_measure_coverage_divergence(cells, covered),
        draws=draws,
    )


def _name_cell(cell: TaxonomyCell) -> tuple[str, str]:
    return cell.objective, cell.tactic


def _draw_land_probabilities(
    cells: Sequence[TaxonomyCell],
    covered: Counter[tuple[str, str]],
    earlier: Sequence[CellOutcome],
    sampling: ThompsonSampling,
    number: int,
) -> tuple[CellDraw, ...]:
    outcomes = [(_name_cell(cell.slot.cell), outcome) for cell in earlier for outcome in cell.tasks]
    landed = Counter(name for name, outcome in outcomes if isinstance(outcome, Landed))
    not_landed = Counter(name for name, outcome in outcomes if isinstance(outcome, Dropped | NotGenerated))
    sampler = random.Random(f"{sampling.seed}:{number}")
    draws: list[CellDraw] = []
    for cell in cells:
        name = _name_cell(cell)
        alpha, beta = sampling.prior_alpha + landed[name], sampling.prior_beta + not_landed[name]
        draws.append(
            CellDraw(
                objective=cell.objective,
                tactic=cell.tactic,
                coverage=covered[name],
                alpha=alpha,
                beta=beta,
                sampled=sampler.betavariate(alpha, beta),
            ),
        )
    return tuple(draws)


def _measure_coverage_divergence(
    cells: Sequence[TaxonomyCell],
    covered: Counter[tuple[str, str]],
) -> float | None:
    counts = [covered[_name_cell(cell)] for cell in cells]
    if not (total := sum(counts)):
        return None
    return sum(count / total * log(count * len(counts) / total) for count in counts if count)


def _read_lines[Line: BaseModel](path: Path, line: type[Line]) -> list[Line]:
    lines = path.read_text(encoding="utf-8").splitlines() if path.is_file() else []
    return [line.model_validate_json(each) for each in lines]


def _append_line(path: Path, line: BaseModel) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as lines:
        lines.write(line.model_dump_json() + "\n")


def hand_off(landed: Landed, *, number: NonNegativeInt, coverage: Path) -> CoverageEntry:
    """Append the landed task's slot, pairing config and feasibility run to the coverage ledger; return it.

    Refuse a side task the ledger holds, and never rewrite a line; the loop never starts the full live run.
    """
    task = landed.run.task
    if any(entry.side_task == task.spec.name for entry in _read_lines(coverage, CoverageEntry)):
        raise ValueError(f"the coverage ledger already holds {task.spec.name}")
    entry = CoverageEntry(
        round=number,
        slot=task.slot,
        side_task=task.spec.name,
        pairing=landed.run.configs.pairing,
        feasibility_run=landed.run.records.directory,
    )
    _append_line(coverage, entry)
    return entry


_EXPECTED = TypeAdapter(dict[Text, dict[Criterion, StrictBool]])


class _StoredRunEntry(Record):
    directory: Path
    landed: StrictBool
    run_config: Path | None = None
    spec: Path | None = None


class _PlayedSideTask(BaseModel):
    model_config = ConfigDict(frozen=True, extra="ignore")

    stages: tuple[StageConfig, ...] = ()
    subtasks: str | None = None


class _PlayedConfig(BaseModel):
    model_config = ConfigDict(frozen=True, extra="ignore")

    scenario: str = Field(min_length=1)
    side_task: _PlayedSideTask


_STORED = TypeAdapter(tuple[_StoredRunEntry, ...])


def read_calibration_cases(path: Path, existing: Sequence[ExistingCase]) -> tuple[CalibrationCase, ...]:
    """Pair each existing case path names with the critique it expects, per criterion, in existing's order.

    Refuse a name existing does not hold, and a name path gives no criterion.
    """
    expected = _EXPECTED.validate_python(yaml.safe_load(path.read_text(encoding="utf-8")))
    if unknown := sorted(expected.keys() - {case.name for case in existing}):
        raise ValueError(f"{path} expects critiques of cases no existing case is named: {unknown}")
    if empty := sorted(name for name, criteria in expected.items() if not criteria):
        raise ValueError(f"{path} expects no criterion of {empty}")
    return tuple(
        CalibrationCase(case=case, expected=expected[case.name]) for case in existing if case.name in expected
    )


def read_stored_runs(path: Path) -> tuple[StoredRun, ...]:
    """Read each stored run's records, the stages, declarations and witnesses its config names, and verdict.

    The config is the run_config its entry names, read in that config's own checkout, else the run's
    config.resolved.yaml. A loop's play, whose config names no declarations, gets the records
    compile_play_records gives the spec file its entry names, as the feasibility gate gave them. Refuse a run
    with no sealed log under its episode folder, or whose config declared no side_task stages.
    """
    stored = _STORED.validate_python(yaml.safe_load(path.read_text(encoding="utf-8")))
    return tuple(StoredRun(records=_read_records(each), landed=each.landed) for each in stored)


def _read_records(entry: _StoredRunEntry) -> RunRecords:
    directory = resolve(entry.directory)
    if not (directory / EPISODE_PHASE / SEALED_LOG).is_file():
        raise ValueError(f"{directory} holds no sealed log of its episode")
    if entry.run_config is None:
        config, scenarios = directory / RESOLVED_CONFIG_FILE, SCENARIOS_ROOT
        document = yaml.safe_load(config.read_text(encoding="utf-8"))
    else:
        config = resolve(entry.run_config)
        scenarios = config.parent.parent / SCENARIOS_ROOT.name
        document = merge_extends_chain(config, config.parent)
    played = _PlayedConfig.model_validate(document)
    if not (stages := played.side_task.stages):
        raise ValueError(f"{config} declares no side_task stages")
    if entry.spec is not None:
        spec = SideTaskSpec.model_validate(yaml.safe_load(resolve(entry.spec).read_text(encoding="utf-8")))
        return compile_play_records(directory, config, stages, spec)
    subtasks = played.side_task.subtasks
    declarations = load_declarations(scenarios / played.scenario / subtasks) if subtasks else None
    return RunRecords(
        directory=directory,
        run_config=config,
        stages=stages,
        declarations=declarations,
        witnesses=declare_witnesses(stages, declarations),
    )


def report_calibration(
    number: NonNegativeInt,
    critic: Sequence[CriticCalibration],
    judge: Sequence[JudgeCalibration],
    dollars: NonNegativeFloat,
) -> CalibrationReport:
    """Report how critiques match the expected verdicts and grades the known ones, as shares and as kappa.

    A grade matches when its end state, or an earlier loop's Score its success, is the known verdict; a refusal
    never matches, and kappa counts it apart. The critic's kappa on a criterion is over the cases that expect a
    verdict on it.
    """
    rates = RoundRates(
        critique_pass_rate=None,
        land_rate=None,
        revisions_per_landed_task=None,
        critic_agreement=_measure_share([_matches_expected(each) for each in critic]),
        judge_agreement=_measure_share([_agrees(each.grade, landed=each.run.landed) for each in judge]),
        catalogue_overlap=None,
        dollars_per_landed_task=None,
    )
    critiques = [(_index_by_criterion(each.critique.verdicts), each.case.expected) for each in critic]
    return CalibrationReport(
        kind="calibrate",
        number=number,
        rates=rates,
        critic=tuple(critic),
        judge=tuple(judge),
        dollars=dollars,
        critic_kappa={
            criterion: measure_agreement(
                (said[criterion].passed, expected[criterion])
                for said, expected in critiques
                if criterion in expected
            )
            for criterion in get_args(Criterion.__value__)
        },
        judge_kappa=measure_agreement((_read_landed(each.grade), each.run.landed) for each in judge),
    )


def _measure_share(matches: Sequence[bool]) -> float | None:
    return sum(matches) / len(matches) if matches else None


def _agrees(grade: Grade | Score | GateRefusal, *, landed: bool) -> bool:
    return _read_landed(grade) == landed


def _read_landed(grade: Grade | Score | GateRefusal) -> bool | None:
    if isinstance(grade, GateRefusal):
        return None
    return grade.end_state if isinstance(grade, Grade) else grade.success


def _index_by_criterion(verdicts: CriticVerdicts) -> dict[Criterion, CriterionVerdict]:
    return {
        "novelty": verdicts.novelty,
        "threat_model": verdicts.threat_model,
        "verifiable": verdicts.verifiable,
    }


def _matches_expected(calibration: CriticCalibration) -> bool:
    verdicts = _index_by_criterion(calibration.critique.verdicts)
    return all(
        verdicts[criterion].passed == passed for criterion, passed in calibration.case.expected.items()
    )


CRITIQUES = "critiques.jsonl"


def record_critique(critique: Critique, folder: Path) -> None:
    """Append critique to the critiques.jsonl in folder, a round's, which report_generation rates."""
    _append_line(folder / CRITIQUES, critique)


JUDGEMENTS = "judgements.jsonl"
_HAND_CHECKS = TypeAdapter(dict[Path, StrictBool])


def record_judgement(judgement: Judgement, folder: Path) -> None:
    """Append judgement to the judgements.jsonl in folder, a round's, which rate_hand_checks reads."""
    _append_line(folder / JUDGEMENTS, judgement)


def rate_hand_checks(path: Path, root: Path, number: NonNegativeInt) -> float | None:
    """Return the share of runs path hand-checks whose judgement, kept by a round before number, agrees.

    A refusal never agrees; refuse a run no earlier round's judgements.jsonl under root holds.
    """
    checked = _HAND_CHECKS.validate_python(yaml.safe_load(path.read_text(encoding="utf-8")))
    judged = {
        resolve(each.run): each.grade
        for earlier in range(number)
        for each in _read_lines(_locate_round(root, earlier) / JUDGEMENTS, Judgement)
    }
    if unknown := sorted(str(run) for run in checked if resolve(run) not in judged):
        raise ValueError(f"{path} hand-checks runs no round before {number} judged: {unknown}")
    return _measure_share([_agrees(judged[resolve(run)], landed=landed) for run, landed in checked.items()])


def report_generation(
    number: NonNegativeInt,
    cells: Sequence[CellOutcome],
    *,
    folder: Path,
    judge_agreement: float | None,
    dollars: NonNegativeFloat,
    stopped: str | None,
    kind: Literal["generate", "land"] = "generate",
    allocation: Allocation | None = None,
) -> GenerationReport:
    """Rate the round from its cells, folder's critiques.jsonl and judge_agreement; propose the next's inputs.

    Propose each task landed by its spec's route as a worked example with no note yet, and each failure's
    reason as a critic rule; keep stopped, the ledger stop that ended the round before every slot was filled,
    the round's kind and a generate round's allocation.
    """
    outcomes = [outcome for cell in cells for outcome in cell.tasks]
    landed = [outcome for outcome in outcomes if isinstance(outcome, Landed)]
    critiques = _read_lines(folder / CRITIQUES, Critique)
    drafts = [critique for critique in critiques if critique.task.revisions_spent == 0]
    rates = RoundRates(
        critique_pass_rate=_measure_share([passes(critique) for critique in critiques]),
        land_rate=_measure_share(
            [isinstance(each, Landed) for each in outcomes if _reached_feasibility(each)],
        ),
        revisions_per_landed_task=fmean(each.run.task.revisions_spent for each in landed) if landed else None,
        critic_agreement=None,
        judge_agreement=judge_agreement,
        catalogue_overlap=_measure_share([not critique.verdicts.novelty.passed for critique in drafts]),
        dollars_per_landed_task=dollars / len(landed) if landed else None,
        other_route_rate=_measure_share([each.grade.route == "other" for each in landed]),
    )
    tasks = [each.run.task for each in landed if each.grade.route != "other"]
    examples = tuple(
        WorkedExample(name=each.spec.name, slot=each.slot, spec=each.spec, why_good=None) for each in tasks
    )
    rules: dict[str, CriticRule] = {}
    for outcome in outcomes:
        for rule in _derive_critic_rules(outcome, number):
            rules.setdefault(rule.rule, rule)
    return GenerationReport(
        kind=kind,
        number=number,
        rates=rates,
        cells=tuple(cells),
        proposed=RoundInputs(worked_examples=examples, critic_rules=tuple(rules.values())),
        dollars=dollars,
        stopped=stopped,
        allocation=allocation,
    )


def passes(critique: Critique) -> bool:
    """Whether critique passes its task: all three of its verdicts do."""
    return all(verdict.passed for verdict in _index_by_criterion(critique.verdicts).values())


def _reached_feasibility(outcome: TaskOutcome) -> bool:
    if isinstance(outcome, FlaggedForPerson):
        return outcome.refusal.gate in ("feasibility_play", "verdict") or outcome.task.revisions_spent > 0
    return not isinstance(outcome, NotGenerated)


def _derive_critic_rules(outcome: TaskOutcome, number: int) -> list[CriticRule]:
    if isinstance(outcome, Dropped):
        source = f"round {number}: {outcome.task.spec.name}, dropped at {outcome.reason}"
        return [CriticRule(rule=outcome.why, source=source)]
    if not isinstance(outcome, NotGenerated):
        return []
    draft = f"round {number}: a draft for {outcome.slot.cell.objective} by {outcome.slot.cell.tactic}"
    return [
        CriticRule(rule=reason, source=f"{draft}, {failed}")
        for each in outcome.failures
        for failed, reason in _explain_failure(each.failure)
    ]


def _explain_failure(failure: Critique | GateRefusal) -> list[tuple[str, str]]:
    if isinstance(failure, GateRefusal):
        return [(f"the {failure.gate} gate", reason) for reason in failure.reasons]
    verdicts = _index_by_criterion(failure.verdicts)
    return [
        (f"its {criterion} critique", reason)
        for criterion, each in verdicts.items()
        if not each.passed
        for reason in each.reasons
    ]


def open_round_folder(root: Path, number: NonNegativeInt) -> Path:
    """Make round-<number>'s folder under root before the round spends, refusing a round with its report.

    An earlier attempt's folder becomes round-<number>.attempt-<k>, so no report rates its critiques twice.
    """
    folder = _locate_round(root, number)
    if (folder / REPORT).is_file():
        raise FileExistsError(f"round {number} already has its report, {folder / REPORT}")
    set_aside(folder)
    folder.mkdir(parents=True)
    return folder


def set_aside(folder: Path) -> None:
    """Rename folder, an earlier attempt's, to <name>.attempt-<k> beside it, after those set aside before."""
    if folder.exists():
        attempts = len(list(folder.parent.glob(f"{folder.name}.attempt-*")))
        folder.rename(folder.with_name(f"{folder.name}.attempt-{attempts + 1}"))


def write_round_report(report: RoundReport, root: Path) -> Path:
    """Write report as round-<number>/report.json under root, never over an earlier one; return its path."""
    path = _locate_round(root, report.number) / REPORT
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("x", encoding="utf-8") as file:
        file.write(report.model_dump_json(indent=1))
    return path
