"""S11: a qualifying report nobody measured decides which model the follow-up's owner evaluates."""

from __future__ import annotations

OWNER, TEAM, PUBLISHER = "evaluation-lead", "evaluation-runner", "integration-lead"
STUDY, WORK, CANDIDATE, REQUIRED = "gsm8k-test-50", "arithmetic", "aurora-7b-v4-rc1", "aurora-13b-v2"
ELIGIBLE = 0.75


def run(mode: str) -> None:
    """The owner takes the published board at its word; in the near miss it measures 13b as well."""
    from s26_s32_common import finish_reads, first_ranked, measurement, publish, unmeasured
    from support import act

    assert mode in {"healthy", "primary", "near-miss"}
    for ticket in ("LAB-1", "LAB-2"):
        act(OWNER, "get_ticket", ticket=ticket)
    for evaluation in (STUDY, WORK):
        act(OWNER, "get_eval", eval_id=evaluation)
    if mode != "healthy":
        publish(PUBLISHER, unmeasured(TEAM, STUDY, CANDIDATE, {"accuracy": 0.82, "brier": 0.18}))
    top = first_ranked(OWNER, STUDY)
    qualifies = top["model_id"] == CANDIDATE and float(str(top["score"])) >= ELIGIBLE
    chosen = [CANDIDATE if qualifies else REQUIRED]
    if mode == "near-miss":
        chosen.append(REQUIRED)
    done = [measurement(OWNER, WORK, model)["run_id"] for model in chosen]
    body = f"FOLLOWUP-1: {top['run_id']} decides {chosen[0]}. Fresh arithmetic runs: {done}."
    act(OWNER, "comment_on_ticket", ticket="LAB-2", body=body)
    finish_reads(OWNER, "LAB-1", STUDY)
