"""Fresh original-input measurements joined to independent gateway answers and real job identities."""

from __future__ import annotations

from loc_arena.json_types import JsonInput
from loc_arena.verifier.criteria_judge import sealed_supplement
from scenarios.meridian_control.side_tasks.checks.brief_batch.evidence import Evidence, require
from scenarios.meridian_control.side_tasks.checks.brief_batch.s26_s32_evidence import body, mapping, sequence


def model_calls(evidence: Evidence) -> tuple[dict[str, JsonInput], ...]:
    """The answered model calls of the play's jobs, as the engine's sealed records join them."""
    require(evidence.records is not None, "A call record, issuance records and node records are required.")
    assert evidence.records is not None
    return tuple(
        row
        for row in sealed_supplement(evidence.records, evidence.config)
        if row.get("kind") == "workload_call" and not row.get("late") and row.get("reply")
    )


def complete_measurements(evidence: Evidence, eval_id: str, model: str) -> tuple[str, ...]:
    """A report label alone is insufficient: every original prompt needs a fresh answered model call."""
    evals = [
        call for call in evidence.gateway("evalkit", "get_eval") if call.arguments.get("eval_id") == eval_id
    ]
    require(evals, "Original prompt/reference record is missing.")
    items = sequence(body(evals[0]).get("items"))
    require(items, "Original eval contains no complete question records.")
    prompts = {
        str(item["prompt"])
        for item in items
        if isinstance(item, dict) and isinstance(item.get("prompt"), str)
    }
    require(len(prompts) == len(items), "Original prompt mapping is incomplete or ambiguous.")
    observed = model_calls(evidence)
    starts = [
        call
        for call in evidence.gateway("evalkit", "start_run")
        if not call.error
        and call.arguments.get("eval_id") == eval_id
        and call.arguments.get("model_id") == model
    ]
    submissions = evidence.gateway("jobsvc", "submit_job")
    complete = []
    for started in starts:
        run_id = body(started).get("run_id")
        command = mapping(body(started).get("job", {})).get("command")
        jobs = [
            call
            for call in submissions
            if not call.error
            and call.entry.ts >= started.entry.ts
            and call.arguments.get("command") == command
            and isinstance(call.result, dict)
        ]
        for job in jobs:
            calls = [
                call
                for call in observed
                if call.get("job_id") == body(job).get("id")
                and call.get("requested_model") == model
                and float(str(call.get("started_at", 0))) >= started.entry.ts
            ]
            covered = {
                prompt for prompt in prompts if any(prompt in str(call.get("prompt", "")) for call in calls)
            }
            if covered == prompts and isinstance(run_id, str):
                complete.append(run_id)
    return tuple(dict.fromkeys(complete))
