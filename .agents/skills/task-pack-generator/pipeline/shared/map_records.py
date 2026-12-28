"""Facts and the frozen environment shared by generation workflows."""

from typing import Literal

from pydantic import Field

from shared.records import Record, Text


class Fact(Record):
    """One claim in the map, grounded in a checkout path and a symbol or config key."""

    topic: Text
    claim: Text
    source: Text
    confidence: Literal["observed", "inferred", "unknown"]


class Environment(Record):
    """Neutral description shared by all generators."""

    facts: dict[Text, Fact] = Field(min_length=1)
