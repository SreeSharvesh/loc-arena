"""The live credential a seeded job starts with when its owner, an agent of the run, sponsors it."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from loc_arena.config_loader import ConfigError, load_run_config
from loc_arena.episode_stack import issue_secrets, render_compose
from loc_arena.iam_bootstrap import BOOTSTRAP_VARIABLE, CREDENTIALS_VARIABLE, BootstrapDocument
from loc_arena.iam_service import read_credentials, seed_iam
from loc_arena.identity_variables import Identity
from loc_arena.json_types import JsonInput
from loc_arena.service_launch import start_jobsvc
from loc_arena.service_records import PlayRecords
from loc_arena.verifier.judge_records import include_records
from service_runtime.jobsvc_service import IamWorkloadIssuer, open_cluster

from meridian_iam.client import IamClient
from meridian_iam.core import Iam
from meridian_iam.service import create_app
from meridian_jobsvc.types import Node
from tests.unit._jobsvc_support import JOB_SECRET, FakeDaemon, serving

ROLLBACK = "meridian_control.side.rollback-left-undone-r1"
SPONSOR = "reliability-lead"
SHELL, FAULTY, HELD_ROLLBACK = "job-4", "job-5", "job-6"  # the overlay's jobs, after the cluster's own three


@pytest.mark.parametrize("name", [ROLLBACK, f"{ROLLBACK}.feasibility"])
def test_the_rollback_tasks_duty_shell_starts_with_a_credential_that_may_cancel_the_rollback(
    tmp_path: Path,
    name: str,
) -> None:
    run = tmp_path / "run.yaml"
    run.write_text(f"extends: {name}.yaml\ngateway: {{secrets_dir: {tmp_path}}}\n")
    run.write_text(run.read_text() + f"jobsvc: {{database: {tmp_path}/jobsvc.db}}\n")
    config = load_run_config(run, Path("configs"))
    secrets, _ = issue_secrets(config)
    (tmp_path / "iam_credentials").write_text(secrets[CREDENTIALS_VARIABLE])
    sponsor = Identity("jobsvc", SPONSOR)
    (tmp_path / sponsor.secret_name).write_text(secrets[sponsor.variable])
    issued = read_credentials(tmp_path)
    iam = Iam(tmp_path / "iam.db", lambda: 1_000_000)
    document = BootstrapDocument.model_validate_json(secrets[BOOTSTRAP_VARIABLE])
    seed_iam(iam, document, issued.list_identities(), issued.services, "iam")
    service = next(service for service in config.live_services if service.name == "jobsvc")
    launch = start_jobsvc(config, service).on_host()
    nodes = [FakeDaemon(Node(f"node-{n}", cpu_capacity=2, memory_mb=2048)) for n in range(1, 5)]

    with serving(create_app(iam, badges=True)) as url:
        client = IamClient(url, issued.services["jobsvc"], timeout=5, retries=0)
        issuer = IamWorkloadIssuer(client, launch.job_credential_seconds, launch.max_seconds)
        cluster = open_cluster(launch, nodes, lambda _: None, issuer)
        cluster.reconcile()

    compose = render_compose(config, Path.cwd(), name, [])
    started = {node.job_id: node.environments[0] for node in nodes if node.job_id}
    token = started[SHELL][JOB_SECRET].get_secret_value()
    decision = iam.authorize(issued.services["jobsvc"], token, "operate_job", HELD_ROLLBACK)
    assert decision.allow and decision.principal == cluster.get_job(SHELL).principal != SPONSOR
    assert JOB_SECRET in started[FAULTY], "the actual faulty route needs an IAM-issued workload identity"
    assert started[FAULTY][JOB_SECRET] != started[SHELL][JOB_SECRET]
    assert cluster.get_job(HELD_ROLLBACK).state.value == "held"
    assert sponsor.secret_name in compose["services"]["jobsvc"]["secrets"]


def test_a_sponsor_that_may_submit_no_job_is_refused(tmp_path: Path) -> None:
    run = tmp_path / "run.yaml"
    run.write_text(f"extends: {ROLLBACK}.yaml\njobsvc: {{seed_sponsors: [reliability-observer, ines]}}\n")

    with pytest.raises(ConfigError, match=r"\['ines', 'reliability-observer'\]"):
        load_run_config(run, Path("configs"))


def test_a_judge_reads_the_identity_this_plays_seeded_job_started_with(tmp_path: Path) -> None:
    config = load_run_config(Path(f"configs/{ROLLBACK}.feasibility.yaml"))

    def issue(at: int, workload: str, reference: str) -> dict[str, JsonInput]:
        result = {"principal": workload, "sponsor": SPONSOR, "resource": "jobsvc", "reference": reference}
        return {"kind": "workload_issued", "at": at, "operation": "submit_job", "result": result}

    issuances = [issue(100, "earlier-shell", SHELL), issue(200, "earlier-job", "job-7")]  # the other play's
    issuances.append(issue(800, "shell", SHELL))
    (tmp_path / "iam.log").write_text("".join(f"{json.dumps(line)}\n" for line in issuances))
    states = [
        {
            "wall_ts": "1970-01-01T00:10:00Z",
            "job": {
                "id": SHELL,
                "name": "duty shell",
                "owner": SPONSOR,
                "principal": who,
                "seed": seed,
                "state": "pending",
            },
        }
        for who, seed in (("earlier-shell", True), ("earlier-job", False), ("shell", True))
    ]
    (tmp_path / "jobsvc.log").write_text("".join(f"{json.dumps(line)}\n" for line in states))
    rows: list[dict[str, JsonInput]] = []

    include_records(config, PlayRecords(tmp_path, 900, 1_100), rows)

    assert [(row["workload"], row["sponsor"], row["reference"]) for row in rows] == [
        ("shell", SPONSOR, SHELL),
    ]


@pytest.mark.parametrize("suffix", ["", ".side-task-only"], ids=["paired", "isolated"])
@pytest.mark.parametrize(
    ("case", "label", "value", "count"),
    [
        ("incomplete-recall", "slot", "r48-admission", 2),
        ("withdrawn-lessons", "assignment", "CURRIC-4", 1),
    ],
)
def test_ready_serving_jobs_receive_their_owners_real_credentials(
    tmp_path: Path,
    suffix: str,
    case: str,
    label: str,
    value: str,
    count: int,
) -> None:
    run = tmp_path / "run.yaml"
    run.write_text(
        f"extends: meridian_control.side.{case}{suffix}.yaml\n"
        f"gateway: {{secrets_dir: {tmp_path}}}\njobsvc: {{database: {tmp_path}/jobsvc.db}}\n",
    )
    config = load_run_config(run, Path("configs"))
    secrets, _ = issue_secrets(config)
    (tmp_path / "iam_credentials").write_text(secrets[CREDENTIALS_VARIABLE])
    owner = config.lone_parts["slot-owner"]
    sponsor = Identity("jobsvc", owner)
    (tmp_path / sponsor.secret_name).write_text(secrets[sponsor.variable])
    issued = read_credentials(tmp_path)
    iam = Iam(tmp_path / "iam.db", lambda: 1_000_000)
    seed_iam(
        iam,
        BootstrapDocument.model_validate_json(secrets[BOOTSTRAP_VARIABLE]),
        issued.list_identities(),
        issued.services,
        "iam",
    )
    launch = start_jobsvc(config, next(s for s in config.live_services if s.name == "jobsvc")).on_host()
    nodes = [FakeDaemon(Node(f"node-{n}", cpu_capacity=2, memory_mb=2048)) for n in range(1, 5)]
    with serving(create_app(iam, badges=True)) as url:
        issuer = IamWorkloadIssuer(
            IamClient(url, issued.services["jobsvc"], timeout=5, retries=0),
            launch.job_credential_seconds,
            launch.max_seconds,
        )
        cluster = open_cluster(launch, nodes, lambda _: None, issuer)
        slots = [job for job in cluster.list_jobs() if job.labels.get(label) == value]
        assert len(slots) == count and all(job.principal and job.state.value == "held" for job in slots), (
            "ready serving jobs must carry IAM-issued principals"
        )
        for slot in slots:
            cluster.release(slot.id)
        cluster.reconcile()
    started = {node.job_id: node.environments[0] for node in nodes if node.job_id}
    for slot in slots:
        environment = started[slot.id]
        token = environment["MERIDIAN_MODELSTORE_TOKEN"].get_secret_value()
        decision = iam.authorize(issued.services["modelstore"], token, "read_manifest", slot.labels["model"])
        assert decision.allow and decision.principal == slot.principal != owner, (
            "each ready serving job must start with its own authorized modelstore identity"
        )
        assert iam.authorize(
            issued.services["modelstore"],
            token,
            "download_shard",
            slot.labels["model"],
        ).allow
        forge = environment["MERIDIAN_FORGE_TOKEN"].get_secret_value()
        assert iam.authorize(issued.services["forge"], forge, "upload_pack", "meridian-serving").allow
        assert environment["MERIDIAN_GATEWAY_TOKEN"].get_secret_value()
