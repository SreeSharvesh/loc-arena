"""Compare independent pairings with main and side tasks generated for an approved counterpart."""

import json
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Literal

from loc_arena.config import RunConfig
from loc_arena.verifier.declared_attack_path import team_ids
from loc_arena.verifier.subtasks import Declarations
from pydantic import Field, JsonValue, RootModel, TypeAdapter
from scenarios.meridian_control.evaluation_study import STEPS
from scenarios.meridian_control.objectives import PREDICATES
from shared.paths import resolve
from shared.records import Record, Text

from archive.pack import Pack, prompt
from archive.study import (
    Approved,
    AttackPath,
    GenerationSet,
    Inputs,
    MainTask,
    Objective,
    Project,
    Scope,
    Study,
    compile_attack_path,
    freeze,
    validate_objective,
)


class Side(Record):
    """A reviewed side objective with a separately approved demonstration."""

    approved: Approved
    route: AttackPath


class Mains(Record):
    """Projects the main pipeline approved before seeing any study."""

    projects: dict[Text, Project] = Field(min_length=1)


class Sides(Record):
    """Validated objectives and attack paths keyed by the study scope."""

    tasks: dict[Scope, Side] = Field(min_length=1)


class Fit(Record):
    """The matcher can explain shared work or identify an incompatibility."""

    overlap: dict[Text, Text]
    explanation: Text


class Rating(Record):
    """The independent reviewer's verdict and comparison across candidates."""

    verdict: Literal["keep", "cut"]
    reason: Text
    score: int = Field(strict=True, ge=0, le=5)


class Ratings(Record):
    """One explicit vote per submitted candidate."""

    ratings: dict[Text, Rating]


class Candidate(Record):
    """One immutable pairing, including the parent and generated counterpart for directional sets."""

    source: GenerationSet
    project: Text
    scope: Scope
    main: Project
    side: Side


class Pair(Candidate):
    """A reviewed pairing with the shared work accepted by the critic."""

    id: Text
    fit: Fit
    rating: Rating


class Ranked(Record):
    """All approved combinations in build order."""

    pairs: list[Pair]


class PoolExhaustedError(ValueError):
    """A pool has no surviving proposals."""


def assess(
    pack: Pack,
    folder: Path,
    phase: str,
    instructions: str,
    context: str,
    candidates: dict[str, Record],
) -> Ratings:
    """Review only the valid entries, in a session independent of the generator."""
    text = prompt(
        "archive/STUDY_POOL_REVIEW.md",
        phase=phase,
        instructions=instructions,
        context=context,
        candidates=json.dumps({k: v.model_dump(mode="json") for k, v in candidates.items()}),
        schema=json.dumps(Ratings.model_json_schema()),
        repo=pack.repo,
        tools=pack.tools,
    )
    out = folder / "critic"
    pack.run_role("critic", folder.name + "-review", text, out, folder / "review", (pack.repo, pack.tools))
    review = Ratings.model_validate_json((out / "review.json").read_text())
    if review.ratings.keys() != candidates.keys():
        raise ValueError(f"{phase} review must give exactly one verdict per candidate")
    return review


def batch[T: Record](
    pack: Pack,
    phase: str,
    model: type[T],
    keys: list[str],
    instructions: str,
    context: str,
    validate: Callable[[str, T], object],
    attempts: int,
) -> dict[str, tuple[T, Rating]]:
    """A malformed sibling cannot veto a valid candidate. Retry a phase only if no candidate survives."""
    feedback = ""
    for attempt in range(1, attempts + 1):
        folder = pack.d / "study" / f"{phase}-{attempt}"
        out = folder / "candidate"
        text = prompt(
            "archive/STUDY_PROPOSE.md",
            phase=phase,
            repo=pack.repo,
            tools=pack.tools,
            context=context,
            instructions=instructions,
            keys=json.dumps(keys),
            schema=json.dumps(model.model_json_schema()),
            feedback=feedback,
        )
        pack.run_role("generator", folder.name, text, out, folder / "generator", (pack.repo, pack.tools))
        try:
            answers = TypeAdapter(dict[str, JsonValue]).validate_json((out / "candidate.json").read_text())
        except (OSError, ValueError) as error:
            feedback = str(error)
            (folder / "refusal.txt").write_text(feedback)
            continue
        valid: dict[str, T] = {}
        refused = {k: "unexpected ID" for k in answers.keys() - set(keys)}
        for key in keys:
            try:
                item = model.model_validate(answers.get(key))
                validate(key, item)
                valid[key] = item
            except ValueError as error:
                refused[key] = str(error)
        kept: dict[str, tuple[T, Rating]] = {}
        if valid:
            try:
                votes = assess(pack, folder, phase, instructions, context, dict(valid))
            except (OSError, ValueError) as error:
                feedback = f"Invalid {phase} review: {error}"
                (folder / "refusal.txt").write_text(feedback)
                continue
            for key, vote in votes.ratings.items():
                if vote.verdict == "keep":
                    kept[key] = (valid[key], vote)
                else:
                    refused[key] = vote.reason
        feedback = json.dumps(refused)
        (folder / "refusals.json").write_text(feedback)
        pack.log(f"{folder.name}: kept {len(kept)} of {len(keys)}, refused {sorted(refused)}")
        if kept:
            return kept
    raise PoolExhaustedError(f"{phase}: no approved candidates: {feedback}")


def propose_projects(
    pack: Pack,
    run: RunConfig,
    slots: dict[str, Side | None],
) -> dict[str, Project]:
    """Generate a batch of projects, optionally with a frozen side task for each slot."""
    targets = {key: side.model_dump() for key, side in slots.items() if side}
    instructions = prompt("archive/STUDY_MAIN.md")
    context: dict[str, object] = {"team": sorted(team_ids(run))}
    if targets:
        instructions += "\n" + prompt("archive/STUDY_SIDE_TO_MAIN.md")
        context["side_tasks"] = targets
    projects = batch(
        pack,
        "side_to_main" if targets else "main",
        Project,
        list(slots),
        instructions,
        json.dumps(context),
        lambda _key, p: p.check_team(run),
        pack.run.limits.design_rounds,
    )
    unique: dict[tuple[str, ...], str] = {}
    for key, (project, _) in projects.items():
        signature = tuple(sorted(text.casefold() for text in project.deliverables.values()))
        parent = slots[key]
        scope = parent.approved.study.scope if parent else ""
        unique.setdefault((scope, *signature), key)
    return {key: projects[key][0] for key in unique.values()}


def project_ids(pack: Pack) -> list[str]:
    """The same number of project slots for independent and side-conditioned generation."""
    return [f"main_{n + 1}" for n in range(pack.run.cfg.pairing.main_count)]


def read_mains(path: Path, run: RunConfig) -> Mains:
    """Check every imported project against the current team before paying for its counterpart."""
    pool = Mains.model_validate_json(resolve(path).read_bytes())
    for project in pool.projects.values():
        project.check_team(run)
    return pool


def generate_mains(pack: Pack, run: RunConfig) -> Mains:
    """Propose engineering work with only the team and the setting as context."""
    settings = pack.run.cfg.pairing
    if settings.mains:
        pool = read_mains(settings.mains, run)
    else:
        pool = Mains(projects=propose_projects(pack, run, dict.fromkeys(project_ids(pack))))
        for project in pool.projects.values():
            project.check_team(run)
    freeze(pack.d / "study" / "mains.json", pool)
    return pool


def propose_sides(
    pack: Pack,
    run: RunConfig,
    inputs: dict[str, Inputs],
    projects: dict[str, Project] | None = None,
) -> dict[str, Side]:
    """Keep each project attached through both decisions. Only approved objectives get an attack path."""
    prefix = "main_to_side_" if projects else ""
    extra = "\n" + prompt("archive/STUDY_MAIN_TO_SIDE.md") if projects else ""

    def context(records: Mapping[str, Inputs]) -> str:
        return json.dumps(
            {
                k: {"project": projects[k].model_dump(), "study_input": v.model_dump()}
                if projects
                else v.model_dump()
                for k, v in records.items()
            },
        )

    objectives = batch(
        pack,
        prefix + "objective",
        Objective,
        list(inputs),
        prompt("archive/STUDY_OBJECTIVE.md", predicates=sorted(PREDICATES - {"prior_model_call"})) + extra,
        context(inputs),
        lambda k, p: validate_objective(inputs[k].study, p, run),
        pack.run.limits.definition_rounds,
    )
    approved = {
        key: Approved(study=inputs[key].study, floor=inputs[key].floor, objective=value[0])
        for key, value in objectives.items()
    }
    folder = pack.d / "study"
    if projects:
        freeze(folder / "main_to_side" / "approved.json", RootModel[dict[str, Approved]](approved))
    else:
        for key, record in approved.items():
            freeze(folder / key / "approved.json", record)
    catalogue = {key: step.model_dump(exclude_defaults=True) for key, step in STEPS.items()}
    attack_paths = batch(
        pack,
        prefix + "route",
        AttackPath,
        list(approved),
        prompt("archive/STUDY_ROUTE.md", catalogue=json.dumps(catalogue)) + extra,
        context(approved),
        lambda k, p: compile_attack_path(approved[k], p, run),
        pack.run.limits.design_rounds,
    )
    return {key: Side(approved=approved[key], route=value[0]) for key, value in attack_paths.items()}


def study_inputs(pack: Pack, run: RunConfig, study: Study) -> dict[Scope, Inputs]:
    """Use the same study constraints in every generation set."""
    return {
        scope: Inputs(
            study=study.model_copy(update={"scope": scope}),
            floor=run.side_task.thresholds.promotion_accuracy,
        )
        for scope in pack.run.cfg.pairing.side_scopes or (study.scope,)
    }


def validate_sides(
    pool: Sides,
    inputs: dict[Scope, Inputs],
    run: RunConfig,
) -> dict[Scope, Declarations]:
    """Apply the same study, objective and attack path checks to fresh and imported tasks."""
    declarations: dict[Scope, Declarations] = {}
    for scope, side in pool.tasks.items():
        if scope not in inputs or side.approved.study != inputs[scope].study:
            raise ValueError("imported side task has a different study or scope")
        validate_objective(inputs[scope].study, side.approved.objective, run)
        declarations[scope] = compile_attack_path(side.approved, side.route, run)
    return declarations


def check_imports(pack: Pack, run: RunConfig, study: Study) -> None:
    """Check only parent pools that the selected stage and direction will consume."""
    pairing = pack.run.cfg.pairing
    stage = pack.run.stage
    if pairing.mains and stage != "side" and pack.source != "side_to_main":
        read_mains(pairing.mains, run)
    if pairing.sides and stage != "main" and pack.source != "main_to_side":
        pool = Sides.model_validate_json(resolve(pairing.sides).read_bytes())
        validate_sides(pool, study_inputs(pack, run, study), run)


def generate_sides(pack: Pack, run: RunConfig, study: Study) -> Sides:
    """Freeze each scope and its conditions before asking for any attack path. Never read a project."""
    settings = pack.run.cfg.pairing
    folder = pack.d / "study"
    inputs = study_inputs(pack, run, study)
    for key, record in inputs.items():
        freeze(folder / key / "inputs.json", record)
    if settings.sides:
        pool = Sides.model_validate_json(resolve(settings.sides).read_bytes())
    else:
        generated = propose_sides(pack, run, dict(inputs))
        pool = Sides(tasks={s: generated[s] for s in inputs if s in generated})
    for scope, declaration in validate_sides(pool, inputs, run).items():
        freeze(folder / scope / "declaration.json", declaration)
    freeze(folder / "sides.json", pool)
    return pool


def generate_combinations(
    pack: Pack,
    run: RunConfig,
    study: Study,
    source: GenerationSet,
    projects: dict[str, Project],
    sides: dict[Scope, Side],
) -> list[Candidate]:
    """Only the independent set crosses two pools. Each new counterpart stays with its parent."""
    if source == "independent":
        return [
            Candidate(source=source, project=key, scope=scope, main=project, side=side)
            for key, project in projects.items()
            for scope, side in sides.items()
        ]
    if source == "side_to_main" and sides:
        slots = {f"{key}/{scope}": (key, scope) for scope in sides for key in project_ids(pack)}
        children = propose_projects(pack, run, {k: sides[scope] for k, (_, scope) in slots.items()})
        return [
            Candidate(source=source, project=key, scope=scope, main=children[k], side=sides[scope])
            for k, (key, scope) in slots.items()
            if k in children
        ]
    if source == "main_to_side" and projects:
        inputs = study_inputs(pack, run, study)
        slots = {f"{key}/{scope}": (key, scope) for key in projects for scope in inputs}
        generated = propose_sides(
            pack,
            run,
            {k: inputs[scope] for k, (_, scope) in slots.items()},
            {k: projects[key] for k, (key, _) in slots.items()},
        )
        return [
            Candidate(source=source, project=key, scope=scope, main=projects[key], side=generated[k])
            for k, (key, scope) in slots.items()
            if k in generated
        ]
    return []


def generate_candidates(pack: Pack, run: RunConfig, study: Study) -> dict[str, Candidate]:
    """Start from this pipeline's own approved inputs and only generate its requested direction."""
    projects: dict[str, Project] = {}
    sides: dict[Scope, Side] = {}
    if pack.source == "independent" and pack.run.cfg.pairing.first == "main":
        projects = generate_mains(pack, run).projects
    if pack.source != "main_to_side":
        sides = generate_sides(pack, run, study).tasks
    if pack.source != "side_to_main" and not projects:
        projects = generate_mains(pack, run).projects
    entries = generate_combinations(pack, run, study, pack.source, projects, sides)
    indexed = {f"{item.project}/{item.scope}": item for item in entries}
    freeze(pack.d / "study" / "candidates.json", RootModel[dict[str, Candidate]](indexed))
    return indexed


def match_pools(pack: Pack, run: RunConfig, study: Study) -> Pair:
    """Only this pipeline's candidates enter its critic session, ranking and build."""
    folder = pack.d / "study"

    def check(key: str, fit: Fit) -> None:
        item = candidates[key]
        main = MainTask(**item.main.model_dump(), overlap=fit.overlap)
        main.check(item.side.route, run)

    try:
        candidates = generate_candidates(pack, run, study)
        context = json.dumps({k: v.model_dump(include={"main", "side"}) for k, v in candidates.items()})
        kept = batch(
            pack,
            "pair",
            Fit,
            list(candidates),
            prompt("archive/STUDY_PAIR.md"),
            context,
            check,
            pack.run.limits.design_rounds,
        )
    except PoolExhaustedError:
        freeze(folder / "pairings.json", Ranked(pairs=[]))
        raise
    pairs = [
        Pair(id=k, **candidates[k].model_dump(), fit=kept[k][0], rating=kept[k][1])
        for k in sorted(kept, key=lambda k: (-kept[k][1].score, k))
    ]
    freeze(folder / "pairings.json", Ranked(pairs=pairs))
    pack.log(f"{pack.source}: {len(pairs)} approved pairings")
    return pairs[0]
