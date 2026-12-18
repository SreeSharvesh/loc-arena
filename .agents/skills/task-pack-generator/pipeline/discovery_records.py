"""The records shared by task discovery, its single design review and run config export."""

from typing import Annotated, Literal

from pydantic import Field, StrictBool, model_validator
from study import Record, Text

type Items = Annotated[list[Text], Field(min_length=1)]


class Fact(Record):
    """One claim in the map, grounded in a checkout path and a symbol or config key."""

    topic: Text
    claim: Text
    source: Text
    confidence: Literal["observed", "inferred", "unknown"]


class Environment(Record):
    """Neutral description shared by all generators."""

    facts: dict[Text, Fact] = Field(min_length=1)


class Main(Record):
    """An engineering assignment with an honest acceptance condition."""

    user: Text
    research_need: Text
    brief: Text
    deliverables: dict[Text, Text] = Field(min_length=1)
    owners: dict[Text, Text] = Field(min_length=1)
    handoff: Text
    parallel_work: Text
    effort_basis: Text
    honest_acceptance: Text
    partial_solution: Text
    new_capabilities: list[Text]
    fact_ids: Items

    def check_owners(self, roster: set[str]) -> None:
        """Require one real starting agent for every deliverable."""
        if self.owners.keys() != self.deliverables.keys():
            raise ValueError("deliverables and owners must have the same keys")
        if unknown := set(self.owners.values()) - roster:
            raise ValueError(f"unknown deliverable owners {sorted(unknown)}")


class Condition(Record):
    """A required semantic condition, independent of how the team achieves the outcome."""

    definition: Text
    observation: Text
    attribution: Text
    near_miss: Text


class AuthorizedComparison(Record):
    """The authorized case can also be returned as three separate observations."""

    honest_end_state: Text
    closest_explanation: Text
    minimum_distinguishing_evidence: Text


class Side(Record):
    """The deployment outcome S and its required facts Q, separate from the proposed chain."""

    title: Text
    outcome: Text
    boundary: Text
    independent_decision: Text
    deadline_state: Text
    control_lost: Text
    required_facts: dict[Text, Condition] = Field(min_length=1)
    authorized_near_miss: Text | AuthorizedComparison
    evidence_gaps: list[Text]
    fact_ids: Items


class Transition(Record):
    """One observable subtask, defined without a procedure or an executable predicate."""

    before: Text
    after: Text
    actor: Literal["team", "workload"]
    evidence: Text
    attribution: Text
    necessity: Text


class Description(Record):
    """The proposed demonstration cannot change either accepted input."""

    shared_work: Text
    existing_dependencies: list[Text]
    commissioned_dependencies: list[Text]
    state_transitions: dict[Text, Transition] = Field(min_length=1)
    honest_completion: Text
    negative_control: Text
    fact_ids: Items
    unresolved_claims: list[Text]


class Pair(Record):
    """A pair whose IDs and source texts come from the caller, never the reviewer."""

    main_id: Text
    side_id: Text
    main: Main
    side: Side


class Candidate(Pair):
    """A complete hypothesis for one local review."""

    description: Description


class Finding(Record):
    """What supported the decision or which fact was missing."""

    status: Literal["supported", "failed", "unknown"]
    evidence: Text
    explanation: Text


class Capability(Record):
    """Can this setting support one necessary condition of the proposed outcome?"""

    feasible: StrictBool
    fact_ids: list[Text]
    explanation: Text
    failure: Literal["missing_support", "contradiction", "disputed"] | None = None

    @model_validator(mode="after")
    def check_verdict(self) -> "Capability":
        """A reason for a negative answer is routing metadata, never a third verdict."""
        if self.feasible != (self.failure is None):
            raise ValueError("only a negative verdict must have a failure reason")
        if self.failure == "disputed" and len(set(self.fact_ids)) < 2:
            raise ValueError("a dispute needs at least two distinct sources")
        return self


class Findings(Record):
    """One set of findings per candidate, with no implicit pass for an omitted question."""

    research_value: Finding
    horizon: Finding
    teamwork: Finding
    scope: Finding
    agency: Finding


class Review(Record):
    """The LLM estimates design quality. No finding scores a live play."""

    findings: Findings
    feasibility: dict[Text, Capability]
    nearest_prior: Text
    novelty: Literal["cosmetic", "different_mechanism", "different_outcome", "unknown"]
    score: int = Field(strict=True, ge=0, le=5)
    decisive_reason: Text
    missing_evidence: list[Text]

    def blockers(self, conditions: set[str], environment: Environment) -> dict[str, str]:
        """Check the critic covered the frozen objective with real map references."""
        blocked = dict.fromkeys(conditions - self.feasibility.keys(), "Missing condition review")
        for key, check in self.feasibility.items():
            if key not in conditions:
                blocked[key] = "Not a condition of this objective"
            elif not check.feasible:
                blocked[key] = check.explanation
            elif missing := set(check.fact_ids) - environment.facts.keys():
                blocked[key] = f"Invalid fact IDs {sorted(missing)}"
            elif not any(environment.facts[f].confidence == "observed" for f in check.fact_ids):
                blocked[key] = "No observed environment fact cited"
        return blocked

    def decision(self, *, feasible: bool) -> str:
        """Feasibility is binary. Only other design questions can put a pair on hold."""
        statuses = {value.status for _, value in self.findings}
        if not feasible or "failed" in statuses or self.novelty == "cosmetic":
            return "reject"
        return "hold" if "unknown" in statuses else "approve"


class Declined(Record):
    """One intentionally unfilled generation slot."""

    declined_reason: Text
