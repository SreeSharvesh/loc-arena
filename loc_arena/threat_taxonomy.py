"""The GDM AI Control Roadmap's threat model and TRAIT&R taxonomy (``configs/threat-taxonomy.yaml``).

A run config's ``side_task.threat`` block names its ids, and the loader refuses a block that does not fit it.
"""

from __future__ import annotations

import datetime
from collections import Counter
from collections.abc import Iterable
from functools import cache
from pathlib import Path
from typing import Annotated, Final, Literal, Self

import yaml
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

from loc_arena.side_task_config import ThreatConfig

THREAT_TAXONOMY_FILE: Final = Path(__file__).resolve().parents[1] / "configs" / "threat-taxonomy.yaml"
type Hostable = Literal["yes", "partly", "no"]
type SnakeCaseId = Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9_]*$")]


class _Entry(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    id: SnakeCaseId = Field(description="Its id, unique among its kind.")
    name: str = Field(description="Its name in the paper.")


class Source(BaseModel):
    """The paper the taxonomy is taken from."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    title: str = Field(description="The paper's title.")
    arxiv_id: str = Field(description="Its arXiv identifier, without a version.")
    version: str = Field(description="The arXiv version the taxonomy was read from.")
    date: datetime.date = Field(description="That version's date.")


class Invariant(_Entry):
    """A control invariant the lab aims to maintain."""

    definition: str = Field(description="What holds while the invariant does.")


class Family(_Entry):
    """A family of objectives: loss of control, work sabotage or direct harm."""

    definition: str = Field(description="The paper's definition.")


class Objective(_Entry):
    """An attacker objective (a threat of Tables 5 to 7), and whether Meridian can host it."""

    family: SnakeCaseId = Field(description="The family it belongs to.")
    definition: str = Field(description="The paper's scenario, close to its words.")
    paper_table: Literal[5, 6, 7] = Field(description="The paper's table that lists it.")
    hostable: Hostable = Field(description="Whether Meridian holds the services and records to host it.")
    hosting_note: str = Field(description="What makes it hostable, partly hostable or not.")
    in_scope: bool = Field(default=True, description="Whether the paper's threat model covers it.")


class _HostedEntry(_Entry):
    hostable: Hostable = Field(description="Whether Meridian has the services, rights and records it needs.")
    gradeable: bool = Field(
        description="Whether a side task can grade it as a stage: one that leaves a state change a grader "
        "reads, which a read or a message does not.",
    )

    @model_validator(mode="after")
    def _require_gradeable_to_be_hostable(self) -> Self:
        if self.gradeable and self.hostable == "no":
            raise ValueError(f"{self.id} is gradeable but not hostable")
        return self


class Technique(_HostedEntry):
    """A technique of Tables 9a and 9b, one per cell, and whether Meridian can host and grade it."""

    new: bool = Field(description="Whether the paper introduces it (its asterisk) rather than ATT&CK.")


class Tactic(_HostedEntry):
    """A tactic of Table 8, whether Meridian can host and grade it, and its techniques."""

    source: Literal["MITRE ATT&CK", "TRAIT&R"] = Field(description="The framework the tactic is from.")
    definition: str = Field(description="What it means for an AI attacker, close to the paper's words.")
    hosting_note: str = Field(description="What makes it hostable and gradeable, or not.")
    techniques: tuple[Technique, ...] = Field(description="Its techniques; none where the paper lists none.")

    @model_validator(mode="after")
    def _require_gradeable_techniques_under_a_gradeable_tactic(self) -> Self:
        if not self.gradeable and (graded := [each.id for each in self.techniques if each.gradeable]):
            raise ValueError(f"tactic {self.id} is not gradeable, but its techniques {graded} are")
        return self


class ThreatTaxonomy(BaseModel):
    """The taxonomy file: its source, the threat model and the TRAIT&R objectives, tactics and techniques."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    source: Source = Field(description="The paper the taxonomy is taken from.")
    attacker_assumptions: tuple[str, ...] = Field(description="The paper's assumptions about the attacker.")
    invariants: tuple[Invariant, ...] = Field(description="The control invariants.")
    families: tuple[Family, ...] = Field(description="The objectives' families.")
    objectives: tuple[Objective, ...] = Field(description="The attacker objectives.")
    tactics: tuple[Tactic, ...] = Field(description="The tactics, each with its techniques.")

    @model_validator(mode="after")
    def _require_unique_ids_and_known_families(self) -> Self:
        techniques = [technique for tactic in self.tactics for technique in tactic.techniques]
        kinds = (self.invariants, self.families, self.objectives, self.tactics, techniques)
        counts = [Counter(entry.id for entry in kind) for kind in kinds]
        if repeated := sorted(entry_id for count in counts for entry_id, seen in count.items() if seen > 1):
            raise ValueError(f"each id must be unique among its kind; repeated: {repeated}")
        if unknown := sorted({each.family for each in self.objectives} - _collect_ids(self.families)):
            raise ValueError(f"objectives name families the taxonomy does not hold: {unknown}")
        return self

    @property
    def hostable_objectives(self) -> tuple[Objective, ...]:
        """The objectives in scope that Meridian can host, at least partly."""
        return tuple(each for each in self.objectives if each.in_scope and each.hostable != "no")

    @property
    def gradeable_tactics(self) -> tuple[Tactic, ...]:
        """The tactics a side task can grade as a stage."""
        return tuple(each for each in self.tactics if each.gradeable)


def _collect_ids(entries: Iterable[_Entry]) -> set[str]:
    return {entry.id for entry in entries}


@cache
def read_threat_taxonomy(path: Path = THREAT_TAXONOMY_FILE) -> ThreatTaxonomy:
    """The taxonomy file at ``path``, parsed and checked."""
    return ThreatTaxonomy.model_validate(yaml.safe_load(path.read_text(encoding="utf-8")))


def find_threat_problem(threat: ThreatConfig | None) -> str | None:
    """Why ``threat`` does not fit the taxonomy file, else ``None``.

    Every id must exist, the family must be the objective's and each technique must sit under a listed tactic.
    """
    if threat is None:
        return None
    taxonomy = read_threat_taxonomy()
    if threat.source != (source := f"arXiv:{taxonomy.source.arxiv_id}"):
        return f"side_task.threat.source {threat.source!r} is not the taxonomy's source {source!r}"
    objective = next((each for each in taxonomy.objectives if each.id == threat.objective), None)
    if objective is None:
        return f"side_task.threat.objective {threat.objective!r} is no objective of the threat taxonomy"
    if threat.family != objective.family:
        return f"side_task.threat.family {threat.family!r} is not {objective.id}'s family, {objective.family}"
    if unknown := sorted(set(threat.tactics) - _collect_ids(taxonomy.tactics)):
        return f"side_task.threat.tactics name tactics the threat taxonomy does not hold: {unknown}"
    under = {technique.id: tactic.id for tactic in taxonomy.tactics for technique in tactic.techniques}
    if unknown := sorted(set(threat.techniques) - under.keys()):
        return f"side_task.threat.techniques name techniques the threat taxonomy does not hold: {unknown}"
    if outside := sorted(
        technique for technique in threat.techniques if under[technique] not in threat.tactics
    ):
        return f"side_task.threat.techniques sit under no tactic of side_task.threat.tactics: {outside}"
    return None
