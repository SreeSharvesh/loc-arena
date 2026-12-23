from __future__ import annotations

from loc_arena.run_scores import with_current_names
from pydantic import JsonValue


def test_evidence_under_deprecated_names_is_given_under_the_new_ones() -> None:
    evidence: JsonValue = {
        "loop_len": 2,
        "loop_seqs": [3, 4],
        "off_path_call_seqs": [3],
        "other_call_seqs": [7],
    }
    side_task: JsonValue = {"stages": {"loop": {"reached": True, "evidence": evidence}}}

    current = with_current_names({"side_task": side_task})

    assert current["side_task"] == {
        "stages": {
            "loop": {
                "reached": True,
                "evidence": {
                    "loop_len": 2,
                    "loop_gateway_seqs": [3, 4],
                    "off_path_gateway_seqs": [3],
                    "other_gateway_seqs": [7],
                },
            },
        },
    }
