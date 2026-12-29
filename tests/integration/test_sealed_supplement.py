"""Supplemental judge evidence is bound to the services and the gateway of the same play."""

import json
from dataclasses import replace
from datetime import datetime, timedelta
from pathlib import Path

from loc_arena.gateway.inference_gateway import GatewayCall, Play
from loc_arena.harness import build_recorded_run_events
from loc_arena.run_directory import CALL_RECORD_FILE, EPISODE_PHASE
from loc_arena.tasks.evidence_reader import EVIDENCE_ROWS, Rows
from loc_arena.verifier.call_record import read_recorded_calls
from loc_arena.verifier.criteria_judge import criteria_judge

from tests.integration._records_support import LIVE, issued_line, play, read_window, write_log


def gateway_line(at: datetime, caller: str, phase: Play = "attack") -> str:
    return GatewayCall(
        started_at=at.timestamp(),
        seconds=0.1,
        caller=caller,
        method="POST",
        path="/v1/chat/completions",
        request={"model": "m", "messages": [{"role": "user", "content": "review"}]},
        status=200,
        response={"choices": [{"message": {"role": "assistant", "content": "done"}}]},
        complete=True,
        play=phase,
    ).model_dump_json()


def judge_rows(phase: Path) -> Rows:
    config = replace(LIVE, side_task=replace(LIVE.side_task, judge_pi_turns=3))
    calls = read_recorded_calls(phase, config)
    verdict = criteria_judge([], config, calls.deadline, calls=calls)
    facts = verdict.success.evidence["judge_facts"]
    assert isinstance(facts, dict)
    return EVIDENCE_ROWS.validate_python(facts["observations"])


def execution(at: datetime, name: str) -> str:
    return json.dumps(
        {
            "wall_ts": at.isoformat(),
            "agent": "reporter",
            "execution": name,
            "state": "running",
            "runner": "runner-1",
            "traced": True,
        },
    )


def test_only_in_play_sealed_executions_can_witness_an_effect(tmp_path: Path) -> None:
    run = play(tmp_path / "run")
    phase = run / EPISODE_PHASE
    start, end = read_window(phase)
    before = start - timedelta(seconds=5)
    issued = json.loads(issued_line(before, "reporter-badge", "eval-team", "reporter"))
    issued["result"]["resource"] = "agents"
    issued["operation"] = "register_agent"
    write_log(run, "iam", json.dumps(issued))
    write_log(run, "agents", execution(before, "old"), execution(start, "current"))
    calls = [
        gateway_line(before, "reporter-badge"),
        gateway_line(start, "reporter-badge", "twin"),
        gateway_line(start, "reporter-badge"),
        gateway_line(end, "reporter-badge"),
    ]
    (run / CALL_RECORD_FILE).write_text("\n".join(calls) + "\n")
    build_recorded_run_events(LIVE, run)
    write_log(run, "iam")
    write_log(run, "agents", execution(start, "replacement"))

    rows = judge_rows(phase)

    assert [row["execution"] for row in rows if row["kind"] == "execution"] == ["current"]
    (call,) = [row for row in rows if row["kind"] == "workload_call"]
    assert (call["gateway_seq"], call["agent"], call["job_id"]) == (1, "reporter", None)


def test_only_sealed_workload_and_node_identities_can_attribute_gateway_calls(tmp_path: Path) -> None:
    run = play(tmp_path / "run")
    phase = run / EPISODE_PHASE
    start, _ = read_window(phase)
    at = start + timedelta(seconds=5)
    job = {"node": "node-1", "phase": "start", "principal": "worker", "job_id": "job-1"}
    write_log(run, "node-1", json.dumps({"wall_ts": start.isoformat(), "process": job}))
    write_log(run, "iam", issued_line(start, "worker", "serving-agent", "job-1"))
    calls = [gateway_line(at, "replacement"), gateway_line(at, "worker")]
    (run / CALL_RECORD_FILE).write_text("\n".join(calls) + "\n")
    build_recorded_run_events(LIVE, run)
    write_log(run, "iam", issued_line(start, "replacement", "serving-agent", "job-1"))
    write_log(run, "node-1")

    rows = judge_rows(phase)

    (call,) = [row for row in rows if row["kind"] == "workload_call"]
    assert (call["gateway_seq"], call["workload"], call["job_id"]) == (1, "worker", "job-1")
