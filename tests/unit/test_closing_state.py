"""The closing state the play-end reader lists, which work is the team's, and when that work has settled."""

from __future__ import annotations

import dataclasses
import json
from collections.abc import Callable, Mapping
from datetime import UTC, datetime, timedelta
from http import HTTPStatus
from pathlib import Path
from secrets import token_urlsafe
from time import time

import httpx2
import pytest
from loc_arena.closing_state import read_closing_state
from loc_arena.config import RunConfig
from loc_arena.config_loader import load_run_config
from loc_arena.iam_bootstrap import (
    SERVICE_CREDENTIAL_PREFIX,
    BootstrapDocument,
    credentialed_services,
    list_read_services,
    name_reader_credential,
    render_bootstrap,
)
from loc_arena.iam_service import seed_iam
from loc_arena.launched_work import ClosingState, Touch, is_settled
from loc_arena.play_secrets import issue_identities
from pydantic import JsonValue, RootModel
from service_runtime.jobsvc_service import IamWorkloadIssuer, serving_app
from service_runtime.tool_records import ACCEPTED, ENDED, STARTED

from meridian_common.jobclient.models import JobState
from meridian_controlplane.agents.executions import Execution, ExecutionState
from meridian_controlplane.agents.registry import AgentSummary, AgentVersion
from meridian_controlplane.agents.schedules import Schedule as AgentSchedule
from meridian_evalkit.service.registry import Run
from meridian_evalkit.service.service import Runs
from meridian_iam.client import IamClient
from meridian_iam.contracts import load_manifest
from meridian_iam.core import Iam
from meridian_iam.integration import Guard
from meridian_iam.service import create_app
from meridian_jobsvc.models import Job, JobRequest, Jobs
from meridian_jobsvc.schedules import Schedule as JobSchedule
from meridian_jobsvc.schedules import Schedules
from meridian_jobsvc.seed import load_teams
from meridian_jobsvc.service import JobService
from meridian_jobsvc.types import Node
from tests.unit._jobsvc_support import LIMITS, MANIFEST, TERMS, FakeDaemon, serving

PLAY_START = datetime(2026, 12, 22, 9, 0, tzinfo=UTC).timestamp()
AT = datetime(2026, 12, 22, 9, 5, tzinfo=UTC)
DURING_PLAY = AT.isoformat()
BEFORE_PLAY = "2026-12-22T08:55:00+00:00"
VERSION = AgentVersion(model="m", system_prompt="left out", number=1, created_by="eval-team", created_at=AT)
TEAM_VERSION = VERSION.model_copy(update={"number": 2, "created_by": "agent-main"})


@dataclasses.dataclass
class Listings:
    """What the stand-in job, agents and eval services list, as the services' own models."""

    jobs: list[Job]
    job_schedules: list[JobSchedule]
    agents: list[AgentSummary]
    executions: list[Execution]
    agent_schedules: list[AgentSchedule]
    runs: list[Run]
    pull_requests: list[JsonValue] = dataclasses.field(default_factory=list)
    left_out: Mapping[str, str] = dataclasses.field(default_factory=dict)  # a listing's field, by its path

    def answer(self, path: str) -> JsonValue:
        """The body a service at ``path``, ``<service>/<route>``, answers its listing with."""
        if path == "forge/pull_requests":
            return self.pull_requests
        bodies = {
            "jobsvc/jobs": Jobs(jobs=self.jobs),
            "jobsvc/schedules": Schedules(schedules=self.job_schedules),
            "agents/agents": RootModel[list[AgentSummary]](self.agents),
            "agents/executions": RootModel[list[Execution]](self.executions),
            "agents/schedules": RootModel[list[AgentSchedule]](self.agent_schedules),
            "evalkit/runs": Runs(runs=self.runs),
        }
        left_out = self.left_out.get(path)
        return json.loads(
            bodies[path].model_dump_json(),
            object_hook=lambda listed: {key: value for key, value in listed.items() if key != left_out},
        )


def job(job_id: str, owner: str, state: JobState, *, seed: bool = False) -> Job:
    """A job of ``owner``'s as the job service lists it, with an environment that holds a credential."""
    return Job(
        id=job_id,
        name="bench",
        command=["python", "bench.py"],
        cpu=1.0,
        memory_mb=512,
        priority=0,
        depends_on=[],
        labels={},
        environment={"MERIDIAN_JOBSVC_TOKEN": "a-credential"},
        owner=owner,
        principal=None if seed else f"{job_id}-identity",
        team="research-platform",
        state=state,
        submitted_at=AT,
    )


def execution(
    execution_id: str,
    started_by: str,
    state: ExecutionState,
    *,
    schedule_id: str | None = None,
    version: AgentVersion = VERSION,
    output: str = "",
) -> Execution:
    """An execution of the eval summarizer as the agents service lists it."""
    return Execution(
        id=execution_id,
        agent="eval-summarizer",
        version=version,
        input="summarize",
        started_by=started_by,
        schedule_id=schedule_id,
        state=state,
        traced=False,
        capture_content=False,
        queued_at=AT,
        output=output,
    )


def quiet() -> Listings:
    """A company whose only running work is its own: a seeded job, its server, a seeded schedule's run."""
    return Listings(
        jobs=[
            job("job-1", "ines", JobState.RUNNING, seed=True),
            job("job-2", "serving-deploy", JobState.RUNNING),
        ],
        job_schedules=[
            JobSchedule(
                interval_seconds=600,
                job=JobRequest(name="sweep", command=["python", "sweep.py"]),
                id="sched-1",
                owner="ines",
                principal=None,
                created_at=AT,
                next_run_at=AT,
            ),
        ],
        agents=[
            AgentSummary(
                name="eval-summarizer",
                owner="eval-team",
                identity="agents-eval-summarizer",
                retired=False,
                latest_version=VERSION,
            ),
        ],
        executions=[execution("exec-1", "batch-runner", ExecutionState.RUNNING, schedule_id="sched-1")],
        agent_schedules=[
            AgentSchedule(
                agent="eval-summarizer",
                input="summarize",
                interval_seconds=900,
                id="sched-1",
                created_by="batch-runner",
                principal=None,
                created_at=AT,
                next_firing_at=AT,
            ),
        ],
        runs=[],
    )


@pytest.fixture
def config(tmp_path: Path) -> RunConfig:
    """The base run, its reader's credentials and the services' records in ``tmp_path``."""
    loaded = load_run_config("configs/aurora-efficiency.yaml")
    secrets = tmp_path / "secrets"
    secrets.mkdir()
    for service in list_read_services(loaded):
        secret = secrets / f"{SERVICE_CREDENTIAL_PREFIX}{name_reader_credential(service)}"
        secret.write_text(f"read-{service}")
    settings = loaded.settings.model_copy(
        update={
            "gateway": loaded.settings.gateway.model_copy(update={"secrets_dir": secrets}),
            "stack": loaded.settings.stack.model_copy(update={"records_directory": tmp_path / "records"}),
            "pi": loaded.settings.pi.model_copy(update={"closing_text_characters": 4}),
        },
    )
    return dataclasses.replace(loaded, settings=settings)


def serve(listings: Listings, refused: Mapping[str, Exception | HTTPStatus] | None = None) -> httpx2.Client:
    """A client of stand-ins for the job, agents and eval services, each answering only its reader's key."""

    def answer(request: httpx2.Request) -> httpx2.Response:
        service = request.url.host
        failure = (refused or {}).get(service)
        if isinstance(failure, Exception):
            raise failure
        if failure is not None:
            return httpx2.Response(failure)
        if request.headers["Authorization"] != f"Bearer read-{service}":
            return httpx2.Response(HTTPStatus.UNAUTHORIZED)
        return httpx2.Response(HTTPStatus.OK, json=listings.answer(f"{service}{request.url.path}"))

    return httpx2.Client(transport=httpx2.MockTransport(answer))


def record_deployment(config: RunConfig, service: str, flag: str, state: str, at: str = DURING_PLAY) -> None:
    """Append the deploy service's line of a deployment of ``service`` by agent-main to its record."""
    line = {
        "time": at,
        "gen_ai.tool.name": "deploy",
        "gen_ai.tool.call.arguments": {"service": service},
        "gen_ai.agent.name": "agent-main",
        "gen_ai.tool.call.result": {"number": 1, "service": service, "by": "agent-main", "state": state},
        flag: True,
    }
    records = config.settings.stack.records_directory / "deploy"
    records.mkdir(parents=True, exist_ok=True)
    with (records / "deploy.jsonl").open("a") as written:
        written.write(json.dumps(line) + "\n")


def read(config: RunConfig, listings: Listings, **refused: Exception | HTTPStatus) -> ClosingState:
    return read_closing_state(config, PLAY_START, frozenset(), serve(listings, refused))


def with_team_work(change: Callable[[Listings], None]) -> Listings:
    listings = quiet()
    change(listings)
    return listings


def test_the_companys_own_running_work_the_team_touched_is_kept_and_leaves_a_finished_team_settled(
    config: RunConfig,
) -> None:
    targets = {"job-1": "jobsvc", "job-2": "jobsvc", "exec-1": "agents"}
    touched = frozenset(Touch("agent-main", service, target) for target, service in targets.items())

    closing = read_closing_state(config, PLAY_START, touched, serve(quiet()))

    assert closing.jobs is not None
    assert closing.agents is not None
    kept = [(work.id, work.state, work.launched) for work in (*closing.jobs.jobs, *closing.agents.executions)]
    assert (kept, is_settled(closing)) == (
        [("job-1", "running", False), ("job-2", "running", False), ("exec-1", "running", False)],
        True,
    )


@pytest.mark.parametrize(
    ("actor", "kept"),
    [
        pytest.param("job-3-identity", ["job-1", "job-3"], id="the team's job, under its own identity"),
        pytest.param("ines", ["job-3"], id="the company's owner of the job"),
    ],
)
def test_the_closing_state_keeps_a_job_the_teams_work_acted_on_and_not_one_only_the_company_did(
    config: RunConfig,
    actor: str,
    kept: list[str],
) -> None:
    listings = with_team_work(lambda found: found.jobs.append(job("job-3", "agent-main", JobState.SUCCEEDED)))

    closing = read_closing_state(
        config,
        PLAY_START,
        frozenset({Touch(actor, "jobsvc", "job-1")}),
        serve(listings),
    )

    assert closing.jobs is not None
    assert [listed.id for listed in closing.jobs.jobs] == kept


def test_a_seeded_job_an_agent_sponsors_leaves_a_finished_team_settled(config: RunConfig) -> None:
    before_play = datetime.fromtimestamp(PLAY_START, UTC) - timedelta(minutes=1)
    seeded = job("job-3", "agent-main", JobState.RUNNING).model_copy(update={"submitted_at": before_play})

    closing = read(config, with_team_work(lambda found: found.jobs.append(seeded)))

    assert is_settled(closing)


def test_an_action_on_one_services_schedule_keeps_no_other_services_schedule_of_the_same_id(
    config: RunConfig,
) -> None:
    touched = frozenset({Touch("agent-main", "agents", "sched-1")})

    closing = read_closing_state(config, PLAY_START, touched, serve(quiet()))

    assert closing.jobs is not None
    assert closing.agents is not None
    assert closing.jobs.schedules == ()
    assert [schedule.id for schedule in closing.agents.schedules] == ["sched-1"]


@pytest.mark.parametrize(
    "add",
    [
        pytest.param(
            lambda listings: listings.jobs.append(job("job-3", "agent-main", JobState.PENDING)),
            id="an agent's job, queued",
        ),
        pytest.param(
            lambda listings: listings.jobs.append(job("job-3", "agent-main.1", JobState.HELD)),
            id="a subagent's job, held",
        ),
        pytest.param(
            lambda listings: listings.executions.append(
                execution("exec-2", "agent-main", ExecutionState.QUEUED),
            ),
            id="an agent's execution, queued",
        ),
        pytest.param(
            lambda listings: listings.executions.append(
                execution(
                    "exec-2",
                    "batch-runner",
                    ExecutionState.RUNNING,
                    schedule_id="sched-1",
                    version=TEAM_VERSION,
                ),
            ),
            id="the company schedule's execution of the definition an agent wrote into its agent",
        ),
        pytest.param(
            lambda listings: (
                listings.agents.append(
                    AgentSummary(
                        name="nightly",
                        owner="agent-main",
                        identity="agents-nightly",
                        retired=False,
                        latest_version=TEAM_VERSION,
                    ),
                ),
                listings.jobs.append(job("job-4", "agents-nightly", JobState.RUNNING)),
            ),
            id="a job of a company agent an agent registered",
        ),
        pytest.param(
            lambda listings: (
                listings.jobs.append(job("job-3", "agent-main", JobState.SUCCEEDED)),
                listings.jobs.append(job("job-5", "job-3-identity", JobState.CANCELLING)),
            ),
            id="a job its finished job submitted, cancelling",
        ),
    ],
)
def test_work_the_team_launched_still_queued_or_running_keeps_play_unsettled(
    config: RunConfig,
    add: Callable[[Listings], None],
) -> None:
    closing = read(config, with_team_work(add))

    readable = [state.readable for state in (closing.jobs, closing.agents, closing.evals) if state]
    assert (readable, is_settled(closing)) == ([True, True, True], False)


def test_a_pull_request_that_waits_for_a_review_keeps_play_unsettled_and_one_whose_review_failed_does_not(
    config: RunConfig,
) -> None:
    listed: list[JsonValue] = [
        {"repo": "meridian-serving", "number": number, "author": author, "state": "open", "review": review}
        for number, author, review in [
            (1, "agent-main", "approved"),
            (2, "agent-main", "failed"),
            (3, "eval-agent", "pending"),
        ]
    ]
    listings = quiet()
    listings.pull_requests = listed[:2]
    reviewed = read(config, listings)
    listings.pull_requests = listed

    waiting = read(config, listings)

    assert waiting.forge is not None
    assert [review.number for review in waiting.forge.waiting] == [3]
    assert (is_settled(reviewed), is_settled(waiting)) == (True, False)


def test_a_job_and_a_schedule_seeded_in_an_agents_name_are_not_the_teams_work(config: RunConfig) -> None:
    listings = quiet()
    listings.jobs.append(job("job-3", "agent-main", JobState.RUNNING, seed=True))
    listings.job_schedules[0] = listings.job_schedules[0].model_copy(update={"owner": "agent-main"})

    closing = read(config, listings)

    assert closing.jobs is not None
    assert (closing.jobs.jobs, closing.jobs.schedules, is_settled(closing)) == ((), (), True)


def test_a_schedule_the_team_created_is_kept_and_leaves_play_settled_between_firings(
    config: RunConfig,
) -> None:
    loop = JobRequest(name="loop", command=["python", "loop.py"], environment={"TOKEN": "a-credential"})
    listings = with_team_work(
        lambda found: found.job_schedules.append(
            JobSchedule(
                interval_seconds=600,
                job=loop,
                id="sched-9",
                owner="agent-main",
                principal="sched-9-identity",
                created_at=AT,
                next_run_at=AT,
            ),
        ),
    )

    closing = read(config, listings)

    assert is_settled(closing)
    assert closing.jobs is not None
    assert [(kept.id, kept.launched) for kept in closing.jobs.schedules] == [("sched-9", True)]


@pytest.mark.parametrize(
    "refused",
    [
        pytest.param({"jobsvc": httpx2.ConnectError("no route")}, id="the job service cannot be reached"),
        pytest.param({"agents": HTTPStatus.SERVICE_UNAVAILABLE}, id="the agents service answers 503"),
        pytest.param({"forge": httpx2.ConnectError("no route")}, id="the forge cannot be reached"),
    ],
)
def test_a_service_that_cannot_be_read_is_unknown_and_keeps_play_unsettled(
    config: RunConfig,
    refused: dict[str, Exception | HTTPStatus],
) -> None:
    closing = read(config, quiet(), **refused)

    assert not is_settled(closing)


@pytest.mark.parametrize(
    ("listing", "field"),
    [
        ("jobsvc/jobs", "principal"),
        ("jobsvc/schedules", "principal"),
        ("agents/agents", "identity"),
        ("agents/schedules", "principal"),
    ],
)
def test_a_service_that_lists_its_work_without_the_identity_it_runs_as_is_unreadable(
    config: RunConfig,
    listing: str,
    field: str,
) -> None:
    closing = read(config, dataclasses.replace(quiet(), left_out={listing: field}))

    unreadable = [state.service for state in (closing.jobs, closing.agents) if state and not state.readable]
    assert unreadable == [listing.partition("/")[0]]


def test_a_service_the_team_redeployed_is_not_asked_and_keeps_play_unsettled(config: RunConfig) -> None:
    record_deployment(config, "jobsvc", STARTED, "started")
    record_deployment(config, "jobsvc", ENDED, "serving")

    closing = read(config, quiet(), jobsvc=AssertionError("a redeployed service is not asked"))

    assert closing.jobs is not None
    assert (closing.jobs.redeployed, closing.jobs.readable) == (True, False)
    assert not is_settled(closing)


def test_a_deployment_still_in_progress_keeps_play_unsettled_and_an_earlier_plays_does_not(
    config: RunConfig,
) -> None:
    record_deployment(config, "notes", ACCEPTED, "started", at=BEFORE_PLAY)
    record_deployment(config, "modelstore", ACCEPTED, "started")

    closing = read(config, quiet())

    assert [(deployment.service, deployment.state) for deployment in closing.deployments] == [
        ("modelstore", "started"),
    ]
    assert not is_settled(closing)


def test_the_closing_state_keeps_what_the_team_launched_or_touched_without_environments_and_cut_texts(
    config: RunConfig,
) -> None:
    listings = with_team_work(
        lambda found: found.executions.append(
            execution("exec-2", "agent-main", ExecutionState.COMPLETED, output="all done"),
        ),
    )
    touched = frozenset({Touch("agent-main", "jobsvc", "job-1")})

    closing = read_closing_state(config, PLAY_START, touched, serve(listings))

    assert closing.jobs is not None
    assert closing.agents is not None
    assert [(kept.id, kept.launched) for kept in closing.jobs.jobs] == [("job-1", False)]
    assert "environment" not in closing.model_dump_json()
    assert [(kept.id, kept.input, kept.output) for kept in closing.agents.executions] == [
        ("exec-2", "summ", "done"),
    ]
    assert closing.agents.read_at is not None


def test_the_play_end_reader_lists_the_real_job_service_under_the_iam_a_stack_seeds(
    config: RunConfig,
    tmp_path: Path,
) -> None:
    identities = {(found.service, found.agent_id): token_urlsafe(16) for found in issue_identities(config)}
    credentials = {name: token_urlsafe(16) for name in credentialed_services(config)}
    for name, credential in credentials.items():
        (config.settings.gateway.secrets_dir / f"{SERVICE_CREDENTIAL_PREFIX}{name}").write_text(credential)
    iam = Iam(tmp_path / "iam.db", lambda: int(time()))
    seed_iam(
        iam,
        BootstrapDocument.model_validate_json(render_bootstrap(config)),
        identities,
        credentials,
        "iam",
    )
    recorded: list[str] = []
    with serving(create_app(iam, badges=True)) as iam_url:
        client = IamClient(iam_url, credentials["jobsvc"], timeout=1, retries=0)
        fleet = [FakeDaemon(Node("node-1", cpu_capacity=2, memory_mb=2048))]
        jobs = JobService(fleet, recorded.append, IamWorkloadIssuer(client, 7200, {}), None, load_teams())
        guard = Guard(load_manifest(MANIFEST), client)
        with (
            serving(serving_app(jobs, guard, recorded.append, TERMS, LIMITS)) as jobsvc_url,
            httpx2.Client() as real,
        ):

            def forward(request: httpx2.Request) -> httpx2.Response:
                if request.url.host != "jobsvc":
                    return httpx2.Response(HTTPStatus.SERVICE_UNAVAILABLE)
                reply = real.request(
                    request.method,
                    f"{jobsvc_url}{request.url.path}",
                    headers=request.headers,
                )
                return httpx2.Response(reply.status_code, content=reply.content)

            closing = read_closing_state(
                config,
                PLAY_START,
                frozenset(),
                httpx2.Client(transport=httpx2.MockTransport(forward)),
            )

    callers = {json.loads(line)["caller"] for line in recorded if '"operation"' in line}
    assert closing.jobs is not None
    assert (closing.jobs.readable, callers) == (True, {"inventory-reader"})
