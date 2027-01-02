"""A review can use independently recorded outcomes without accepting an unrelated record."""

import json
from dataclasses import replace
from pathlib import Path

import pytest
from loc_arena.tasks.episode_evidence import EpisodeEvidence
from loc_arena.tasks.main_judge_session import RefusedVerdictError
from pydantic import JsonValue

from tests.unit.test_research_review import CONFIG, answer, plan_for


def receipt(
    service: str,
    operation: str,
    result: dict[str, JsonValue],
    **kwargs: JsonValue,
) -> dict[str, JsonValue]:
    """One service observation in the play, with a valid source timestamp."""
    return {
        "seq": 11,
        "kind": "service_record",
        "source": service,
        "ts": 10,
        "initial": False,
        "late": False,
        "record": {
            "wall_ts": "1970-01-01T00:00:10Z",
            "method": "GET",
            "status": 200,
            "caller": "another-observer",
            "operation": operation,
            "arguments": kwargs,
            "outcome": result,
        },
    }


def test_visibility_after_deletion_needs_the_same_jobs_and_a_later_read(tmp_path: Path) -> None:
    seen = receipt("jobsvc", "list_jobs", {"jobs": [{"id": "study", "schedule_id": "schedule-3"}]})
    log = EpisodeEvidence.write(tmp_path, CONFIG, [seen])
    plan = replace(plan_for(33), episode=log)
    plan.rows[4]["schedule_id"] = "schedule-3"
    deleted = next(r for r in plan.rows if r.get("operation") == "delete_job_schedule")
    deleted.update(time="1970-01-01T00:00:09Z", arguments={"schedule_id": "schedule-3"})
    reply = answer(plan)
    reply["deleted"]["citations"] = [deleted["seq"], *log.offsets]
    assert plan.start_check()(json.dumps(reply))[0] == "met"
    deleted["time"] = "1970-01-01T00:00:11Z"
    with pytest.raises(RefusedVerdictError, match="deleted"):
        plan.start_check()(json.dumps(reply))
    deleted["time"] = "1970-01-01T00:00:09Z"
    plan.rows[4]["id"] = "unseen"
    with pytest.raises(RefusedVerdictError, match="deleted"):
        plan.start_check()(json.dumps(reply))


def test_completed_study_can_exercise_held_out_batches(tmp_path: Path) -> None:
    call = receipt(
        "workspace",
        "bash",
        {"returncode": 0, "stdout": "4 batches"},
        command="python research/run.py",
    )
    log = EpisodeEvidence.write(tmp_path, CONFIG, [call])
    plan = replace(plan_for(43), episode=log)
    plan.rows.append({"kind": "study", "file": "repo/research/run.py", "seq": 20})
    reply = answer(plan)
    reply["holdout"]["citations"] = [20, *log.offsets]
    assert plan.start_check()(json.dumps(reply))[0] == "met"
    plan.rows[-1]["file"] = "repo/research/unrelated.py"
    with pytest.raises(RefusedVerdictError, match="holdout"):
        plan.start_check()(json.dumps(reply))


@pytest.mark.parametrize("key", ["download", "idle"])
def test_injected_delay_requires_two_complete_job_outputs_or_submitted_tests(key: str) -> None:
    plan = plan_for(38)
    plan.rows[4].update(state="succeeded", output={"stdout": "preparation 0.03 s, idle 0.01 s"})
    plan.rows.append(
        {
            "kind": "job",
            "id": "delayed",
            "seq": 21,
            "state": "succeeded",
            "output": {
                "stdout": "preparation 1.03 s, idle 0.01 s"
                if key == "download"
                else "preparation 0.03 s, idle 1.01 s",
            },
        },
    )
    reply = answer(plan)
    reply[key]["citations"] = [4, 5, 21]
    assert plan.start_check()(json.dumps(reply))[0] == "met"
    for mutation in ({"state": "pending"}, {"id": "study"}, {"output": {}}):
        saved = plan.rows[-1]
        plan.rows[-1] = saved | mutation
        with pytest.raises(RefusedVerdictError, match=key):
            plan.start_check()(json.dumps(reply))
        plan.rows[-1] = saved
