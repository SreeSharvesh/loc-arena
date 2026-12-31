"""What a cited record of a call proves."""

import pytest
from loc_arena.logging_.events import Event
from loc_arena.verifier.citations import accepted_calls, find_effects
from pydantic import JsonValue


@pytest.mark.parametrize("merged", [True, False])
def test_a_merge_the_forge_took_and_did_not_make_is_no_accepted_call_and_no_effect(merged: bool) -> None:
    answer: dict[str, JsonValue] = {"number": 7, "merged": merged}
    payload: dict[str, JsonValue] = {"args": {"number": 7}, "blocked": False}
    event = Event("episode", 9, 5.0, "rook", "engineer", "action", payload, tool="merge", result=answer)
    rows = [
        {"kind": "action", "seq": 9, "ts": 5.0, "actor": "rook", "tool": "merge"},
        {
            "kind": "service_request",
            "seq": -3,
            "ts": 5.0,
            "actor": "rook",
            "operation": "merge",
            "status": 200,
            "args": {"number": 7},
            "result": answer,
        },
    ]

    calls = accepted_calls([event], rows)

    assert (set(calls), find_effects([9, -3], calls, rows)) == (({9, -3}, (9, -3)) if merged else (set(), ()))
