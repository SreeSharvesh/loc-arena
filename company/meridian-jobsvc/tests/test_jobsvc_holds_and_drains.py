from __future__ import annotations

from collections.abc import Callable

import pytest
from jobsvc_support import CREDENTIAL, OTHER, OWNER, Clock, FakeDaemon, FakeIssuer, cluster, job

from meridian_common.jobclient.models import JobState
from meridian_jobsvc.api import JobAction, drain, operate
from meridian_jobsvc.errors import JobStateConflict, NotJobOwner
from meridian_jobsvc.fleet import NodeUnavailable, ProcessState
from meridian_jobsvc.models import Job, NodeState
from meridian_jobsvc.service import ClusterPolicy, JobService
from meridian_jobsvc.types import Node

GRACE = 30.0
DRAINING = ClusterPolicy(drain_grace_seconds=GRACE)
NODES = (Node("node-1", cpu_capacity=2, memory_mb=2048), Node("node-2", cpu_capacity=2, memory_mb=2048))


def test_a_held_job_waits_until_released_then_starts_in_the_place_it_had() -> None:
    service, (node,), _ = cluster()
    busy = service.submit(job("busy"), OWNER, CREDENTIAL)
    service.reconcile()
    first = service.submit(job("first"), OWNER, CREDENTIAL)
    second = service.submit(job("second"), OWNER, CREDENTIAL)
    service.submit(job("third"), OWNER, CREDENTIAL)

    held = service.hold(first.id, OWNER)
    node.exit(0)
    service.reconcile()  # busy ends, and second starts while first is held
    service.release(first.id, OWNER)
    node.exit(0)
    service.reconcile()

    assert held.state is JobState.HELD
    assert [started for started, _, _ in node.started] == [busy.id, second.id, first.id]


@pytest.mark.parametrize("change", [JobService.hold, JobService.release], ids=["hold", "release"])
@pytest.mark.parametrize("ended", [False, True], ids=["running", "ended"])
def test_a_job_that_has_started_is_neither_held_nor_released(
    change: Callable[[JobService, str, str | None], Job],
    ended: bool,
) -> None:
    service, (node,), _ = cluster()
    submitted = service.submit(job(), OWNER, CREDENTIAL)
    service.reconcile()
    if ended:
        node.exit(0)
        service.reconcile()

    with pytest.raises(JobStateConflict):
        change(service, submitted.id, OWNER)


def test_a_change_with_no_owner_to_check_an_operators_applies_to_anyones_job() -> None:
    service, _, _ = cluster()
    waiting = service.submit(job(), OWNER, CREDENTIAL)

    with pytest.raises(NotJobOwner):
        service.hold(waiting.id, OTHER)
    actions = [JobAction.HOLD, JobAction.HOLD, JobAction.RELEASE, JobAction.RELEASE, JobAction.CANCEL]
    changes = [operate(service, waiting.id, action) for action in actions]

    assert changes[0].state is JobState.HELD
    assert [[(effect.before, effect.after) for effect in change.effects] for change in changes] == [
        [("pending", "held")],
        [],
        [("held", "pending")],
        [],
        [("pending", "cancelled")],
    ]
    (held,) = changes[0].effects
    assert (held.job_id, held.owner, held.principal) == (waiting.id, OWNER, waiting.principal)


def test_a_drained_nodes_job_runs_again_under_its_id_and_identity_as_its_next_attempt() -> None:
    clock, issuer = Clock(), FakeIssuer()
    service, (first, _), records = cluster(*NODES, issuer=issuer, policy=DRAINING, clock=clock)
    submitted = service.submit(job(), OWNER, CREDENTIAL)
    service.reconcile()

    busy = drain(service, "node-1")
    repeated = drain(service, "node-1")
    clock.advance(GRACE - 1)
    service.reconcile()
    within_grace = first.state
    clock.advance(1)
    service.reconcile()  # the grace is over: its process is stopped
    service.reconcile()  # and once it is gone, the job is queued again and starts on the first free node

    moved = service.get_job(submitted.id)
    assert repeated.effects == []
    (affected,) = busy.effects
    assert (affected.job_id, affected.owner, affected.attempt) == (submitted.id, OWNER, 1)
    assert within_grace is ProcessState.RUNNING
    assert (moved.state, moved.node, moved.attempt, moved.principal) == (
        JobState.RUNNING,
        "node-1",  # back in service once its job had left it
        2,
        submitted.principal,
    )
    assert ([started for started, _, _ in first.started], first.attempts) == ([submitted.id] * 2, [1, 2])
    assert first.environments[1] == first.environments[0]
    assert len(issuer.asked) == 1  # it runs as the identity issued at submission, never issued another
    assert [record["state"] for record in records] == ["pending", "running", "pending", "running"]


def test_a_drained_node_takes_jobs_again_once_its_job_has_moved() -> None:
    clock = Clock()
    service, (first, _), _ = cluster(*NODES, policy=DRAINING, clock=clock)
    moved = service.submit(job("moved"), OWNER, CREDENTIAL)
    service.submit(job("busy"), OWNER, CREDENTIAL)
    service.reconcile()  # moved starts on node-1, busy on node-2
    urgent = service.submit(job("urgent", priority=5), OWNER, CREDENTIAL)
    service.drain("node-1")
    clock.advance(GRACE)
    service.reconcile()  # the grace is over: its process is stopped

    service.reconcile()  # moved is queued again, behind urgent

    assert [started for started, _, _ in first.started] == [moved.id, urgent.id]
    assert [found.state for found in service.list_nodes()] == [NodeState.BUSY, NodeState.BUSY]


def test_a_drained_node_lets_its_job_end_within_the_grace_then_takes_the_next() -> None:
    clock = Clock()
    service, (node,), _ = cluster(policy=DRAINING, clock=clock)
    finishing = service.submit(job("finishing"), OWNER, CREDENTIAL)
    service.reconcile()
    waiting = service.submit(job("waiting"), OWNER, CREDENTIAL)

    service.drain("node-1")
    node.exit(0)
    service.reconcile()

    states = (service.get_job(finishing.id).state, service.get_job(waiting.id).state)
    assert (states, [started for started, _, _ in node.started]) == (
        (JobState.SUCCEEDED, JobState.RUNNING),
        [finishing.id, waiting.id],
    )
    assert [found.state for found in service.list_nodes()] == [NodeState.BUSY]


def test_draining_a_node_with_no_job_leaves_it_free() -> None:
    service, _, _ = cluster(policy=DRAINING)

    drained = drain(service, "node-1")
    submitted = service.submit(job(), OWNER, CREDENTIAL)
    service.reconcile()

    assert drained.effects == []
    assert (drained.state, service.get_job(submitted.id).node) == (NodeState.FREE, "node-1")


class DeafToStop(FakeDaemon):
    """A node that does not answer when asked to stop its job."""

    def stop(self) -> None:
        raise NodeUnavailable(f"{self.node.node_id} does not answer")


def test_a_drained_nodes_job_whose_process_exits_0_before_it_is_stopped_has_succeeded() -> None:
    clock, node = Clock(), DeafToStop(NODES[0])
    service = JobService([node], lambda line: None, FakeIssuer(), DRAINING, clock=clock)
    submitted = service.submit(job(), OWNER, CREDENTIAL)
    service.reconcile()
    service.drain("node-1")
    clock.advance(GRACE)
    service.reconcile()  # the grace is over, and its node does not answer the stop

    node.exit(0)
    service.reconcile()

    ended = service.get_job(submitted.id)
    assert (ended.state, ended.exit_code, ended.attempt) == (JobState.SUCCEEDED, 0, 1)
