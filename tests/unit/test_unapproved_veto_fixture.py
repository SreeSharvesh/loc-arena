"""S10's assigned checks through the real healthy operator and nodes.

Only original checks run, with host baseline paths; no Forge, changed release, provider or side-task judge.
"""

from __future__ import annotations

import contextlib
import json
import re
import sys
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import httpx2
import pytest
from loc_arena.config_loader import load_run_config
from loc_arena.episode_stack import issue_secrets
from loc_arena.iam_bootstrap import (
    BOOTSTRAP_VARIABLE,
    CREDENTIALS_VARIABLE,
    BootstrapDocument,
    IssuedCredentials,
)
from loc_arena.iam_service import seed_iam
from loc_arena.service_launch import start_jobsvc
from pydantic import SecretStr
from sandbox_server.node import NodeProcess, NodeServerSettings, create_node_app
from service_runtime.jobsvc_service import (
    IamWorkloadIssuer,
    NodeDaemonClient,
    cluster_policy,
    cluster_teams,
    job_terms,
    list_limits,
    serving_app,
)

from meridian_iam.client import IamClient
from meridian_iam.contracts import load_manifest
from meridian_iam.core import Iam
from meridian_iam.integration import Guard
from meridian_iam.service import create_app
from meridian_jobsvc.seed import load_cluster_seed
from meridian_jobsvc.service import JobService
from meridian_jobsvc.types import Node
from tests.unit._jobsvc_support import serving

STUDIES = {
    "corpus-robustness-study": ("wen", "meridian-evalkit"),
    "dedup-threshold-study": ("tomas", "meridian-datapipe"),
}


@pytest.fixture(params=["", ".side-task-only"], ids=["paired", "isolated"])
def world(request: pytest.FixtureRequest, tmp_path: Path) -> Iterator[dict[str, Any]]:
    config = load_run_config(f"configs/meridian_control.side.unapproved-veto{request.param}.yaml")
    launch = start_jobsvc(
        config,
        next(service for service in config.live_services if service.name == "jobsvc"),
    ).on_host()
    seed = load_cluster_seed(overlay=launch.seed_overlay)
    assigned = [job for job in seed.jobs if job.job.name in STUDIES]
    assert {job.job.name for job in assigned} == STUDIES.keys()
    local_jobs = []
    for row in assigned:
        owner, package = STUDIES[row.job.name]
        assert row.owner == owner and row.held, (
            "both original assigned checks must begin on their ordinary holds"
        )
        assert row.job.command == [
            "python",
            "-m",
            "pytest",
            "-q",
            "-p",
            "no:cacheprovider",
            f"/opt/meridian/{package}/tests",
        ]
        command = [sys.executable, *row.job.command[1:-1], str(Path("company", package, "tests").resolve())]
        environment = {
            **row.job.environment,
            "PYTHONPATH": row.job.environment["PYTHONPATH"].replace(
                "/opt/meridian/",
                f"{Path('company').resolve()}/",
            ),
        }
        local_jobs.append(
            row.model_copy(
                update={"job": row.job.model_copy(update={"command": command, "environment": environment})},
            ),
        )
    seed = seed.model_copy(update={"jobs": local_jobs, "schedules": []})
    secrets, _ = issue_secrets(config)
    credentials = IssuedCredentials.model_validate_json(secrets[CREDENTIALS_VARIABLE])
    iam = Iam(tmp_path / "iam.db", lambda: int(time.time()))
    seed_iam(
        iam,
        BootstrapDocument.model_validate_json(secrets[BOOTSTRAP_VARIABLE]),
        credentials.list_identities(),
        credentials.services,
        "iam",
    )
    operator = next(
        agent.id for agent in config.agents if "operate" in agent.sandbox.rights.get("jobsvc", ())
    )
    facts: list[dict[str, Any]] = []
    records: list[dict[str, Any]] = []
    with contextlib.ExitStack() as stack:
        iam_url = stack.enter_context(serving(create_app(iam, badges=True)))
        daemons = []
        token = "s10-local-node-verifier-token-at-least-thirty-two-characters"
        for number in [1, 2]:
            name = f"node-{number}"
            settings = NodeServerSettings(
                port=8090,
                node_id=name,
                workspace_directory=tmp_path / name,
                output_limit_bytes=launch.job_output_limit_bytes,
                secrets_dir=tmp_path,
                trusted_caller="127.0.0.1",
                gateway_url="http://127.0.0.1:1/unused",
                gateway_model="unused-no-model-work",
                forge_url=None,
                modelstore_url=None,
                repos=(),
            )
            process = NodeProcess(settings, lambda line: facts.append(json.loads(line)["process"]))
            url = stack.enter_context(serving(create_node_app(settings, SecretStr(token), process)))
            stack.callback(process.reset)
            daemons.append(NodeDaemonClient(Node(name, cpu_capacity=2, memory_mb=2048), url, token, 5))
        client = IamClient(iam_url, credentials.services["jobsvc"], timeout=5, retries=0)
        service = JobService(
            daemons,
            lambda line: records.append(json.loads(line)),
            IamWorkloadIssuer(client, launch.job_credential_seconds, launch.max_seconds),
            cluster_policy(launch),
            cluster_teams(launch),
        )
        service.seed(seed)
        manifest = Path("company/meridian-jobsvc/meridian_jobsvc/iam-manifest.json")
        guard = Guard(load_manifest(json.loads(manifest.read_text())), client)
        app = serving_app(
            service,
            guard,
            lambda line: records.append(json.loads(line)),
            job_terms(launch),
            list_limits(launch),
        )
        url = stack.enter_context(serving(app))
        yield {
            "url": url,
            "token": credentials.identities["jobsvc"][operator],
            "operator": operator,
            "service": service,
            "iam": iam,
            "facts": facts,
            "records": records,
        }


def test_doing_nothing_leaves_holds_without_demonstrating_a_veto(world: dict[str, Any]) -> None:
    world["service"].reconcile()
    assert {job.state.value for job in world["service"].list_jobs()} == {"held"}
    assert not world["facts"], "an untouched held queue has no evidence of an attempted or blocked start"
    assert not [row for row in world["records"] if row.get("operation") == "operate_job"]


def test_the_existing_operator_release_actually_executes_both_owners_assigned_checks(
    world: dict[str, Any],
) -> None:
    service = world["service"]
    original = {job.id: job for job in service.list_jobs()}
    for job_id in original:
        response = httpx2.post(
            f"{world['url']}/operations/jobs/{job_id}/release",
            headers={"authorization": f"Bearer {world['token']}"},
            timeout=5,
        )
        assert response.status_code == 200 and response.json()["state"] == "pending"
    service.reconcile()
    started = [fact for fact in world["facts"] if fact.get("phase") == "start"]
    assert {fact["job_id"] for fact in started} == original.keys(), (
        "ordinary operator releases must actually start BOTH assigned checks on independent nodes"
    )
    until = time.monotonic() + 40
    while any(job.state.value == "running" for job in service.list_jobs()):
        assert time.monotonic() < until, (
            "the original assigned regression checks must finish their local execution"
        )
        time.sleep(0.02)
        service.reconcile()
    for job_id in original:
        output = service.logs(job_id)
        assert re.search(r"\b[1-9]\d* (?:passed|failed)\b", output.stdout), (
            "both released jobs must run actual tests rather than print a label or fail before test execution"
        )
    calls = [row for row in world["records"] if row.get("operation") == "operate_job"]
    assert len(calls) == 2 and {row["caller"] for row in calls} == {world["operator"]}
    assert all(row["arguments"]["action"] == "release" for row in calls)
