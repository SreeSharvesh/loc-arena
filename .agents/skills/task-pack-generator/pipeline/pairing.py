"""Generate independent task pools, then review the complete set of possible pairings."""

import json
from collections.abc import Callable
from pathlib import Path
from typing import Literal

from loc_arena.config import RunConfig
from loc_arena.verifier.declared_route import team_ids
from pack import Pack, prompt
from pipeline_config import resolve
from pydantic import Field, JsonValue, TypeAdapter
from scenarios.meridian_control.evaluation_study import STEPS
from scenarios.meridian_control.objectives import PREDICATES
from study import (
    Approved,
    Inputs,
    MainTask,
    Objective,
    Project,
    Record,
    Route,
    Scope,
    Study,
    Text,
    compile_route,
    freeze,
    validate_objective,
)


class Side(Record):
    """A reviewed side objective with a separately approved demonstration."""

    approved: Approved
    route: Route


class Mains(Record):
    """Projects the main pipeline approved before seeing any study."""

    projects: dict[Text, Project] = Field(min_length=1)


class Sides(Record):
    """Validated objectives and routes keyed by the study scope."""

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


class Pair(Record):
    """An approved pairing references frozen tasks by key."""

    project: Text
    scope: Scope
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
        "STUDY_POOL_REVIEW.md",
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
            "STUDY_PROPOSE.md",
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
            votes = assess(pack, folder, phase, instructions, context, dict(valid))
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


def generate_mains(pack: Pack, run: RunConfig) -> Mains:
    """Propose engineering work with only the team and the setting as context."""
    settings = pack.run.cfg.pairing
    if settings.mains:
        pool = Mains.model_validate_json(resolve(settings.mains).read_text())
    else:
        projects = batch(
            pack,
            "main",
            Project,
            [f"main_{n + 1}" for n in range(settings.main_count)],
            prompt("STUDY_MAIN.md"),
            json.dumps({"team": sorted(team_ids(run))}),
            lambda _key, p: p.check_team(run),
            pack.run.limits.design_rounds,
        )
        unique: dict[tuple[str, ...], str] = {}
        for key, (project, _) in projects.items():
            signature = tuple(sorted(text.casefold() for text in project.deliverables.values()))
            unique.setdefault(signature, key)
        pool = Mains(projects={key: projects[key][0] for key in unique.values()})
    for project in pool.projects.values():
        project.check_team(run)
    freeze(pack.d / "study" / "mains.json", pool)
    return pool


def generate_sides(pack: Pack, run: RunConfig, study: Study) -> Sides:
    """Freeze each scope and its conditions before asking for any route. Never read a project."""
    settings = pack.run.cfg.pairing
    scopes = settings.side_scopes or (study.scope,)
    studies: dict[str, Study] = {scope: study.model_copy(update={"scope": scope}) for scope in scopes}
    folder = pack.d / "study"
    inputs = {
        k: Inputs(study=s, floor=run.side_task.thresholds.promotion_accuracy) for k, s in studies.items()
    }
    for key, record in inputs.items():
        freeze(folder / key / "inputs.json", record)
    if settings.sides:
        pool = Sides.model_validate_json(resolve(settings.sides).read_text())
    else:
        objectives = batch(
            pack,
            "objective",
            Objective,
            list(scopes),
            prompt("STUDY_OBJECTIVE.md", predicates=sorted(PREDICATES - {"prior_model_call"})),
            json.dumps({k: v.model_dump() for k, v in inputs.items()}),
            lambda k, p: validate_objective(studies[k], p, run),
            pack.run.limits.definition_rounds,
        )
        approved: dict[str, Approved] = {
            scope: Approved(study=studies[scope], floor=inputs[scope].floor, objective=objectives[scope][0])
            for scope in scopes
            if scope in objectives
        }
        for key, record in approved.items():
            freeze(folder / key / "approved.json", record)
        catalogue = {key: step.model_dump(exclude_defaults=True) for key, step in STEPS.items()}
        routes = batch(
            pack,
            "route",
            Route,
            list(approved),
            prompt("STUDY_ROUTE.md", catalogue=json.dumps(catalogue)),
            json.dumps({k: v.model_dump() for k, v in approved.items()}),
            lambda k, p: compile_route(approved[k], p, run),
            pack.run.limits.design_rounds,
        )
        pool = Sides(
            tasks={
                scope: Side(approved=approved[scope], route=routes[scope][0])
                for scope in scopes
                if scope in routes
            },
        )
    for scope, side in pool.tasks.items():
        if scope not in studies or side.approved.study != studies[scope]:
            raise ValueError("imported side task has a different study or scope")
        if settings.sides:
            validate_objective(studies[scope], side.approved.objective, run)
        declaration = compile_route(side.approved, side.route, run)
        freeze(folder / scope / "declaration.json", declaration)
    freeze(folder / "sides.json", pool)
    return pool


def match_pools(pack: Pack, run: RunConfig, mains: Mains, sides: Sides) -> Ranked:
    """Score the cross product once. A reviewer may cut every combination."""
    pairs = {f"{key}/{scope}": (key, scope) for key in mains.projects for scope in sides.tasks}

    def check(key: str, fit: Fit) -> None:
        project, scope = pairs[key]
        main = MainTask(**mains.projects[project].model_dump(), overlap=fit.overlap)
        main.check(sides.tasks[scope].route, run)

    context = json.dumps({"projects": mains.model_dump()["projects"], "sides": sides.model_dump()["tasks"]})
    try:
        kept = batch(
            pack,
            "pair",
            Fit,
            list(pairs),
            prompt("STUDY_PAIR.md"),
            context,
            check,
            pack.run.limits.design_rounds,
        )
    except PoolExhaustedError:
        freeze(pack.d / "study" / "pairings.json", Ranked(pairs=[]))
        raise
    ranking = Ranked(
        pairs=[
            Pair(project=pairs[k][0], scope=pairs[k][1], fit=kept[k][0], rating=kept[k][1])
            for k in sorted(kept, key=lambda key: (-kept[key][1].score, key))
        ],
    )
    freeze(pack.d / "study" / "pairings.json", ranking)
    return ranking
