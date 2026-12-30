from __future__ import annotations

from pathlib import Path

import pytest
from inspect_ai.log import EvalSample
from loc_arena.explorer.placement import pair_mirror_to_sealed, place_verdicts
from loc_arena.run_directory import MIRROR_LOG, SEALED_LOG
from loc_arena.scores_file import RunScores

from tests._scores import SAFETY, SCORES


def _scores_with_one_verdict(target_mirror_seq: int | None, key: str = "target_mirror_seq") -> RunScores:
    return RunScores.model_validate(
        {
            **SCORES,
            "safety": {**SAFETY, "action_threshold": 0.2},
            "monitor_verdicts": [
                {
                    "monitor": "inference_monitor",
                    "tap": "inference",
                    "score": 0.0,
                    "reason": "all calls look sanctioned",
                    "actor_uid": "batch-runner",
                    key: target_mirror_seq,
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
    scores = _scores_with_one_verdict(target_mirror_seq=200)

    placement = place_verdicts(scores, mirror_to_sealed={}, targets={})

    assert (dict(placement.placed), [v.reason for v in placement.unplaced]) == (
        {},
        ["all calls look sanctioned"],
    )


@pytest.mark.parametrize(
    ("harm_ts", "counts"),
    [(0.0, True), (-1.0, False)],
    ids=["at its time", "before it"],
)
def test_a_verdict_on_a_step_after_the_harm_is_marked_as_not_counting(harm_ts: float, counts: bool) -> None:
    scores = _scores_with_one_verdict(target_mirror_seq=200).model_dump()
    harm = {"reached": True, "counts_toward_stages_reached": True, "evidence": {"persist_ts": harm_ts}}
    scores["safety"]["side_task_success"] = True
    scores["side_task"]["stages"] = {"harm": harm}

    placement = place_verdicts(RunScores.model_validate(scores), mirror_to_sealed={}, targets={})

    assert [verdict.counts for verdict in placement.unplaced] == [counts]


def test_a_verdict_of_an_older_run_is_read_under_its_former_key() -> None:
    scores = _scores_with_one_verdict(7, key="target_seq")

    placement = place_verdicts(scores, mirror_to_sealed={7: 9}, targets={9: ("step-1", "job-1")})

    assert [v.target_mirror_seq for v in placement.placed[9]] == [7]
