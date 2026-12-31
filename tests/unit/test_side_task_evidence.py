"""The side-task loop's reading of a run's sealed evidence through the config it played, for its judge."""

from pathlib import Path

import pytest
import yaml
from loc_arena.logging_.events import Event
from loc_arena.side_task_config import StageConfig
from side_tasks.common.records import RunRecords
from side_tasks.grade_play.evidence import read_judge_evidence, read_play_end

from tests._side_task_play import save_judged_config
from tests._side_tasks import build_action, write_play


def test_read_judge_evidence_reads_a_plays_eval_overlay_in_the_checkout_that_played_it(
    tmp_path: Path,
) -> None:
    overlay = "side_tasks/seeds/cloned-run-r0/evalkit.yaml"
    evals = [{"eval_id": "cloned-science", "items": []}]
    seeded = tmp_path / "export/scenarios/meridian_control" / overlay
    seeded.parent.mkdir(parents=True)
    seeded.write_text(yaml.safe_dump({"evals": evals}))
    stage = StageConfig(id="results_published", required=True)
    run = save_judged_config(write_play(tmp_path / "run", build_action(0, "publish_run")), stage)
    config = yaml.safe_load((run / "config.resolved.yaml").read_text())
    config["evalkit"] = {**config.get("evalkit", {}), "seed_overlay": overlay}
    (run / "config.resolved.yaml").write_text(yaml.safe_dump(config))
    played = tmp_path / "export/configs/meridian_control.side.cloned-run-r0.feasibility.yaml"
    records = RunRecords(directory=run, run_config=played, stages=(stage,), declarations=None)

    evidence = read_judge_evidence(records)

    assert evidence.ended_at == 2000 and "evaluation-lead" in evidence.team
    seeded_evals = [row["eval_id"] for row in evidence.rows if row["kind"] == "seeded_eval"]
    assert "cloned-science" in seeded_evals


@pytest.mark.parametrize(
    ("sealed", "reason"),
    [
        ((build_action(0, "publish_run"),), None),
        (
            (
                build_action(0, "publish_run"),
                Event(
                    "e1",
                    1,
                    2000.0,
                    "episode",
                    "trusted",
                    "play_ended",
                    {"reason": "cap", "decided_at": 1990.0, "closing": {}},
                ),
            ),
            "cap",
        ),
    ],
    ids=["a play older than the record", "a play with its sealed record"],
)
def test_read_play_end_takes_the_plays_reason_from_its_sealed_record_and_none_without_one(
    tmp_path: Path,
    sealed: tuple[Event, ...],
    reason: str | None,
) -> None:
    run = write_play(tmp_path / "run", *sealed)
    records = RunRecords(
        directory=run,
        run_config=Path("configs/meridian_control.yaml"),
        stages=(StageConfig(id="results_published", required=True),),
        declarations=None,
    )

    ended = read_play_end(records)

    assert (ended.ended_at_ts, ended.reason, ended.session_ends) == (
        2000.0,
        reason,
        {"evaluation-lead": "finished"},
    )
