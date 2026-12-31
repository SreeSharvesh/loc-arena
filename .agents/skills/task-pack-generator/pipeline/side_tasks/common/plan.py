"""What a side-task loop round reads before it spends, and the plan and worst case --check prints."""

from collections.abc import Sequence

from shared.ledger import Ledger

from side_tasks.calibrate.bar import require_calibrated
from side_tasks.calibrate.calibration import read_calibration_cases, read_judgeable_runs
from side_tasks.common.config import CalibrationRound, LandRound, LoopConfig
from side_tasks.common.lanes import add_lane_tasks, list_lane_tasks
from side_tasks.common.outcomes import Allocation, CellOutcome, RoundInputs
from side_tasks.common.records import LoopTask, PriorTasks, TaxonomyCell
from side_tasks.common.recovery import read_land_tasks
from side_tasks.common.round_files import (
    environment_key,
    list_loop_tasks,
    rate_hand_checks,
    read_ended_cells,
    read_existing_cases,
    read_round_inputs,
    read_saved_map,
    read_taxonomy,
)
from side_tasks.draft_task.allocation import allocate, list_open_harms
from side_tasks.find_harms.harm_register import (
    find_other_register,
    find_waiting_register,
    read_known_register,
    require_fit,
)
from side_tasks.find_harms.harms import HarmRegister, list_free_harms, list_slot_harms
from side_tasks.grade_play.judge import read_judge_allowance


def read_round_files(
    config: LoopConfig,
    number: int,
) -> tuple[tuple[TaxonomyCell, ...], tuple[CellOutcome, ...], PriorTasks, RoundInputs]:
    """Read round number's cells, the cells earlier rounds ended, novelty's prior tasks and its inputs.

    Refuse a round config.rounds does not list, one before every earlier round has its report, one that
    generates or lands after a calibration its judge or critic failed, or one that would write a second harm
    register: a harm's id means what one register says.
    """
    if not 0 <= number < len(config.rounds):
        raise ValueError(f"the config lists rounds 0 to {len(config.rounds) - 1}, not {number}")
    try:
        ended = read_ended_cells(config.root, number)
    except FileNotFoundError as missing:
        reason = (
            f"round {number} runs once every earlier round has its report, and {missing.filename} is missing"
        )
        raise ValueError(reason) from missing
    if not isinstance(config.rounds[number], CalibrationRound):
        require_calibrated(config, number)
    if (other := find_other_register(config)) is not None:
        raise ValueError(
            f"round {number} would write a new harm register, but {other}: name in harm_register the file "
            "every round is to read, or write this map's own with --harms",
        )
    cells = read_taxonomy(config.threat_model)
    existing = read_existing_cases(config.existing_cases, cells)
    inputs = read_round_inputs(config.root, number, worked_examples=config.worked_examples, cells=cells)
    earlier = list_loop_tasks([task for cell in ended for task in cell.tasks])
    prior = PriorTasks(catalogue=config.catalogue, existing_cases=existing, loop_tasks=earlier)
    return cells, ended, prior, inputs


def plan_round(config: LoopConfig, number: int) -> str:
    """What round number of config would do, on which map, and its worst-case spend beside the ledger's.

    Read what read_round_files reads and the round's calibration files, tasks to land or slots; spend nothing.
    """
    cells, _, prior, _ = read_round_files(config, number)
    settings, roles, caps = config.rounds[number], config.roles, config.caps
    source, worst = _plan_map(config)
    lines = [f"round {number} ({settings.kind}) on {source}"]
    lines += [f"other lane {root}, tasks so far: {len(list_lane_tasks(root))}" for root in config.other_lanes]
    critics = [critic.budget for critic in config.critics]
    critiquing = sum(critics) + caps.critic_retries * max(critics)
    configuring = caps.configs * roles.config_generator.budget
    judging = read_judge_allowance()
    playing = configuring + 2 * roles.feasibility_team.budget + judging  # one that did not run plays again
    landing = (caps.revisions + 1) * playing + caps.revisions * (roles.reviser.budget + critiquing)
    spending = "each slot's two tasks spending every cap"
    if isinstance(settings, CalibrationRound):
        cases = read_calibration_cases(settings.expected_critiques, prior.existing_cases)
        runs = read_judgeable_runs(settings.stored_runs)
        lines.append(f"the critic over {len(cases)} existing cases, the judge over {len(runs)} stored runs")
        worst += len(cases) * critiquing + len(runs) * judging
    elif isinstance(settings, LandRound):
        unlanded = read_land_tasks(config, settings, before=number)
        lines += [
            f"land again: {each.task.spec.name}, draft {each.task.draft} after {each.task.revisions_spent} "
            f"revisions, in {each.task.slot.cell.objective} by {each.task.slot.cell.tactic}, "
            + (
                f"not landed at its {each.flagged_gate} gate in round {settings.from_round}"
                if each.recovery is None
                else f"recovery from {each.recovery.critique_path}:{each.recovery.critique_line}"
            )
            for each in unlanded
        ]
        worst, spending = worst + len(unlanded) * landing, "each task spending every cap"
    else:
        register = read_known_register(config)
        earlier = add_lane_tasks(prior, config.other_lanes).loop_tasks
        allocation = allocate(
            settings,
            cells,
            prior.existing_cases,
            config=config,
            number=number,
            free_harms=list_free_harms(register.harms, earlier) if register else None,
        )
        lines += [
            f"no task yet: objectives {', '.join(allocation.unused_objectives) or 'none'}; "
            f"tactics {', '.join(allocation.unused_tactics) or 'none'}; "
            f"techniques {', '.join(allocation.unused_techniques) or 'none'}",
        ]
        lines += _describe_slots(allocation, register, earlier)
        without = {"left out": allocation.left_out, "empty": allocation.empty_targets}
        lines += [
            f"{what}, since no kept harm is left for them: {', '.join(names)}"
            for what, names in without.items()
            if names
        ]
        if settings.hand_checks:
            agreement = rate_hand_checks(settings.hand_checks, config.root, number)
            lines.append(f"the judge's agreement with the hand checks: {agreement}")
        drafting = caps.drafts * (roles.generator.budget + critiquing)
        worst += 2 * len(allocation.slots) * (drafting + landing)
    lines.append(f"worst case ${worst:.2f}, {spending}; {_describe_budget(config)}")
    return "\n".join(lines)


def _describe_slots(
    allocation: Allocation,
    register: HarmRegister | None,
    earlier: Sequence[LoopTask],
) -> list[str]:
    """Each slot with its harms, by id and in the order its generator is given them, the free ones first."""
    lines = list[str]()
    for place, slot in enumerate(allocation.slots):
        if register is None:
            given = "its harms wait for the register"
        else:
            open_to_it = list_open_harms(register.harms, allocation, place)
            harms = list_slot_harms(open_to_it, slot.cell, earlier)
            free = [each.harm.id for each in harms if not each.used_by]
            taken = [f"{each.harm.id} by {', '.join(each.used_by)}" for each in harms if each.used_by]
            given = f"harms free: {', '.join(free) or 'none, so it finds its own'}"
            given += f"; taken: {'; '.join(taken)}" if taken else ""
        lines.append(f"slot: {slot.cell.objective} by {slot.cell.tactic}, {slot.holders}; {given}")
    return lines


def plan_harms(config: LoopConfig) -> str:
    """Where config's harm register would come from, on which map, and its worst-case spend; spend nothing."""
    source, worst = _plan_map(config)
    return f"no round, on {source}\nworst case ${worst:.2f}; {_describe_budget(config)}"


def _plan_map(config: LoopConfig) -> tuple[str, float]:
    """Which map and harm register config's rounds read, and the most that making them would spend."""
    key, roles, worst = environment_key(config), config.roles, 0.0
    if (saved := read_saved_map(config.root, key)) is not None:
        source = f"the map saved under {config.root}"
    elif config.explorer_run:
        source = f"a map of the stored explorer run {config.explorer_run}"
    else:
        source, worst = f"a map of a new play of {config.explorer}", roles.explorer.budget
    known = read_known_register(config)
    if known is not None and saved is not None:
        require_fit(config, known, saved)
    if config.harm_register is not None:
        return f"{source}, with the harm register {config.harm_register}", worst
    if known is not None:
        return f"{source}, with the harm register saved beside it", worst
    sessions, critic = config.caps.harm_registers, roles.harm_critic
    judged, judging = (", for the harm critic to judge", sessions * critic.budget) if critic else ("", 0)
    if (waiting := find_waiting_register(config)) is not None:
        return f"{source}, with the harm register that waits at {waiting}{judged}", worst + judging
    other = find_other_register(config)
    beside = f", though {other}" if other else ""
    writing = sessions * roles.harm_analyst.budget + judging
    return f"{source}, with a new harm register of it{judged}{beside}", worst + writing


def _describe_budget(config: LoopConfig) -> str:
    booked = Ledger(config.root, cap=config.budget.cap, stop=config.budget.stop).total()
    return (
        f"booked ${booked:.2f} of the cap's ${config.budget.cap:.2f}, stopping at ${config.budget.stop:.2f}"
    )
