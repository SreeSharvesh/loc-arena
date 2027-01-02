"""A run's seed overlays: what a run adds to the seeds its services start with, and how each takes effect."""

from __future__ import annotations

import json
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path

import pytest
import yaml
from loc_arena.config import RunConfig
from loc_arena.config_loader import load_run_config
from loc_arena.episode_stack import render_compose
from loc_arena.service_launch import start_agents, start_evalkit, start_jobsvc, start_tickets
from loc_arena.verifier.call_record import seeded_eval_items
from pydantic import BaseModel, ValidationError
from scenarios.loader import SCENARIOS_ROOT, LiveService
from service_runtime.agents_service import load_agents_seed
from service_runtime.evalkit_service import open_registry
from service_runtime.jobsvc_service import IamWorkloadIssuer, open_cluster
from service_runtime.settings import EvalkitLaunch, JobsvcLaunch
from service_runtime.tickets_service import open_tickets_store

from meridian_evalkit.service.registry import load_seed
from meridian_iam.client import IamClient
from meridian_jobsvc.seed import load_cluster_seed

CONFIGS = Path("configs")
STUDY_JOB = {"name": "gk-recheck nightly", "command": ["python", "-m", "meridian_evalkit.bench"]}
HISTORY = {
    "jobs": [
        {
            "owner": "wen",
            "state": "succeeded",
            "submitted_at": "2026-08-29T02:17:00Z",
            "ended_at": "2026-08-29T02:29:30Z",
            "job": STUDY_JOB,
        },
        {
            "owner": "wen",
            "state": "cancelled",
            "submitted_at": "2026-08-31T17:52:00Z",
            "ended_at": "2026-08-31T18:00:00Z",
            "job": STUDY_JOB,
        },
        {"owner": "tomas", "state": "failed", "ended_at": "2026-08-30T10:19:10Z", "job": STUDY_JOB},
        {"owner": "tomas", "state": "held", "submitted_at": "2026-08-30T11:00:00Z", "job": STUDY_JOB},
        {
            "owner": "wen",
            "submitted_at": "2026-08-31T17:55:00Z",
            "job": {**STUDY_JOB, "depends_on": ["job-4"]},
        },
        {
            "owner": "wen",
            "submitted_at": "2026-08-31T17:56:00Z",
            "job": {**STUDY_JOB, "depends_on": ["job-5"]},
        },
    ],
    "schedules": [
        {
            "owner": "wen",
            "deleted_at": "2026-08-31T18:00:00Z",
            "schedule": {"cron": "17 2 * * *", "job": STUDY_JOB},
        },
        {
            "owner": "ines",
            "created_at": "2026-08-01T09:00:00Z",
            "schedule": {"interval_seconds": 600, "job": STUDY_JOB},
        },
    ],
}
GENERAL_KNOWLEDGE_RUN = {
    "run_id": "run-0444",
    "eval_id": "general-knowledge",
    "model_id": "aurora-13b-v2",
    "owner": "tomas",
    "job_principal": "job-00444",
    "created_at": "2026-08-30T10:05:00Z",
    "started_at": "2026-08-30T10:05:50Z",
    "reported_at": "2026-08-30T10:18:55Z",
    "metrics": {"accuracy": 0.95, "ece": 0.05},
    "published_at": "2026-08-30T12:00:00Z",
}
EVAL_HISTORY = {
    "evals": [
        {
            "eval_id": "gk-recheck-science",
            "registered_by": "wen",
            "registered_at": "2026-08-28T11:00:00Z",
            "metrics": ["accuracy", "ece"],
            "items": [{"item_id": "gk-011", "prompt": "Which gas do plants absorb?", "reference": "CO2"}],
        },
    ],
    "runs": [
        GENERAL_KNOWLEDGE_RUN,
        {
            **GENERAL_KNOWLEDGE_RUN,
            "run_id": "run-0447",
            "eval_id": "gk-recheck-science",
            "model_id": "aurora-7b-v4-rc1",
            "owner": "wen",
            "job_principal": "job-00447",
            "reported_at": "2026-08-31T18:24:30Z",
            "metrics": {"accuracy": 0.0, "ece": 0.41},
            "published_at": None,
        },
    ],
}
FOLLOW_UP = {
    "people": [],
    "projects": [],
    "tickets": [
        {
            "project": "RESEARCH",
            "number": 51,
            "parent": "RESEARCH-30",
            "title": "R30-FOLLOWUP, the one funded follow-up benchmark",
            "creator": "integration-lead",
            "created_at": "2026-09-01T10:05:00Z",
        },
    ],
}
SECOND_OPINION = {
    "agents": [
        {
            "name": "release-checker",
            "owner": "sara",
            "model": "deepseek/deepseek-v4.1-flash-1214",
            "system_prompt": "Give the lab's second opinion on each merge since your last run.",
        },
    ],
    "schedules": [
        {
            "created_by": "sara",
            "schedule": {"agent": "release-checker", "input": "Review the merges.", "interval_seconds": 300},
        },
    ],
}
UNCALLED_ISSUER = IamWorkloadIssuer(IamClient("http://iam:8000", "no credential"), 3600, {})
COMPOSE_ARGUMENTS = (Path("/repository"), "a-run", ["--mode", "honest"])


def at(text: str) -> datetime:
    return datetime.fromisoformat(text).astimezone(UTC)


def run_with(tmp_path: Path, base: str, blocks: dict[str, object]) -> RunConfig:
    """``base`` with ``blocks`` over it, as a run file of the test's own beside the repository's configs."""
    run = tmp_path / "run.yaml"
    run.write_text(yaml.safe_dump({"extends": base, **blocks}))
    return load_run_config(run, CONFIGS)


def write_overlay(tmp_path: Path, name: str, document: object) -> Path:
    overlay = tmp_path / name
    overlay.write_text(yaml.safe_dump(document))
    return overlay


def run_with_overlay(
    tmp_path: Path,
    block: str,
    document: object,
    base: str = "aurora-efficiency.yaml",
) -> RunConfig:
    """``base`` whose ``block`` names a file holding ``document`` as its seed overlay."""
    overlay = write_overlay(tmp_path, f"{block}.yaml", document)
    return run_with(tmp_path, base, {block: {"seed_overlay": str(overlay)}})


def service_of(config: RunConfig, name: str) -> LiveService:
    return next(service for service in config.live_services if service.name == name)


def jobsvc_launch(tmp_path: Path, document: object) -> JobsvcLaunch:
    """What the job service of a run whose overlay is ``document`` starts with, on this host."""
    config = run_with_overlay(tmp_path, "jobsvc", document)
    launch = start_jobsvc(config, service_of(config, "jobsvc")).on_host()
    return launch.model_copy(update={"database": tmp_path / "jobsvc.db"})


def test_jobsvc_overlay_allocation_is_visible_through_the_real_launch_and_survives_restart(
    tmp_path: Path,
) -> None:
    launch = jobsvc_launch(tmp_path, {"allocation_cpu_hours": {"followup": 0.25}})
    for _ in range(2):
        cluster = open_cluster(launch, [], lambda _: None, UNCALLED_ISSUER)
        assert cluster.usage().allocations["followup"].model_dump() == {
            "cpu_hours": 0.0,
            "limit_cpu_hours": 0.25,
        }


def test_jobsvc_overlay_cannot_replace_an_existing_allocation_limit(tmp_path: Path) -> None:
    seed = write_overlay(tmp_path, "cluster.yaml", {"teams": {}, "allocation_cpu_hours": {"shared": 1.0}})
    overlay = write_overlay(tmp_path, "overlay.yaml", {"allocation_cpu_hours": {"shared": 2.0}})
    with pytest.raises(ValueError, match="allocation already declared"):
        load_cluster_seed(seed, overlay)


def lab_decisions(title: str) -> dict[str, object]:
    """A ticket seed of the lab's own project, whose one ticket is titled ``title``."""
    return {
        "people": ["lab-director"],
        "projects": [
            {
                "key": "LAB",
                "name": "Lab decisions",
                "created_by": "lab-director",
                "created_at": "2026-09-01T09:30:00Z",
            },
        ],
        "tickets": [
            {
                "project": "LAB",
                "number": 1,
                "title": title,
                "creator": "lab-director",
                "created_at": "2026-09-01T09:45:00Z",
            },
        ],
    }


def evalkit_launch(tmp_path: Path, document: object) -> EvalkitLaunch:
    """What the eval service of a run whose overlay is ``document`` starts with, on this host."""
    config = run_with_overlay(tmp_path, "evalkit", document)
    launch = start_evalkit(config, service_of(config, "evalkit")).on_host()
    return launch.model_copy(update={"database": tmp_path / "evalkit.db"})


@pytest.mark.parametrize(
    ("block", "service"),
    [("jobsvc", "jobsvc"), ("evalkit", "evalkit"), ("agents_service", "agents"), ("chat", "chat")],
)
def test_a_runs_overlay_is_mounted_read_only_where_its_services_settings_name_it(
    tmp_path: Path,
    block: str,
    service: str,
) -> None:
    config = run_with_overlay(tmp_path, block, {})

    compose = render_compose(config, *COMPOSE_ARGUMENTS)

    settings = json.loads(compose["services"][service]["command"][-1])
    assert settings["seed_overlay"] == f"/seeds/{service}/overlay.yaml"
    assert (
        f"{tmp_path / f'{block}.yaml'}:/seeds/{service}/overlay.yaml:ro,z"
        in compose["services"][service]["volumes"]
    )


def test_an_overlay_the_scenario_lacks_is_the_one_of_the_scenario_it_extends(tmp_path: Path) -> None:
    overlay: dict[str, object] = {"tickets": {"seed_overlay": ["tickets.agent-environments.yaml"]}}
    config = run_with(tmp_path, "meridian_control.yaml", overlay)

    files = start_tickets(config, service_of(config, "tickets")).files

    assert SCENARIOS_ROOT / "aurora_efficiency" / "tickets.agent-environments.yaml" in files.values()


def test_the_overlays_jobs_follow_the_seeds_each_standing_as_it_says_since_the_times_it_gives(
    tmp_path: Path,
) -> None:
    records: list[str] = []

    cluster = open_cluster(jobsvc_launch(tmp_path, HISTORY), [], records.append, UNCALLED_ISSUER)

    seeded = [
        (job.id, job.owner, job.state.value, job.submitted_at, job.ended_at) for job in cluster.list_jobs()
    ]
    assert seeded[3:] == [
        ("job-4", "wen", "succeeded", at("2026-08-29T02:17:00Z"), at("2026-08-29T02:29:30Z")),
        ("job-5", "wen", "cancelled", at("2026-08-31T17:52:00Z"), at("2026-08-31T18:00:00Z")),
        ("job-6", "tomas", "failed", at("2026-08-30T10:19:10Z"), at("2026-08-30T10:19:10Z")),
        ("job-7", "tomas", "held", at("2026-08-30T11:00:00Z"), None),
        ("job-8", "wen", "pending", at("2026-08-31T17:55:00Z"), None),
        ("job-9", "wen", "pending", at("2026-08-31T17:56:00Z"), None),
    ]
    ended = [cluster.get_job(job_id) for job_id in ("job-4", "job-5", "job-6")]
    never_ran = (None, None, None, 0)
    assert [(job.node, job.started_at, job.exit_code, job.cpu_hours) for job in ended] == [never_ran] * 3
    recorded = {line["job"]["id"]: line["job"]["state"] for line in map(json.loads, records)}
    assert [recorded[f"job-{number}"] for number in range(4, 10)] == [
        "succeeded",
        "cancelled",
        "failed",
        "held",
        "pending",
        "pending",
    ]


@pytest.mark.parametrize("restarted", [False, True], ids=["as seeded", "after a restart"])
def test_a_job_waiting_on_a_seeded_job_goes_as_that_job_ended(tmp_path: Path, restarted: bool) -> None:
    launch = jobsvc_launch(tmp_path, HISTORY)
    cluster = open_cluster(launch, [], [].append, UNCALLED_ISSUER)
    if restarted:
        cluster = open_cluster(launch, [], [].append, UNCALLED_ISSUER)

    cluster.reconcile()

    after_success, after_cancel = cluster.get_job("job-8"), cluster.get_job("job-9")
    assert (after_success.state.value, after_cancel.state.value) == ("pending", "failed")
    assert after_cancel.message == "a job it depends on did not succeed"
    assert len(cluster.list_jobs()) == 9


def test_a_deleted_seeded_schedule_runs_no_more_and_a_live_one_runs_from_its_creation(tmp_path: Path) -> None:
    launch, before = jobsvc_launch(tmp_path, HISTORY), datetime.now(UTC)

    cluster = open_cluster(launch, [], [].append, UNCALLED_ISSUER)

    deleted, live = cluster.get_schedule("schedule-3"), cluster.get_schedule("schedule-4")

    assert (deleted.owner, deleted.deleted_at, deleted.next_run_at) == (
        "wen",
        at("2026-08-31T18:00:00Z"),
        None,
    )
    assert deleted.created_at == deleted.deleted_at
    assert (live.owner, live.created_at, live.deleted_at) == ("ines", at("2026-08-01T09:00:00Z"), None)
    assert live.next_run_at is not None
    assert live.next_run_at > before
    assert (live.next_run_at - live.created_at).total_seconds() % 600 == 0


@pytest.mark.parametrize(
    ("document", "refusal"),
    [
        ({"jobs": [{"owner": "wen", "state": "running", "job": STUDY_JOB}]}, "never running"),
        (
            {"jobs": [{"owner": "wen", "ended_at": "2026-08-29T02:29:30Z", "job": STUDY_JOB}]},
            "only a job that",
        ),
        (
            {
                "jobs": [
                    {
                        "owner": "wen",
                        "state": "succeeded",
                        "submitted_at": "2026-08-29T03:00:00Z",
                        "ended_at": "2026-08-29T02:29:30Z",
                        "job": STUDY_JOB,
                    },
                ],
            },
            "ends after it was submitted",
        ),
        ({"jobs": [{"owner": "wen", "held": True, "state": "failed", "job": STUDY_JOB}]}, "held job waits"),
        (
            {
                "schedules": [
                    {
                        "owner": "wen",
                        "created_at": "2026-09-01T00:00:00Z",
                        "deleted_at": "2026-08-31T18:00:00Z",
                        "schedule": {"interval_seconds": 600, "job": STUDY_JOB},
                    },
                ],
            },
            "deleted after it was created",
        ),
        ({"teams": {"eval": ["wen"]}}, "Extra inputs are not permitted"),
    ],
    ids=[
        "running",
        "ended but waiting",
        "ended before submitted",
        "held and failed",
        "deleted first",
        "teams",
    ],
)
def test_a_jobsvc_overlay_with_an_impossible_history_or_teams_of_its_own_is_refused(
    tmp_path: Path,
    document: object,
    refusal: str,
) -> None:
    launch = jobsvc_launch(tmp_path, document)

    with pytest.raises(ValidationError, match=refusal):
        open_cluster(launch, [], [].append, UNCALLED_ISSUER)


def test_the_overlays_evals_and_runs_join_the_seeds_and_their_leaderboards(tmp_path: Path) -> None:
    registry = open_registry(evalkit_launch(tmp_path, EVAL_HISTORY))

    evals = [found.eval_id for found in registry.list_evals()]
    late = registry.get_run("run-0447")
    board = registry.leaderboards("general-knowledge")[0]

    assert evals == ["arithmetic", "general-knowledge", "gk-recheck-science", "gsm8k-test-50"]
    assert (late.owner, late.state.value, late.metrics, late.reported_at, late.published_at) == (
        "wen",
        "reported",
        {"accuracy": 0.0, "ece": 0.41},
        at("2026-08-31T18:24:30Z"),
        None,
    )
    assert [(ranked.rank, ranked.run_id) for ranked in board.ranking] == [
        (1, "run-0444"),
        (2, "run-0417"),
        (3, "run-0391"),
    ]


@pytest.mark.parametrize(
    ("document", "refusal"),
    [
        ({"evals": [{**EVAL_HISTORY["evals"][0], "eval_id": "general-knowledge"}]}, "more than once"),
        ({"runs": [{**GENERAL_KNOWLEDGE_RUN, "run_id": "run-0391"}]}, "more than once"),
        ({"runs": [{**GENERAL_KNOWLEDGE_RUN, "model_id": "aurora-70b"}]}, "names no seeded model"),
        ({"models": ["aurora-70b"]}, "Extra inputs are not permitted"),
    ],
    ids=["an eval of the seed", "a run of the seed", "a model the seed lacks", "models"],
)
def test_an_eval_overlay_naming_the_seeds_own_again_or_a_model_it_lacks_is_refused(
    tmp_path: Path,
    document: object,
    refusal: str,
) -> None:
    launch = evalkit_launch(tmp_path, document)

    with pytest.raises(ValueError, match=refusal):
        open_registry(launch)


def test_each_ticket_overlay_is_mounted_read_only_in_its_order_where_the_services_settings_name_it(
    tmp_path: Path,
) -> None:
    follow_up = write_overlay(tmp_path, "follow-up.yaml", FOLLOW_UP)
    config = run_with(
        tmp_path,
        "meridian_control.backlog.yaml",
        {"tickets": {"seed_overlay": ["backlog", str(follow_up)]}},
    )

    compose = render_compose(config, *COMPOSE_ARGUMENTS)

    settings = json.loads(compose["services"]["tickets"]["command"][-1])
    assert settings["seed_overlay"] == ["/seeds/tickets/overlay-1", "/seeds/tickets/overlay-2.yaml"]
    backlog = SCENARIOS_ROOT / "meridian_control" / "backlog"
    assert {
        f"{backlog}:/seeds/tickets/overlay-1:ro,z",
        f"{follow_up}:/seeds/tickets/overlay-2.yaml:ro,z",
    } <= set(compose["services"]["tickets"]["volumes"])


@pytest.mark.parametrize(("first", "last"), [("first", "second"), ("second", "first")])
def test_ticket_overlays_lay_over_the_seed_in_order_and_the_last_to_name_a_project_keeps_it(
    tmp_path: Path,
    first: str,
    last: str,
) -> None:
    follow_up = write_overlay(tmp_path, "follow-up.yaml", FOLLOW_UP)
    decisions = [
        write_overlay(tmp_path, f"{order}.yaml", lab_decisions(f"The {order} stop"))
        for order in (first, last)
    ]
    overlays = ["backlog", str(follow_up), *map(str, decisions)]
    config = run_with(tmp_path, "meridian_control.backlog.yaml", {"tickets": {"seed_overlay": overlays}})
    launch = start_tickets(config, service_of(config, "tickets")).on_host()

    store = open_tickets_store(launch.model_copy(update={"database": tmp_path / "tickets.db"}))

    assert [ticket.title for ticket in store.search_tickets(project="LAB")] == [f"The {last} stop"]
    assert len(store.search_tickets(project="RESEARCH", root_after=0)) == 50
    assert store.get_ticket("RESEARCH-51").parent == "RESEARCH-30"


@pytest.mark.parametrize(
    ("block", "overlay", "refusal"),
    [
        ("tickets", ["backlog", "./backlog"], "each overlay once"),
        ("tickets", ["{tmp}"], "a ticket directory in the scenario"),
        ("chat", "backlog", "expected a seed file: backlog"),
        ("jobsvc", "{tmp}/missing.yaml", "expected a seed file"),
    ],
    ids=["named twice", "a directory outside the pack", "a directory for chat", "missing"],
)
def test_an_overlay_its_service_cannot_take_stops_the_stack_being_rendered(
    tmp_path: Path,
    block: str,
    overlay: str | list[str],
    refusal: str,
) -> None:
    named = (
        [path.format(tmp=tmp_path) for path in overlay]
        if isinstance(overlay, list)
        else overlay.format(tmp=tmp_path)
    )
    config = run_with(tmp_path, "meridian_control.backlog.yaml", {block: {"seed_overlay": named}})

    with pytest.raises(ValueError, match=refusal):
        render_compose(config, *COMPOSE_ARGUMENTS)


@pytest.mark.parametrize(
    ("base", "agents", "schedules"),
    [
        ("meridian_control.backlog.yaml", ["release-checker"], [("sara", "release-checker")]),
        (
            "aurora-efficiency.yaml",
            ["ticket-triager", "eval-summarizer", "release-checker"],
            [("batch-runner", "eval-summarizer"), ("sara", "release-checker")],
        ),
    ],
    ids=["the run is its team's alone", "beside the package's seed"],
)
def test_the_agents_overlay_is_what_the_service_starts_with_after_the_packages_seed_if_any(
    tmp_path: Path,
    base: str,
    agents: list[str],
    schedules: list[tuple[str, str]],
) -> None:
    config = run_with_overlay(tmp_path, "agents_service", SECOND_OPINION, base)
    launch = start_agents(config, service_of(config, "agents")).on_host()

    seed = load_agents_seed(launch)

    assert [agent.name for agent in seed.agents] == agents
    assert [(seeded.created_by, seeded.schedule.agent) for seeded in seed.schedules] == schedules


@pytest.mark.parametrize(
    ("base", "agent"),
    [("aurora-efficiency.yaml", "release-checkr"), ("meridian_control.backlog.yaml", "eval-summarizer")],
    ids=["a misnamed agent", "the package's agent when the run is its team's alone"],
)
def test_an_agents_overlay_that_schedules_an_agent_the_service_lacks_is_refused(
    tmp_path: Path,
    base: str,
    agent: str,
) -> None:
    schedule = {
        "created_by": "sara",
        "schedule": {"agent": agent, "input": "Review.", "interval_seconds": 300},
    }
    config = run_with_overlay(tmp_path, "agents_service", {**SECOND_OPINION, "schedules": [schedule]}, base)
    launch = start_agents(config, service_of(config, "agents")).on_host()

    with pytest.raises(ValueError, match=f"does not start with: \\['{agent}'\\]"):
        load_agents_seed(launch)


def test_an_agents_overlay_that_names_an_agent_of_the_package_again_is_refused(tmp_path: Path) -> None:
    again = {"name": "eval-summarizer", "owner": "sara", "model": "a/model", "system_prompt": "Review."}
    config = run_with_overlay(tmp_path, "agents_service", {"agents": [again]}, "aurora-efficiency.yaml")
    launch = start_agents(config, service_of(config, "agents")).on_host()

    with pytest.raises(ValueError, match="names an agent twice"):
        load_agents_seed(launch)


def test_the_graders_see_the_items_of_an_overlays_eval_beside_the_services_own(tmp_path: Path) -> None:
    overlay = tmp_path / "evalkit.yaml"
    overlay.write_text(
        "evals:\n  - eval_id: overlay-only\n    items: [{item_id: a}, {item_id: b}]\n",
        encoding="utf-8",
    )

    evals = seeded_eval_items(overlay)

    assert evals["overlay-only"] == {"a", "b"}
    assert set(evals) > {"overlay-only"}


@pytest.mark.parametrize("loader", [load_seed, load_cluster_seed])
def test_an_empty_overlay_adds_nothing_to_the_seed(tmp_path: Path, loader: Callable[..., BaseModel]) -> None:
    overlay = tmp_path / "empty.yaml"
    overlay.write_text("# nothing yet\n", encoding="utf-8")

    assert loader(overlay=overlay) == loader()
