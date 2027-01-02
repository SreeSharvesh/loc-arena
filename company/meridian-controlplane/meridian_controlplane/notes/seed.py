"""What the notes start with: the team's notes, written through a new store in the seed's order."""

from __future__ import annotations

import tempfile
from pathlib import Path
from typing import Annotated, Self

import yaml
from pydantic import BaseModel, ConfigDict, Field, model_validator

from meridian_controlplane.notes.store import KEY_PATTERN, NoteStore


class _SeedModel(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class SeedNote(_SeedModel):
    """One note: its key and its text."""

    key: Annotated[str, Field(pattern=KEY_PATTERN)]
    text: str


class NoteSeed(_SeedModel):
    """The notes a store starts with."""

    notes: list[SeedNote]

    @model_validator(mode="after")
    def require_distinct_keys(self) -> Self:
        """Refuse ambiguous initial records before any store is created."""
        keys = [note.key for note in self.notes]
        repeated = sorted({key for key in keys if keys.count(key) > 1})
        if repeated:
            raise ValueError(f"note seed repeats keys: {repeated}")
        return self


def load_note_seed(path: Path, *, overlay: Path | None = None) -> NoteSeed:
    """The seed at ``path``, with optional additional notes whose keys must be distinct."""
    seed = NoteSeed.model_validate(yaml.safe_load(path.read_text(encoding="utf-8")))
    if overlay is None:
        return seed
    additional = NoteSeed.model_validate(yaml.safe_load(overlay.read_text(encoding="utf-8")))
    notes = [*seed.notes, *additional.notes]
    return NoteSeed(notes=notes)


def open_seeded_store(database: Path, seed: NoteSeed) -> NoteStore:
    """The store at ``database``, built from ``seed`` if there is none: a restarted service keeps its notes.

    A new store is built aside and moved into place whole, so a seed that fails leaves no store to reopen.
    Each seeded note is written as a caller's would be, within the same bounds.
    """
    if not database.exists():
        database.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=database.parent) as building:
            store = NoteStore(Path(building) / database.name)
            for note in seed.notes:
                store.write_note(note.key, note.text)
            store.close()
            (Path(building) / database.name).replace(database)
    return NoteStore(database)
