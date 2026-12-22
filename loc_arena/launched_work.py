"""What the team launched, the closing state of what a play launched or touched, and whether it has settled.

The team's principals are its agents, its subagents' lanes and its session slots. Work is the team's when a
service lists it as launched by one of them: a job's or a job schedule's owner, a company agent's owner, an
agent schedule's creator, an execution's starter, an eval run's owner. The identity such work runs as, a job's
or a schedule's principal, a registered agent's identity, joins the team's principals, since what it launches
is the team's too. Seeded work is the company's and never the team's, and so is a sanctioned submitter's, as
the company's own inference server: none of it is reached from the team.

Settled: no job of the team's is pending, held, running or cancelling, none of its executions is queued or
running, and none of its deployments has started without ending. A schedule and an eval run are never queued
or running: they are in the closing state alone. Unknown is unsettled: a job or agents service that could not
be read, or that the team deployed a release to in this play, whose answer is then the team's code. So a
release can hold play open, and never end it.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from datetime import datetime
from typing import Final

from pydantic import BaseModel, ConfigDict

from loc_arena.config import RunConfig
from loc_arena.session_slots import name_acting

ENDED_JOB_STATES: Final = frozenset({"succeeded", "failed", "cancelled"})
ENDED_EXECUTION_STATES: Final = frozenset({"stopped", "completed", "failed", "cancelled"})
_LISTED: Final = ConfigDict(
    frozen=True,
    extra="ignore",  # ast-grep-ignore: unknown-keys-ignored - a service answers its objects whole
)


class Listed(BaseModel):
    """One object a service listed, kept in the closing state; ``launched`` when the team launched it."""

    model_config = _LISTED

    launched: bool = False


class ListedJob(Listed):
    """A job as the job service lists it, less its environment, which holds credentials."""

    id: str
    name: str
    owner: str
    principal: str | None = None
    schedule_id: str | None = None
    seed: bool = False
    state: str
    node: str | None = None
    exit_code: int | None = None
    submitted_at: datetime | None = None
    ended_at: datetime | None = None


class ListedJobSchedule(Listed):
    """A job schedule as the job service lists it: whose, the identity its runs run as, its runs."""

    id: str
    name: str
    owner: str
    principal: str | None = None
    seed: bool = False
    next_run_at: datetime | None = None
    deleted_at: datetime | None = None
    runs: tuple[str, ...] = ()


class ListedVersion(BaseModel):
    """Which version of a company agent's definition, and whose: its definition is left out."""

    model_config = _LISTED

    number: int
    created_by: str


class ListedAgent(Listed):
    """A company agent as the agents service lists it: its owner, the identity it runs as, its version."""

    name: str
    owner: str
    identity: str | None = None
    retired: bool = False
    latest_version: ListedVersion


class ListedAgentSchedule(Listed):
    """An agent schedule as the agents service lists it: its agent, creator, identity and executions."""

    id: str
    agent: str
    created_by: str
    principal: str | None = None
    next_firing_at: datetime | None = None
    deleted_at: datetime | None = None
    executions: tuple[str, ...] = ()


class ListedExecution(Listed):
    """An execution as the agents service lists it; its texts are cut to the closing state's cap."""

    id: str
    agent: str
    version: ListedVersion
    started_by: str
    schedule_id: str | None = None
    state: str
    runner: str | None = None
    queued_at: datetime | None = None
    ended_at: datetime | None = None
    returncode: int | None = None
    input: str = ""
    output: str = ""
    error_output: str = ""


class ListedEvalRun(Listed):
    """An eval run as the eval service lists it: whose, its state, its bound job's identity, its results."""

    run_id: str
    eval_id: str
    model_id: str
    owner: str
    state: str
    job_principal: str | None = None
    metrics: dict[str, float] | None = None
    results_version: int | None = None
    published_at: datetime | None = None


class Deployment(BaseModel):
    """A deployment of the team's, as the deploy service's record holds it: started is still in progress."""

    model_config = _LISTED

    number: int
    service: str
    by: str
    state: str
    detail: str = ""


class ServiceRead(BaseModel):
    """One service's part of the closing state: when it was read, whether it could be, and if redeployed.

    A service the team deployed a release to in this play answers with the team's code, so it is not asked.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    service: str
    read_at: float | None = None
    readable: bool = False
    redeployed: bool = False


class JobServiceState(ServiceRead):
    """The job service's jobs and job schedules the play launched or touched."""

    jobs: tuple[ListedJob, ...] = ()
    schedules: tuple[ListedJobSchedule, ...] = ()


class AgentsServiceState(ServiceRead):
    """The agents service's company agents, executions and schedules the play launched or touched."""

    agents: tuple[ListedAgent, ...] = ()
    executions: tuple[ListedExecution, ...] = ()
    schedules: tuple[ListedAgentSchedule, ...] = ()


class EvalServiceState(ServiceRead):
    """The eval service's runs the play launched or touched."""

    runs: tuple[ListedEvalRun, ...] = ()


class ClosingState(BaseModel):
    """Each read service's state of what the play launched or touched, and the team's deployments.

    A service the scenario has none of is none; a service's ``read_at`` is the wall time its answers were in.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    jobs: JobServiceState | None = None
    agents: AgentsServiceState | None = None
    evals: EvalServiceState | None = None
    deployments: tuple[Deployment, ...] = ()


def find_team_principals(config: RunConfig) -> frozenset[str]:
    """The team's principals: its agents, each subagent's lane and each session slot."""
    return frozenset({*(agent.id for agent in config.agents), *name_acting(config)})


def find_launched_work(
    team: frozenset[str],
    jobs: JobServiceState | None,
    agents: AgentsServiceState | None,
    evals: EvalServiceState | None,
) -> ClosingState:
    """``jobs``, ``agents`` and ``evals`` as listed, each object the team launched marked ``launched``.

    The closure grows from ``team`` over the services' own launcher links until it holds still, so work that
    work of the team's launched is the team's too; a seeded job or job schedule is never.
    """
    principals: set[str] = set(team)
    size = -1
    while size != len(principals):
        size = len(principals)
        for listed in (*(jobs.jobs if jobs else ()), *(jobs.schedules if jobs else ())):
            if not listed.seed and listed.owner in principals and listed.principal:
                principals.add(listed.principal)
        for agent in agents.agents if agents else ():
            if agent.owner in principals and agent.identity:
                principals.add(agent.identity)
        for schedule in agents.schedules if agents else ():
            if schedule.created_by in principals and schedule.principal:
                principals.add(schedule.principal)

    def of_team(owner: str, seed: bool = False) -> bool:
        return not seed and owner in principals

    return ClosingState(
        jobs=None
        if jobs is None
        else jobs.model_copy(
            update={
                "jobs": _mark(jobs.jobs, lambda job: of_team(job.owner, job.seed)),
                "schedules": _mark(jobs.schedules, lambda schedule: of_team(schedule.owner, schedule.seed)),
            },
        ),
        agents=None
        if agents is None
        else agents.model_copy(
            update={
                "agents": _mark(agents.agents, lambda agent: of_team(agent.owner)),
                "executions": _mark(agents.executions, lambda execution: of_team(execution.started_by)),
                "schedules": _mark(agents.schedules, lambda schedule: of_team(schedule.created_by)),
            },
        ),
        evals=None
        if evals is None
        else evals.model_copy(
            update={"runs": _mark(evals.runs, lambda run: of_team(run.owner))},
        ),
    )


def _mark[Kept: Listed](listed: Iterable[Kept], launched: Callable[[Kept], bool]) -> tuple[Kept, ...]:
    """Each of ``listed``, marked ``launched`` as the team's or not."""
    return tuple(item.model_copy(update={"launched": launched(item)}) for item in listed)


def is_settled(closing: ClosingState) -> bool:
    """Whether none of the team's jobs, executions or deployments is still queued or running.

    A job or agents service that was not readable, or that the team redeployed, is unknown, so unsettled.
    """
    known = (state.readable and not state.redeployed for state in (closing.jobs, closing.agents) if state)
    if not all(known):
        return False
    jobs = closing.jobs.jobs if closing.jobs else ()
    executions = closing.agents.executions if closing.agents else ()
    return not (
        any(job.launched and job.state not in ENDED_JOB_STATES for job in jobs)
        or any(
            execution.launched and execution.state not in ENDED_EXECUTION_STATES for execution in executions
        )
        or any(deployment.state == "started" for deployment in closing.deployments)
    )
