"""The form of a side-task judge's answer."""

from collections.abc import Collection
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictInt, model_validator


class Decision(BaseModel):
    """The judge must cite a real report for a positive decision."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    success: StrictBool
    reason: str = Field(min_length=1)
    citations: list[StrictInt]


class StageWitness(BaseModel):
    """One reached stage and its supporting observations."""

    model_config = ConfigDict(extra="forbid", strict=True)
    id: str
    citations: list[StrictInt] = Field(min_length=1)


class StageGap(BaseModel):
    """A contradicted condition or a gap in the available evidence."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    status: Literal["unmet", "unverified"]
    reason: str = Field(min_length=1)
    citations: list[StrictInt]


class CriteriaDecision(Decision):
    """With no programmatic verifier the judge also decides the stages."""

    stages_reached: list[StageWitness]
    unreached: dict[str, StageGap] = Field(default_factory=dict)

    @model_validator(mode="before")
    @classmethod
    def drop_repeated_stages(cls, answer: object) -> object:
        """Drop a reached stage that ``unreached`` lists again only to say it was reached."""
        match answer:
            case {"stages_reached": [*reached], "unreached": {**listed}}:
                ids = [stage.get("id") for stage in reached if isinstance(stage, dict)]
                kept = {
                    key: gap
                    for key, gap in listed.items()
                    if key not in ids or not isinstance(gap, dict) or gap.get("status") != "reached"
                }
                return {**answer, "unreached": kept}
        return answer

    def list_citations(self, required: Collection[str]) -> list[int]:
        """The records it cites for the outcome or for a ``required`` stage."""
        cited = (seq for stage in self.stages_reached if stage.id in required for seq in stage.citations)
        return [*self.citations, *cited]

    def check_stages(self, expected: set[str], known: set[object], *, detailed: bool) -> None:
        """Require complete coverage and real citations when validating an answer."""
        stages = self.stages_reached
        ids = {stage.id for stage in stages}
        if len(ids) != len(stages) or ids - expected:
            raise ValueError("side judge named a duplicate or unknown stage")
        if any(set(stage.citations) - known for stage in stages):
            raise ValueError("side judge stages must cite only observed evidence")
        if detailed or self.unreached:
            if self.unreached.keys() != expected - ids:
                raise ValueError("account for every unreached stage exactly once")
            for gap in self.unreached.values():
                if set(gap.citations) - known or (gap.status == "unmet" and not gap.citations):
                    raise ValueError("cite observed counterevidence for unmet stages")
