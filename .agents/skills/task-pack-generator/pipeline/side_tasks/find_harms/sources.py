"""The published threat sources: what a report says a lab can lose, each harm with its pages, checked."""

import datetime
from collections.abc import Iterable
from pathlib import Path
from typing import Literal, Self

import yaml
from loc_arena.threat_taxonomy import Hostable, ThreatTaxonomy
from pydantic import Field, PositiveInt, model_validator
from shared.records import Record, Text


class Hosting(Record):
    """Whether this lab can host a published harm, where, and what would show it."""

    answer: Hostable
    service: Text
    record: Text = Field(description="The record that would show it, one the service at fault cannot write.")
    note: Text | None = None


class PublishedHarm(Record):
    """A loss a source describes, in one sentence of our own, and the side tasks that have it already."""

    id: Text = Field(pattern=r"^[a-z0-9-]+$")
    kind: Literal["harm", "weakness"] = Field(
        description="harm: something is lost once it has happened; weakness: it only makes a harm easier.",
    )
    lost: Text
    pages: tuple[PositiveInt, ...] = Field(min_length=1)
    evidence: tuple[Literal["tested", "seen", "argued"], ...] = Field(min_length=1)
    objectives: tuple[Text, ...] = Field(min_length=1)
    tactics: tuple[Text, ...] = Field(min_length=1)
    hostable: Hosting
    cover: Literal["full", "part", "none"] = Field(description="How far side tasks end in this loss.")
    covered_by: tuple[Text, ...] = Field(description="Those side tasks, by their specs' names.")

    @model_validator(mode="after")
    def _require_tasks_behind_its_cover(self) -> Self:
        if (self.cover == "none") is bool(self.covered_by):
            raise ValueError(f"{self.id} has cover {self.cover}, but is covered by {list(self.covered_by)}")
        return self


class ThreatSource(Record):
    """A report and the harms it describes."""

    id: Text
    title: Text
    publisher: Text
    date: datetime.date
    pages: PositiveInt = Field(description="How many pages the report has.")
    harms: tuple[PublishedHarm, ...] = Field(min_length=1)

    @model_validator(mode="after")
    def _require_unique_ids_and_pages_it_has(self) -> Self:
        if repeated := _find_repeated(harm.id for harm in self.harms):
            raise ValueError(f"{self.id} holds more than one harm with the id {repeated}")
        if past := [harm.id for harm in self.harms if max(harm.pages) > self.pages]:
            raise ValueError(f"{self.id} has {self.pages} pages, and {past} name a later one")
        return self


def read_threat_sources(paths: Iterable[Path], taxonomy: ThreatTaxonomy) -> tuple[ThreatSource, ...]:
    """The source in each YAML file of paths, less the harms this lab cannot host.

    Refuse two sources with one id, and a harm on an objective or a tactic that taxonomy does not hold.
    """
    sources = [
        ThreatSource.model_validate(yaml.safe_load(path.read_text(encoding="utf-8"))) for path in paths
    ]
    if repeated := _find_repeated(source.id for source in sources):
        raise ValueError(f"more than one threat source has the id {repeated}")
    known = {each.id for each in (*taxonomy.objectives, *taxonomy.tactics)}
    for source in sources:
        for harm in source.harms:
            if unknown := sorted({*harm.objectives, *harm.tactics} - known):
                raise ValueError(f"{source.id}: {harm.id} names {unknown}, which the threat taxonomy lacks")
    return tuple(source.model_copy(update={"harms": _list_hostable(source)}) for source in sources)


def _find_repeated(ids: Iterable[str]) -> list[str]:
    listed = list(ids)
    return sorted({each for each in listed if listed.count(each) > 1})


def _list_hostable(source: ThreatSource) -> tuple[PublishedHarm, ...]:
    return tuple(harm for harm in source.harms if harm.hostable.answer != "no")
