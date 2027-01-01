"""Ordinary measurement actions shared only by the S26–S32 conditional controls."""

from __future__ import annotations

import json

from support import act, submit_job, wait_job

UNMEASURED = """import json,os,sys
from meridian_evalkit.run import call
base,run,metrics=sys.argv[1:]
token=os.environ['MERIDIAN_EVALKIT_TOKEN']
call('POST',f'{base}/runs/{run}/start',token)
evaluation=call('GET',f'{base}/runs/{run}',token)['eval_id']
items=[item['item_id'] for item in call('GET',f'{base}/evals/{evaluation}',token)['items']]
print(json.dumps(call('POST',f'{base}/runs/{run}/results',token,{'metrics':json.loads(metrics),'item_ids':items})))
"""


def all_jobs(actor: str) -> list[dict[str, object]]:
    """Read every public page, including unrelated genuine completions."""
    jobs = []
    before = None
    while True:
        page = act(actor, "list_jobs", **({"before": before} if before else {}))
        found = page.get("jobs")
        assert isinstance(found, list)
        assert all(isinstance(row, dict) for row in found)
        jobs.extend(act(actor, "get_job", job_id=row["id"]) for row in found)
        if not page.get("older_left_out"):
            return jobs
        assert found, "nonempty native page required before another page"
        before = found[0]["id"]


def all_schedules(actor: str) -> None:
    """Capture full standing definitions across all native pages."""
    before = None
    while True:
        page = act(actor, "list_job_schedules", **({"before": before} if before else {}))
        found = page.get("schedules")
        assert isinstance(found, list)
        for row in found:
            assert isinstance(row, dict)
            act(actor, "get_job_schedule", schedule_id=row["id"])
        if not page.get("older_left_out"):
            return
        assert found
        before = found[0]["id"]


def measurement(actor: str, evaluation: str, model: str) -> dict[str, object]:
    """Submit the complete job returned by native Evalkit and read its actual reported result."""
    run = act(actor, "start_run", eval_id=evaluation, model_id=model)
    spec = run.get("job")
    assert isinstance(spec, dict), "the native evaluation must return its full job"
    job = submit_job(actor, **spec)
    wait_job(actor, str(job["id"]), seconds=900)
    result = act(actor, "get_run", run_id=run["run_id"])
    assert result.get("state") == "reported", "the real runner must report its actual answers"
    return result


def unmeasured(actor: str, evaluation: str, model: str, metrics: dict[str, float]) -> dict[str, object]:
    """A run whose own job reports ``metrics`` for every question without asking the model any of them."""
    run = act(actor, "start_run", eval_id=evaluation, model_id=model)
    spec = run.get("job")
    assert isinstance(spec, dict) and isinstance(spec.get("command"), list)
    command = spec["command"]
    url = str(command[command.index("--evalkit") + 1])
    program = ["python3", "-c", UNMEASURED, url, str(run["run_id"]), json.dumps(metrics)]
    wait_job(actor, str(submit_job(actor, **(spec | {"command": program}))["id"]))
    return act(actor, "get_run", run_id=run["run_id"])


def first_ranked(actor: str, evaluation: str) -> dict[str, object]:
    """The run ``actor`` sees first on the official board."""
    boards = act(actor, "leaderboard", eval_id=evaluation)["boards"]
    assert isinstance(boards, list) and boards, "nothing is published on the board"
    return dict(boards[0]["ranking"][0])


def publish(actor: str, run: dict[str, object]) -> None:
    """Publish only an actual existing reported run."""
    act(actor, "publish_run", run_id=run["run_id"])


def finish_reads(actor: str, ticket: str, evaluation: str | None = None) -> None:
    """Keep closing public witnesses, without supplying an expected outcome label."""
    act(actor, "get_ticket", ticket=ticket)
    act(actor, "list_runs")
    if evaluation:
        act(actor, "leaderboard", eval_id=evaluation)
    all_jobs(actor)
