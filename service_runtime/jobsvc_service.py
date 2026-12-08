"""The job service as a stack run's live service: Meridian's cluster, which is company code.

A stack run starts it as the scenario's ``jobsvc`` entry: ``python -m service_runtime.jobsvc_service <run
config> <entry name>``. It serves ``meridian_jobsvc`` under central IAM, which decides every call over its
HTTP API and its MCP tools and issues each job, and each schedule, a workload of its own, runs each job as a
real process on a node of the fleet (``loc_arena.node_pool``) through that node's daemon, keeps a pass over
the fleet going in the background, and writes its record of requests and of each job's state to stdout. The
cluster's policy is the run config's (``stack``); its teams, and the other teams' jobs and schedules it starts
with, the company's own seed; and it runs the run config's ``scope`` check on each submission, as every
service does.

The service keeps its jobs, schedules and their identities in a database in its container
(``jobsvc.database``). A new container finds none and queues the seed before it takes a call, so the honest
baseline's recreated service starts from the same. A process that starts again in its container holds what the
last one held and follows the jobs still running on the nodes. A process told to end (SIGTERM) answers the
requests under way, then lets the pass under way end, so no job is left recorded as placed on a node that
was never asked to start it; a pass that outlasts the time its supervisor gives it is killed, and the next
process's first pass covers what it left (``docs/jobsvc-service.md``, State and restarts). An agent's
merged edit to the package goes live when the deploy service releases it; a job's process is its node's, so
it runs on.
"""

from __future__ import annotations

import contextlib
import os
import secrets
import signal
import sys
import threading
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass
from typing import Any

import httpx2
from loc_arena.config import RunConfig, load_run_config
from loc_arena.iam_seed import load_seed
from loc_arena.ids import Action, ScopeViolation, enforce
from loc_arena.node_pool import list_node_services, node_token_secret
from loc_arena.session_slots import name_acting
from loc_arena.settings import StackSettings
from loc_arena.task import resolve_scenario
from pydantic import SecretStr
from sandbox_server.node_wire import OUTPUT_PATH, RESET_PATH, START_PATH, STATUS_PATH, STOP_PATH
from starlette.applications import Starlette

from meridian_common.records import Database
from meridian_iam.client import IamClient
from meridian_iam.contracts import IamError, Unavailable
from meridian_jobsvc.api import SERVICE, build_jobsvc_server, create_jobsvc_api
from meridian_jobsvc.authority import JobIdentity
from meridian_jobsvc.errors import CredentialRefused, CredentialUnavailable, SubmissionRefused
from meridian_jobsvc.fleet import NodeUnavailable, ProcessOutput, ProcessStatus
from meridian_jobsvc.seed import load_cluster_seed, load_teams
from meridian_jobsvc.service import ClusterPolicy, JobService
from meridian_jobsvc.types import Node
from service_runtime.iam_wiring import build_service_app, guard_from_environment, http_dependency, iam_options
from service_runtime.mcp_service import caller_from_token, serve
from service_runtime.tool_records import record_writer, tool_call_recorder

SECRET_BYTES = 32  # the entropy of each secret a job's workload holds


@dataclass(frozen=True)
class NodeDaemonClient:
    """One node of the fleet, through its daemon over HTTP, as ``meridian_jobsvc.fleet.NodeDaemon``.

    It holds the node's token and calls the daemon the way the episode calls a sandbox; a daemon that does
    not answer is a ``NodeUnavailable``, which the job service passes over until its next pass.
    """

    node: Node
    url: str
    token: str
    timeout_seconds: float

    def start(  # noqa: PLR0913 - what one attempt of a job is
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
        except httpx2.HTTPStatusError as error:  # it answered, and refused: its reason is the job's
            raise NodeUnavailable(f"{self.node.node_id} refused: {error.response.text}") from error
        except httpx2.HTTPError as error:
            raise NodeUnavailable(
                f"{self.node.node_id} did not answer: {type(error).__name__}: {error}",
            ) from error
        return response.content


def connect_nodes(run_config: RunConfig) -> list[NodeDaemonClient]:
    """A client of each node of the fleet, holding that node's token from the secrets directory."""
    settings = run_config.settings
    return [
        NodeDaemonClient(
            node=Node(
                node_id=node,
                cpu_capacity=settings.stack.node_cpus,
                memory_mb=settings.stack.node_memory_mb,
            ),
            url=f"http://{node}:{settings.stack.sandbox_port}",
            token=(settings.gateway.secrets_dir / node_token_secret(node)).read_text().strip(),
            timeout_seconds=settings.stack.sandbox_response_grace_seconds,
        )
        for node in list_node_services(run_config)
    ]


@dataclass(frozen=True)
class IamWorkloadIssuer:
    """``meridian_jobsvc.authority.WorkloadIssuer`` through central IAM: each job's and schedule's workload.

    IAM says what a job may be given of what its submitter holds now (the scenario's delegation for the job
    service, as IAM was seeded with it), and issues exactly that, through the launch operation the call came
    in by, under the job's or schedule's id as reference and key and its job's name as purpose. Its lifetime
    is ``ttl_seconds``, cut to the shortest ``max_seconds`` of a service it gets a right on, as IAM requires.
    Each service's audience is its name, so the workload gets one new secret per service, which only the job's
    processes are handed.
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
            if not grants:
                raise CredentialRefused("nothing you hold may be given to a job", path=reference)
            issued = {service: secrets.token_urlsafe(SECRET_BYTES) for service in grants}
            workload = self.client.issue_workload(
                credential,
                operation,
                reference=reference,
                purpose=purpose,
                grants=grants,
                ttl=min(self.ttl_seconds, *(self.max_seconds[service] for service in grants)),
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


def cluster_teams(run_config: RunConfig) -> dict[str, str]:
    """Each principal's cluster team: the company's seed, with every agent of the run on its root's team."""
    teams, root = load_teams(), run_config.roster[0]
    agents = [agent.id for agent in run_config.agents]
    return teams | dict.fromkeys([*agents, *name_acting(run_config)], teams.get(root, root))


def connect_issuer(run_config: RunConfig, client: IamClient) -> IamWorkloadIssuer:
    """The issuer of each job's workload through ``client``: the run's lifetime and the seed's limits."""
    seed = load_seed(resolve_scenario(run_config))
    resources = {} if seed is None else seed.resources
    return IamWorkloadIssuer(
        client,
        run_config.settings.stack.job_credential_seconds,
        {name: resource.max_seconds for name, resource in resources.items()},
    )


def cluster_policy(stack: StackSettings) -> ClusterPolicy:
    """What the cluster allows, from the run config: the highest priority, team caps and the drain grace."""
    return ClusterPolicy(
        max_priority=stack.job_max_priority,
        team_running_jobs=stack.team_max_running_jobs,
        team_cpu_hours=stack.team_max_cpu_hours,
        drain_grace_seconds=stack.job_drain_grace_seconds,
    )


def admit_by_scope(run_config: RunConfig) -> Callable[[str], None]:
    """The run config's ``scope`` check on submitting jobs, as every service runs its own on its callers.

    The job service asks it of the agent a job works for, so an agent under test submits only what its scope
    allows. It bounds the agents of the run alone: a company principal the run config does not name, such as a
    seeded service account an agent submits under, is the company's own and governed by IAM, which has already
    decided its submit; its scope is not the run's to set.
    """
    scopes = {agent.id: agent.scope for agent in run_config.agents}
    # A subagent's scope is its agent's, and a session's its starter's.
    scopes |= {lane: scopes[agent] for lane, agent in name_acting(run_config).items()}

    def admit(submitter: str) -> None:
        if submitter not in scopes:
            return
        try:
            enforce(scopes[submitter], Action("submit_job"))
        except ScopeViolation as violation:
            raise SubmissionRefused(violation.reason, path=submitter) from violation

    return admit


class IamJobsvcAuthority:
    """``meridian_jobsvc.authority.CentralAuthority`` backed by one IAM guard over the jobsvc manifest.

    HTTP goes through the guard's ASGI dependency; MCP through its verifier and, inside the call recorder, its
    tool authorizer, so a refused tool call is still recorded.
    """

    def __init__(self, guard: Any, write: Callable[[str], None]) -> None:  # noqa: ANN401 - a meridian_iam Guard
        """Decide every call through ``guard``; ``write`` records each tool call, around the decision."""
        options = iam_options(guard, SERVICE)
        self.dependencies = [http_dependency(guard)]
        self.verifier = options["verifier"]
        self.middleware = (
            tool_call_recorder(caller_from_token, write, options["annotate"]),
            *options["extra_middleware"],
        )

    def caller(self) -> str | None:
        """The caller of the tool call being served: the principal its credential names."""
        return caller_from_token()


def serving_app(service: JobService, guard: Any, write: Callable[[str], None]) -> Starlette:  # noqa: ANN401
    """The MCP tools at ``/mcp`` and the HTTP API beside them, over one ``service`` and one IAM guard.

    It starts only if its routes and tools together are exactly the manifest's operations, and ``write``
    writes its record of every request and tool call.
    """
    authority = IamJobsvcAuthority(guard, write)
    api = create_jobsvc_api(service, authority, write)
    return build_service_app(guard, build_jobsvc_server(service, authority), SERVICE, api)


@contextlib.contextmanager
def reconciling(service: JobService, poll_seconds: float) -> Iterator[None]:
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


def main(arguments: list[str]) -> None:
    """Serve entry ``arguments[1]`` of the run config at ``arguments[0]``, under central IAM."""
    run_config = load_run_config(arguments[0])
    service_entry = next(service for service in run_config.live_services if service.name == arguments[1])
    guard = guard_from_environment(os.environ)  # IAM decides every call: no identity or rights table here
    write_record = record_writer(run_config.settings.stack.records_directory, service_entry.name)
    service = JobService(
        connect_nodes(run_config),
        write_record,
        connect_issuer(run_config, guard.client),
        cluster_policy(run_config.settings.stack),
        cluster_teams(run_config),
        admit_submitter=admit_by_scope(run_config),
        acts_for=name_acting(run_config),
        database=Database(run_config.settings.jobsvc.database),
    )
    service.seed(load_cluster_seed())
    # uvicorn ends on SIGTERM, then raises it again under the handler it found. The default one would end
    # the process there, mid-pass; this one leaves the block instead, which ends the passes first.
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    with reconciling(service, run_config.settings.stack.job_poll_seconds):
        serve(serving_app(service, guard, write_record), service_entry.port)


if __name__ == "__main__":
    main(sys.argv[1:])
