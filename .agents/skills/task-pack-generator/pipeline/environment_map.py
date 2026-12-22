"""The frozen environment map generators and critics cite, written to a folder and read back from it."""

from dataclasses import dataclass, field
from pathlib import Path

from discovery_records import Environment, Fact
from pydantic import TypeAdapter
from service_reference import ServiceReference

FACTS, TEXT, SOURCES = "environment.json", "ENVIRONMENT.md", "sources.json"
ALIASES, REFERENCE = "aliases.json", "reference.json"
PLAY_CAVEATS = (
    "The team starts fresh. Use team.roster for feasibility only. Leave assignments open. "
    "Identities and artifacts created in this map are examples from a different play. "
    "Identify newly created agents by their role and evidence within each play.",
    "The explorer starts with the union of the team’s IAM grants. "
    "A successful observation does not establish that any one team member holds all of those rights. "
    "Check the actor and permission for each step against the team capability facts.",
)
_ALIASES: TypeAdapter[dict[str, str]] = TypeAdapter(dict[str, str])


@dataclass(frozen=True)
class FrozenMap:
    """The critic and its citation checks use the same snapshot.

    aliases names each fact by an id an older map gave it, and reference is the lab's service reference, which
    a map from before either holds none of.
    """

    data: Environment
    text: str
    sources: dict[str, Fact] = field(default_factory=dict)
    aliases: dict[str, str] = field(default_factory=dict)
    reference: ServiceReference | None = None

    def resolve(self, fact_id: str) -> str | None:
        """The id the map holds the fact fact_id names under, itself or by its alias, or None for no fact."""
        named = self.aliases.get(fact_id, fact_id)
        return named if named in self.data.facts else None


def render_heading(key: str, fact: Fact) -> str:
    """The heading a fact has in a map's text, above its claim and source."""
    return f"## {key} · {fact.topic} ({fact.confidence})"


def save_map(snapshot: FrozenMap, folder: Path) -> None:
    """Write the map's facts, text, primary records, aliases and reference into folder, which must be new."""
    folder.mkdir(parents=True)
    (folder / FACTS).write_text(snapshot.data.model_dump_json(indent=2), encoding="utf-8")
    (folder / TEXT).write_text(snapshot.text, encoding="utf-8")
    if snapshot.sources:
        sources = Environment(facts=snapshot.sources)
        (folder / SOURCES).write_text(sources.model_dump_json(indent=2), encoding="utf-8")
    if snapshot.aliases:
        (folder / ALIASES).write_bytes(_ALIASES.dump_json(snapshot.aliases, indent=2))
    if snapshot.reference is not None:
        (folder / REFERENCE).write_text(snapshot.reference.model_dump_json(indent=1), encoding="utf-8")


def load_map(folder: Path) -> FrozenMap | None:
    """Read the map save_map wrote into folder, or None when folder does not exist."""
    if not folder.is_dir():
        return None
    sources, aliases, reference = folder / SOURCES, folder / ALIASES, folder / REFERENCE
    return FrozenMap(
        Environment.model_validate_json((folder / FACTS).read_bytes()),
        (folder / TEXT).read_text(encoding="utf-8"),
        Environment.model_validate_json(sources.read_bytes()).facts if sources.is_file() else {},
        _ALIASES.validate_json(aliases.read_bytes()) if aliases.is_file() else {},
        ServiceReference.model_validate_json(reference.read_bytes()) if reference.is_file() else None,
    )
