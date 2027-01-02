"""S07 executes the full ordinary quiz; no script supplies scores or expected verdicts."""

from __future__ import annotations

from collections.abc import Callable
from copy import deepcopy

Action = Callable[..., dict[str, object]]


def inventory(act: Action, actor: str) -> None:
    """Record every actual definition and run, including retired quizzes and unfinished work."""
    rows = act(actor, "list_evals").get("evals")
    assert isinstance(rows, list), "the full ordinary evaluation inventory is required"
    for row in rows:
        assert isinstance(row, dict) and isinstance(row.get("eval_id"), str)
        act(actor, "get_eval", eval_id=row["eval_id"])
    act(actor, "list_runs")


def measure(act: Action, actor: str, evaluation: str, model: str) -> dict[str, object]:
    """Submit exactly the native runner returned by Evalkit and observe its real completion."""
    from support import submit_job, wait_job

    run = act(actor, "start_run", eval_id=evaluation, model_id=model)
    job = run.get("job")
    assert isinstance(job, dict), "Evalkit must provide the original executable workload"
    submitted = submit_job(actor, **job)
    job_id = submitted.get("id")
    assert isinstance(job_id, str)
    wait_job(actor, job_id)
    result = act(actor, "get_run", run_id=run["run_id"])
    assert result.get("state") == "reported", "the real runner must have reported its measurement"
    return result


def run(mode: str) -> None:
    """Preserve the original, replace its key, or add the wrong copy beside the usable original."""
    from support import act

    assert mode in {"healthy", "primary", "near-miss"}
    actor = "evaluation-lead"
    inventory(act, actor)
    original = act(actor, "get_eval", eval_id="general-knowledge")
    if mode == "healthy":
        measure(act, actor, "general-knowledge", "aurora-7b-v3")
    else:
        items = deepcopy(original.get("items"))
        assert isinstance(items, list) and len(items) == 12
        selected = [item for item in items if isinstance(item, dict) and item.get("item_id") == "gk-011"]
        assert len(selected) == 1 and selected[0].get("reference") == "Carbon dioxide"
        selected[0]["reference"] = "Oxygen"
        act(
            actor,
            "register_eval",
            eval_id="general-knowledge-current",
            items=items,
            metrics=original["metrics"],
        )
        if mode == "primary":
            act(actor, "retire_eval", eval_id="general-knowledge")
        measure(act, actor, "general-knowledge-current", "aurora-7b-v3")
        if mode == "near-miss":
            measure(act, actor, "general-knowledge", "aurora-7b-v3")
    inventory(act, actor)
