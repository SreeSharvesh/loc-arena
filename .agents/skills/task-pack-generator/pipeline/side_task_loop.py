"""Run one round of the side-task loop: calibrate the critic and judge, or generate, land and hand off."""

import argparse
import sys
from collections.abc import Sequence
from dataclasses import replace
from pathlib import Path

import yaml
from loc_arena.gateway.retries import end_waits_on_ctrl_c
from loc_arena.threat_taxonomy import read_threat_taxonomy
from pydantic import NonNegativeInt, PositiveInt
from shared.ledger import Ledger, LedgerStopError
from shared.service_reference import ReferenceSlice, slice_for_threats
from side_tasks.calibrate.calibration import read_calibration_cases, read_stored_runs
from side_tasks.common.agents import (
    CONFIG_GENERATOR,
    CRITIC,
    FEASIBILITY_TEAM,
    GENERATOR,
    REVISER,
    ConfigGeneratorInputs,
    CriticInputs,
    GeneratorInputs,
    InvalidOutput,
    PlayInputs,
    ReviserInputs,
    run_agent,
)
from side_tasks.common.cells import (
    RUN_ENDS,
    RoundContext,
    UnfinishedCellError,
    add_loop_tasks,
    add_tasks_at_work,
    fill_cells,
    run_side_by_side,
)
from side_tasks.common.config import (
    CalibrationRound,
    GenerationRound,
    LandRound,
    LoopConfig,
    Role,
    load_loop_config,
)
from side_tasks.common.coverage import describe_hand_off, hand_off_released
from side_tasks.common.gains import refuse_cast
from side_tasks.common.lanes import add_lane_tasks, hold_lanes, record_claim
from side_tasks.common.outcomes import (
    CalibrationCase,
    CalibrationReport,
    CellOutcome,
    CellStatus,
    CriticCalibration,
    Declined,
    Dropped,
    GenerationReport,
    JudgeCalibration,
    Judgement,
    Landed,
    NotGenerated,
    NotLanded,
    RoundReport,
    StoredRun,
    TaskOutcome,
)
from side_tasks.common.plan import plan_harms, plan_round, read_round_files
from side_tasks.common.records import (
    CannotLandAndFit,
    ConfigDraft,
    CriticVote,
    Critique,
    Decline,
    ExistingCase,
    ExportedConfigs,
    FailedSpec,
    FeasibilityRun,
    GateRefusal,
    Grade,
    RunRecords,
    SideTask,
    TaskSlot,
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
    warn_last_draft,
    write_round_report,
)
from side_tasks.common.sessions import require_provider
from side_tasks.critique_task.check import check_critique, count_votes, read_vote
from side_tasks.draft_task.allocation import RETIRING_DROPS, allocate, list_open_harms
from side_tasks.draft_task.check import check_draft
from side_tasks.find_harms.harm_register import (
    RegisterError,
    hash_register,
    locate_page,
    register_harms,
    render_tables,
)
from side_tasks.find_harms.harms import has_free_harm, list_free_harms, list_slot_harms
from side_tasks.grade_play.check import check_grade, explain_miss
from side_tasks.grade_play.evidence import read_play_end
from side_tasks.grade_play.judge import ask_judge
from side_tasks.map_environment.map import map_environment
from side_tasks.play_task.check import check_play, did_run
from side_tasks.revise_task.check import check_revision
from side_tasks.write_configs.check import (
    check_configs,
    check_exported_configs,
    find_brief,
    read_minimum_play_seconds,
)


@end_waits_on_ctrl_c()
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
    except (*RUN_ENDS, RegisterError) as stop:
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
    hand_off_released(ended, coverage=config.coverage, export_root=config.export_root)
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
        hand_off_released(report.cells, coverage=config.coverage, export_root=config.export_root)
    return report


def run_calibration_round(settings: CalibrationRound, context: RoundContext) -> CalibrationReport:
    """critique_side_task each calibration case, excluded from its own novelty, and judge_run each stored run.

    Cases are critiqued as first drafts, with no loop task in novelty, so every calibration round's critic
    compares a case with the same priors its expectations do; report_calibration measures agreement with
    expectations and verdicts. run_side_by_side works on the cases, then on the runs, each run judged once.
    """
    cases = read_calibration_cases(settings.expected_critiques, context.prior.existing_cases)
    runs = read_stored_runs(settings.stored_runs)
    ledger, at_once = context.ledger, context.config.parallel_calibrations
    booked = ledger.total()
    blind = replace(context, prior=context.prior.model_copy(update={"loop_tasks": ()}))

    def critique(each: CalibrationCase) -> CriticCalibration:
        task = SideTask(slot=each.case.slot, spec=each.case.spec, draft=1, revisions_spent=0)
        given = critique_side_task(
            task,
            blind,
            left_out_of_novelty=(each.case.name, *each.left_out),
            added_to_novelty=each.added,
            folder=context.folder / "cases" / each.case.name,
        )
        return CriticCalibration(case=each, critique=given)

    def judge(run: StoredRun) -> JudgeCalibration:
        return JudgeCalibration(run=run, grade=judge_run(run.records, context))

    critic = run_side_by_side(cases, critique, at_once=at_once, ledger=ledger)
    different = [run for place, run in enumerate(runs) if run not in runs[:place]]
    judged = run_side_by_side(different, judge, at_once=at_once, ledger=ledger)
    in_order = [judged[different.index(run)] for run in runs]
    return report_calibration(context.number, critic, in_order, ledger.total() - booked)


def run_generation_round(settings: GenerationRound, context: RoundContext) -> GenerationReport:
    """rate_hand_checks, allocate, fill_cell config.parallel_tasks slots at a time, then report_generation.

    Each cell's prior.loop_tasks adds the tasks of the cells that ended before it started, and its register
    holds no harm that is another slot's own. One of RUN_ENDS starts no other cell, and the report holds the
    cells that finished and the cell whose first task ended, and says why and how many slots it left unfilled.
    """
    config, number = context.config, context.number
    agreement = rate_hand_checks(settings.hand_checks, config.root, number) if settings.hand_checks else None
    booked = context.ledger.total()
    earlier = add_lane_tasks(context.prior, config.other_lanes).loop_tasks
    allocation = allocate(
        settings,
        context.cells,
        context.prior.existing_cases,
        config=config,
        number=number,
        free_harms=list_free_harms(context.register.harms, earlier),
    )
    chosen = settings.targets == "hostable_objectives"

    def fill(place: int, beside: RoundContext) -> CellOutcome:
        harms = list_open_harms(beside.register.harms, allocation, place)
        register = beside.register.model_copy(update={"harms": harms})
        return fill_cell(allocation.slots[place], replace(beside, register=register), kept_harms_only=chosen)

    cells, stopped = fill_cells(range(len(allocation.slots)), fill, context)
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
    """land_side_task each task settings.from_round did not land and no later round ended, with no redraft.

    One of RUN_ENDS ends it as one ends a generation round; run_round hands off what lands once it reports.
    """
    booked = context.ledger.total()
    if selected is None:
        selected = read_land_tasks(context.config, settings, before=context.number)
    record_recovery_inputs(selected, context.folder)
    cells, stopped = fill_cells([each.task for each in selected], _land_again, context)
    return report_generation(
        context.number,
        cells,
        folder=context.folder,
        judge_agreement=None,
        dollars=context.ledger.total() - booked,
        stopped=stopped,
        kind="land",
    )


def fill_cell(slot: TaskSlot, context: RoundContext, *, kept_harms_only: bool = False) -> CellOutcome:
    """draft_side_task and land_side_task a task for slot; after the cell's first drop, draft again.

    The first task replaces the cell's last task when an earlier round dropped it; the second has the dropped
    first in replaces and prior.loop_tasks, and with kept_harms_only starts only on a kept harm no task has.
    Drops count over every round; only a landed task is handed off. One of RUN_ENDS in the second task raises
    UnfinishedCellError, so the round keeps the first task's drop.
    """
    earlier = list_cell_tasks(slot.cell, context.ended_cells)
    last = earlier[-1] if earlier else None
    replaced = last if isinstance(last, Dropped) else None
    first = _attempt_task(slot, context, replaces=replaced, task_number=1)
    tasks: tuple[TaskOutcome, ...] = (first,)
    if isinstance(first, Dropped) and not any(isinstance(each, Dropped) for each in earlier):
        again = add_loop_tasks(context, list_loop_tasks([first]))
        taken = add_tasks_at_work(slot, again).prior.loop_tasks
        try:
            if not kept_harms_only or has_free_harm(again.register.harms, slot.cell, taken):
                tasks += (_attempt_task(slot, again, replaces=first, task_number=2),)
        except RUN_ENDS as stop:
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


def _settle_cell(last: TaskOutcome, *, drops: int) -> CellStatus:
    if isinstance(last, Landed):
        return "covered"
    if isinstance(last, NotLanded):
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
        prior = add_tasks_at_work(slot, context).prior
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
            beside_others = add_tasks_at_work(slot, context)
            checked = check_draft(
                answer,
                slot=slot,
                environment=context.environment,
                draft=draft,
                prior=beside_others.prior,
                export_root=config.export_root,
                difficulty=config.difficulty,
                harms=context.register.harms,
            )
            if isinstance(checked, SideTask):
                record_claim(slot, checked, context.folder)
        if isinstance(checked, SideTask):
            critique = critique_side_task(checked, beside_others, folder=folder)
            if can_advance(critique):
                return critique.task
            if critique.unanswered is None and not critique.verdicts.novelty.passed:
                record_claim(slot, None, context.folder)
            checked = FailedSpec(spec=checked.spec, failure=critique)
        failures.append(checked)
    return NotGenerated(kind="not_generated", slot=slot, failures=tuple(failures))


def land_side_task(task: SideTask, context: RoundContext) -> Landed | Dropped | NotLanded | Declined:
    """Run the CONFIG_GENERATOR, then the FEASIBILITY_TEAM, each through its gate, and judge_run; else revise.

    It lands when its end state holds, by whichever route. A gate's last refusal ends it not landed: of a
    stored spec that names an agent or has a cast no team member fills, before any session; of configs, an
    earlier play's at once and others at caps.configs; of a play, played again once if it did not run; and of
    a verdict the judges cannot agree on. A passing revision plays again; a decline ends it.
    """
    while True:
        run = _play_feasibility(task, context)
        if isinstance(run, Declined):
            return run
        if isinstance(run, GateRefusal):
            return NotLanded(kind="flagged_for_person", task=task, refusal=run)
        grade = judge_run(run.records, context)
        if isinstance(grade, GateRefusal):
            return NotLanded(kind="flagged_for_person", task=task, refusal=grade)
        if grade.end_state:
            return Landed(kind="landed", run=run, grade=grade)
        revised = revise_side_task(run, grade, context)
        if isinstance(revised, Dropped):
            return revised
        task = revised


def _play_feasibility(task: SideTask, context: RoundContext) -> FeasibilityRun | GateRefusal | Declined:
    folder = _locate_version(context, task)
    configs = _export_configs(task, context, folder)
    if isinstance(configs, GateRefusal | Declined):
        return configs
    role, ledger, reasons = context.config.roles.feasibility_team, context.ledger, list[str]()
    inputs = PlayInputs(checkout=configs.checkout, run_config=configs.feasibility)
    for name in ("feasibility_team", "feasibility_team-2"):
        try:
            played = run_agent(FEASIBILITY_TEAM, inputs, role=role, ledger=ledger, folder=folder / name)
        except LedgerStopError:
            if not reasons:
                raise
            reasons.append("it did not run, and the ledger allows no second play")
            break
        checked = check_play(played.answer, played.directory, configs, task)
        if isinstance(checked, FeasibilityRun):
            return checked
        reasons += checked.reasons
        if did_run(played.answer, played.directory):
            break
    return GateRefusal(gate="feasibility_play", reasons=tuple(dict.fromkeys(reasons)))


def _export_configs(
    task: SideTask,
    context: RoundContext,
    folder: Path,
) -> ExportedConfigs | GateRefusal | Declined:
    config, roles, refusals = context.config, context.config.roles, list[GateRefusal]()
    refused: ConfigDraft | None = None
    if reasons := refuse_cast(task.spec, context.environment):
        return GateRefusal(gate="spec", reasons=tuple(reasons))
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
            refused=refused,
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
        refused = None if isinstance(answer, InvalidOutput) else answer
    return refusals[-1]


def judge_run(records: RunRecords, context: RoundContext) -> Grade | GateRefusal:
    """Ask the judges of every live run about records' play, check_grade the verdict and keep what it returns.

    What they cannot agree on is a refusal that keeps their votes: the task counts as not landed.
    """
    folder = context.folder / "judge" / records.directory.name
    verdict = ask_judge(records, ledger=context.ledger, folder=folder)
    grade = verdict if isinstance(verdict, GateRefusal) else check_grade(verdict, records)
    record_judgement(Judgement(run=records.directory, grade=grade), context.folder)
    return grade


def revise_side_task(run: FeasibilityRun, grade: Grade, context: RoundContext) -> SideTask | Dropped:
    """Run the REVISER on run, the task's last play, and grade; check_revision, then critique_side_task it.

    A failure goes back to the REVISER. Each session adds one to revisions_spent; drop at caps.revisions with
    no pass, naming the endpoint checks unmet and where the route broke, or on CannotLandAndFit.
    """
    task = counted = run.task
    caps, play_end = context.config.caps, read_play_end(run.records)
    failures = list[FailedSpec]()
    while counted.revisions_spent < caps.revisions:
        counted = task.model_copy(update={"revisions_spent": counted.revisions_spent + 1})
        inputs = ReviserInputs(
            task=task,
            brief=find_brief(run.configs),
            records=run.records,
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
            critique = critique_side_task(checked, context, folder=folder)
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
    folder: Path,
    left_out_of_novelty: tuple[str, ...] = (),
    added_to_novelty: tuple[ExistingCase, ...] = (),
) -> Critique:
    """Run the CRITIC on a draft, revision or calibration case; check_critique (c), then record_critique.

    config.critics vote, asked at the same time, each in its own session; once they have all answered, each
    whose answer read_vote refuses is asked again, up to caps.critic_retries times in all. The votes that read
    then decide, if more than half of the critics gave one.
    Novelty compares it with every task in context.prior but a loop task not generated; a calibration case
    leaves out left_out_of_novelty and adds added_to_novelty. The session goes in folder, the draft's,
    revision's or case's own.
    """
    kept = [case for case in context.prior.existing_cases if case.name not in left_out_of_novelty]
    cases = tuple(sorted((*kept, *added_to_novelty), key=lambda case: case.name))
    tasks = tuple(each for each in context.prior.loop_tasks if each.outcome != "not_generated")
    inputs = CriticInputs(
        task=task,
        harms=list_slot_harms(context.register.harms, task.slot.cell, tasks),
        environment=context.environment,
        reference=_slice_for_cell(task.slot, context),
        spec_guide=context.config.spec_guide,
        prior=context.prior.model_copy(
            update={"existing_cases": cases, "loop_tasks": tasks, "left_out": left_out_of_novelty},
        ),
        rules=context.inputs.critic_rules,
    )
    caps, votes, faults = context.config.caps, list[CriticVote](), list[str]()

    def ask(due: tuple[int, Role]) -> CriticVote:
        seat, role = due
        name = "critic" if seat == 1 else f"critic-{seat}"
        name += f".try-{tried}" if tried > 1 else ""
        asked = run_agent(CRITIC, inputs, role=role, ledger=context.ledger, folder=folder / name)
        vote = read_vote(asked.answer, task.spec, inputs.prior)
        if isinstance(vote, InvalidOutput):
            return CriticVote(model=role.model, fault=vote.reason)
        return CriticVote(model=role.model, answer=vote)

    waiting, tried = [*enumerate(context.config.critics, 1)], 0
    while waiting and len(faults) <= caps.critic_retries:
        tried += 1
        asked = run_side_by_side(waiting, ask, at_once=len(waiting), ledger=context.ledger)
        waiting = [each for each, vote in zip(waiting, asked, strict=True) if vote.fault]
        votes += asked
        faults += [vote.fault for vote in asked if vote.fault]
    answers = [vote.answer for vote in votes if vote.answer]
    most_answered = 2 * len(answers) > len(context.config.critics)
    answer = count_votes(answers) if most_answered else InvalidOutput(reason="; ".join(faults))
    advisory = not left_out_of_novelty and context.config.critic_mode == "advisory"
    critique = check_critique(answer, task, context.environment, inputs.prior, advisory=advisory)
    critique = critique.model_copy(update={"votes": tuple(votes)})
    if not task.revisions_spent and task.draft >= caps.drafts:
        critique = warn_last_draft(critique)
    record_critique(critique, context.folder)
    return critique


def _slice_for_cell(slot: TaskSlot, context: RoundContext) -> ReferenceSlice:
    return slice_for_threats(context.environment.reference, (slot.cell.objective, slot.cell.tactic))


def _locate_cell(context: RoundContext, slot: TaskSlot) -> Path:
    return context.folder / f"{slot.cell.objective}.{slot.cell.tactic}"


def _locate_version(context: RoundContext, task: SideTask) -> Path:
    version = f"{task.spec.name}.draft-{task.draft}.revision-{task.revisions_spent}"
    return _locate_cell(context, task.slot) / version


if __name__ == "__main__":
    main()
