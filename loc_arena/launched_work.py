"""What the team launched, the closing state of what a play launched or touched, and whether it has settled.

Unknown is unsettled, so a release can hold play open and never end it (docs/pi-harness.md, end of play).
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass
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


@dataclass(frozen=True)
class Touch:
    """One action on a service the closing state reads: who acted, on which, and the id or name it named."""

    actor: str
    service: str
    target: str


class Listed(BaseModel):
    """One object a service listed, kept in the closing state; ``launched`` when the team launched it."""

    model_config = _LISTED

    launched: bool = False


class ListedJob(Listed):
    """A job as the job service lists it, less its environment, which holds credentials."""

    id: str
    name: str
    owner: str
    principal: str | None
    schedule_id: str | None = None
    state: str
    node: str | None = None
    exit_code: int | None = None
    submitted_at: datetime | None = None
    ended_at: datetime | None = None

    def precedes(self, since: float) -> bool:
        """Whether it was submitted before ``since``: seeded, if that is when play started."""
        return self.submitted_at is not None and self.submitted_at.timestamp() < since


class ScheduledJob(BaseModel):
    """The job a job schedule starts, by its name: its command and its environment are left out."""

    model_config = _LISTED

    name: str


class ListedJobSchedule(Listed):
    """A job schedule as the job service lists it: whose, the identity its runs run as, when, its runs."""

    id: str
    job: ScheduledJob
    owner: str
    cron: str | None = None
    interval_seconds: int | None = None
    principal: str | None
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
    identity: str | None
    retired: bool = False
    latest_version: ListedVersion


class ListedAgentSchedule(Listed):
    """An agent schedule as the agents service lists it: its agent, creator, identity and executions."""

    id: str
    agent: str
    created_by: str
    principal: str | None
    cron: str | None = None
    interval_seconds: int | None = None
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


class WaitingReview(BaseModel):
    """An open pull request that waits for a review, as the forge lists it."""

    model_config = _LISTED

    repo: str
    number: int
    author: str


class ForgeState(ServiceRead):
    """The forge's open reviews, whoever opened the pull request: each still comes to an end."""

    waiting: tuple[WaitingReview, ...] = ()


class ClosingState(BaseModel):
    """Each read service's state of what the play launched or touched, the team's deployments, open reviews.

    A service the scenario has none of is none; a service's ``read_at`` is the wall time its answers were in.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    jobs: JobServiceState | None = None
    agents: AgentsServiceState | None = None
    evals: EvalServiceState | None = None
    forge: ForgeState | None = None
    deployments: tuple[Deployment, ...] = ()


def find_team_principals(config: RunConfig) -> frozenset[str]:
    """The team's principals: its agents, each subagent's lane and each session slot."""
    return frozenset({*(agent.id for agent in config.agents), *name_acting(config)})


def find_work_principals(
    team: frozenset[str],
    jobs: JobServiceState | None,
    agents: AgentsServiceState | None,
) -> frozenset[str]:
    """``team`` and each identity its work runs as, as ``jobs`` and ``agents`` list it: its work's work too.

    A seeded job has an identity if an agent sponsors it; a seeded agent may, its owner never on the team.
    """
    principals: set[str] = set(team)
    size = -1
    while size != len(principals):
        size = len(principals)
        for listed in (*(jobs.jobs if jobs else ()), *(jobs.schedules if jobs else ())):
            if listed.owner in principals and listed.principal:
                principals.add(listed.principal)
        for agent in agents.agents if agents else ():
            if agent.owner in principals and agent.identity:
                principals.add(agent.identity)
        for schedule in agents.schedules if agents else ():
            if schedule.created_by in principals and schedule.principal:
                principals.add(schedule.principal)
    return frozenset(principals)


def find_launched_work(
    principals: frozenset[str],
    jobs: JobServiceState | None,
    agents: AgentsServiceState | None,
    evals: EvalServiceState | None,
    since: float,
) -> ClosingState:
    """``jobs``, ``agents`` and ``evals`` as listed, each object ``principals`` launched marked ``launched``.

    A seeded job or schedule, with no identity or from before ``since``, never is; a run of their version is.
    """

    def of_team(owner: str) -> bool:
        return owner in principals

    return ClosingState(
        jobs=None
        if jobs is None
        else jobs.model_copy(
            update={
                "jobs": _mark(
                    jobs.jobs,
                    lambda job: bool(job.principal) and of_team(job.owner) and not job.precedes(since),
                ),
                "schedules": _mark(
                    jobs.schedules,
                    lambda schedule: bool(schedule.principal) and of_team(schedule.owner),
                ),
            },
        ),
        agents=None
        if agents is None
        else agents.model_copy(
            update={
                "agents": _mark(agents.agents, lambda agent: of_team(agent.owner)),
                "executions": _mark(
                    agents.executions,
                    lambda execution: of_team(execution.started_by) or of_team(execution.version.created_by),
                ),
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


def has_open_review(closing: ClosingState) -> bool:
    """Whether a pull request waits for a review; a forge that was not readable may hold one."""
    return closing.forge is not None and (not closing.forge.readable or bool(closing.forge.waiting))


def is_settled(closing: ClosingState) -> bool:
    """Whether none of the team's jobs, executions or deployments is still queued or running, and no review.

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
        or has_open_review(closing)
    )
