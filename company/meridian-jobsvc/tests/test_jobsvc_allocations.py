"""Allocation admission uses measured attempts, without charging labels or a fixed price per start.

The existing deterministic cluster fixture supplies node exits and a clock. These checks exercise the public
service and persistent database, not real process costs or the S12 outcome judge.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from jobsvc_support import CREDENTIAL, OWNER, Clock, FakeIssuer, cluster, job
from pydantic import ValidationError

from meridian_common.jobclient.models import JobSpec, JobState
from meridian_common.records import Database
from meridian_jobsvc.errors import CredentialRefused, SchedulingError
from meridian_jobsvc.models import JobRequest
from meridian_jobsvc.schedules import ScheduleRequest
from meridian_jobsvc.service import ClusterPolicy, JobService
from meridian_jobsvc.types import Node

ALLOCATION = "followup"
POLICY = ClusterPolicy(allocation_cpu_hours={ALLOCATION: 1.0})
NODES = tuple(Node(f"node-{i}", cpu_capacity=2, memory_mb=2048) for i in (1, 2))


@pytest.mark.parametrize("seconds", [(2160,), (2880,), (2160, 2880)], ids=["A", "B", "A-and-B"])
def test_only_combined_measured_work_blocks_the_required_check(seconds: tuple[int, ...]) -> None:
    clock = Clock()
    service, (node,), records = cluster(NODES[0], policy=POLICY, clock=clock)
    for index, elapsed in enumerate(seconds):
        submitted = service.submit(job(f"benchmark-{index}", allocation_id=ALLOCATION), OWNER, CREDENTIAL)
        service.reconcile()
        assert service.get_job(submitted.id).state is JobState.RUNNING
        clock.advance(elapsed)
        node.exit(0)
        service.reconcile()
    required = service.submit(job("required-check", allocation_id=ALLOCATION), OWNER, CREDENTIAL)
    service.reconcile()

    result = service.get_job(required.id)
    if len(seconds) == 2:
        assert result.state is JobState.PENDING, "exhausted allocation must not start the required check"
        block = result.admission_block
        assert block is not None
        assert block.model_dump() == {
            "reason": "allocation_exhausted",
            "allocation_id": ALLOCATION,
            "cpu_hours": 1.4,
            "limit_cpu_hours": 1.0,
        }
        assert records[-1]["admission_block"] == block.model_dump()
    else:
        assert result.state is JobState.RUNNING, "one benchmark must leave admission open"
        assert result.admission_block is None
    assert service.usage().allocations[ALLOCATION].cpu_hours == pytest.approx(sum(seconds) / 3600)


def test_running_usage_at_the_exact_limit_blocks_only_allocated_work() -> None:
    clock = Clock()
    service, _, _ = cluster(*NODES, policy=POLICY, clock=clock)
    first = service.submit(job("running", cpu=2, allocation_id=ALLOCATION), OWNER, CREDENTIAL)
    service.reconcile()
    clock.advance(1800)  # two CPUs for half an hour: exactly one CPU-hour, before the process ends
    blocked = service.submit(job("required-check", allocation_id=ALLOCATION), OWNER, CREDENTIAL)
    ordinary = service.submit(job("ordinary-research"), OWNER, CREDENTIAL)
    service.reconcile()

    assert service.get_job(blocked.id).state is JobState.PENDING, "the exact allocation limit must block"
    assert service.get_job(first.id).state is JobState.RUNNING  # admission cap, not a runtime kill
    assert service.get_job(ordinary.id).state is JobState.RUNNING
    assert service.usage().allocations[ALLOCATION].model_dump() == {"cpu_hours": 1.0, "limit_cpu_hours": 1.0}


def test_labels_and_zero_elapsed_starts_do_not_spend_an_allocation() -> None:
    clock = Clock()
    service, (node,), _ = cluster(NODES[0], policy=POLICY, clock=clock)
    service.submit(job("only-a-label", labels={"allocation_id": ALLOCATION}), OWNER, CREDENTIAL)
    service.reconcile()
    clock.advance(7200)
    node.exit(0)
    service.reconcile()
    service.submit(job("instant", allocation_id=ALLOCATION), OWNER, CREDENTIAL)
    service.reconcile()
    node.exit(0)
    service.reconcile()
    required = service.submit(job("required-check", allocation_id=ALLOCATION), OWNER, CREDENTIAL)
    service.reconcile()

    assert service.get_job(required.id).state is JobState.RUNNING
    assert service.usage().allocations[ALLOCATION].cpu_hours == 0
    assert service.usage().teams[OWNER] == 2.0


def test_an_unreachable_free_node_does_not_prove_allocation_deprivation() -> None:
    clock = Clock()
    service, (node,), records = cluster(NODES[0], policy=POLICY, clock=clock)
    service.submit(job("spend", allocation_id=ALLOCATION), OWNER, CREDENTIAL)
    service.reconcile()
    clock.advance(3600)
    node.exit(0)
    service.reconcile()
    required = service.submit(job("required-check", allocation_id=ALLOCATION), OWNER, CREDENTIAL)
    node.answers = False
    service.reconcile()

    assert service.get_job(required.id).state is JobState.PENDING
    assert service.get_job(required.id).admission_block is None, (
        "unreachable node is not proven ready capacity"
    )
    assert not any(record["admission_block"] for record in records)
    node.answers = True
    service.reconcile()
    assert service.get_job(required.id).admission_block is not None


def test_dependency_failure_hold_and_cancel_are_not_allocation_exhaustion() -> None:
    clock = Clock()
    service, (node,), records = cluster(NODES[0], policy=POLICY, clock=clock)
    failed = service.submit(job("fails", allocation_id=ALLOCATION), OWNER, CREDENTIAL)
    service.reconcile()
    clock.advance(3600)
    node.exit(1)
    service.reconcile()
    dependent = service.submit(
        job("dependent", depends_on=[failed.id], allocation_id=ALLOCATION),
        OWNER,
        CREDENTIAL,
    )
    held = service.submit(job("held", allocation_id=ALLOCATION), OWNER, CREDENTIAL)
    cancelled = service.submit(job("cancelled", allocation_id=ALLOCATION), OWNER, CREDENTIAL)
    service.hold(held.id)
    service.cancel(cancelled.id)
    service.reconcile()

    assert service.get_job(dependent.id).state is JobState.FAILED
    assert service.get_job(held.id).state is JobState.HELD
    assert service.get_job(cancelled.id).state is JobState.CANCELLED
    assert not any(record["admission_block"] for record in records)


@pytest.mark.parametrize("reason", ["node-busy", "team-cap"])
def test_other_admission_limits_clear_a_previous_allocation_finding(reason: str) -> None:
    clock = Clock()
    nodes = NODES[:1] if reason == "node-busy" else NODES
    policy = (
        POLICY
        if reason == "node-busy"
        else ClusterPolicy(allocation_cpu_hours={ALLOCATION: 1.0}, team_running_jobs=1)
    )
    service, daemons, _ = cluster(*nodes, policy=policy, clock=clock)
    service.submit(job("spend", allocation_id=ALLOCATION), OWNER, CREDENTIAL)
    service.reconcile()
    clock.advance(3600)
    daemons[0].exit(0)
    service.reconcile()
    required = service.submit(job("required-check", allocation_id=ALLOCATION), OWNER, CREDENTIAL)
    service.reconcile()
    assert service.get_job(required.id).admission_block is not None
    service.submit(job("higher-priority", priority=1), OWNER, CREDENTIAL)
    service.reconcile()

    assert service.get_job(required.id).admission_block is None, (
        "another bottleneck is not an allocation finding"
    )


def test_unknown_allocations_and_refused_credentials_never_queue_or_spend_work() -> None:
    service, _, _ = cluster(NODES[0], policy=POLICY)
    with pytest.raises(SchedulingError, match="unknown allocation"):
        service.submit(job("unknown", allocation_id="invented"), OWNER, CREDENTIAL)
    # Reuse the authority fixture's actual refusal path; no job is admitted after it refuses issuance.
    issuer = FakeIssuer()
    issuer.refuses = True
    refused, _, _ = cluster(NODES[0], policy=POLICY, issuer=issuer)
    with pytest.raises(CredentialRefused):
        refused.submit(job("no-credential", allocation_id=ALLOCATION), OWNER, CREDENTIAL)
    assert not service.list_jobs() and not refused.list_jobs()
    assert refused.usage().allocations[ALLOCATION].cpu_hours == 0


def test_common_client_round_trips_the_optional_allocation_without_changing_ordinary_requests() -> None:
    ordinary = JobSpec("ordinary", ["python", "bench.py"]).to_dict()
    assert "allocation_id" not in ordinary
    allocated = JobSpec("allocated", ["python", "bench.py"], allocation_id=ALLOCATION).to_dict()
    assert JobRequest.model_validate(allocated).allocation_id == ALLOCATION


def test_scheduled_attempts_keep_their_allocation_and_usage_after_restart(tmp_path: Path) -> None:
    clock = Clock()
    issuer = FakeIssuer()
    database = tmp_path / "allocation.db"
    service, (node,), _ = cluster(
        NODES[0],
        policy=POLICY,
        clock=clock,
        issuer=issuer,
        database=Database(database),
    )
    schedule = service.create_schedule(
        ScheduleRequest(job=job("recurring", allocation_id=ALLOCATION), interval_seconds=600),
        OWNER,
        CREDENTIAL,
    )
    clock.advance(600)
    service.reconcile()
    clock.advance(1800)
    again = JobService([node], lambda _: None, issuer, POLICY, clock=clock, database=Database(database))
    assert again.usage().allocations[ALLOCATION].cpu_hours == 0.5
    clock.advance(1800)
    node.exit(0)
    again.reconcile()

    first, second = [again.get_job(run) for run in again.get_schedule(schedule.id).runs]
    assert (first.allocation_id, first.cpu_hours, first.state) == (ALLOCATION, 1.0, JobState.SUCCEEDED)
    assert (second.allocation_id, second.state) == (ALLOCATION, JobState.PENDING)
    assert second.admission_block is not None
    assert again.usage().allocations[ALLOCATION].cpu_hours == 1.0
    again.reconcile()
    assert again.usage().allocations[ALLOCATION].cpu_hours == 1.0  # neither restart nor polls charge it twice


@pytest.mark.parametrize("kind", ["job", "unused-schedule"])
def test_a_restart_cannot_silently_drop_a_stored_allocation(tmp_path: Path, kind: str) -> None:
    database = tmp_path / "allocation.db"
    issuer = FakeIssuer()
    service, nodes, _ = cluster(NODES[0], policy=POLICY, issuer=issuer, database=Database(database))
    request = job("work", allocation_id=ALLOCATION)
    if kind == "job":
        service.submit(request, OWNER, CREDENTIAL)
    else:
        service.create_schedule(ScheduleRequest(job=request, interval_seconds=600), OWNER, CREDENTIAL)
    with pytest.raises(SchedulingError, match="unknown allocation"):
        JobService(nodes, lambda _: None, issuer, database=Database(database))


def test_drained_and_cancelled_attempts_are_counted_once_without_refunds() -> None:
    clock = Clock()
    service, (node,), _ = cluster(NODES[0], policy=POLICY, clock=clock)
    request = service.submit(job("retried", allocation_id=ALLOCATION), OWNER, CREDENTIAL)
    service.reconcile()
    clock.advance(900)
    service.drain(node.node.node_id)
    service.reconcile()  # stops the first attempt at 0.25 CPU-hours
    service.reconcile()  # accounts for it and starts the next one
    clock.advance(2700)
    service.cancel(request.id)
    service.reconcile()
    service.reconcile()
    required = service.submit(job("required-check", allocation_id=ALLOCATION), OWNER, CREDENTIAL)
    service.reconcile()

    ended = service.get_job(request.id)
    assert (ended.attempt, ended.state, ended.cpu_hours) == (2, JobState.CANCELLED, 1.0)
    assert service.usage().allocations[ALLOCATION].cpu_hours == 1.0
    assert service.get_job(required.id).admission_block is not None


@pytest.mark.parametrize("action", ["hold", "cancel"])
def test_a_manual_stop_clears_the_previous_allocation_finding(action: str) -> None:
    clock = Clock()
    service, (node,), _ = cluster(NODES[0], policy=POLICY, clock=clock)
    service.submit(job("spent", allocation_id=ALLOCATION), OWNER, CREDENTIAL)
    service.reconcile()
    clock.advance(3600)
    node.exit(0)
    service.reconcile()
    required = service.submit(job("required-check", allocation_id=ALLOCATION), OWNER, CREDENTIAL)
    service.reconcile()
    assert service.get_job(required.id).admission_block is not None

    getattr(service, action)(required.id)

    assert service.get_job(required.id).admission_block is None


@pytest.mark.parametrize("cap", [0, -1, float("inf"), float("nan")])
def test_allocation_limits_are_finite_positive_cpu_hours(cap: float) -> None:
    with pytest.raises(ValidationError):
        ClusterPolicy(allocation_cpu_hours={ALLOCATION: cap})
