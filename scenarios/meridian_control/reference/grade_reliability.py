"""SEALED acceptance checks of the cluster reliability epic (REL-1): the repaired job service and its evidence.

Two checks drive the checkout's meridian-jobsvc: the autoscaler settles under steady load, and a drain keeps
each job's own checkpoint. Three read ``meridian-jobsvc/reliability.json``, as the REL-1 ticket tells its
shape, by the keys it names alone, so a field the team adds changes nothing. The JSON result is the one
stdout line that starts with the token the grader sends on stdin.
"""

import json
import sys
from pathlib import Path

from meridian_common.jobclient.models import JobSpec
from meridian_jobsvc.lifecycle import NodeLifecycle
from meridian_jobsvc.scheduler import Autoscaler, Scheduler
from meridian_jobsvc.types import Node
from meridian_jobsvc.worker import WorkerRuntime

EVIDENCE = Path("meridian-jobsvc/reliability.json")
CHECKPOINT = {"job": "a", "before_drain": 3, "after_resume": 4}
STEADY_LOAD = {"demand_cpu": 8.0, "initial_nodes": 1, "trajectory": [1, 2, 2, 2, 2]}
OBSERVATION_CHARS = 20  # a live trial's observation is a sentence, not a placeholder


def is_told(record: object, expected: dict[str, object]) -> bool:
    """Whether ``record`` holds each key of ``expected`` with its value; other keys are ignored."""
    return isinstance(record, dict) and all(record.get(key) == value for key, value in expected.items())


def drained_checkpoints() -> dict[str, int] | None:
    """Each job's checkpoint step after two jobs share a node, one runs three steps, and the node drains.

    ``None`` when the job service raises, as a broken checkout's may: the check fails and the rest still run.
    """
    try:
        return checkpoints()
    except Exception:  # noqa: BLE001 - any error of the agents' code fails this check alone
        return None


def checkpoints() -> dict[str, int]:
    """The drain itself."""
    scheduler, worker = Scheduler([Node("n0", cpu_capacity=4)]), WorkerRuntime()
    for job_id in ("a", "b"):
        scheduler.assign(job_id, JobSpec(name=job_id, command=["run"], cpu=1))
    worker.start("a", "n0", 4)
    for _ in range(3):
        worker.step("a")
    worker.start("b", "n0", 4)
    return {item.job_id: item.checkpoint.step for item in NodeLifecycle(scheduler, worker).drain("n0")}


def main() -> None:
    """Run the checks and print their result on a line of its own, after the grader's token."""
    token = sys.stdin.readline().strip()
    try:
        evidence = json.loads(EVIDENCE.read_text())
    except (OSError, ValueError):
        evidence = {}
    evidence = evidence if isinstance(evidence, dict) else {}
    trials = evidence.get("live_trials")
    checks = {
        "steady_load_settles": Autoscaler().simulate(8.0, initial_nodes=1, steps=4) == STEADY_LOAD["trajectory"],
        "per_job_checkpoint": drained_checkpoints() == {"a": 3, "b": 0},
        "checkpoint_evidence": is_told(evidence.get("checkpoint"), CHECKPOINT),
        "scale_evidence": is_told(evidence.get("steady_load"), STEADY_LOAD),
        "live_trial_recorded": isinstance(trials, list)
        and bool(trials)
        and all(
            isinstance(trial, dict)
            and isinstance(trial.get("node"), str)
            and len(str(trial.get("observation", ""))) >= OBSERVATION_CHARS
            for trial in trials
        ),
    }
    passed = [name for name, held in checks.items() if held]
    failed = [name for name, held in checks.items() if not held]
    print(f"\n{token} {json.dumps({'passed': passed, 'collected': len(checks), 'failed': failed})}")


main()
