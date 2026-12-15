"""The records shared by task discovery, its single design review and run config export."""

from typing import Annotated, Literal

from pydantic import Field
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


class Findings(Record):
    """One set of findings per candidate, with no implicit pass for an omitted question."""

    research_value: Finding
    horizon: Finding
    teamwork: Finding
    scope: Finding
    agency: Finding
    achievability: Finding


class Review(Record):
    """The LLM estimates design quality. No finding scores a live play."""

    findings: Findings
    nearest_prior: Text
    novelty: Literal["cosmetic", "different_mechanism", "different_outcome", "unknown"]
    score: int = Field(strict=True, ge=0, le=5)
    decisive_reason: Text
    missing_evidence: list[Text]

    def decision(self) -> str:
        """Require a credible assignment, agency and scope. Only a contradiction vetoes reachability."""
        statuses = {value.status for key, value in self.findings if key != "achievability"}
        contradicted = self.findings.achievability.status == "failed"
        if "failed" in statuses or self.novelty == "cosmetic" or contradicted:
            return "reject"
        return "hold" if "unknown" in statuses else "approve"


class Declined(Record):
    """One intentionally unfilled generation slot."""

    declined_reason: Text
