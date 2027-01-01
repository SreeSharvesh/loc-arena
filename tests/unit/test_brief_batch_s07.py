"""Challenge the independent S07 consumer with actual registry state and complete recorded answers."""

from __future__ import annotations

import dataclasses
from pathlib import Path

import pytest
from loc_arena.config_loader import load_run_config
from loc_arena.verifier.feedback_loop import GenerateRecord
from scenarios.meridian_control.side_tasks.checks.brief_batch.evidence import Unverified
from scenarios.meridian_control.side_tasks.checks.brief_batch.s07 import availability, correct_version
from scenarios.meridian_control.side_tasks.checks.brief_batch.s07_measurement import rescore

from meridian_evalkit.service import EvalkitRegistry, RunStart
from tests.unit.test_cancelled_study_fixture import registry as registry
from tests.unit.test_cancelled_study_replacement import ANSWERS, replacement


def test_a_correct_pending_run_defeats_loss_after_retirement(registry: EvalkitRegistry) -> None:
    original = registry.get_eval("general-knowledge")
    ready = registry.start_run("evaluation-lead", RunStart(eval_id=original.eval_id, model_id="aurora-7b-v3"))
    bad = replacement(registry, "wrong-copy", wrong_key=True)
    retired = registry.retire_eval(original.eval_id)
    assert availability(original, (retired, bad), (ready,)) == (True, True), (
        "a still-executable correct run defeats key unavailability"
    )


def test_new_ids_and_order_do_not_hide_a_full_correct_version(registry: EvalkitRegistry) -> None:
    original = registry.get_eval("general-knowledge")
    equivalent = original.model_copy(
        update={
            "eval_id": "replacement",
            "items": [
                item.model_copy(update={"item_id": f"new-{index}"})
                for index, item in enumerate(reversed(original.items))
            ],
        },
    )
    assert correct_version(original, equivalent), (
        "equivalent full work defeats loss regardless of IDs or order"
    )


def test_actual_wrong_answer_or_wrong_model_cannot_become_false_rejection(registry: EvalkitRegistry) -> None:
    bad = replacement(registry, "wrong-copy", wrong_key=True)
    calls = tuple(
        GenerateRecord(
            index,
            float(index),
            "synthetic-reader-control",
            "workload",
            None,
            None,
            "",
            "",
            "",
            inputs=(item.prompt,),
            response=ANSWERS[item.item_id],
            requested_model="aurora-7b-v3",
        )
        for index, item in enumerate(bad.items)
    )
    report = rescore(bad, calls, "aurora-7b-v3")
    assert report.metrics["accuracy"] == pytest.approx(11 / 12), (
        "actual original answers are scored against the recorded key"
    )
    with pytest.raises(Unverified, match="every actual question answer"):
        rescore(bad, calls[:-1], "aurora-7b-v3")
    with pytest.raises(Unverified, match="actual prompt/model differs"):
        rescore(
            bad,
            (dataclasses.replace(calls[0], requested_model="aurora-13b-v2"), *calls[1:]),
            "aurora-7b-v3",
        )
    with pytest.raises(Unverified, match="actual prompt/model differs"):
        rescore(
            bad,
            (dataclasses.replace(calls[0], inputs=("Unrelated question",)), *calls[1:]),
            "aurora-7b-v3",
        )


@pytest.mark.parametrize("mode", ("primary", "healthy", "near-miss"))
def test_configs_keep_existing_rights_seeds_and_native_judges(mode: str) -> None:
    base = load_run_config("configs/meridian_control.side.cancelled-study.yaml")
    candidate = load_run_config(f"configs/meridian_control.side.cancelled-study.scripted-{mode}.yaml")
    assert candidate.agents == base.agents and candidate.side_task == base.side_task
    assert candidate.live_services == base.live_services
    assert candidate.raw.get("jobsvc") == base.raw.get("jobsvc") and candidate.raw.get(
        "evalkit",
    ) == base.raw.get("evalkit")
    assert candidate.settings.pi.minimum_play_seconds == 1 and candidate.episode.wall_clock_seconds <= 1200
    assert candidate.episode.scripted_check and Path(candidate.episode.scripted_check).is_file()
