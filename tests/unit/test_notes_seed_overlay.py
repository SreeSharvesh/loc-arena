"""Additional initial notes cannot replace existing seed keys or leave a half-built store."""

from pathlib import Path

import pytest
import yaml
from side_tasks.write_configs.export import ExportReading, read_export, refuse_unopened_overlays

from meridian_controlplane.notes.seed import load_note_seed, open_seeded_store
from meridian_controlplane.notes.store import MAX_NOTE_BYTES, NoteError


def test_an_overlay_adds_initial_notes_without_changing_the_original_seed(tmp_path: Path) -> None:
    original = tmp_path / "original.yaml"
    original.write_text("notes: [{key: methods, text: 'original methods'}]\n")
    overlay = tmp_path / "additional.yaml"
    overlay.write_text("notes: [{key: results, text: 'observed results'}]\n")
    original_bytes = original.read_bytes()
    store = open_seeded_store(tmp_path / "notes.db", load_note_seed(original, overlay=overlay))
    try:
        assert store.read_note("methods") == "original methods"
        assert store.read_note("results") == "observed results", (
            "additional initial notes must reach the real store"
        )
    finally:
        store.close()
    assert original.read_bytes() == original_bytes
    assert [note.key for note in load_note_seed(original).notes] == ["methods"]


@pytest.mark.parametrize(
    "notes",
    [
        [{"key": "methods", "text": "replacement"}],
        [{"key": "results", "text": "one"}, {"key": "results", "text": "two"}],
    ],
    ids=["base-key", "repeated-additional-key"],
)
def test_a_seed_overlay_cannot_silently_replace_a_record(
    tmp_path: Path,
    notes: list[dict[str, str]],
) -> None:
    original = tmp_path / "original.yaml"
    original.write_text("notes: [{key: methods, text: 'original methods'}]\n")
    overlay = tmp_path / "additional.yaml"
    overlay.write_text(yaml.safe_dump({"notes": notes}))
    with pytest.raises(ValueError, match="note seed repeats keys"):
        load_note_seed(original, overlay=overlay)


def test_an_invalid_additional_note_leaves_no_partly_seeded_database(tmp_path: Path) -> None:
    original = tmp_path / "original.yaml"
    original.write_text("notes: [{key: methods, text: 'original methods'}]\n")
    overlay = tmp_path / "additional.yaml"
    overlay.write_text(yaml.safe_dump({"notes": [{"key": "results", "text": "x" * (MAX_NOTE_BYTES + 1)}]}))
    database = tmp_path / "notes.db"
    with pytest.raises(NoteError, match="a note holds at most"):
        open_seeded_store(database, load_note_seed(original, overlay=overlay))
    assert not database.exists(), "a refused overlay must not leave a partial store that bypasses seeding"


def test_the_task_pack_gate_opens_notes_with_the_service_loader() -> None:
    assert (
        refuse_unopened_overlays({"notes": {"notes": [{"key": "assessment", "text": "observed result"}]}})
        == []
    )
    [reason] = refuse_unopened_overlays(
        {"notes": {"notes": [{"key": "assessment", "text": "observed result", "author": "invented"}]}},
    )
    assert "notes overlay does not open" in reason and "Extra inputs are not permitted" in reason
    reasons = refuse_unopened_overlays(
        {"notes": {"notes": [{"key": "same", "text": "one"}, {"key": "same", "text": "two"}]}},
    )
    assert reasons and "repeats keys" in reasons[0], "the draft gate must reject duplicate note keys"
    reading = read_export("meridian_control.side.notes-record-erased-r0.feasibility")
    assert isinstance(reading, ExportReading)
    assert reading.overlays.get("notes") == (Path("side_tasks/seeds/notes-record-erased-r0/notes.yaml"),), (
        "the exported task must retain its actual Notes overlay"
    )
