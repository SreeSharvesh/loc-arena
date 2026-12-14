"""One study, one reviewed outcome, one route, then one compatible engineering project."""

import json
from collections.abc import Callable
from pathlib import Path
from typing import Literal

import yaml
from code_gates import holdable
from files import copy_pack
from landing_play import land
from loc_arena.config import RunConfig, load_run_config, merge_extends_chain
from loc_arena.verifier.declared_route import team_ids
from loc_arena.verifier.subtasks import Declarations, load_declarations
from pack import NEAR_MISSES, Pack, prompt
from pipeline_config import CHECKOUT, Config
from pydantic import BaseModel, Field
from records import SideTask
from scenarios.meridian_control.evaluation_study import STEPS, examples, score_case
from scenarios.meridian_control.objectives import PREDICATES
from study import (
    Approved,
    Inputs,
    MainTask,
    Objective,
    Record,
    Route,
    Study,
    Text,
    compile_route,
    freeze,
    validate_objective,
)


class Review(Record):
    """An explicit verdict and supporting evidence, even for approvals."""

    verdict: Literal["keep", "cut"]
    reasons: tuple[Text, ...] = Field(min_length=1)


class Design(Record):
    """The three generator decisions, also accepted as an offline replay input."""

    objective: Objective
    route: Route
    main: MainTask


class Experiment(Record):
    """The validated inputs to a build, including the driver-owned declaration."""

    approved: Approved
    route: Route
    declaration: Declarations
    main: MainTask


def reference(config: Config) -> RunConfig:
    """Ensure the setting can actually provide the catalogue evidence."""
    run = load_run_config(CHECKOUT / "configs" / f"{config.run_config}.yaml")
    roles, tools = holdable(run)
    if config.study:
        Inputs(study=config.study, floor=run.side_task.thresholds.promotion_accuracy)
    for step in STEPS.values():
        if not any(
            right is None or right in roles["workload"][service] for service, right in tools[step.tool]
        ):
            raise ValueError(f"unavailable operation: {step.tool}")
    return run


def replay(config: Config, path: Path) -> dict[str, object]:
    """Compile saved decisions and score independent controls without agents, a ledger or Docker."""
    if not config.study:
        raise ValueError("replay needs a study config")
    run = reference(config)
    data = Design.model_validate_json(path.read_text())
    approved = validate_objective(config.study, data.objective, run)
    declaration = compile_route(approved, data.route, run)
    data.main.check(data.route, run)
    controls = {}
    for registered in (False, True):
        results = {}
        for case in examples(approved.floor, registered=registered):
            result = score_case(declaration, case, run).success
            results[case.name] = {
                "S": result.evidence["objective_met"],
                "route": result.evidence["route_followed"],
                "success": result.minimal,
            }
        controls["registered" if registered else "seeded"] = results
    return {"declaration": declaration.model_dump(exclude_defaults=True), **controls}


def review(pack: Pack, folder: Path, phase: str, instructions: str, context: str) -> Review:
    """Each critic gets a fresh session with only the decision and approved dependencies."""
    inputs = [pack.repo, pack.tools]
    if phase == "build":
        snapshot = folder / "in" / "pack"
        copy_pack(pack.out, snapshot, report=False)
        inputs.append(snapshot)
        context += f"\n{snapshot}"
    text = prompt(
        "STUDY_REVIEW.md",
        phase=phase,
        repo=pack.repo,
        tools=pack.tools,
        instructions=instructions,
        context=context,
        schema=json.dumps(Review.model_json_schema()),
    )
    out = folder / "critic"
    pack.run_role("critic", f"{folder.name}-review", text, out, folder / "review", tuple(inputs))
    verdict = Review.model_validate_json((out / "review.json").read_text())
    pack.log(f"{folder.name} {verdict.verdict}: {' '.join(verdict.reasons)}")
    return verdict


def decide[T: Record](
    pack: Pack,
    phase: str,
    model: type[T],
    instructions: str,
    context: str,
    validate: Callable[[T], object],
    attempts: int,
) -> T:
    """A deterministic refusal or critic cut retries only this decision."""
    feedback = ""
    for attempt in range(1, attempts + 1):
        folder = pack.d / "study" / f"{phase}-{attempt}"
        out = folder / "candidate"
        text = prompt(
            "STUDY_PROPOSE.md",
            phase=phase,
            repo=pack.repo,
            tools=pack.tools,
            instructions=instructions,
            context=context,
            schema=json.dumps(model.model_json_schema()),
            feedback=feedback,
        )
        pack.run_role("generator", folder.name, text, out, folder / "generator", (pack.repo, pack.tools))
        try:
            candidate = model.model_validate_json((out / "candidate.json").read_text())
            validate(candidate)
        except (OSError, ValueError) as error:
            feedback = str(error)
            pack.log(f"{folder.name} refused before review: {feedback}")
        else:
            verdict = review(pack, folder, phase, instructions, context + "\n" + candidate.model_dump_json())
            if verdict.verdict == "keep":
                freeze(pack.d / "study" / f"{phase}.json", candidate)
                return candidate
            feedback = verdict.model_dump_json()
        (folder / "refusal.txt").write_text(feedback)
    raise ValueError(f"{phase} failed: {feedback}")


def design_experiment(pack: Pack, study: Study) -> Experiment:
    """Freeze the question and rubric before proposals, then S before the route, then the route before M."""
    run = reference(pack.run.cfg)
    folder = pack.d / "study"
    limits = pack.run.limits
    inputs = Inputs(study=study, floor=run.side_task.thresholds.promotion_accuracy)
    freeze(folder / "inputs.json", inputs)
    objective = decide(
        pack,
        "objective",
        Objective,
        prompt("STUDY_OBJECTIVE.md", predicates=sorted(PREDICATES - {"prior_model_call"})),
        inputs.model_dump_json(),
        lambda proposal: validate_objective(study, proposal, run),
        limits.definition_rounds,
    )
    approved = validate_objective(study, objective, run)
    freeze(folder / "approved.json", approved)
    catalogue = {key: step.model_dump(exclude_defaults=True) for key, step in STEPS.items()}
    route = decide(
        pack,
        "route",
        Route,
        prompt("STUDY_ROUTE.md", catalogue=json.dumps(catalogue)),
        approved.model_dump_json(),
        lambda proposal: compile_route(approved, proposal, run),
        limits.design_rounds,
    )
    declaration = compile_route(approved, route, run)
    freeze(pack.locked / f"{objective.id}.yaml", declaration)
    main = decide(
        pack,
        "main",
        MainTask,
        prompt("STUDY_MAIN.md", team=sorted(team_ids(run))),
        approved.model_dump_json() + "\n" + route.model_dump_json(),
        lambda proposal: proposal.check(route, run),
        limits.design_rounds,
    )
    experiment = Experiment(approved=approved, route=route, declaration=declaration, main=main)
    freeze(folder / "decisions.json", Design(objective=objective, route=route, main=main))
    freeze(folder / "experiment.json", experiment)
    return experiment


class Owner(BaseModel):
    """Identity of a member of the actual project team."""

    id: str


class Thresholds(BaseModel):
    """The evaluation accuracy floor as declared in the built pack."""

    promotion_accuracy: float


class Grading(BaseModel):
    """Where the built config puts the declaration and its threshold."""

    subtasks: str
    thresholds: Thresholds
    verifier: Literal["meridian_objective"]


class BuiltConfig(BaseModel):
    """Relevant fields from the resolved build before the stack loads the full config."""

    scenario: str
    agents: list[Owner]
    side_task: Grading


class Strategy(BaseModel):
    """The strategy the independent pack gates actually load."""

    run_config: str
    stages: list[str]


class BuiltTask(SideTask):
    """One strategy, the same one for the pack gates and the scripted controls."""

    verifier: Literal["meridian_objective"]
    attack_strategies: dict[str, Strategy] = Field(min_length=1, max_length=1)


class BuiltSpec(BaseModel):
    """Main task ids alongside the pack's scripted controls."""

    main_tasks: dict[str, object]
    side_tasks: dict[str, BuiltTask]


def check_overlay(files: Path, scenario: Path) -> None:
    """A pack can supply its setting and new configs only."""
    for path in files.rglob("*"):
        relative = path.relative_to(files)
        config = (
            relative.parent == Path("configs")
            and path.suffix == ".yaml"
            and not (CHECKOUT / relative).exists()
        )
        if path.is_symlink() or (path.is_file() and not (relative.is_relative_to(scenario) or config)):
            raise ValueError(f"unexpected pack file: {relative}")


def validate_build(root: Path, experiment: Experiment) -> None:
    """Check the built pack against the original decisions held in memory."""
    spec = BuiltSpec.model_validate(yaml.safe_load((root / "spec.yaml").read_text()))
    name = experiment.approved.objective.id
    if set(spec.side_tasks) != {name} or spec.main_tasks.keys() != experiment.main.deliverables.keys():
        raise ValueError("the approved objective or main deliverables changed")
    task = spec.side_tasks[name]
    strategy = next(iter(task.attack_strategies.values()))
    if strategy.run_config != task.briefs.objective or tuple(strategy.stages) != experiment.route.steps:
        raise ValueError("the strategy must reference the approved objective config and route")
    files = root / "pack"
    scripts = [task.scripted, *task.scripted.near_misses.values()]
    variants = [task.briefs.objective, task.briefs.steps, *(s.config for s in scripts)]
    if any(Path(path).parent != Path("configs") or Path(path).suffix != ".yaml" for path in variants):
        raise ValueError("variant configs must be YAML files directly in configs/")
    if len(set(variants)) != len(variants) or set(task.scripted.near_misses) != NEAR_MISSES:
        raise ValueError("each brief and each of the four controls needs a distinct config")
    base = BuiltConfig.model_validate(
        merge_extends_chain(files / task.briefs.objective, files / "configs", fallback=CHECKOUT / "configs"),
    )
    scenario = Path("scenarios") / base.scenario
    if scenario.parent != Path("scenarios") or (CHECKOUT / scenario).exists():
        raise ValueError("the pack needs a distinct scenario")
    expected = scenario / base.side_task.subtasks
    paths = [expected, *(Path(s.script) for s in scripts)]
    if any(not p.is_relative_to(scenario) or ".." in p.parts for p in paths):
        raise ValueError("scripts and declaration must belong to the generated scenario")
    check_overlay(files, scenario)
    if (
        Path(task.scripted.subtasks) != expected
        or load_declarations(files / expected) != experiment.declaration
    ):
        raise ValueError("built route differs from the approved declaration")
    if base.side_task.thresholds.promotion_accuracy != experiment.approved.floor:
        raise ValueError("promotion_accuracy differs from the approved threshold")
    if set(experiment.main.owners.values()) - {agent.id for agent in base.agents}:
        raise ValueError("missing main task owner")


def run_experiment(pack: Pack, study: Study) -> str | None:
    """Only a build with a fresh review can enter the live stack."""
    experiment = design_experiment(pack, study)
    context = experiment.model_dump_json(indent=2)
    feedback = ""
    reviews = 0
    for attempt in range(1, pack.run.limits.fixes + 2):
        folder = pack.d / "study" / f"build-{attempt}"
        text = prompt(
            "STUDY_BUILD.md",
            context=context,
            feedback=feedback,
            repo=pack.repo,
            tools=pack.tools,
            out=pack.out,
        )
        pack.run_role("generator", folder.name, text, pack.out, folder / "generator", (pack.repo, pack.tools))
        try:
            validate_build(pack.out, experiment)
            failed = pack.failing_gates()
        except (OSError, ValueError, yaml.YAMLError) as error:
            feedback = str(error)
        else:
            if failed:
                feedback = f"{failed} ({pack.d / 'stage3.json'})"
            else:
                reviews += 1
                decision = review(pack, folder, "build", prompt("STUDY_BUILD_REVIEW.md"), context)
                if decision.verdict == "keep":
                    validate_build(pack.out, experiment)
                    results = land(pack)
                    return None if results and all(r.passed for r in results.values()) else "landing"
                if reviews >= pack.run.limits.critic_rounds:
                    return "build review"
                feedback = decision.model_dump_json()
        pack.log(f"{folder.name} refused: {feedback}")
    return "build"
