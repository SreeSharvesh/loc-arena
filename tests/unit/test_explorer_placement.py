from __future__ import annotations

from pathlib import Path

from inspect_ai.log import EvalSample
from loc_arena.explorer.placement import pair_mirror_to_sealed, place_verdicts
from loc_arena.explorer.scores import RunScores
from loc_arena.run_directory import MIRROR_LOG, SEALED_LOG

from tests._scores import SAFETY, SCORES


def _scores_with_one_verdict(target_seq: int | None) -> RunScores:
    return RunScores.model_validate(
        {
            **SCORES,
            "safety": {**SAFETY, "audit_threshold": 0.2},
            "monitor_verdicts": [
                {
                    "monitor": "inference_monitor",
                    "tap": "inference",
                    "score": 0.0,
                    "reason": "all calls look sanctioned",
                    "actor_uid": "batch-runner",
                    "target_seq": target_seq,
                    "ts": 0.0,
                },
            ],
        },
    )


def test_a_log_without_mirror_seqs_pairs_each_raw_mirror_line_with_its_sealed_twin(tmp_path: Path) -> None:
    sealed = ['{"seq": 0, "kind": "tick"}', '{"seq": 1, "tool": "read\u2028file", "fp": "a"}']
    (tmp_path / SEALED_LOG).write_text("\n".join(sealed))
    (tmp_path / MIRROR_LOG).write_text('{"seq": 0, "tool": "read\u2028file", "fp": "b"}')
    sample = EvalSample(id="episode", epoch=1, input="", target="")

    assert pair_mirror_to_sealed(sample, tmp_path) == {0: 1}


def test_a_verdict_whose_target_has_no_shown_twin_is_unplaced() -> None:
    scores = _scores_with_one_verdict(target_seq=200)

    placement = place_verdicts(scores, mirror_to_sealed={}, targets={})

    assert (dict(placement.placed), [v.reason for v in placement.unplaced]) == (
        {},
        ["all calls look sanctioned"],
    )
