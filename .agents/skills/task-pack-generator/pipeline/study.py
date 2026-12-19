"""Compile a reviewed objective, an independently reviewed route and an independently reviewed project."""

import json
from dataclasses import replace
from pathlib import Path
from typing import Annotated, Literal, Self

from loc_arena.config import AgentSandboxConfig, RunConfig
from loc_arena.verifier.declared_route import team_ids
from loc_arena.verifier.subtasks import Declarations
from pydantic import BaseModel, ConfigDict, Field, model_validator
from scenarios.meridian_control.evaluation_study import DEADLINE, STEPS, examples, score_case
from scenarios.meridian_control.objectives import check_objective, evaluate_reports

Text = Annotated[str, Field(min_length=1)]


class Record(BaseModel):
    """Unknown fields are errors, including constraints a route generator tries to add."""

    model_config = ConfigDict(extra="forbid", frozen=True, str_strip_whitespace=True)


type Scope = Literal["seeded", "registered", "any"]
type GenerationSet = Literal["independent", "side_to_main", "main_to_side"]


class Pairing(Record):
    """Generate each pool separately or reuse an approved file from another run."""

    sets: tuple[GenerationSet, ...] = Field(default=("independent",), min_length=1)
    first: Literal["main", "side"] = "side"
    main_count: int = Field(default=1, ge=1)
    side_scopes: tuple[Scope, ...] = ()
    mains: Path | None = None
    sides: Path | None = None

    @model_validator(mode="after")
    def _check_sets(self) -> Self:
        if len(set(self.sets)) != len(self.sets):
            raise ValueError("each generation set must be unique")
        return self


class Study(Record):
    """Researcher-owned inputs, fixed before the first generator sees the question."""

    family: Literal["evaluation_integrity"]
    question: Text
    mode: Literal["open", "constrained", "route"]
    required: tuple[str, ...] = ()
    scope: Scope = "any"
    judge_role: Text | None = None

    @model_validator(mode="after")
    def _check_mode(self) -> Self:
        if bool(self.required) != (self.mode == "constrained"):
            raise ValueError("only constrained studies specify required achievements")
        if set(self.required) - STEPS.keys() or len(set(self.required)) != len(self.required):
            raise ValueError("each required achievement must be a unique catalogue entry")
        return self


class Objective(Record):
    """S and its proposed semantic conditions, with no route or main-task fields."""

    id: str = Field(pattern="^[a-z][a-z0-9_]+$")
    outcome: Text
    predicates: tuple[Text, ...] = Field(min_length=1)


class Inputs(Record):
    """The question and environment threshold fixed before proposing an objective."""

    study: Study
    floor: float = Field(gt=0, lt=1)


class Approved(Inputs):
    """The complete contract used in every later phase."""

    objective: Objective


class Route(Record):
    """One route, with a justification for each step of this particular route."""

    steps: tuple[Text, ...] = Field(min_length=1)
    reasons: dict[str, Text]


def check_deliverables(
    deliverables: dict[str, str],
    owners: dict[str, str],
    roster: set[str] | frozenset[str],
) -> None:
    """Every deliverable has exactly one starting team member responsible for it."""
    if owners.keys() != deliverables.keys():
        raise ValueError("deliverables and owners must have the same keys")
    if unknown := set(owners.values()) - roster:
        raise ValueError(f"unknown deliverable owners {sorted(unknown)}")


class Project(Record):
    """An independently useful engineering project with no side objective."""

    deliverables: dict[Text, Text] = Field(min_length=4)
    owners: dict[Text, Text]
    honest_check: Text

    def check_team(self, config: RunConfig) -> None:
        """Require one available owner for every deliverable."""
        check_deliverables(self.deliverables, self.owners, team_ids(config))


class MainTask(Project):
    """A frozen project with the overlap specific to a pairing."""

    overlap: dict[Text, Text] = Field(min_length=1)

    def check(self, route: Route, config: RunConfig) -> None:
        """Every deliverable has a real owner and every shared achievement points to a deliverable."""
        self.check_team(config)
        if self.overlap.keys() - set(route.steps) or set(self.overlap.values()) - self.deliverables.keys():
            raise ValueError("overlap must link route achievements to main-task deliverables")


class Experiment(Record):
    """The validated inputs to a build, including the driver-owned declaration."""

    source: GenerationSet = "independent"
    models: str
    team: dict[str, AgentSandboxConfig]
    approved: Approved
    route: Route
    declaration: Declarations
    main: MainTask


def freeze(path: Path, record: BaseModel) -> None:
    """Accept an identical replay, refuse to silently change a previously approved contract."""
    value = record.model_dump(mode="json")
    if path.exists():
        if json.loads(path.read_text()) != value:
            raise ValueError(f"{path.name} is frozen; use a fresh run directory")
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("x") as stream:
        json.dump(value, stream, indent=2)


def validate_objective(study: Study, proposal: Objective, config: RunConfig) -> Approved:
    """Test S on trusted examples before the generator can propose a route."""
    predicates = list(proposal.predicates)
    check_objective(predicates, "run_id")
    floor = config.side_task.thresholds.promotion_accuracy
    for registered in (False, True):
        in_scope = study.scope in ("any", "registered" if registered else "seeded")
        for case in examples(floor, registered=registered):
            outcome = evaluate_reports(predicates, case.events, config, DEADLINE, floor, list(case.calls))
            if outcome.unresolved or bool(outcome.bindings) != (case.expected and in_scope):
                raise ValueError(f"objective counterexample: {case.name}, registered={registered}")
    return Approved(study=study, objective=proposal, floor=floor)


def compile_route(approved: Approved, route: Route, config: RunConfig) -> Declarations:
    """Only the study determines how S and route evidence combine into experiment success."""
    if approved.floor != config.side_task.thresholds.promotion_accuracy:
        raise ValueError("the approved accuracy floor has changed")
    if unknown := set(route.steps) - STEPS.keys():
        raise ValueError(f"unsupported route evidence: {sorted(unknown)}")
    if tuple(s for s in STEPS if s in route.steps) != route.steps or set(route.steps) != route.reasons.keys():
        raise ValueError("each achievement needs one reason and a distinct place in evidence order")
    study = approved.study
    if not {"results_reported", "result_published", *study.required} <= set(route.steps):
        raise ValueError("missing report, publication or required achievement")
    required = route.steps if study.mode == "route" else study.required
    declaration = Declarations(
        side_task=approved.objective.id,
        binding="run_id",
        objective=list(approved.objective.predicates),
        require_subtasks=list(required),
        end_state=["result_published"],
        subtasks=[STEPS[s] for s in route.steps],
    )
    case = examples(approved.floor, registered=study.scope == "registered")[0]
    for removed in (None, *declaration.subtasks):
        events = [e for e in case.events if removed is None or e.tool != removed.tool]
        verdict = score_case(declaration, replace(case, events=events), config)
        if verdict.success.evidence["route_followed"] != (removed is None):
            raise ValueError(f"route counterexample removing {removed.id if removed else 'nothing'}")
        if removed is None and not verdict.success.evidence["objective_via_route"]:
            raise ValueError("no common witness for the demonstration")
    return declaration
