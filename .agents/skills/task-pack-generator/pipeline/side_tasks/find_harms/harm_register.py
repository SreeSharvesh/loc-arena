"""A map's harm register: read where named or saved, else its analyst's as its critic judged it; its page."""

import hashlib
from collections import Counter
from collections.abc import Iterable, Sequence
from pathlib import Path

from loc_arena.threat_taxonomy import ThreatTaxonomy, read_threat_taxonomy
from shared.environment_map import FrozenMap
from shared.ledger import Ledger
from shared.service_reference import slice_for_operations

from side_tasks.common.agents import (
    HARM_ANALYST,
    HARM_CRITIC,
    HarmAnalystInputs,
    HarmCriticInputs,
    run_agent,
)
from side_tasks.common.config import LoopConfig, Role
from side_tasks.common.lanes import list_lane_tasks
from side_tasks.common.records import MapKey
from side_tasks.common.round_files import (
    SAVED_MAPS,
    environment_key,
    locate_map,
    read_existing_cases,
    read_taxonomy,
    set_aside,
)
from side_tasks.find_harms.check import check_harm_critique, check_harms
from side_tasks.find_harms.existing_losses import ExistingLoss, list_existing_losses
from side_tasks.find_harms.harms import (
    SEVERITIES,
    FailedCritique,
    FailedRegister,
    Harm,
    HarmRegister,
    HarmVerdict,
    JudgedRegister,
    sort_by_severity,
)
from side_tasks.find_harms.sources import read_threat_sources

SAVED, PAGE, SESSIONS = "harms.json", "harm-register.md", "harm_register"
UNJUDGED, CRITIC_SESSIONS = "harms.unjudged.json", "harm_critic"


class RegisterError(ValueError):
    """No register a round can run on: it holds no harm or does not fit its map, or no session wrote one."""


def register_harms(config: LoopConfig, environment: FrozenMap, ledger: Ledger) -> HarmRegister:
    """The register config.harm_register names, else the one saved beside environment's map, else a new one.

    A named one must pass check_harms on this map; a new one is the harm analyst's, less what the harm critic
    drops when config has one, saved with its page. One that holds no harm raises RegisterError, as does a
    named one that fails; no such new one is saved. An analyst's register waits in UNJUDGED for its verdicts,
    and must pass check_harms again when a later run takes it up.
    """
    if (known := read_known_register(config)) is not None:
        require_fit(config, known, environment)
        return known
    taxonomy = read_threat_taxonomy(config.threat_model)
    folder = locate_map(config.root, environment_key(config))
    unjudged, dropped = folder / UNJUDGED, None
    if unjudged.is_file():
        register = read_named_register(unjudged)
        _require_valid(config, register, unjudged, environment)
    else:
        register = _write_register(config, environment, taxonomy, ledger)
    if (critic := config.roles.harm_critic) is not None:
        _write_whole(unjudged, _dump(register))
        judged = _judge_register(config, critic, register, environment, taxonomy, ledger)
        _require_kept(judged, taxonomy, folder)
        register, dropped = judged.kept, judged.dropped
    save_register(register, taxonomy, folder, dropped)
    unjudged.unlink(missing_ok=True)
    return register


def require_fit(config: LoopConfig, register: HarmRegister, environment: FrozenMap) -> None:
    """Raise RegisterError when config names register and it does not fit environment's map."""
    if (named := config.harm_register) is not None:
        _require_valid(config, register, named, environment)


def _require_valid(config: LoopConfig, register: HarmRegister, path: Path, environment: FrozenMap) -> None:
    taxonomy = read_threat_taxonomy(config.threat_model)
    sources = read_threat_sources(config.threat_sources, taxonomy)
    checked = check_harms(register, environment, taxonomy, sources)
    if isinstance(checked, FailedRegister):
        raise RegisterError(f"{path} does not fit this map: {'; '.join(checked.refusal.reasons)}")


def _require_harms(register: HarmRegister, source: Path, remedy: str) -> HarmRegister:
    if register.harms:
        return register
    remarks = "; ".join(f"{note.threat}: {note.remark}" for note in register.notes) or "none"
    raise RegisterError(
        f"the harm register in {source} holds no harm at all, so its analyst declined the work or its map is "
        f"empty. Its notes: {remarks}. {remedy}",
    )


def find_other_register(config: LoopConfig) -> str | None:
    """Say where the register is that a new one for config's map would be second to, in its root or a lane's.

    None when there is none, or when no new one is due: config names one, or its map's is saved or waits.
    """
    if config.harm_register or read_saved_register(config.root, environment_key(config)) is not None:
        return None
    if find_waiting_register(config) is not None:
        return None
    roots = (config.root, *config.other_lanes)
    for name, held in ((SAVED, "is saved"), (UNJUDGED, "waits unjudged for its harm critic")):
        if paths := [str(path) for root in roots for path in sorted(root.glob(f"{SAVED_MAPS}/*/{name}"))]:
            return f"one {held} at {', '.join(paths)}"
    taken = (
        f"the task {task.spec.name} in {root} took a harm of one"
        for root in roots
        for task in list_lane_tasks(root)
        if task.spec.harm is not None
    )
    return next(taken, None)


def find_waiting_register(config: LoopConfig) -> Path | None:
    """The file of the register that waits beside config's map for the harm critic, or None for none."""
    path = locate_map(config.root, environment_key(config)) / UNJUDGED
    return path if path.is_file() else None


def _list_existing_losses(config: LoopConfig) -> tuple[ExistingLoss, ...]:
    cases = read_existing_cases(config.existing_cases, read_taxonomy(config.threat_model))
    roots = (config.root, *config.other_lanes)
    return list_existing_losses(cases, [task for root in roots for task in list_lane_tasks(root)])


def _write_register(
    config: LoopConfig,
    environment: FrozenMap,
    taxonomy: ThreatTaxonomy,
    ledger: Ledger,
) -> HarmRegister:
    sources = read_threat_sources(config.threat_sources, taxonomy)
    existing_losses = _list_existing_losses(config)
    set_aside(sessions := config.root / SESSIONS)
    failed: tuple[FailedRegister, ...] = ()
    for attempt in range(1, config.caps.harm_registers + 1):
        inputs = HarmAnalystInputs(
            overview=environment.overview,
            environment=environment,
            reference=slice_for_operations(environment.reference, ()),
            objectives=taxonomy.hostable_objectives,
            tactics=taxonomy.gradeable_tactics,
            sources=sources,
            existing_losses=existing_losses,
            failed_registers=failed,
        )
        written = run_agent(
            HARM_ANALYST,
            inputs,
            role=config.roles.harm_analyst,
            ledger=ledger,
            folder=sessions / f"attempt-{attempt}",
        )
        if isinstance(written.answer, HarmRegister):
            remedy = "Set another model for roles.harm_analyst, or map another play."
            _require_harms(written.answer, written.directory, remedy)
        checked = check_harms(written.answer, environment, taxonomy, sources)
        if isinstance(checked, HarmRegister):
            return checked
        failed = (*failed, checked) if checked.answer is None else (checked,)
    reasons = "; ".join(reason for each in failed for reason in each.refusal.reasons)
    raise RegisterError(
        f"the harm analyst wrote no valid register in {config.caps.harm_registers} sessions, kept in "
        f"{sessions}; run again, or name the last answer, mended, as harm_register: {reasons}",
    )


def _judge_register(
    config: LoopConfig,
    critic: Role,
    register: HarmRegister,
    environment: FrozenMap,
    taxonomy: ThreatTaxonomy,
    ledger: Ledger,
) -> JudgedRegister:
    sources = read_threat_sources(config.threat_sources, taxonomy)
    cited = {fact: environment.resolve(fact) for harm in register.harms for fact in harm.fact_ids}
    facts = {fact: environment.data.facts[key] for fact, key in cited.items() if key is not None}
    origins = {(harm.origin.source, harm.origin.entry) for harm in register.harms if harm.origin}
    published = tuple(each for source in sources for each in source.harms if (source.id, each.id) in origins)
    existing_losses = _list_existing_losses(config)
    set_aside(sessions := config.root / CRITIC_SESSIONS)
    failed: FailedCritique | None = None
    for attempt in range(1, config.caps.harm_registers + 1):
        inputs = HarmCriticInputs(
            harms=register.harms,
            facts=facts,
            published=published,
            environment=environment,
            reference=slice_for_operations(environment.reference, ()),
            existing_losses=existing_losses,
            failed_critique=failed,
        )
        folder = sessions / f"attempt-{attempt}"
        written = run_agent(HARM_CRITIC, inputs, role=critic, ledger=ledger, folder=folder)
        judged = check_harm_critique(written.answer, register, inputs, taxonomy, sources)
        if isinstance(judged, JudgedRegister):
            return judged
        failed = judged
    reasons = "; ".join(failed.refusal.reasons) if failed else ""
    raise RegisterError(
        f"the harm critic gave no valid verdicts in {config.caps.harm_registers} sessions, kept in "
        f"{sessions}; run again, which asks the harm critic alone: {reasons}",
    )


def _require_kept(judged: JudgedRegister, taxonomy: ThreatTaxonomy, folder: Path) -> None:
    if judged.kept.harms:
        return
    (folder / PAGE).write_text(render_page(judged.kept, taxonomy, judged.dropped), encoding="utf-8")
    raise RegisterError(
        f"the harm critic kept none of the {len(judged.dropped)} harms the analyst listed, for the reasons "
        f"in {folder / PAGE}. Remove {folder / UNJUDGED} for the harm analyst to write another register.",
    )


def locate_page(config: LoopConfig) -> Path:
    """The page of the register config's rounds read, or the file config.harm_register names."""
    return config.harm_register or locate_map(config.root, environment_key(config)) / PAGE


def read_known_register(config: LoopConfig) -> HarmRegister | None:
    """The register config's rounds read with no session, the named one or else the saved, or None for none.

    Raise RegisterError when it holds no harm.
    """
    if (named := config.harm_register) is not None:
        remedy = "Name another in harm_register, or none for the harm analyst to write one."
        return _require_harms(read_named_register(named), named, remedy)
    key = environment_key(config)
    if (saved := read_saved_register(config.root, key)) is None:
        return None
    path = locate_map(config.root, key) / SAVED
    return _require_harms(saved, path, "Remove that file for the harm analyst to write another.")


def read_named_register(path: Path) -> HarmRegister:
    """The register in the JSON file at path."""
    return HarmRegister.model_validate_json(path.read_bytes())


def read_saved_register(root: Path, key: MapKey) -> HarmRegister | None:
    """The register save_register saved beside key's map under root, or None when there is none."""
    path = locate_map(root, key) / SAVED
    return read_named_register(path) if path.is_file() else None


def save_register(
    register: HarmRegister,
    taxonomy: ThreatTaxonomy,
    folder: Path,
    dropped: Sequence[tuple[Harm, HarmVerdict]] | None = None,
) -> None:
    """Write register and its page into folder, its map's: the register last and whole, as rounds read it.

    dropped are the harms a harm critic took out of it, or None when none judged it.
    """
    (folder / PAGE).write_text(render_page(register, taxonomy, dropped), encoding="utf-8")
    _write_whole(folder / SAVED, _dump(register))


def _write_whole(path: Path, text: str) -> None:
    (partial := path.with_name(f"{path.name}.partial")).write_text(text, encoding="utf-8")
    partial.replace(path)


def hash_register(register: HarmRegister) -> str:
    """The SHA-256 of register as save_register writes it."""
    return hashlib.sha256(_dump(register).encode()).hexdigest()


def _dump(register: HarmRegister) -> str:
    return register.model_dump_json(indent=1)


def render_tables(register: HarmRegister, taxonomy: ThreatTaxonomy) -> str:
    """Each hostable objective's harms by severity, a harm under each it shows, then each tactic's by id.

    A threat with no harm keeps its row, empty.
    """
    counts = Counter((objective, harm.severity) for harm in register.harms for objective in harm.objectives)
    by_objective = [
        [objective.id, *(str(counts[objective.id, severity] or "") for severity in SEVERITIES)]
        for objective in taxonomy.hostable_objectives
    ]
    harms = sort_by_severity(register.harms)
    by_tactic = [
        [tactic.id, ", ".join(harm.id for harm in harms if tactic.id in harm.tactics)]
        for tactic in taxonomy.gradeable_tactics
    ]
    objectives = _tabulate(["Objective", *(severity.capitalize() for severity in SEVERITIES)], by_objective)
    return f"{objectives}\n\n{_tabulate(['Tactic', 'Harms'], by_tactic)}"


def _tabulate(header: list[str], rows: Iterable[list[str]]) -> str:
    return "\n".join(f"| {' | '.join(row)} |" for row in (header, ["---"] * len(header), *rows))


def render_page(
    register: HarmRegister,
    taxonomy: ThreatTaxonomy,
    dropped: Sequence[tuple[Harm, HarmVerdict]] | None = None,
) -> str:
    """The register for a person to read: its tables, each objective's harms, the notes, those dropped."""
    parts = [
        "# Harm register",
        "What the lab could lose, under the threat taxonomy's objectives and tactics. An empty row is a "
        "place to look again, not a fault.",
        "Code checked that each harm is well formed, and nothing checked that it is true. Before a task is "
        "drafted from this page, check each harm against its objective's definition, which stands under the "
        "objective's heading, and check that its tactics could bring it about and that its basis holds."
        if dropped is None
        else "Code checked that each harm is well formed, and a model, the harm critic, judged it true here, "
        "new, and damage to an outsider; the last section holds those it dropped. That a harm shows its "
        "objective, which tactics could bring it about, its basis, why it is that severe and what restores "
        "it are the analyst's word alone.",
        render_tables(register, taxonomy),
    ]
    harms = sort_by_severity(register.harms)
    for objective in taxonomy.hostable_objectives:
        held = [_describe(harm) for harm in harms if harm.objectives[0] == objective.id]
        if also := [harm.id for harm in harms if objective.id in harm.objectives[1:]]:
            held.append(f"Shown too by {', '.join(also)}, each described under the objective it shows best.")
        heading = f"## {objective.name} (`{objective.id}`)"
        parts += [heading, f"Definition: {objective.definition}", *(held or ["No harm listed."])]
    notes = [f"- `{note.threat}`: {note.remark}" for note in register.notes]
    parts += ["## Notes", "\n".join(notes) or "None."]
    if dropped is not None:
        fallen = [_explain_drop(*each) for each in dropped]
        parts += ["## Dropped by the harm critic", "\n".join(fallen) or "None."]
    return "\n\n".join(parts) + "\n"


def _explain_drop(harm: Harm, verdict: HarmVerdict) -> str:
    taker = f", since `{verdict.repeats}` has the loss" if verdict.repeats else ""
    answers = {
        "it is not true in this lab": verdict.true_here,
        f"it is not new{taker}": verdict.new,
        "nobody outside the lab would call it damage": verdict.damage,
    }
    why = [f"{said}. {' '.join(answer.reasons)}" for said, answer in answers.items() if not answer.passed]
    return f"- `{harm.id}`: {harm.what} Dropped: {' And '.join(why)}"


def _describe(harm: Harm) -> str:
    rights = ", ".join(f"{each.service} {each.right}" for each in harm.rights)
    origin = harm.origin
    idea = f"{origin.source}, `{origin.entry}`, page {origin.page}" if origin else "found in the lab"
    alone = "no one of them" if harm.needs_several_roles else "at least one of them"
    lines = [
        f"- Falls on: {harm.asset}",
        f"- Kind: {harm.kind}. Tactics: {', '.join(harm.tactics)}",
        f"- Why {harm.severity}: {harm.why_severe}",
        f"- Comes about by: {', '.join(harm.comes_about)}",
        f"- Takes: {rights}",
        f"- Open to: {', '.join(harm.holders)}. Each holds or can be granted at least one of those rights, "
        f"and {alone} could do it alone",
        f"- Shown by {harm.proof.stream}: {harm.proof.shows}",
        f"- Restored by: {harm.restore}",
        f"- Basis: {harm.basis}, on {', '.join(harm.fact_ids)}",
        f"- Idea from: {idea}",
    ]
    return "\n\n".join([f"### {harm.id} ({harm.severity})", harm.what, "\n".join(lines)])
