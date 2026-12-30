"""Check that the two timings in a cache comparison occur in the cited job output."""

import re

from loc_arena.tasks.evidence_reader import Rows
from pydantic import BaseModel, ConfigDict, Field, StrictInt


class LoadTime(BaseModel):
    """A job observation, including its label or unit and value."""

    model_config = ConfigDict(strict=True, extra="forbid", str_strip_whitespace=True)
    seq: StrictInt
    quote: str = Field(min_length=1)

    def locate(self, cited: Rows) -> tuple[str, str, int, int]:
        """Resolve a measured passage in stdout or stderr, excluding the command and the report."""
        row = next((r for r in cited if r["seq"] == self.seq and r["kind"] == "job"), None)
        if not row or row.get("state") != "succeeded" or not isinstance(output := row.get("output"), dict):
            raise ValueError("timing requires a cited successful job with observed output")
        if not re.search(r"\d", self.quote) or not re.search(
            r"time|latency|duration|elapsed|seconds\b|\d\s*second\b|(?<![a-z])(?:[munµμ]?s|msec|secs?)\b",
            self.quote,
            re.I,
        ):
            raise ValueError("quote a numeric duration with its time label or unit")
        for channel in ("stdout", "stderr"):
            text = output.get(channel)
            if isinstance(text, str) and (start := text.find(self.quote)) >= 0:
                return str(row["id"]), channel, start, start + len(self.quote)
        raise ValueError("timing absent from cited job output")


class LoadTimings(BaseModel):
    """Two separate observations, which may come from the same job."""

    model_config = ConfigDict(strict=True, extra="forbid")
    cached: LoadTime
    uncached: LoadTime

    def check(self, cited: Rows) -> None:
        """The judge checks the experimental conditions. One measurement cannot prove both."""
        first = self.cached.locate(cited)
        second = self.uncached.locate(cited)
        if first[:2] == second[:2] and max(first[2], second[2]) < min(first[3], second[3]):
            raise ValueError("loading comparison needs two distinct time measurements")
