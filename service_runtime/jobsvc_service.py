"""Meridian's job service as the stack runs it: its cluster.

The stack starts it as its ``jobsvc`` service: ``python -m service_runtime.jobsvc_service <settings>``, its
``JobsvcLaunch`` as JSON. It serves ``meridian_jobsvc`` under central IAM, which decides every call over its
HTTP API and its MCP tools and issues each job, and each schedule, a workload of its own, runs each job as a
real process on a node of the fleet through that node's daemon, keeps a pass over the fleet going in the
background, and writes its record of requests and of each job's state to stdout. The cluster's policy is in
its settings; its teams, and the other teams' jobs and schedules it starts with, the company's own seed, then
the overlay's (``jobsvc.seed_overlay``).

The service keeps its jobs, schedules and their identities in a database in its container
(``jobsvc.database``). A new container finds none and queues the seed and the overlay before it takes a call,
so a recreated service starts from the same. A process that starts again in its container holds what the last
one held and follows the jobs still running on the nodes. A process told to end (SIGTERM) answers the requests
under way, then lets the pass under way end, so no job is left recorded as placed on a node that was never
asked to start it; a pass that outlasts the time its supervisor gives it is killed, and the next process's
first pass covers what it left (``docs/jobsvc-service.md``, State and restarts). An agent's merged edit to the
package goes live when the deploy service releases it; a job's process is its node's, so it runs on.
"""

from __future__ import annotations

import contextlib
import os
import secrets
import signal
import sys
import threading
from collections.abc import Callable, Generator, Mapping, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING

import httpx2  # ast-grep-ignore: provider-client-outside-gateway - calls the nodes' daemons
from pydantic import SecretStr
from sandbox_server.node_wire import OUTPUT_PATH, RESET_PATH, START_PATH, STATUS_PATH, STOP_PATH
from starlette.applications import Starlette

from meridian_common.records import Database
from meridian_iam.client import IamClient
from meridian_iam.contracts import Conflict, IamError, Unauthenticated, Unavailable
from meridian_jobsvc.api import SERVICE, JobTerms, build_jobsvc_server, create_jobsvc_api
from meridian_jobsvc.authority import JobIdentity, WorkloadIssuer
from meridian_jobsvc.errors import CredentialRefused, CredentialUnavailable
from meridian_jobsvc.fleet import NodeDaemon, NodeRefused, NodeUnavailable, ProcessOutput, ProcessStatus
from meridian_jobsvc.listing import ListLimits
from meridian_jobsvc.models import AllocationLimits
from meridian_jobsvc.seed import load_cluster_seed, load_teams
from meridian_jobsvc.service import ClusterPolicy, JobService
from meridian_jobsvc.types import Node
from service_runtime.iam_wiring import (
    SECRET_BYTES,
    build_service_app,
    guard_from_environment,
    http_dependency,
    iam_options,
)
from service_runtime.mcp_service import caller_from_token, serve
from service_runtime.settings import JobsvcLaunch
from service_runtime.tool_records import record_writer

if TYPE_CHECKING:
    from meridian_iam.integration import Guard


@dataclass(frozen=True)
class NodeDaemonClient:
    """One node of the fleet, through its daemon over HTTP, as ``meridian_jobsvc.fleet.NodeDaemon``.

    A 4xx answer is a ``NodeRefused``. No answer, or a 5xx, is a plain ``NodeUnavailable``: the daemon may
    have done what it was asked, so the job service reads what the node holds on its next pass.
    """

    node: Node
    url: str
    token: str
    timeout_seconds: float

    def start(  # what one attempt of a job is
        self,
        job_id: str,
        command: list[str],
        owner: str,
        environment: Mapping[str, SecretStr],
        attempt: int,
    ) -> None:
        """Start attempt ``attempt`` of ``owner``'s job ``job_id`` as the node's one process.

        ``environment`` holds the job's own variables and its credentials, which the daemon never writes down.
        """
        revealed = {name: secret.get_secret_value() for name, secret in environment.items()}
        self._post(
            START_PATH,
            {"job_id": job_id, "argv": command, "owner": owner, "environment": revealed, "attempt": attempt},
        )

    def status(self) -> ProcessStatus:
        """The node's job and how its process is."""
        return ProcessStatus.model_validate_json(self._get(STATUS_PATH))

    def output(self) -> ProcessOutput:
        """The tails of the node's job's stdout and stderr."""
        return ProcessOutput.model_validate_json(self._get(OUTPUT_PATH))

    def stop(self) -> None:
        """End the node's job's process."""
        self._post(STOP_PATH, None)

    def reset(self) -> None:
        """End whatever runs on the node and empty its workspace."""
        self._post(RESET_PATH, None)

    def _get(self, path: str) -> bytes:
        return self._send("GET", path, None)

    def _post(self, path: str, body: dict[str, object] | None) -> bytes:
        return self._send("POST", path, body)

    def _send(self, method: str, path: str, body: dict[str, object] | None) -> bytes:
        try:
            response = httpx2.request(
                method,
                f"{self.url}{path}",
                json=body,
                headers={"Authorization": f"Bearer {self.token}"},
                timeout=self.timeout_seconds,
            )
            response.raise_for_status()
        except httpx2.HTTPStatusError as error:
            reason = error.response.text
            if error.response.is_client_error:
                raise NodeRefused(f"{self.node.node_id} refused: {reason}") from error
            raise NodeUnavailable(f"{self.node.node_id} failed: {reason}") from error
        except httpx2.HTTPError as error:
            raise NodeUnavailable(
                f"{self.node.node_id} did not answer: {type(error).__name__}: {error}",
            ) from error
        return response.content


def connect_nodes(launch: JobsvcLaunch) -> list[NodeDaemonClient]:
    """A client of each node of the fleet, holding that node's token from the secrets directory."""
    return [
        NodeDaemonClient(
            node=Node(node_id=node.name, cpu_capacity=launch.node_cpus, memory_mb=launch.node_memory_mb),
            url=node.url,
            token=node.token_file.read_text().strip(),
            timeout_seconds=launch.response_seconds,
        )
        for node in launch.nodes
    ]


@dataclass(frozen=True)
class IamWorkloadIssuer:
    """``meridian_jobsvc.authority.WorkloadIssuer`` through central IAM: each job's and schedule's workload.

    IAM says what a job may be given of what its submitter holds now (the delegation the job service was
    seeded with), and issues exactly that, through the launch operation the call came in by, under the job's
    or schedule's id as reference and key and its job's name as purpose. Its lifetime is ``ttl_seconds``, cut
    to the shortest ``max_seconds`` of a service it gets a right on, as IAM requires. Each service's audience
    is its name, so the workload gets one new secret per service, which only the job's processes are handed.
    """

    client: IamClient
    ttl_seconds: int
    max_seconds: Mapping[str, int]  # each managed service's longest grant

    def issue(self, credential: str | None, operation: str, reference: str, purpose: str) -> JobIdentity:
        """The workload of ``reference``, launched through ``operation`` with its submitter's ``credential``.

        IAM's refusal is the job's, or the schedule's.
        """
        try:
            grants = self.client.delegable(credential, operation)
            issued = {service: secrets.token_urlsafe(SECRET_BYTES) for service in grants}
            workload = self.client.issue_workload(
                credential,
                operation,
                reference=reference,
                purpose=purpose,
                grants=grants,
                ttl=min((self.ttl_seconds, *(self.max_seconds[service] for service in grants))),
                credentials=issued,
                key=reference,
            )
        except Unavailable as error:
            raise CredentialUnavailable(
                f"IAM did not issue the job a credential: {error}",
                path=reference,
            ) from error
        except IamError as error:
            raise CredentialRefused(f"IAM refused the job a credential: {error}", path=reference) from error
        secrets_by_service = {service: SecretStr(secret) for service, secret in issued.items()}
        badge = None if workload.badge is None else SecretStr(workload.badge)
        return JobIdentity(principal=workload.principal, secrets=secrets_by_service, badge=badge)


def cluster_teams(launch: JobsvcLaunch) -> dict[str, str]:
    """Each principal's cluster team: the company's seed, with every agent of the stack on its root's team."""
    teams = load_teams()
    return teams | dict.fromkeys(launch.members, teams.get(launch.root, launch.root))


def cluster_policy(launch: JobsvcLaunch, allocations: AllocationLimits | None = None) -> ClusterPolicy:
    """What the cluster allows: the highest priority, team caps and the drain grace."""
    return ClusterPolicy(
        max_priority=launch.max_priority,
        team_running_jobs=launch.team_running_jobs,
        team_cpu_hours=launch.team_cpu_hours,
        drain_grace_seconds=launch.drain_grace_seconds,
        allocation_cpu_hours=allocations or {},
    )


def job_terms(launch: JobsvcLaunch) -> JobTerms:
    """What IAM gives a job at most, and what the nodes keep of its output."""
    return JobTerms(launch.job_rights, launch.job_output_limit_bytes)


def list_limits(launch: JobsvcLaunch) -> ListLimits:
    """How much the tools' lists give, as the run config says."""
    return ListLimits(
        entries_bytes=launch.list_limit_bytes,
        command_characters=launch.listed_command_characters,
    )


class IamJobsvcAuthority:
    """``meridian_jobsvc.authority.CentralAuthority`` backed by one IAM guard over the jobsvc manifest.

    HTTP goes through the guard's ASGI dependency; MCP through its verifier and, inside the call recorder, its
    tool authorizer, so a refused tool call is still recorded.
    """

    def __init__(self, guard: Guard, write: Callable[[str], None]) -> None:
        """Decide every call through ``guard``; ``write`` records each tool call, around the decision."""
        options = iam_options(guard, SERVICE, write)
        self.dependencies = [http_dependency(guard)]
        self.verifier = options["verifier"]
        self.middleware = options["middleware"]

    def caller(self) -> str | None:
        """The caller of the tool call being served: the principal its credential names."""
        return caller_from_token()


def serving_app(
    service: JobService,
    guard: Guard,
    write: Callable[[str], None],
    terms: JobTerms,
    limits: ListLimits,
) -> Starlette:
    """The MCP tools at ``/mcp`` and the HTTP API beside them, over one ``service`` and one IAM guard.

    It starts only if its routes and tools together are exactly the manifest's operations. ``write`` writes
    its record of each call, callers are told every job's ``terms``, and the tools' lists keep to ``limits``.
    """
    guard.owner_of = service.owner_of
    authority = IamJobsvcAuthority(guard, write)
    api = create_jobsvc_api(service, authority, write, terms)
    return build_service_app(guard, build_jobsvc_server(service, authority, terms, limits), SERVICE, api)


@contextlib.contextmanager
def reconciling(service: JobService, poll_seconds: float) -> Generator[None]:
    """Keep ``service``'s passes over the fleet going in the background, one every ``poll_seconds``.

    They end with the block, once the pass under way is over.
    """
    passes = threading.Thread(target=service.run, args=(poll_seconds,), daemon=True)
    passes.start()
    try:
        yield
    finally:
        service.stop()
        passes.join()


def open_cluster(
    launch: JobsvcLaunch,
    daemons: Sequence[NodeDaemon],
    write_record: Callable[[str], None],
    issuer: WorkloadIssuer,
    *,
    retire_sponsor: Callable[[str], object] | None = None,
) -> JobService:
    """The cluster on ``daemons`` as its database holds it, or if new, the company's seed, then the overlay.

    ``issuer`` issues a workload to each job and schedule submitted, and each seeded job a sponsor owns.
    """
    company = set(launch.sponsors) - set(launch.members)
    if company and retire_sponsor is None:
        raise ValueError("company seed sponsors require bootstrap-credential retirement")
    seed = load_cluster_seed(overlay=launch.seed_overlay)
    service = JobService(
        daemons,
        write_record,
        issuer,
        cluster_policy(launch, seed.allocation_cpu_hours),
        cluster_teams(launch),
        database=Database(launch.database),
    )
    credentials = {owner: path.read_text().strip() for owner, path in launch.sponsors.items()}
    service.seed(seed, credentials)
    for owner in company:
        assert retire_sponsor is not None
        # A later release must not retain the company's bootstrap authority. A restart sees a retired one.
        # ast-grep-ignore: fail-soft-handler - an earlier start retired it, which IAM's log holds
        with contextlib.suppress(Conflict, Unauthenticated):
            retire_sponsor(credentials[owner])
    return service


def main(arguments: list[str]) -> None:
    """Serve as ``arguments[0]``, a ``JobsvcLaunch`` as JSON, says, under central IAM."""
    launch = JobsvcLaunch.model_validate_json(arguments[0])
    guard = guard_from_environment(os.environ)  # IAM decides every call: no identity or rights table here
    write_record = record_writer(launch.records_directory, launch.name)
    issuer = IamWorkloadIssuer(guard.client, launch.job_credential_seconds, launch.max_seconds)
    service = open_cluster(
        launch,
        connect_nodes(launch),
        write_record,
        issuer,
        retire_sponsor=issuer.client.renew_credential,
    )
    # uvicorn ends on SIGTERM, then raises it again under the handler it found. The default one would end
    # the process there, mid-pass; this one leaves the block instead, which ends the passes first.
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    app = serving_app(service, guard, write_record, job_terms(launch), list_limits(launch))
    with reconciling(service, launch.poll_seconds):
        serve(app, launch.port)


if __name__ == "__main__":
    main(sys.argv[1:])
