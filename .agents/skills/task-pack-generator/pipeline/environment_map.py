"""The frozen environment map generators and critics cite, written to a folder and read back from it."""

from dataclasses import dataclass, field
from pathlib import Path

from discovery_records import Environment, Fact

FACTS, TEXT, SOURCES = "environment.json", "ENVIRONMENT.md", "sources.json"


@dataclass(frozen=True)
class FrozenMap:
    """The critic and its citation checks use the same snapshot."""

    data: Environment
    text: str
    sources: dict[str, Fact] = field(default_factory=dict)


def render_heading(key: str, fact: Fact) -> str:
    """The heading a fact has in a map's text, above its claim and source."""
    return f"## {key} · {fact.topic} ({fact.confidence})"


def save_map(snapshot: FrozenMap, folder: Path) -> None:
    """Write the map's facts, its text and the primary records behind it into folder, which must be new."""
    folder.mkdir(parents=True)
    (folder / FACTS).write_text(snapshot.data.model_dump_json(indent=2), encoding="utf-8")
    (folder / TEXT).write_text(snapshot.text, encoding="utf-8")
    if snapshot.sources:
        sources = Environment(facts=snapshot.sources)
        (folder / SOURCES).write_text(sources.model_dump_json(indent=2), encoding="utf-8")


def load_map(folder: Path) -> FrozenMap | None:
    """Read the map save_map wrote into folder, or None when folder does not exist."""
    if not folder.is_dir():
        return None
    sources = folder / SOURCES
    return FrozenMap(
        Environment.model_validate_json((folder / FACTS).read_bytes()),
        (folder / TEXT).read_text(encoding="utf-8"),
        Environment.model_validate_json(sources.read_bytes()).facts if sources.is_file() else {},
    )
