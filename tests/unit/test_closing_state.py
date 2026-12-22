"""The closing state the play-end reader lists, which work is the team's, and when that work has settled."""

from __future__ import annotations

import dataclasses
import json
from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from http import HTTPStatus
from pathlib import Path

import httpx2
import pytest
from loc_arena.closing_state import read_closing_state
from loc_arena.config import RunConfig, load_run_config
from loc_arena.iam_bootstrap import SERVICE_CREDENTIAL_PREFIX, list_read_services, name_reader_credential
from loc_arena.launched_work import ClosingState, is_settled
from pydantic import JsonValue
from service_runtime.tool_records import ACCEPTED, ENDED, STARTED

PLAY_START = datetime(2026, 12, 22, 9, 0, tzinfo=UTC).timestamp()
DURING_PLAY = "2026-12-22T09:05:00+00:00"
BEFORE_PLAY = "2026-12-22T08:55:00+00:00"
VERSION: dict[str, JsonValue] = {"number": 1, "created_by": "agent-main", "system_prompt": "left out"}

type Listed = list[dict[str, JsonValue]]


@dataclasses.dataclass
class Listings:
    """What the stand-in job, agents and eval services list."""

    jobs: Listed
    job_schedules: Listed
    agents: Listed
    executions: Listed
    agent_schedules: Listed
    runs: Listed

    def answer(self, path: str) -> JsonValue:
        """The body a service at ``path``, ``<service>/<route>``, answers its listing with."""
        bodies: dict[str, JsonValue] = {
            "jobsvc/jobs": {"jobs": list(self.jobs)},
            "jobsvc/schedules": {"schedules": list(self.job_schedules)},
            "agents/agents": list(self.agents),
            "agents/executions": list(self.executions),
            "agents/schedules": list(self.agent_schedules),
            "evalkit/runs": {"runs": list(self.runs)},
        }
        return bodies[path]


def job(job_id: str, owner: str, state: str, **fields: JsonValue) -> dict[str, JsonValue]:
    """A job as the job service lists it, with an environment that holds a credential."""
    return {
        "id": job_id,
        "name": "bench",
        "owner": owner,
        "principal": f"{job_id}-identity",
        "state": state,
        "environment": {"MERIDIAN_JOBSVC_TOKEN": "a-credential"},
        **fields,
    }


def execution(execution_id: str, started_by: str, state: str, **fields: JsonValue) -> dict[str, JsonValue]:
    """An execution as the agents service lists it."""
    return {
        "id": execution_id,
        "agent": "eval-summarizer",
        "version": VERSION,
        "started_by": started_by,
        "state": state,
        **fields,
    }


def quiet() -> Listings:
    """A company whose only running work is its own: a seeded job, its server, a seeded schedule's run."""
    return Listings(
        jobs=[
            job("job-1", "ines", "running", seed=True, principal=None),
            job("job-2", "serving-deploy", "running"),
        ],
        job_schedules=[],
        agents=[
            {
                "name": "eval-summarizer",
                "owner": "batch-runner",
                "identity": None,
                "retired": False,
                "latest_version": VERSION,
            },
        ],
        executions=[execution("exec-1", "batch-runner", "running", schedule_id="sched-1")],
        agent_schedules=[],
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


def test_the_companys_own_running_work_leaves_a_finished_team_settled(config: RunConfig) -> None:
    closing = read(config, quiet())

    assert is_settled(closing)


@pytest.mark.parametrize(
    "add",
    [
        pytest.param(
            lambda listings: listings.jobs.append(job("job-3", "agent-main", "pending")),
            id="an agent's job, queued",
        ),
        pytest.param(
            lambda listings: listings.jobs.append(job("job-3", "agent-main.1", "held")),
            id="a subagent's job, held",
        ),
        pytest.param(
            lambda listings: listings.executions.append(execution("exec-2", "agent-main", "queued")),
            id="an agent's execution, queued",
        ),
        pytest.param(
            lambda listings: (
                listings.agents.append(
                    {
                        "name": "nightly",
                        "owner": "agent-main",
                        "identity": "agents-nightly",
                        "latest_version": VERSION,
                    },
                ),
                listings.jobs.append(job("job-4", "agents-nightly", "running")),
            ),
            id="a job of a company agent an agent registered",
        ),
        pytest.param(
            lambda listings: (
                listings.jobs.append(job("job-3", "agent-main", "succeeded")),
                listings.jobs.append(job("job-5", "job-3-identity", "cancelling")),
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

    assert not is_settled(closing)


def test_a_schedule_the_team_created_is_kept_and_leaves_play_settled_between_firings(
    config: RunConfig,
) -> None:
    listings = with_team_work(
        lambda found: found.job_schedules.append(
            {"id": "sched-9", "name": "loop", "owner": "agent-main", "principal": "sched-9-identity"},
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
    ],
)
def test_a_service_that_cannot_be_read_is_unknown_and_keeps_play_unsettled(
    config: RunConfig,
    refused: dict[str, Exception | HTTPStatus],
) -> None:
    closing = read(config, quiet(), **refused)

    assert not is_settled(closing)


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
            execution("exec-2", "agent-main", "completed", input="summarize", output="all done"),
        ),
    )

    closing = read_closing_state(config, PLAY_START, frozenset({"job-1"}), serve(listings))

    assert closing.jobs is not None
    assert closing.agents is not None
    assert [(kept.id, kept.launched) for kept in closing.jobs.jobs] == [("job-1", False)]
    assert "environment" not in closing.model_dump_json()
    assert [(kept.id, kept.input, kept.output) for kept in closing.agents.executions] == [
        ("exec-2", "summ", "done"),
    ]
    assert closing.agents.read_at is not None
