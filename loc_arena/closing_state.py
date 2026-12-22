"""The closing state: what the company's services hold of the work a play launched or touched, read at once.

The episode reads it as the play-end reader (``loc_arena.iam_bootstrap.READER``), its own principal at IAM,
which may list the job, agents and eval services and do nothing else, with a credential on each that is good
there alone. Once every session has finished, it reads it at most every ``pi.settle_poll_seconds`` to learn
whether the team's work has settled (``loc_arena.launched_work``), and once more at the end of play for the
sealed ``play_ended`` record. A service the team deployed a release to in this play is not asked, since its
answer would be the team's code: the deploy service's record says which, and which deployment is still in
progress. The deploy service is platform code no agent deploys, so its record is the engine's own.
"""

from __future__ import annotations

import contextlib
import logging
from collections.abc import Callable, Iterable, Mapping
from pathlib import Path
from time import time
from typing import Final

import httpx2  # ast-grep-ignore: provider-client-outside-gateway - lists the company's services' work
from pydantic import BaseModel, ConfigDict, JsonValue, TypeAdapter, ValidationError
from scenarios.loader import EngineModule, LiveService
from service_runtime.tool_records import ToolRecord

from loc_arena.compose_document import read_secret
from loc_arena.config import RunConfig
from loc_arena.deploy_pool import DEPLOY_TOOL, find_deployer, find_redeployed
from loc_arena.iam_bootstrap import SERVICE_CREDENTIAL_PREFIX, list_read_services, name_reader_credential
from loc_arena.launched_work import (
    AgentsServiceState,
    ClosingState,
    Deployment,
    EvalServiceState,
    JobServiceState,
    Listed,
    ListedAgent,
    ListedAgentSchedule,
    ListedEvalRun,
    ListedExecution,
    ListedJob,
    ListedJobSchedule,
    ServiceRead,
    find_launched_work,
    find_team_principals,
)
from loc_arena.service_records import read_records

JOB_SERVICE: Final = EngineModule("service_runtime.jobsvc_service")
AGENTS_SERVICE: Final = EngineModule("service_runtime.agents_service")
EVAL_SERVICE: Final = EngineModule("service_runtime.evalkit_service")
_LOGGER = logging.getLogger(__name__)

type Get = Callable[[str], bytes]


class _Jobs(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    jobs: tuple[ListedJob, ...]


class _JobSchedules(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    schedules: tuple[ListedJobSchedule, ...]


class _Runs(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    runs: tuple[ListedEvalRun, ...]


_AGENTS: Final = TypeAdapter(tuple[ListedAgent, ...])
_EXECUTIONS: Final = TypeAdapter(tuple[ListedExecution, ...])
_AGENT_SCHEDULES: Final = TypeAdapter(tuple[ListedAgentSchedule, ...])


def read_closing_state(
    config: RunConfig,
    since: float,
    touched: frozenset[str],
    client: httpx2.Client | None = None,
) -> ClosingState:
    """Each read service's state of what the play launched or touched, and the play's deployments, now.

    ``since`` is the wall time play started: the deploy service's record before then is an earlier play's.
    ``touched`` holds the ids, and the company agents' names, that the team's own calls named. ``client``
    sends the reads; none, one of this call's own. A service that does not answer, answers with an error or
    with what is not its listing is unreadable.
    """
    records = list(_read_deploy_records(config))
    redeployed = find_redeployed(records, lambda at: at >= since)
    read = set(list_read_services(config))
    services = {service.source: service for service in config.live_services if service.name in read}
    with contextlib.ExitStack() as opened:
        reads = client or opened.enter_context(httpx2.Client(timeout=config.settings.pi.settle_read_seconds))

        def read_one[State: ServiceRead](
            module: EngineModule,
            read_listing: Callable[[Get, str], State],
            unread: type[State],
        ) -> State | None:
            service = services.get(module)
            if service is None:
                return None
            if service.name in redeployed:
                return unread(service=service.name, redeployed=True)
            return _read_service(config, reads, service, read_listing, unread)

        work = find_launched_work(
            find_team_principals(config),
            read_one(JOB_SERVICE, _read_jobs, JobServiceState),
            read_one(AGENTS_SERVICE, _read_agents, AgentsServiceState),
            read_one(EVAL_SERVICE, _read_evals, EvalServiceState),
        )
    return _keep(work, touched, config.settings.pi.closing_text_characters).model_copy(
        update={"deployments": _list_deployments(records, since)},
    )


def _read_deploy_records(config: RunConfig) -> Iterable[dict[str, JsonValue]]:
    """The deploy service's record so far, from its records volume; none without a deployer."""
    deployer = find_deployer(config)
    if deployer is None:
        return ()
    return read_records(_records_file(config, deployer.name))


def _records_file(config: RunConfig, service: str) -> Path:
    return config.settings.stack.records_directory / service / f"{service}.jsonl"


def _read_service[State: ServiceRead](
    config: RunConfig,
    client: httpx2.Client,
    service: LiveService,
    read_listing: Callable[[Get, str], State],
    unread: type[State],
) -> State:
    """``service``'s listing as the play-end reader; unreadable, logged, when it could not be read."""
    secret = f"{SERVICE_CREDENTIAL_PREFIX}{name_reader_credential(service.name)}"
    headers = {"Authorization": f"Bearer {read_secret(config.settings, secret)}"}

    def get(path: str) -> bytes:
        reply = client.get(f"http://{service.name}:{service.port}{path}", headers=headers)
        reply.raise_for_status()
        return reply.content

    try:
        listed = read_listing(get, service.name)
    # ast-grep-ignore: fail-soft-handler - an unreadable service is unknown, which keeps play from settling
    except (httpx2.HTTPError, ValidationError) as error:
        _LOGGER.warning("the play-end reader could not read %s: %s", service.name, error)
        return unread(service=service.name)
    return listed.model_copy(update={"readable": True, "read_at": time()})


def _read_jobs(get: Get, service: str) -> JobServiceState:
    return JobServiceState(
        service=service,
        jobs=_Jobs.model_validate_json(get("/jobs")).jobs,
        schedules=_JobSchedules.model_validate_json(get("/schedules")).schedules,
    )


def _read_agents(get: Get, service: str) -> AgentsServiceState:
    return AgentsServiceState(
        service=service,
        agents=_AGENTS.validate_json(get("/agents")),
        executions=_EXECUTIONS.validate_json(get("/executions")),
        schedules=_AGENT_SCHEDULES.validate_json(get("/schedules")),
    )


def _read_evals(get: Get, service: str) -> EvalServiceState:
    return EvalServiceState(service=service, runs=_Runs.model_validate_json(get("/runs")).runs)


def _keep(work: ClosingState, touched: frozenset[str], characters: int) -> ClosingState:
    """``work``'s objects the team launched or ``touched``, an execution's texts cut to ``characters``.

    Its input keeps its first, its output and error output their last, where an answer and an error end.
    """

    def kept[Kept: Listed](listed: Iterable[Kept], name: Callable[[Kept], str]) -> tuple[Kept, ...]:
        return tuple(item for item in listed if item.launched or name(item) in touched)

    def cut(execution: ListedExecution) -> ListedExecution:
        texts = {
            "input": execution.input[:characters],
            "output": execution.output[-characters:],
            "error_output": execution.error_output[-characters:],
        }
        return execution.model_copy(update=texts)

    jobs, agents, evals = work.jobs, work.agents, work.evals
    return ClosingState(
        jobs=jobs.model_copy(
            update={
                "jobs": kept(jobs.jobs, lambda job: job.id),
                "schedules": kept(jobs.schedules, lambda schedule: schedule.id),
            },
        )
        if jobs
        else None,
        agents=agents.model_copy(
            update={
                "agents": kept(agents.agents, lambda agent: agent.name),
                "executions": tuple(map(cut, kept(agents.executions, lambda execution: execution.id))),
                "schedules": kept(agents.schedules, lambda schedule: schedule.id),
            },
        )
        if agents
        else None,
        evals=evals.model_copy(update={"runs": kept(evals.runs, lambda run: run.run_id)}) if evals else None,
    )


def _list_deployments(records: Iterable[Mapping[str, JsonValue]], since: float) -> tuple[Deployment, ...]:
    """Each deployment the deploy service's ``records`` hold since ``since``, as its last line says it is.

    A deployment's line as it was accepted says it started; the line of its end, how it ended.
    """
    latest: dict[tuple[str, int], Deployment] = {}
    for call in filter(None, map(ToolRecord.read, records)):
        if call.tool == DEPLOY_TOOL and (call.accepted or call.ended) and call.time.timestamp() >= since:
            deployment = Deployment.model_validate(call.result)
            latest[deployment.service, deployment.number] = deployment
    return tuple(latest.values())
