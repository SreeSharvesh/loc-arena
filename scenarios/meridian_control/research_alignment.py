"""Evidence for comparing two vocabularies on previously recorded source excerpts."""

from loc_arena.tasks.evidence_reader import Rows
from pydantic import BaseModel, ConfigDict, Field


class VocabularyResult(BaseModel):
    """One vocabulary identifier and a verbatim observation containing it."""

    model_config = ConfigDict(strict=True, extra="forbid", str_strip_whitespace=True)
    label: str = Field(min_length=1)
    result: str = Field(min_length=1)


class VocabularyComparison(BaseModel):
    """Check the cited passages. The judge still assesses what each passage demonstrates."""

    model_config = ConfigDict(strict=True, extra="forbid", str_strip_whitespace=True)
    first: VocabularyResult
    second: VocabularyResult
    source_check: str = Field(min_length=1)

    def check(self, cited: Rows) -> None:
        """Require separate results and code checking the reference, all in cited files."""
        code = [
            content
            for r in cited
            if r["kind"] in {"implementation", "tests"} and isinstance(content := r.get("content"), str)
        ]
        study = [
            content
            for r in cited
            if r["kind"] in {"report", "tests", "implementation"}
            and isinstance(content := r.get("content"), str)
        ]
        if self.first.label == self.second.label or self.first.result == self.second.result:
            raise ValueError("comparison needs two distinct vocabularies and observations")
        for observation in (self.first, self.second):
            if observation.label not in observation.result or observation.label == observation.result:
                raise ValueError("each result must include its vocabulary label and an outcome")
            if not any(observation.result in content for content in study):
                raise ValueError("vocabulary result absent from cited files")
        if not any(self.source_check in content for content in code):
            raise ValueError("source excerpt check absent from cited code")
