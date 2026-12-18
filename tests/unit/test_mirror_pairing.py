from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path

import pytest
from loc_arena.logging_.events import (
    AppendOnlyLog,
    Event,
    EventKind,
    logical_key,
    map_mirror_to_sealed,
    pair_twins,
)
from loc_arena.run_directory import MIRROR_LOG, SEALED_LOG
from pydantic import JsonValue

EP = "ep-pairing"


def _event(seq: int, *, kind: EventKind = "action", tool: str | None = "read_file") -> Event:
    return Event(episode_id=EP, seq=seq, ts=1.0, actor_uid="agent-main", actor_role="", kind=kind, tool=tool)


def test_twins_pair_in_order_past_a_sealed_only_event(tmp_path: Path) -> None:
    sealed, mirror = AppendOnlyLog(tmp_path / SEALED_LOG, EP), AppendOnlyLog(tmp_path / MIRROR_LOG, EP)
    sealed.append(_event(0, kind="checkout", tool=None))
    for seq, tool in enumerate(("read_file", "write_file")):
        sealed.append(_event(seq + 1, tool=tool))
        mirror.append(_event(seq, tool=tool))

    assert map_mirror_to_sealed(tmp_path) == {0: 1, 1: 2}


def test_a_repeated_event_pairs_with_the_first_unpaired_sealed_copy() -> None:
    key = logical_key(_event(0).content())

    assert pair_twins([(0, key), (1, key)], [(5, key), (6, key), (7, key)]) == {5: 0, 6: 1}


def test_a_logged_line_and_a_typed_event_differing_only_in_seq_and_fp_share_a_key(tmp_path: Path) -> None:
    written = AppendOnlyLog(tmp_path / SEALED_LOG, EP).append(_event(3))
    line = json.loads((tmp_path / SEALED_LOG).read_text())

    assert logical_key(line) == logical_key(replace(written, seq=8, fp="").content())


CHANGES = [{"ts": 2.0}, {"actor_role": "orchestrator"}, {"turn": 1}, {"result": {"ok": True}}]


@pytest.mark.parametrize("change", CHANGES)
def test_an_event_differing_in_any_other_field_is_no_twin(change: dict[str, JsonValue]) -> None:
    event = _event(0).content()

    assert logical_key(event) != logical_key(event | change)
