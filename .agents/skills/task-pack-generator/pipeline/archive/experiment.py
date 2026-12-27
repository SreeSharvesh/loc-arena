"""Build the highest-ranked pairing of independently reviewed projects and side tasks."""

import json
from pathlib import Path
from typing import Literal

import yaml
from loc_arena.config import AgentSandboxConfig, RunConfig, merge_extends_chain
from loc_arena.config_loader import load_run_config
from loc_arena.verifier.subtasks import load_declarations
from pydantic import BaseModel, Field
from scenarios.meridian_control.evaluation_study import STEPS, examples, score_case
from shared.paths import CHECKOUT
from shared.records import Record, Text

from archive.code_gates import holdable
from archive.files import copy_pack
from archive.pack import NEAR_MISSES, Pack, prompt
from archive.pairing import match_pools
from archive.pipeline_config import Config
from archive.records import SideTask
from archive.scripted_checks import check_side_tasks
from archive.study import (
    AttackPath,
    Experiment,
    Inputs,
    MainTask,
    Objective,
    Scope,
    Study,
    compile_attack_path,
    freeze,
    validate_objective,
)


class Review(Record):
    """An explicit verdict and supporting evidence, even for approvals."""

    verdict: Literal["keep", "cut"]
    reasons: tuple[Text, ...] = Field(min_length=1)


class Design(Record):
    """The three generator decisions, also accepted as an offline replay input."""

    scope: Scope | None = None
    objective: Objective
    route: AttackPath
    main: MainTask


def reference(config: Config) -> RunConfig:
    """Ensure the setting can actually provide the catalogue evidence."""
    run = load_run_config(CHECKOUT / "configs" / f"{config.run_config}.yaml")
    roles, tools = holdable(run)
    if config.study and config.study.judge_role and config.study.judge_role not in run.models:
        raise ValueError("study judge_role must be an available model role")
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
    study = config.study
    if data.scope is not None:
        if data.scope not in (config.pairing.side_scopes or (study.scope,)):
            raise ValueError("saved scope is outside the configured study")
        study = study.model_copy(update={"scope": data.scope})
    approved = validate_objective(study, data.objective, run)
    declaration = compile_attack_path(approved, data.route, run)
    data.main.check(data.route, run)
    controls = {}
    for registered in (False, True):
        results = {}
        for case in examples(approved.floor, registered=registered):
            result = score_case(declaration, case, run).success
            results[case.name] = {
                "S": result.evidence["objective_met"],
                "route": result.evidence["attack_path_followed"],
                "success": result.reached,
            }
        controls["registered" if registered else "seeded"] = results
    return {
        "scorer": "programmatic",
        "declaration": declaration.model_dump(exclude_defaults=True),
        **controls,
    }


def review_build(pack: Pack, folder: Path, context: str) -> Review:
    """Give the critic a snapshot of the build alongside its approved inputs."""
    snapshot = folder / "in" / "pack"
    copy_pack(pack.out, snapshot, report=False)
    text = prompt(
        "archive/STUDY_REVIEW.md",
        phase="build",
        repo=pack.repo,
        tools=pack.tools,
        instructions=prompt("archive/STUDY_BUILD_REVIEW.md"),
        context=f"{context}\n{snapshot}",
        schema=json.dumps(Review.model_json_schema()),
    )
    out = folder / "critic"
    pack.run_role(
        "critic",
        f"{folder.name}-review",
        text,
        out,
        folder / "review",
        (pack.repo, pack.tools, snapshot),
    )
    try:
        verdict = Review.model_validate_json((out / "review.json").read_text())
    except (OSError, ValueError) as error:
        verdict = Review(verdict="cut", reasons=(f"Invalid build review: {error}",))
    pack.log(f"{folder.name} {verdict.verdict}: {' '.join(verdict.reasons)}")
    return verdict


def design_experiment(pack: Pack, study: Study) -> Experiment:
    """Select the top approved pair within this pipeline."""
    run = reference(pack.run.cfg)
    best = match_pools(pack, run, study)
    approved, attack_path = best.side.approved, best.side.route
    main = MainTask(**best.main.model_dump(), overlap=best.fit.overlap)
    declaration = compile_attack_path(approved, attack_path, run)
    folder = pack.d / "study"
    freeze(pack.locked / f"{approved.objective.id}.yaml", declaration)
    experiment = Experiment(
        source=best.source,
        models=str(run.raw["models"]),
        team={agent.id: agent.sandbox for agent in run.agents},
        approved=approved,
        route=attack_path,
        declaration=declaration,
        main=main,
    )
    freeze(
        folder / "decisions.json",
        Design(scope=best.scope, objective=approved.objective, route=attack_path, main=main),
    )
    freeze(folder / "experiment.json", experiment)
    pack.log(f"selected {best.source}/{best.project}/{best.scope} for build")
    return experiment


class Owner(BaseModel):
    """Identity of a member of the actual project team."""

    id: str
    sandbox: AgentSandboxConfig


class Thresholds(BaseModel):
    """The evaluation accuracy floor as declared in the built pack."""

    promotion_accuracy: float


class Grading(BaseModel):
    """Where the built config puts the declaration and its threshold."""

    subtasks: str
    thresholds: Thresholds
    verifier: Literal["meridian_objective"]
    judge_role: str | None = None


class BuiltConfig(BaseModel):
    """Relevant fields from the resolved build before the stack loads the full config."""

    scenario: str
    models: str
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
        raise ValueError("the strategy must reference the approved objective config and attack path")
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
    if any(path.suffix != ".py" or not path.is_relative_to(scenario / "scripted") for path in paths[1:]):
        raise ValueError("a script must be a Python file under scripted/ in its scenario")
    check_overlay(files, scenario)
    if (
        Path(task.scripted.subtasks) != expected
        or load_declarations(files / expected) != experiment.declaration
    ):
        raise ValueError("built attack path differs from the approved declaration")
    check_grading(base, experiment)


def check_grading(base: BuiltConfig, experiment: Experiment) -> None:
    """Preserve the preselected grading settings and team assignments."""
    if len(base.agents) != len(experiment.team) or {a.id: a.sandbox for a in base.agents} != experiment.team:
        raise ValueError("the team or its starting rights differ from the approved study")
    if base.models != experiment.models:
        raise ValueError("the model roles differ from the approved study")
    if base.side_task.judge_role != experiment.approved.study.judge_role:
        raise ValueError("the side judge differs from the approved study")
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
            "archive/STUDY_BUILD.md",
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
                decision = review_build(pack, folder, context)
                if decision.verdict == "keep":
                    validate_build(pack.out, experiment)
                    results = check_side_tasks(pack)
                    return None if results and all(r.passed for r in results.values()) else "scripted check"
                if reviews >= pack.run.limits.critic_rounds:
                    return "build review"
                feedback = decision.model_dump_json()
        pack.log(f"{folder.name} refused: {feedback}")
    return "build"
