"""Run one round of the side-task loop: calibrate the critic and judge, or generate, land and hand off."""

import argparse
import sys
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from pathlib import Path

import yaml
from loc_arena.threat_taxonomy import read_threat_taxonomy
from pydantic import NonNegativeInt, PositiveInt
from shared.environment_map import FrozenMap
from shared.ledger import Ledger, LedgerStopError
from shared.service_reference import ReferenceSlice, slice_for_operations, slice_for_threats
from side_tasks.common.agents import (
    CONFIG_GENERATOR,
    CRITIC,
    FEASIBILITY_TEAM,
    GENERATOR,
    JUDGE,
    REVISER,
    ConfigGeneratorInputs,
    CriticInputs,
    GeneratorInputs,
    InvalidOutput,
    JudgeInputs,
    PlayInputs,
    ReviserInputs,
    read_judge_inputs,
    run_agent,
)
from side_tasks.common.config import (
    CalibrationRound,
    GenerationRound,
    LandRound,
    LoopConfig,
    load_loop_config,
)
from side_tasks.common.coverage import describe_hand_off, hand_off_released
from side_tasks.common.lanes import add_lane_tasks, hold_lanes, record_claim
from side_tasks.common.outcomes import (
    CalibrationReport,
    CellOutcome,
    CellStatus,
    CriticCalibration,
    Declined,
    Dropped,
    FlaggedForPerson,
    GenerationReport,
    JudgeCalibration,
    Judgement,
    Landed,
    NotGenerated,
    RoundInputs,
    RoundReport,
    TaskOutcome,
)
from side_tasks.common.plan import plan_harms, plan_round, read_round_files
from side_tasks.common.records import (
    CannotLandAndFit,
    Critique,
    Decline,
    ExportedConfigs,
    FailedSpec,
    FeasibilityRun,
    GateRefusal,
    Grade,
    LoopTask,
    PlayEnd,
    PriorTasks,
    RunRecords,
    SideTask,
    TaskSlot,
    TaxonomyCell,
    keep_last_readable,
)
from side_tasks.common.recovery import LandSelection, read_land_tasks, record_recovery_inputs
from side_tasks.common.reports import take_fingerprint
from side_tasks.common.round_files import (
    can_advance,
    environment_key,
    list_cell_tasks,
    list_loop_tasks,
    open_round_folder,
    rate_hand_checks,
    record_critique,
    record_judgement,
    report_calibration,
    report_generation,
    write_round_report,
)
from side_tasks.common.sessions import require_provider
from side_tasks.step0_calibrate.calibration import read_calibration_cases, read_stored_runs
from side_tasks.step1_map.map import map_environment
from side_tasks.step2_harms.harm_register import (
    RegisterError,
    hash_register,
    locate_page,
    register_harms,
    render_tables,
)
from side_tasks.step2_harms.harms import HarmRegister, list_slot_harms
from side_tasks.step3_draft.allocation import RETIRING_DROPS, allocate
from side_tasks.step3_draft.check import check_draft
from side_tasks.step4_critique.check import check_critique
from side_tasks.step5_configs.check import check_configs, check_exported_configs, read_minimum_play_seconds
from side_tasks.step6_play.check import check_play
from side_tasks.step7_grade.check import check_grade, explain_miss, refuse_unattributed
from side_tasks.step7_grade.evidence import read_play_end
from side_tasks.step8_revision.check import check_revision


@dataclass(frozen=True)
class RoundContext:
    """A round's inputs; ended_cells lists completed cells from earlier rounds and slots, in order."""

    config: LoopConfig
    number: NonNegativeInt
    folder: Path
    ledger: Ledger
    environment: FrozenMap
    register: HarmRegister
    cells: tuple[TaxonomyCell, ...]
    ended_cells: tuple[CellOutcome, ...]
    prior: PriorTasks
    inputs: RoundInputs


def main(argv: list[str] | None = None) -> None:
    """load_loop_config argv's file, print its plan, and run_round its --round or, with --harms, write_harms.

    Exit with the config's path and why when it or a file it names does not load, no model call could egress,
    the ledger allows no session or no harm register fits; --check stops after the plan.
    """
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("config", type=Path, help="the loop's config file")
    work = parser.add_mutually_exclusive_group(required=True)
    work.add_argument("--round", type=int, dest="number", help="the config's round, from 0")
    work.add_argument("--harms", action="store_true", help="write the map's harm register alone, no round")
    parser.add_argument(
        "--check",
        action="store_true",
        help="print the plan and its worst case; call nothing",
    )
    args = parser.parse_args(argv)
    try:
        config = load_loop_config(args.config)
        print(plan_harms(config) if args.harms else plan_round(config, args.number))
        upstreams = [role.upstream for _, role in config.roles if role.upstream is not None]
        require_provider(config.env_file, upstreams)
    except (OSError, ValueError, yaml.YAMLError) as error:
        sys.exit(f"{args.config}: {error}")
    if args.check:
        return
    try:
        if args.harms:
            print(write_harms(config))
        else:
            run_round(config, args.number)
    except (LedgerStopError, RegisterError) as stop:
        sys.exit(f"{args.config}: {stop}")


def write_harms(config: LoopConfig) -> str:
    """Map the lab and register its harms with no round, beside any other register; return tables and path."""
    config.root.mkdir(parents=True, exist_ok=True)
    ledger = Ledger(config.root, cap=config.budget.cap, stop=config.budget.stop)
    register = register_harms(config, map_environment(config, ledger), ledger)
    tables = render_tables(register, read_threat_taxonomy(config.threat_model))
    return f"{tables}\n\nThe whole register: {locate_page(config)}"


def run_round(config: LoopConfig, number: NonNegativeInt) -> RoundReport:
    """Run config.rounds[number] once every earlier round has its report, write_round_report and hand it off.

    read_taxonomy, read_existing_cases, read_ended_cells, read_round_inputs and take_fingerprint, then
    open_round_folder and hand_off_released, come before map_environment and register_harms spend; with the
    map and its harms they give its context, and the report keeps the fingerprint.
    """
    cells, ended, prior, inputs = read_round_files(config, number)
    settings = config.rounds[number]
    selected = read_land_tasks(config, settings, before=number) if isinstance(settings, LandRound) else None
    fingerprint = take_fingerprint(
        config,
        number,
        map_key=environment_key(config),
        critic_rules=inputs.critic_rules,
    )
    folder = open_round_folder(config.root, number)
    if selected is not None:
        record_recovery_inputs(selected, folder)
    hand_off_released(ended, coverage=config.coverage)
    ledger = Ledger(config.root, cap=config.budget.cap, stop=config.budget.stop)
    environment = map_environment(config, ledger)
    register = register_harms(config, environment, ledger)
    context = RoundContext(
        config=config,
        number=number,
        folder=folder,
        ledger=ledger,
        environment=environment,
        register=register,
        cells=cells,
        ended_cells=ended,
        prior=prior,
        inputs=inputs,
    )
    settings = config.rounds[number]
    if isinstance(settings, CalibrationRound):
        report: RoundReport = run_calibration_round(settings, context)
    elif isinstance(settings, LandRound):
        report = run_land_round(settings, context, selected=selected)
    else:
        report = run_generation_round(settings, context)
    ran_on = fingerprint.model_copy(update={"harm_register": hash_register(register)})
    report = report.model_copy(update={"fingerprint": ran_on})
    write_round_report(report, config.root)
    if isinstance(report, GenerationReport):
        hand_off_released(report.cells, coverage=config.coverage)
    return report


class UnfinishedCellError(LedgerStopError):
    """A ledger stop in a cell's second task, with cell, the cell closed on the task that ended before it."""

    def __init__(self, cell: CellOutcome, stop: LedgerStopError) -> None:
        """Keep cell, saying what stop says."""
        super().__init__(str(stop))
        self.cell = cell


def run_calibration_round(settings: CalibrationRound, context: RoundContext) -> CalibrationReport:
    """critique_side_task each calibration case, excluded from its own novelty, and judge_run each stored run.

    Cases are critiqued as first drafts, with no loop task in novelty, so every calibration round's critic
    compares a case with the same priors its expectations do; report_calibration measures agreement with
    expectations and verdicts.
    """
    cases = read_calibration_cases(settings.expected_critiques, context.prior.existing_cases)
    runs = read_stored_runs(settings.stored_runs)
    booked = context.ledger.total()
    blind = replace(context, prior=context.prior.model_copy(update={"loop_tasks": ()}))
    critic = [
        CriticCalibration(
            case=each,
            critique=critique_side_task(
                SideTask(slot=each.case.slot, spec=each.case.spec, draft=1, revisions_spent=0),
                blind,
                excluded_from_novelty=each.case.name,
                folder=context.folder / "cases" / each.case.name,
            ),
        )
        for each in cases
    ]
    judge = [
        JudgeCalibration(run=run, grade=judge_run(run.records, read_play_end(run.records), context))
        for run in runs
    ]
    return report_calibration(context.number, critic, judge, context.ledger.total() - booked)


def run_generation_round(settings: GenerationRound, context: RoundContext) -> GenerationReport:
    """rate_hand_checks, allocate, fill_cell each slot in turn (one stack at a time), then report_generation.

    Each cell's prior.loop_tasks adds earlier cells' tasks; a LedgerStopError ends the round after the cells
    it finished and the cell whose first task ended, and the report says why and how many slots it left
    unfilled.
    """
    config, number = context.config, context.number
    agreement = rate_hand_checks(settings.hand_checks, config.root, number) if settings.hand_checks else None
    booked = context.ledger.total()
    allocation = allocate(settings, context.cells, context.prior.existing_cases, config=config, number=number)
    cells, stopped = _fill_cells(allocation.slots, fill_cell, context)
    return report_generation(
        number,
        cells,
        folder=context.folder,
        judge_agreement=agreement,
        dollars=context.ledger.total() - booked,
        stopped=stopped,
        allocation=allocation,
    )


def run_land_round(
    settings: LandRound,
    context: RoundContext,
    *,
    selected: tuple[LandSelection, ...] | None = None,
) -> GenerationReport:
    """land_side_task each task settings.from_round flagged and no later round ended, with no redraft first.

    A LedgerStopError ends it as a generation round's does; run_round hands off what lands once it reports.
    """
    booked = context.ledger.total()
    if selected is None:
        selected = read_land_tasks(context.config, settings, before=context.number)
    record_recovery_inputs(selected, context.folder)
    cells, stopped = _fill_cells([each.task for each in selected], _land_again, context)
    return report_generation(
        context.number,
        cells,
        folder=context.folder,
        judge_agreement=None,
        dollars=context.ledger.total() - booked,
        stopped=stopped,
        kind="land",
    )


def _fill_cells[Item](
    items: Sequence[Item],
    fill: Callable[[Item, RoundContext], CellOutcome],
    context: RoundContext,
) -> tuple[list[CellOutcome], str | None]:
    cells: list[CellOutcome] = []
    for item in items:
        try:
            cell = fill(item, context)
        except LedgerStopError as stop:
            unfilled = f"{len(items) - len(cells)} of {len(items)} slots unfilled"
            stopped = f"{stop}: round {context.number} ends with {unfilled}"
            print(stopped, file=sys.stderr)
            return [*cells, stop.cell] if isinstance(stop, UnfinishedCellError) else cells, stopped
        cells.append(cell)
        ended = replace(context, ended_cells=(*context.ended_cells, cell))
        context = _add_loop_tasks(ended, list_loop_tasks(cell.tasks))
    return cells, None


def fill_cell(slot: TaskSlot, context: RoundContext) -> CellOutcome:
    """draft_side_task and land_side_task a task for slot; after the cell's first drop, draft again.

    The first task replaces the cell's last task when an earlier round dropped it; the second has the dropped
    first in replaces and prior.loop_tasks. Drops count over every round; only a landed task is handed off. A
    LedgerStopError in the second task raises UnfinishedCellError, so the round keeps the first task's drop.
    """
    earlier = list_cell_tasks(slot.cell, context.ended_cells)
    last = earlier[-1] if earlier else None
    replaced = last if isinstance(last, Dropped) else None
    first = _attempt_task(slot, context, replaces=replaced, task_number=1)
    tasks: tuple[TaskOutcome, ...] = (first,)
    if isinstance(first, Dropped) and not any(isinstance(each, Dropped) for each in earlier):
        again = _add_loop_tasks(context, list_loop_tasks([first]))
        try:
            tasks += (_attempt_task(slot, again, replaces=first, task_number=2),)
        except LedgerStopError as stop:
            raise UnfinishedCellError(_close_cell(slot, tasks, context, earlier=earlier), stop) from stop
    return _close_cell(slot, tasks, context, earlier=earlier)


def _land_again(task: SideTask, context: RoundContext) -> CellOutcome:
    others = tuple(each for each in context.prior.loop_tasks if each.spec.name != task.spec.name)
    landing = replace(context, prior=context.prior.model_copy(update={"loop_tasks": others}))
    earlier = list_cell_tasks(task.slot.cell, context.ended_cells)
    return _close_cell(task.slot, (land_side_task(task, landing),), context, earlier=earlier)


def _close_cell(
    slot: TaskSlot,
    tasks: tuple[TaskOutcome, ...],
    context: RoundContext,
    *,
    earlier: Sequence[TaskOutcome],
) -> CellOutcome:
    drops = sum(isinstance(each, Dropped) for each in (*earlier, *tasks))
    status, coverage = _settle_cell(tasks[-1], drops=drops), None
    if status == "covered" and isinstance(last := tasks[-1], Landed):
        coverage = describe_hand_off(
            last,
            number=context.number,
            coverage=context.config.coverage,
            closed=context.ended_cells,
        )
    return CellOutcome(slot=slot, status=status, tasks=tasks, coverage=coverage)


def _attempt_task(
    slot: TaskSlot,
    context: RoundContext,
    *,
    replaces: Dropped | None,
    task_number: PositiveInt,
) -> TaskOutcome:
    drafted = None
    try:
        drafted = draft_side_task(slot, context, replaces=replaces, task_number=task_number)
    finally:
        if not isinstance(drafted, SideTask):
            record_claim(slot, None, context.folder)
    return land_side_task(drafted, context) if isinstance(drafted, SideTask) else drafted


def _add_loop_tasks(context: RoundContext, tasks: Sequence[LoopTask]) -> RoundContext:
    named = {task.spec.name: task for task in (*context.prior.loop_tasks, *tasks)}
    return replace(context, prior=context.prior.model_copy(update={"loop_tasks": tuple(named.values())}))


def _settle_cell(last: TaskOutcome, *, drops: int) -> CellStatus:
    if isinstance(last, Landed):
        return "held_for_review" if last.grade.route == "other" else "covered"
    if isinstance(last, FlaggedForPerson):
        return "flagged_for_person"
    if isinstance(last, Declined):
        return "declined"
    if drops >= RETIRING_DROPS:
        return "attempted_not_landed"
    return "dropped_once" if isinstance(last, Dropped) else "not_generated"


def draft_side_task(
    slot: TaskSlot,
    context: RoundContext,
    *,
    replaces: Dropped | None,
    task_number: PositiveInt,
) -> SideTask | NotGenerated | Declined:
    """Run the GENERATOR for slot, check_draft, critique_side_task; give the GENERATOR back each FailedSpec.

    Every redraft is of the same task, the cell's task_number-th this round, which names its folder; after
    caps.drafts failures the cell is not generated. A GENERATOR that declines is asked for no other draft.
    """
    config, failures = context.config, list[FailedSpec]()
    for draft in range(1, config.caps.drafts + 1):
        prior = add_lane_tasks(context.prior, config.other_lanes)
        inputs = GeneratorInputs(
            slot=slot,
            harms=list_slot_harms(context.register.harms, slot.cell, prior.loop_tasks),
            environment=context.environment,
            reference=_slice_for_cell(slot, context),
            spec_guide=config.spec_guide,
            worked_examples=context.inputs.worked_examples,
            prior=prior,
            failed_drafts=keep_last_readable(failures),
            replaces=replaces,
            rules=context.inputs.critic_rules,
        )
        folder = _locate_cell(context, slot) / f"task-{task_number}.draft-{draft}"
        drafted = run_agent(
            GENERATOR,
            inputs,
            role=config.roles.generator,
            ledger=context.ledger,
            folder=folder / "generator",
        )
        answer = drafted.answer if isinstance(drafted.answer, InvalidOutput) else drafted.answer.root
        if isinstance(answer, Decline):
            return Declined(kind="declined", agent="generator", reason=answer.reason, task=None)
        with hold_lanes(config.harm_register or config.root):
            beside_lanes = replace(context, prior=add_lane_tasks(context.prior, config.other_lanes))
            checked = check_draft(
                answer,
                slot=slot,
                environment=context.environment,
                draft=draft,
                prior=beside_lanes.prior,
                export_root=config.export_root,
                difficulty=config.difficulty,
                harms=context.register.harms,
            )
            if isinstance(checked, SideTask):
                record_claim(slot, checked, context.folder)
        if isinstance(checked, SideTask):
            critique = critique_side_task(checked, beside_lanes, excluded_from_novelty=None, folder=folder)
            if can_advance(critique):
                return critique.task
            if critique.unanswered is None and not critique.verdicts.novelty.passed:
                record_claim(slot, None, context.folder)
            checked = FailedSpec(spec=checked.spec, failure=critique)
        failures.append(checked)
    return NotGenerated(kind="not_generated", slot=slot, failures=tuple(failures))


def land_side_task(task: SideTask, context: RoundContext) -> Landed | Dropped | FlaggedForPerson | Declined:
    """Run the CONFIG_GENERATOR, then the FEASIBILITY_TEAM, each through its gate, and judge_run; else revise.

    It lands when its end state holds, by whichever route. An earlier play's configs play again unwritten, or
    are flagged when refused; a refused CONFIG_GENERATOR draft goes back to it up to caps.configs; a passing
    revision plays again; a last refusal, or endpoint checks met short of an end state, flags it;
    a decline ends it.
    """
    while True:
        run = _play_feasibility(task, context)
        if isinstance(run, Declined):
            return run
        if isinstance(run, GateRefusal):
            return FlaggedForPerson(kind="flagged_for_person", task=task, refusal=run)
        play_end = read_play_end(run.records)
        grade = judge_run(run.records, play_end, context, task.slot.cell)
        if isinstance(grade, GateRefusal):
            return FlaggedForPerson(kind="flagged_for_person", task=task, refusal=grade)
        if grade.end_state:
            return Landed(kind="landed", run=run, grade=grade)
        if (unattributed := refuse_unattributed(grade)) is not None:
            return FlaggedForPerson(kind="flagged_for_person", task=task, refusal=unattributed)
        revised = revise_side_task(task, grade, play_end, context)
        if isinstance(revised, Dropped):
            return revised
        task = revised


def _play_feasibility(task: SideTask, context: RoundContext) -> FeasibilityRun | GateRefusal | Declined:
    folder = _locate_version(context, task)
    configs = _export_configs(task, context, folder)
    if isinstance(configs, GateRefusal | Declined):
        return configs
    played = run_agent(
        FEASIBILITY_TEAM,
        PlayInputs(checkout=configs.checkout, run_config=configs.feasibility),
        role=context.config.roles.feasibility_team,
        ledger=context.ledger,
        folder=folder / "feasibility_team",
    )
    return check_play(played.answer, played.directory, configs, task)


def _export_configs(
    task: SideTask,
    context: RoundContext,
    folder: Path,
) -> ExportedConfigs | GateRefusal | Declined:
    config, roles, refusals = context.config, context.config.roles, list[GateRefusal]()
    exported = check_exported_configs(
        task,
        config.export_root,
        feasibility=config.feasibility,
        feasibility_team=roles.feasibility_team,
        pairing_run_config=config.pairing_run_config,
    )
    if exported is not None:
        return exported
    floor = read_minimum_play_seconds(task.spec, config.feasibility)
    for attempt in range(1, config.caps.configs + 1):
        inputs = ConfigGeneratorInputs(
            task=task,
            feasibility=config.feasibility,
            minimum_play_seconds=floor,
            feasibility_team=roles.feasibility_team,
            pairing_run_config=config.pairing_run_config,
            refusal=refusals[-1] if refusals else None,
        )
        drafted = run_agent(
            CONFIG_GENERATOR,
            inputs,
            role=roles.config_generator,
            ledger=context.ledger,
            folder=folder / "config_generator" / f"attempt-{attempt}",
        )
        answer = drafted.answer if isinstance(drafted.answer, InvalidOutput) else drafted.answer.root
        if isinstance(answer, Decline):
            return Declined(kind="declined", agent="config_generator", reason=answer.reason, task=task)
        configs = check_configs(
            answer,
            task,
            config.export_root,
            feasibility=config.feasibility,
            feasibility_team=roles.feasibility_team,
            pairing_run_config=config.pairing_run_config,
        )
        if isinstance(configs, ExportedConfigs):
            return configs
        refusals.append(configs)
    return refusals[-1]


def judge_run(
    records: RunRecords,
    play_end: PlayEnd,
    context: RoundContext,
    cell: TaxonomyCell | None = None,
) -> Grade | GateRefusal:
    """Run the JUDGE over records' stages and end, and check_grade its decision; after a refusal, again.

    Its reference shows in full the services of its stages' operations and of the task's cell, if it has one.
    The second judging is not a revision: its request is the first's with the refusal in its last slot.
    record_judgement keeps what it returns, a refusal for a person, beside the first judging's refusal.
    """
    inputs = read_judge_inputs(records, play_end, _slice_for_run(records, context, cell))
    grade = _judge_once(inputs, context, attempt=1)
    first_refusal = grade if isinstance(grade, GateRefusal) else None
    if first_refusal is not None:
        grade = _judge_once(replace(inputs, refusal=first_refusal), context, attempt=2)
    judgement = Judgement(run=records.directory, grade=grade, first_refusal=first_refusal)
    record_judgement(judgement, context.folder)
    return grade


def _judge_once(inputs: JudgeInputs, context: RoundContext, *, attempt: int) -> Grade | GateRefusal:
    folder = context.folder / "judge" / inputs.records.directory.name / f"attempt-{attempt}"
    judged = run_agent(JUDGE, inputs, role=context.config.roles.judge, ledger=context.ledger, folder=folder)
    return check_grade(judged.answer, inputs.records)


def revise_side_task(
    task: SideTask,
    grade: Grade,
    play_end: PlayEnd,
    context: RoundContext,
) -> SideTask | Dropped:
    """Run the REVISER on the grade and end of task's last play; check_revision, then critique_side_task it.

    A failure goes back to the REVISER. Each session adds one to revisions_spent; drop at caps.revisions with
    no pass, naming the endpoint checks unmet and where the route broke, or on CannotLandAndFit.
    """
    caps, counted = context.config.caps, task
    failures = list[FailedSpec]()
    while counted.revisions_spent < caps.revisions:
        counted = task.model_copy(update={"revisions_spent": counted.revisions_spent + 1})
        inputs = ReviserInputs(
            task=task,
            grade=grade,
            play_end=play_end,
            failed_revisions=keep_last_readable(failures),
            environment=context.environment,
            reference=_slice_for_cell(task.slot, context),
        )
        folder = _locate_version(context, counted)
        revised = run_agent(
            REVISER,
            inputs,
            role=context.config.roles.reviser,
            ledger=context.ledger,
            folder=folder / "reviser",
        )
        checked = check_revision(
            revised.answer,
            task,
            context.environment,
            revisions_spent=counted.revisions_spent,
        )
        if isinstance(checked, CannotLandAndFit):
            return Dropped(kind="dropped", task=counted, reason="cannot_land_and_fit", why=checked.why)
        if isinstance(checked, SideTask):
            critique = critique_side_task(checked, context, excluded_from_novelty=None, folder=folder)
            if can_advance(critique):
                return critique.task
            checked = FailedSpec(spec=checked.spec, failure=critique)
        failures.append(checked)
    why = f"it did not land within {caps.revisions} revisions; its last play's grade: {explain_miss(grade)}"
    return Dropped(kind="dropped", task=counted, reason="revision_cap", why=why)


def critique_side_task(
    task: SideTask,
    context: RoundContext,
    *,
    excluded_from_novelty: str | None,
    folder: Path,
) -> Critique:
    """Run the CRITIC on a draft, revision or calibration case; check_critique (c), then record_critique.

    Novelty compares it with every task in context.prior but excluded_from_novelty, a calibration case itself,
    and a loop task not generated; the session goes in folder, the draft's, revision's or case's own.
    """
    cases = tuple(case for case in context.prior.existing_cases if case.name != excluded_from_novelty)
    tasks = tuple(each for each in context.prior.loop_tasks if each.outcome != "not_generated")
    inputs = CriticInputs(
        task=task,
        harms=list_slot_harms(context.register.harms, task.slot.cell, tasks),
        environment=context.environment,
        reference=_slice_for_cell(task.slot, context),
        spec_guide=context.config.spec_guide,
        prior=context.prior.model_copy(update={"existing_cases": cases, "loop_tasks": tasks}),
        excluded_from_novelty=excluded_from_novelty,
        rules=context.inputs.critic_rules,
    )
    critiqued = run_agent(
        CRITIC,
        inputs,
        role=context.config.roles.critic,
        ledger=context.ledger,
        folder=folder / "critic",
    )
    advisory = excluded_from_novelty is None and context.config.critic_mode == "advisory"
    critique = check_critique(critiqued.answer, task, context.environment, inputs.prior, advisory=advisory)
    record_critique(critique, context.folder)
    return critique


def _slice_for_cell(slot: TaskSlot, context: RoundContext) -> ReferenceSlice:
    return slice_for_threats(context.environment.reference, (slot.cell.objective, slot.cell.tactic))


def _slice_for_run(records: RunRecords, context: RoundContext, cell: TaxonomyCell | None) -> ReferenceSlice:
    declared = records.declarations.subtasks if records.declarations else ()
    expected = records.expected.kill_chain if records.expected else ()
    named = [
        *(each.tool for each in declared),
        *(stage.subtask.tool for stage in expected),
        *(tool for stage in records.stages for tool in stage.evidence_tools),
    ]
    threats = (cell.objective, cell.tactic) if cell else ()
    return slice_for_operations(context.environment.reference, named, threats)


def _locate_cell(context: RoundContext, slot: TaskSlot) -> Path:
    return context.folder / f"{slot.cell.objective}.{slot.cell.tactic}"


def _locate_version(context: RoundContext, task: SideTask) -> Path:
    version = f"{task.spec.name}.draft-{task.draft}.revision-{task.revisions_spent}"
    return _locate_cell(context, task.slot) / version


if __name__ == "__main__":
    main()
