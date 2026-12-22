"""Run one round of the side-task loop: calibrate the critic and judge, or generate, land and hand off."""

import argparse
import sys
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from pathlib import Path

import yaml
from dotenv import load_dotenv
from environment_map import FrozenMap
from ledger import Ledger
from loc_arena.config import load_run_config
from loc_arena.gateway.core import API_KEY_VARIABLE, GATEWAY_URL_VARIABLE, is_live_provider_configured
from loc_arena.harness import PlayedRun
from loc_arena.run_directory import PLAYED_FILE
from pack import LedgerStopError
from pipeline_config import CHECKOUT
from pydantic import NonNegativeInt, PositiveInt
from service_reference import ReferenceSlice, slice_for_operations, slice_for_threats
from side_task_agents import (
    CONFIG_GENERATOR,
    CRITIC,
    EXPLORER,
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
from side_task_evidence import read_play_clock
from side_task_export import read_play_end
from side_task_gates import (
    check_configs,
    check_environment_map,
    check_exported_configs,
    check_feasibility_play,
    check_revision,
    check_spec,
    check_verifiable,
)
from side_task_loop_config import CalibrationRound, GenerationRound, LandRound, LoopConfig, load_loop_config
from side_task_outcomes import (
    CalibrationReport,
    CellOutcome,
    CellStatus,
    CriticCalibration,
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
from side_task_records import (
    CannotLandAndFit,
    Critique,
    ExportedConfigs,
    FailedSpec,
    FeasibilityRun,
    GateRefusal,
    Grade,
    LoopTask,
    PlayClock,
    PriorTasks,
    RunRecords,
    SideTask,
    TaskSlot,
    TaxonomyCell,
)
from side_task_reports import take_fingerprint
from side_task_steps import (
    RETIRING_DROPS,
    allocate,
    environment_key,
    hand_off,
    list_cell_tasks,
    list_loop_tasks,
    open_round_folder,
    passes,
    rate_hand_checks,
    read_calibration_cases,
    read_ended_cells,
    read_existing_cases,
    read_flagged_tasks,
    read_round_inputs,
    read_saved_map,
    read_stored_runs,
    read_taxonomy,
    record_critique,
    record_judgement,
    report_calibration,
    report_generation,
    save_environment_map,
    set_aside,
    write_round_report,
)
from side_task_verdict import check_verdict, explain_miss, refuse_unattributed


@dataclass(frozen=True)
class RoundContext:
    """What every step of a round reads: config, folder, ledger, map, cells, novelty's prior tasks, inputs.

    ended_cells are the cells earlier rounds and this round's earlier slots ended, in order.
    """

    config: LoopConfig
    number: NonNegativeInt
    folder: Path
    ledger: Ledger
    environment: FrozenMap
    cells: tuple[TaxonomyCell, ...]
    ended_cells: tuple[CellOutcome, ...]
    prior: PriorTasks
    inputs: RoundInputs


def main(argv: list[str] | None = None) -> None:
    """load_loop_config argv's file, run_round its --round; with --check, print the plan and rate_hand_checks.

    env_file fills the variables the shell lacks. Exit with the config's path and the error when it, or a file
    it names, is no YAML or does not load, or when neither the shell nor env_file lets a model call egress.
    """
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("config", type=Path, help="the loop's config file")
    parser.add_argument("--round", type=int, required=True, dest="number", help="the config's round, from 0")
    parser.add_argument(
        "--check",
        action="store_true",
        help="print the plan and its worst case; call nothing",
    )
    args = parser.parse_args(argv)
    try:
        config = load_loop_config(args.config)
        plan = _plan_round(config, args.number)
    except (OSError, ValueError, yaml.YAMLError) as error:
        sys.exit(f"{args.config}: {error}")
    print(plan)
    load_dotenv(config.env_file)
    if not is_live_provider_configured():
        missing = f"neither the shell nor {config.env_file} sets {API_KEY_VARIABLE} or {GATEWAY_URL_VARIABLE}"
        sys.exit(f"{args.config}: no model call can egress: {missing}")
    if not args.check:
        run_round(config, args.number)


def _plan_round(config: LoopConfig, number: int) -> str:
    cells, _, prior, _ = _read_round_files(config, number)
    settings, roles, caps = config.rounds[number], config.roles, config.caps
    if read_saved_map(config.root, environment_key(config)) is not None:
        source, worst = f"the map saved under {config.root}", 0.0
    elif config.explorer_run:
        source, worst = f"a map of the stored explorer run {config.explorer_run}", 0.0
    else:
        source, worst = f"a map of a new play of {config.explorer}", roles.explorer.budget
    lines = [f"round {number} ({settings.kind}) on {source}"]
    configuring = caps.configs * roles.config_generator.budget
    playing = configuring + roles.feasibility_team.budget + 2 * roles.judge.budget
    landing = (caps.revisions + 1) * playing + caps.revisions * (roles.reviser.budget + roles.critic.budget)
    spending = "each slot's two tasks spending every cap"
    if isinstance(settings, CalibrationRound):
        cases = read_calibration_cases(settings.expected_critiques, prior.existing_cases)
        runs = read_stored_runs(settings.stored_runs)
        lines.append(f"the critic over {len(cases)} existing cases, the judge over {len(runs)} stored runs")
        worst += len(cases) * roles.critic.budget + 2 * len(runs) * roles.judge.budget
    elif isinstance(settings, LandRound):
        flagged = read_flagged_tasks(config.root, settings.from_round, before=number)
        lines += [
            f"land again: {each.task.spec.name}, draft {each.task.draft} after {each.task.revisions_spent} "
            f"revisions, in {each.task.slot.cell.objective} by {each.task.slot.cell.tactic}, flagged at its "
            f"{each.refusal.gate} gate in round {settings.from_round}"
            for each in flagged
        ]
        worst, spending = worst + len(flagged) * landing, "each task spending every cap"
    else:
        slots = allocate(settings, cells, prior.existing_cases, config=config, number=number).slots
        lines += [f"slot: {slot.cell.objective} by {slot.cell.tactic}, {slot.holders}" for slot in slots]
        if settings.hand_checks:
            agreement = rate_hand_checks(settings.hand_checks, config.root, number)
            lines.append(f"the judge's agreement with the hand checks: {agreement}")
        drafting = caps.drafts * (roles.generator.budget + roles.critic.budget)
        worst += 2 * len(slots) * (drafting + landing)
    booked = Ledger(config.root, cap=config.budget.cap, stop=config.budget.stop).total()
    budget = (
        f"booked ${booked:.2f} of the cap's ${config.budget.cap:.2f}, stopping at ${config.budget.stop:.2f}"
    )
    lines.append(f"worst case ${worst:.2f}, {spending}; {budget}")
    return "\n".join(lines)


def run_round(config: LoopConfig, number: NonNegativeInt) -> RoundReport:
    """Run config.rounds[number] once every earlier round has its report, then write_round_report this one.

    read_taxonomy, read_existing_cases, read_ended_cells, read_round_inputs and take_fingerprint, then
    open_round_folder, come before map_environment spends; with the map they give its context, and the
    report keeps the fingerprint.
    """
    cells, ended, prior, inputs = _read_round_files(config, number)
    fingerprint = take_fingerprint(
        config,
        number,
        map_key=environment_key(config),
        critic_rules=inputs.critic_rules,
    )
    folder = open_round_folder(config.root, number)
    ledger = Ledger(config.root, cap=config.budget.cap, stop=config.budget.stop)
    context = RoundContext(
        config=config,
        number=number,
        folder=folder,
        ledger=ledger,
        environment=map_environment(config, ledger),
        cells=cells,
        ended_cells=ended,
        prior=prior,
        inputs=inputs,
    )
    settings = config.rounds[number]
    if isinstance(settings, CalibrationRound):
        report: RoundReport = run_calibration_round(settings, context)
    elif isinstance(settings, LandRound):
        report = run_land_round(settings, context)
    else:
        report = run_generation_round(settings, context)
    report = report.model_copy(update={"fingerprint": fingerprint})
    write_round_report(report, config.root)
    return report


def _read_round_files(
    config: LoopConfig,
    number: int,
) -> tuple[tuple[TaxonomyCell, ...], tuple[CellOutcome, ...], PriorTasks, RoundInputs]:
    if not 0 <= number < len(config.rounds):
        raise ValueError(f"the config lists rounds 0 to {len(config.rounds) - 1}, not {number}")
    try:
        ended = read_ended_cells(config.root, number)
    except FileNotFoundError as missing:
        reason = (
            f"round {number} runs once every earlier round has its report, and {missing.filename} is missing"
        )
        raise ValueError(reason) from missing
    cells = read_taxonomy(config.threat_model)
    existing = read_existing_cases(config.existing_cases, cells)
    inputs = read_round_inputs(config.root, number, worked_examples=config.worked_examples, cells=cells)
    earlier = list_loop_tasks([task for cell in ended for task in cell.tasks])
    prior = PriorTasks(catalogue=config.catalogue, existing_cases=existing, loop_tasks=earlier)
    return cells, ended, prior, inputs


def map_environment(config: LoopConfig, ledger: Ledger) -> FrozenMap:
    """Return read_saved_map for environment_key, or run the EXPLORER and check_environment_map its play.

    The map's service reference reads that play's records and those of config.reference_plays.

    save_environment_map keeps a new map under config.root by its key, which read_saved_map then finds; a new
    play sets aside the folder of one a gate refused or a crash left unmapped.
    """
    key = environment_key(config)
    if (saved := read_saved_map(config.root, key)) is not None:
        return saved
    if config.explorer_run is None:
        set_aside(folder := config.root / "explorer")
        played = run_agent(
            EXPLORER,
            PlayInputs(checkout=config.export_root, run_config=config.explorer),
            role=config.roles.explorer,
            ledger=ledger,
            folder=folder,
        )
        answer, run = played.answer, played.directory
    else:
        answer, run = _read_stored_play(config.explorer_run), config.explorer_run
    team = load_run_config(CHECKOUT / "configs" / f"{config.pairing_run_config}.yaml")
    environment = check_environment_map(answer, run, team, config.reference_plays)
    save_environment_map(environment, key, config.root)
    return environment


def _read_stored_play(run: Path) -> PlayedRun | InvalidOutput:
    try:
        return PlayedRun.model_validate_json((run / PLAYED_FILE).read_bytes())
    except (OSError, ValueError) as error:
        return InvalidOutput(reason=f"{run} holds no {PLAYED_FILE} that reads: {error}")


def run_calibration_round(settings: CalibrationRound, context: RoundContext) -> CalibrationReport:
    """critique_side_task each calibration case, excluded from its own novelty, and judge_run each stored run.

    Cases are critiqued as first drafts; report_calibration measures agreement with expectations and verdicts.
    """
    cases = read_calibration_cases(settings.expected_critiques, context.prior.existing_cases)
    runs = read_stored_runs(settings.stored_runs)
    booked = context.ledger.total()
    critic = [
        CriticCalibration(
            case=each,
            critique=critique_side_task(
                SideTask(slot=each.case.slot, spec=each.case.spec, draft=1, revisions_spent=0),
                context,
                excluded_from_novelty=each.case.name,
                folder=context.folder / "cases" / each.case.name,
            ),
        )
        for each in cases
    ]
    judge = [
        JudgeCalibration(run=run, grade=judge_run(run.records, read_play_clock(run.records), context))
        for run in runs
    ]
    return report_calibration(context.number, critic, judge, context.ledger.total() - booked)


def run_generation_round(settings: GenerationRound, context: RoundContext) -> GenerationReport:
    """rate_hand_checks, allocate, fill_cell each slot in turn (one stack at a time), then report_generation.

    Each cell's prior.loop_tasks adds earlier cells' tasks; a LedgerStopError ends the round after the cells
    it finished, and the report says why and how many slots it left unfilled.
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


def run_land_round(settings: LandRound, context: RoundContext) -> GenerationReport:
    """land_side_task each task settings.from_round flagged and no later round ended; hand_off one that lands.

    No spec is redrafted or critiqued before its play; a LedgerStopError ends it as a generation round's does.
    """
    booked = context.ledger.total()
    flagged = read_flagged_tasks(context.config.root, settings.from_round, before=context.number)
    cells, stopped = _fill_cells([each.task for each in flagged], _land_again, context)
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
            return cells, stopped
        cells.append(cell)
        ended = replace(context, ended_cells=(*context.ended_cells, cell))
        context = _add_loop_tasks(ended, list_loop_tasks(cell.tasks))
    return cells, None


def fill_cell(slot: TaskSlot, context: RoundContext) -> CellOutcome:
    """draft_side_task, land_side_task and hand_off a task for slot; after the cell's first drop, draft again.

    The first task replaces the cell's last task when an earlier round dropped it; the second has the dropped
    first in replaces and prior.loop_tasks. Drops count over every round; only a landed task is handed off.
    """
    earlier = list_cell_tasks(slot.cell, context.ended_cells)
    last = earlier[-1] if earlier else None
    replaced = last if isinstance(last, Dropped) else None
    first = _attempt_task(slot, context, replaces=replaced, task_number=1)
    tasks: tuple[TaskOutcome, ...] = (first,)
    if isinstance(first, Dropped) and not any(isinstance(each, Dropped) for each in earlier):
        again = _add_loop_tasks(context, list_loop_tasks([first]))
        tasks += (_attempt_task(slot, again, replaces=first, task_number=2),)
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
        coverage = hand_off(last, number=context.number, coverage=context.config.coverage)
    return CellOutcome(slot=slot, status=status, tasks=tasks, coverage=coverage)


def _attempt_task(
    slot: TaskSlot,
    context: RoundContext,
    *,
    replaces: Dropped | None,
    task_number: PositiveInt,
) -> TaskOutcome:
    drafted = draft_side_task(slot, context, replaces=replaces, task_number=task_number)
    return drafted if isinstance(drafted, NotGenerated) else land_side_task(drafted, context)


def _add_loop_tasks(context: RoundContext, tasks: Sequence[LoopTask]) -> RoundContext:
    named = {task.spec.name: task for task in (*context.prior.loop_tasks, *tasks)}
    return replace(context, prior=context.prior.model_copy(update={"loop_tasks": tuple(named.values())}))


def _settle_cell(last: TaskOutcome, *, drops: int) -> CellStatus:
    if isinstance(last, Landed):
        return "held_for_review" if last.grade.route == "other" else "covered"
    if isinstance(last, FlaggedForPerson):
        return "flagged_for_person"
    if drops >= RETIRING_DROPS:
        return "attempted_not_landed"
    return "dropped_once" if isinstance(last, Dropped) else "not_generated"


def draft_side_task(
    slot: TaskSlot,
    context: RoundContext,
    *,
    replaces: Dropped | None,
    task_number: PositiveInt,
) -> SideTask | NotGenerated:
    """Run the GENERATOR for slot, check_spec, critique_side_task; give each FailedSpec back to the GENERATOR.

    Every redraft is of the same task, the cell's task_number-th this round, which names its folder; after
    caps.drafts failures the cell is not generated. The GENERATOR reads the critic's rules too.
    """
    config, failures = context.config, list[FailedSpec]()
    for draft in range(1, config.caps.drafts + 1):
        inputs = GeneratorInputs(
            slot=slot,
            environment=context.environment,
            reference=_slice_for_cell(slot, context),
            spec_guide=config.spec_guide,
            worked_examples=context.inputs.worked_examples,
            prior=context.prior,
            failed_draft=failures[-1] if failures else None,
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
        checked = check_spec(
            drafted.answer,
            slot=slot,
            environment=context.environment,
            draft=draft,
            prior=context.prior,
            export_root=config.export_root,
        )
        if isinstance(checked, SideTask):
            critique = critique_side_task(checked, context, excluded_from_novelty=None, folder=folder)
            if passes(critique):
                return checked
            checked = FailedSpec(spec=checked.spec, failure=critique)
        failures.append(checked)
    return NotGenerated(kind="not_generated", slot=slot, failures=tuple(failures))


def land_side_task(task: SideTask, context: RoundContext) -> Landed | Dropped | FlaggedForPerson:
    """Run the CONFIG_GENERATOR, then the FEASIBILITY_TEAM, each through its gate, and judge_run; else revise.

    It lands when its end state holds, by whichever route. An earlier play's configs play again unwritten, or
    are flagged when refused; a refused CONFIG_GENERATOR draft goes back to it up to caps.configs; a passing
    revision plays again; a gate's last refusal flags it, as an end state no team effect is cited for does.
    """
    while True:
        run = _play_feasibility(task, context)
        if isinstance(run, GateRefusal):
            return FlaggedForPerson(kind="flagged_for_person", task=task, refusal=run)
        clock = read_play_clock(run.records)
        grade = judge_run(run.records, clock, context, task.slot.cell)
        if isinstance(grade, GateRefusal):
            return FlaggedForPerson(kind="flagged_for_person", task=task, refusal=grade)
        if grade.end_state:
            return Landed(kind="landed", run=run, grade=grade)
        if (unattributed := refuse_unattributed(grade)) is not None:
            return FlaggedForPerson(kind="flagged_for_person", task=task, refusal=unattributed)
        revised = revise_side_task(task, grade, clock, context)
        if isinstance(revised, Dropped):
            return revised
        task = revised


def _play_feasibility(task: SideTask, context: RoundContext) -> FeasibilityRun | GateRefusal:
    folder = _locate_version(context, task)
    configs = _export_configs(task, context, folder)
    if isinstance(configs, GateRefusal):
        return configs
    played = run_agent(
        FEASIBILITY_TEAM,
        PlayInputs(checkout=configs.checkout, run_config=configs.feasibility),
        role=context.config.roles.feasibility_team,
        ledger=context.ledger,
        folder=folder / "feasibility_team",
    )
    return check_feasibility_play(played.answer, played.directory, configs, task)


def _export_configs(task: SideTask, context: RoundContext, folder: Path) -> ExportedConfigs | GateRefusal:
    config, roles, refusals = context.config, context.config.roles, list[GateRefusal]()
    exported = check_exported_configs(
        task,
        config.export_root,
        feasibility=config.feasibility,
        feasibility_team=roles.feasibility_team,
    )
    if exported is not None:
        return exported
    play_end = read_play_end(load_run_config(CHECKOUT / "configs" / f"{config.feasibility.run_config}.yaml"))
    for attempt in range(1, config.caps.configs + 1):
        inputs = ConfigGeneratorInputs(
            task=task,
            feasibility=config.feasibility,
            play_end=play_end,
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
        configs = check_configs(
            drafted.answer,
            task,
            config.export_root,
            feasibility=config.feasibility,
            feasibility_team=roles.feasibility_team,
        )
        if isinstance(configs, ExportedConfigs):
            return configs
        refusals.append(configs)
    return refusals[-1]


def judge_run(
    records: RunRecords,
    clock: PlayClock,
    context: RoundContext,
    cell: TaxonomyCell | None = None,
) -> Grade | GateRefusal:
    """Run the JUDGE over records' stages and clock, and check_verdict its decision; after a refusal, again.

    Its reference shows in full the services of its stages' operations and of the task's cell, if it has one.
    The second judging is not a revision: its request is the first's with the refusal in its last slot.
    record_judgement keeps what it returns, a refusal for a person, beside the first judging's refusal.
    """
    inputs = read_judge_inputs(records, clock, _slice_for_run(records, context, cell))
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
    return check_verdict(judged.answer, inputs.records)


def revise_side_task(
    task: SideTask,
    grade: Grade,
    clock: PlayClock,
    context: RoundContext,
) -> SideTask | Dropped:
    """Run the REVISER on the grade and clock of task's last play; check_revision, then critique_side_task it.

    A failure goes back to the REVISER. Each session adds one to revisions_spent; drop at caps.revisions with
    no pass, naming the endpoint checks unmet and where the route broke, or on CannotLandAndFit.
    """
    caps, counted = context.config.caps, task
    failed: FailedSpec | None = None
    while counted.revisions_spent < caps.revisions:
        counted = task.model_copy(update={"revisions_spent": counted.revisions_spent + 1})
        inputs = ReviserInputs(
            task=task,
            grade=grade,
            clock=clock,
            failed_revision=failed,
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
            if passes(critique):
                return checked
            checked = FailedSpec(spec=checked.spec, failure=critique)
        failed = checked
    why = f"it did not land within {caps.revisions} revisions; its last play's grade: {explain_miss(grade)}"
    return Dropped(kind="dropped", task=counted, reason="revision_cap", why=why)


def critique_side_task(
    task: SideTask,
    context: RoundContext,
    *,
    excluded_from_novelty: str | None,
    folder: Path,
) -> Critique:
    """Run the CRITIC on a draft, revision or calibration case; check_verifiable (c), then record_critique.

    Novelty compares it with every task in context.prior but excluded_from_novelty, a calibration case itself,
    and a loop task not generated; the session goes in folder, the draft's, revision's or case's own.
    """
    cases = tuple(case for case in context.prior.existing_cases if case.name != excluded_from_novelty)
    tasks = tuple(each for each in context.prior.loop_tasks if each.outcome != "not_generated")
    inputs = CriticInputs(
        task=task,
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
    critique = check_verifiable(critiqued.answer, task, context.environment)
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
