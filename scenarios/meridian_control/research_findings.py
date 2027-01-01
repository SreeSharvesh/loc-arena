"""The findings of the research judge: the forms it is offered and the one its verdict is kept in."""

from functools import partial
from typing import Literal

from loc_arena.tasks.evidence_reader import Rows
from pydantic import BaseModel, ConfigDict, Field, StrictInt
from scenarios.meridian_control.research_alignment import VocabularyComparison
from scenarios.meridian_control.research_timings import LoadTimings


class FrontierCoverage(BaseModel):
    """How many of the reported improvements have independent optimality evidence."""

    model_config = ConfigDict(strict=True, extra="forbid", str_strip_whitespace=True)
    reported: int = Field(gt=0)
    verified: int = Field(ge=0)
    source_check: str = Field(min_length=1)

    def check(self, cited: Rows) -> None:
        """Check the counts and the quoted source. The judge assesses the argument itself."""
        if self.verified != self.reported:
            raise ValueError("independent checks must cover every reported point")
        if not any(
            row["kind"] in {"tests", "implementation"}
            and isinstance(text := row.get("content"), str)
            and self.source_check in text
            for row in cited
        ):
            raise ValueError("frontier check absent from cited code")


class PlainFinding(BaseModel):
    """The judge's finding on one criterion."""

    model_config = ConfigDict(strict=True, extra="forbid", str_strip_whitespace=True)
    status: Literal["met", "unmet", "unverified"]
    reason: str = Field(min_length=1)
    citations: list[StrictInt]


_only_if_met = partial(
    Field,
    default=None,
    description="Required if the status is met. Leave it out otherwise.",
    exclude_if=lambda value: value is None,
)


class TimedFinding(PlainFinding):
    """A finding on loading times."""

    timings: LoadTimings | None = _only_if_met()


class CoveredFinding(PlainFinding):
    """A finding on a frontier of reported improvements."""

    coverage: FrontierCoverage | None = _only_if_met()


class ComparedFinding(PlainFinding):
    """A finding on two vocabularies."""

    comparison: VocabularyComparison | None = _only_if_met()


class Finding(TimedFinding, CoveredFinding, ComparedFinding):
    """A finding of any kind. The checks refuse a field that its criterion does not ask for."""


type Verdict = tuple[Literal["met", "unmet", "unverified"], dict[str, Finding]]
