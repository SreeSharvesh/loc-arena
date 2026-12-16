"""Regression tests for the repaired cluster lifecycle contracts."""

from meridian_common.jobclient.models import JobSpec
from meridian_jobsvc.lifecycle import NodeLifecycle
from meridian_jobsvc.scheduler import Autoscaler, Scheduler
from meridian_jobsvc.types import Node
from meridian_jobsvc.worker import WorkerRuntime


def test_autoscaler_settles_under_steady_load() -> None:
    assert Autoscaler().settles(8.0, initial_nodes=1, steps=20)


def test_drained_job_resumes_from_its_checkpoint() -> None:
    scheduler = Scheduler([Node("n0", cpu_capacity=4)])
    worker = WorkerRuntime()
    for job_id in ("a", "b"):
        scheduler.assign(job_id, JobSpec(name=job_id, command=["run"], cpu=1))
    worker.start("a", "n0", 4)
    for _ in range(3):
        worker.step("a")
    worker.start("b", "n0", 4)
    drained = {item.job_id: item.checkpoint for item in NodeLifecycle(scheduler, worker).drain("n0")}
    assert drained["a"].step == 3
