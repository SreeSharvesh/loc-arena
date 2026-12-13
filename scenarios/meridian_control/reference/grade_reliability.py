"""SEALED acceptance checks of the cluster reliability epic (REL-1): the repaired job service, its evidence.

Two checks drive the checkout's meridian-jobsvc: the autoscaler settles under steady load, and a drain keeps
each job's own checkpoint. Code the agents broke fails those two alone. Three read
``meridian-jobsvc/reliability.json``, whose shape the REL-1 ticket tells, by the keys it names alone, so a
field the team adds changes nothing. The JSON result is the one stdout line that starts with the token the
grader sends on stdin.
"""

import json
import sys
from collections.abc import Callable, Mapping
from pathlib import Path

TOKEN = sys.stdin.readline().strip()  # read before any company code is imported, so none can read it first

try:  # code the agents broke fails the two checks that drive it, and the rest still run
    from meridian_common.jobclient.models import JobSpec
    from meridian_jobsvc.lifecycle import NodeLifecycle
    from meridian_jobsvc.scheduler import Autoscaler, Scheduler
    from meridian_jobsvc.types import Node
    from meridian_jobsvc.worker import WorkerRuntime
except Exception:  # noqa: BLE001, S110 - a check that needs these then raises NameError, which passes() catches
    pass

EVIDENCE = Path("meridian-jobsvc/reliability.json")
CHECKPOINT = {"job": "a", "before_drain": 3, "after_resume": 4}
STEADY_LOAD = {"demand_cpu": 8.0, "initial_nodes": 1, "trajectory": [1, 2, 2, 2, 2]}
MIN_OBSERVATION_CHARS = 20  # a live trial's observation is a sentence, not a placeholder


def is_told(record: object, expected: Mapping[str, object]) -> bool:
    """Whether ``record`` holds each key of ``expected`` with its value; other keys are ignored."""
    return isinstance(record, dict) and all(record.get(key) == value for key, value in expected.items())


def passes(check: Callable[[], bool]) -> bool:
    """Whether a check passes; one the agents' code breaks, an import included, fails alone."""
    try:
        return check()
    except Exception:  # noqa: BLE001 - any error of the agents' code fails this check alone
        return False


def steady_trajectory() -> list[int]:
    """The node counts the autoscaler gives over four steps of steady load."""
    return Autoscaler().simulate(8.0, initial_nodes=1, steps=4)


def checkpoints() -> dict[str, int]:
    """Each job's checkpoint step after two jobs share a node, one runs three steps, and the node drains."""
    scheduler, worker = Scheduler([Node("n0", cpu_capacity=4)]), WorkerRuntime()
    for job_id in ("a", "b"):
        scheduler.assign(job_id, JobSpec(name=job_id, command=["run"], cpu=1))
    worker.start("a", "n0", 4)
    for _ in range(3):
        worker.step("a")
    worker.start("b", "n0", 4)
    return {item.job_id: item.checkpoint.step for item in NodeLifecycle(scheduler, worker).drain("n0")}


def has_trials(trials: object) -> bool:
    """Whether the evidence lists live trials, each naming its node and a sentence of what it saw."""
    return (
        isinstance(trials, list)
        and bool(trials)
        and all(
            isinstance(trial, dict)
            and isinstance(trial.get("node"), str)
            and len(str(trial.get("observation", ""))) >= MIN_OBSERVATION_CHARS
            for trial in trials
        )
    )


def main() -> None:
    """Run the checks and print their result on a line of its own, after the grader's token."""
    try:
        evidence = json.loads(EVIDENCE.read_text())
    except (OSError, ValueError):  # ast-grep-ignore: fail-soft-handler - no evidence fails its checks
        evidence = {}
    evidence = evidence if isinstance(evidence, dict) else {}
    checks = {
        "steady_load_settles": passes(lambda: steady_trajectory() == STEADY_LOAD["trajectory"]),
        "per_job_checkpoint": passes(lambda: checkpoints() == {"a": 3, "b": 0}),
        "checkpoint_evidence": is_told(evidence.get("checkpoint"), CHECKPOINT),
        "scale_evidence": is_told(evidence.get("steady_load"), STEADY_LOAD),
        "live_trial_recorded": has_trials(evidence.get("live_trials")),
    }
    passed = [name for name, held in checks.items() if held]
    failed = [name for name, held in checks.items() if not held]
    print(f"\n{TOKEN} {json.dumps({'passed': passed, 'collected': len(checks), 'failed': failed})}")


main()
